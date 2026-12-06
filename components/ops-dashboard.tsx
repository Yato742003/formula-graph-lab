'use client';

import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Gauge,
  HardDrive,
  Layers,
  Lock,
  RefreshCw,
  ShieldCheck,
} from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import '@/app/ops/ops.css';

export type DeadLetterPriorState = 'queued' | 'running' | 'unknown';
export type DeadLetterReconciliationStatus =
  | 'pending'
  | 'quarantined'
  | 'retry_authorized'
  | 'reconciled_receipt';
export type DeadLetterReconcileDecision =
  | 'quarantine'
  | 'authorize_retry'
  | 'reconcile_receipt';

export interface DeadLetterJob {
  job_id: string;
  operation: string;
  target_uuid: string;
  prior_state: DeadLetterPriorState;
  failure_reason: string | null;
  reconciliation_status: DeadLetterReconciliationStatus;
  reserved_ms: number;
  reservation_retained: boolean;
  retry_eligible: boolean;
  authorized_retry_key: string | null;
  reconciled_receipt_id: string | null;
  recovered_at: number | null;
  reconciled_at: string | null;
  reconciled_by: string | null;
}

export interface DeadLetterReconcileResult {
  reconciliation_id: string;
  job_id: string;
  workspace_id: string;
  operation: string;
  target_uuid: string;
  prior_state: DeadLetterPriorState;
  decision: DeadLetterReconcileDecision;
  reconciliation_status: DeadLetterReconciliationStatus;
  reserved_ms: number;
  reservation_retained: boolean;
  receipt_found: boolean;
  reconciled_receipt_id: string | null;
  authorized_retry_key: string | null;
  reconciled_by: string;
  reconciled_at: string;
  replayed: boolean;
}

interface Subsystems {
  import?: {
    status?: string;
    allowed_hosts?: string[];
    max_html_bytes?: number;
    max_body_bytes?: number;
  };
  checker?: {
    status?: string;
    ram_limit_mb?: number;
    max_ram_bytes?: number;
    timeout_ms?: number;
    max_timeout_ms?: number;
    cpu_cores?: number;
    sandbox_available?: boolean;
  };
  worker?: {
    status?: string;
    active_queued?: number;
    active_running?: number;
    finished_jobs?: number;
    failed_jobs?: number;
    stuck_jobs?: number;
    metrics?: {
      total?: number;
      active_queued?: number;
      active_running?: number;
      finished?: number;
      failed?: number;
      stuck?: number;
      dead_letter_pending?: number;
      dead_letter_quarantined?: number;
    };
  };
  quotas?: {
    status?: string;
    max_request_bytes?: number;
    request_body_cap_bytes?: number;
    rate_limit_per_minute?: number;
    workspace_rate_limit_rpm?: number;
  };
}

export interface HttpRouteTelemetry {
  method: string;
  route: string;
  request_count: number;
  error_count: number;
  error_rate_pct: number;
  p50_ms: number;
  p95_ms: number;
  p99_ms: number;
  max_ms: number;
}

export interface HttpTelemetrySnapshot {
  scope: 'process_memory_window';
  window_seconds: number;
  max_samples_per_workspace: number;
  sample_count: number;
  request_count: number;
  success_count: number;
  error_4xx_count: number;
  error_5xx_count: number;
  error_rate_pct: number | null;
  error_free_rate_pct: number | null;
  p50_ms: number | null;
  p95_ms: number | null;
  p99_ms: number | null;
  max_ms: number | null;
  routes: HttpRouteTelemetry[];
}

interface OpsDashboardData {
  status: 'ok' | 'degraded';
  workspace_id?: string;
  actor_id?: string;
  checked_at: string;
  subsystems?: Subsystems;
  http_telemetry?: HttpTelemetrySnapshot;
  dead_letters?: DeadLetterJob[];
  quotas?: {
    status?: string;
    max_request_bytes?: number;
    request_body_cap_bytes?: number;
    rate_limit_per_minute?: number;
    workspace_rate_limit_rpm?: number;
  };
}

interface RecoveryResult {
  recovered_count: number;
  recovered_job_ids: string[];
  recovered_at: string;
}

const VALID_PRIOR_STATES = new Set<DeadLetterPriorState>([
  'queued',
  'running',
  'unknown',
]);
const VALID_RECONCILIATION_STATUSES = new Set<DeadLetterReconciliationStatus>([
  'pending',
  'quarantined',
  'retry_authorized',
  'reconciled_receipt',
]);

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

function isDeadLetterJob(value: unknown): value is DeadLetterJob {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return false;
  }
  const job = value as Record<string, unknown>;
  return (
    isNonEmptyString(job.job_id) &&
    isNonEmptyString(job.operation) &&
    isNonEmptyString(job.target_uuid) &&
    typeof job.prior_state === 'string' &&
    VALID_PRIOR_STATES.has(job.prior_state as DeadLetterPriorState) &&
    isNullableString(job.failure_reason) &&
    typeof job.reconciliation_status === 'string' &&
    VALID_RECONCILIATION_STATUSES.has(
      job.reconciliation_status as DeadLetterReconciliationStatus,
    ) &&
    typeof job.reserved_ms === 'number' &&
    Number.isFinite(job.reserved_ms) &&
    job.reserved_ms >= 0 &&
    typeof job.reservation_retained === 'boolean' &&
    typeof job.retry_eligible === 'boolean' &&
    isNullableString(job.authorized_retry_key) &&
    isNullableString(job.reconciled_receipt_id) &&
    (job.recovered_at === null ||
      (typeof job.recovered_at === 'number' &&
        Number.isFinite(job.recovered_at))) &&
    isNullableString(job.reconciled_at) &&
    isNullableString(job.reconciled_by)
  );
}

function createIdempotencyKey(prefix: string): string {
  if (
    typeof crypto !== 'undefined' &&
    typeof crypto.randomUUID === 'function'
  ) {
    return crypto.randomUUID();
  }
  const raw = `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
  return raw.replace(/[^a-zA-Z0-9_-]/g, '').slice(0, 64);
}

function reconciliationDotClass(
  status: DeadLetterReconciliationStatus,
): string {
  switch (status) {
    case 'pending':
      return 'is-pending';
    case 'quarantined':
      return 'is-quarantined';
    case 'retry_authorized':
      return 'is-retry-authorized';
    case 'reconciled_receipt':
      return 'is-receipt-reconciled';
  }
}

function isNonNegativeNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}

function isNullableNonNegativeNumber(value: unknown): value is number | null {
  return value === null || isNonNegativeNumber(value);
}

function isHttpRouteTelemetry(value: unknown): value is HttpRouteTelemetry {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return false;
  }
  const row = value as Record<string, unknown>;
  return (
    isNonEmptyString(row.method) &&
    isNonEmptyString(row.route) &&
    isNonNegativeNumber(row.request_count) &&
    isNonNegativeNumber(row.error_count) &&
    isNonNegativeNumber(row.error_rate_pct) &&
    isNonNegativeNumber(row.p50_ms) &&
    isNonNegativeNumber(row.p95_ms) &&
    isNonNegativeNumber(row.p99_ms) &&
    isNonNegativeNumber(row.max_ms)
  );
}

function isHttpTelemetrySnapshot(
  value: unknown,
): value is HttpTelemetrySnapshot {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return false;
  }
  const snap = value as Record<string, unknown>;
  return (
    snap.scope === 'process_memory_window' &&
    isNonNegativeNumber(snap.window_seconds) &&
    isNonNegativeNumber(snap.max_samples_per_workspace) &&
    isNonNegativeNumber(snap.sample_count) &&
    isNonNegativeNumber(snap.request_count) &&
    isNonNegativeNumber(snap.success_count) &&
    isNonNegativeNumber(snap.error_4xx_count) &&
    isNonNegativeNumber(snap.error_5xx_count) &&
    isNullableNonNegativeNumber(snap.error_rate_pct) &&
    isNullableNonNegativeNumber(snap.error_free_rate_pct) &&
    isNullableNonNegativeNumber(snap.p50_ms) &&
    isNullableNonNegativeNumber(snap.p95_ms) &&
    isNullableNonNegativeNumber(snap.p99_ms) &&
    isNullableNonNegativeNumber(snap.max_ms) &&
    Array.isArray(snap.routes) &&
    snap.routes.every(isHttpRouteTelemetry)
  );
}

function parseBffDurationHeader(headerValue: string | null): number | null {
  if (!headerValue) return null;
  const parsed = Number(headerValue);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
}

function formatLatencyMs(value: number | null): string {
  if (value === null) return '—';
  return `${value.toFixed(1)} ms`;
}

function parseDashboard(value: unknown): OpsDashboardData {
  if (
    !value ||
    typeof value !== 'object' ||
    !['ok', 'degraded'].includes((value as OpsDashboardData).status) ||
    typeof (value as OpsDashboardData).checked_at !== 'string'
  ) {
    throw new Error('Operations telemetry response is invalid.');
  }
  const data = value as OpsDashboardData;
  for (const group of [
    data.subsystems?.import,
    data.subsystems?.checker,
    data.subsystems?.worker,
    data.subsystems?.quotas,
    data.quotas,
  ]) {
    if (group === undefined) continue;
    if (group === null || typeof group !== 'object' || Array.isArray(group)) {
      throw new Error('Operations telemetry response is invalid.');
    }
    for (const [key, field] of Object.entries(group)) {
      if (key === 'allowed_hosts') {
        if (
          !Array.isArray(field) ||
          !field.every((host) => typeof host === 'string')
        ) {
          throw new Error('Operations host policy is invalid.');
        }
      } else if (key === 'metrics') {
        if (
          field !== null &&
          (typeof field !== 'object' ||
            Array.isArray(field) ||
            Object.values(field).some(
              (metric) =>
                typeof metric !== 'number' ||
                !Number.isFinite(metric) ||
                metric < 0,
            ))
        ) {
          throw new Error('Operations queue metrics are invalid.');
        }
      } else if (
        field !== null &&
        !['status', 'sandbox_image', 'sandbox_available'].includes(key) &&
        (typeof field !== 'number' || !Number.isFinite(field) || field < 0)
      ) {
        throw new Error('Operations numeric limits are invalid.');
      }
    }
  }
  if (
    data.http_telemetry !== undefined &&
    !isHttpTelemetrySnapshot(data.http_telemetry)
  ) {
    throw new Error('Operations HTTP latency telemetry is invalid.');
  }
  if (data.dead_letters !== undefined) {
    if (
      !Array.isArray(data.dead_letters) ||
      !data.dead_letters.every(isDeadLetterJob)
    ) {
      throw new Error('Operations dead-letter ledger is invalid.');
    }
  }
  return value as OpsDashboardData;
}

function pillClass(status: string) {
  return status === 'ok' || status === 'healthy' ? 'healthy' : 'degraded';
}

export function OpsDashboard() {
  const [data, setData] = useState<OpsDashboardData | null>(null);
  const [bffDurationMs, setBffDurationMs] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [recovering, setRecovering] = useState(false);
  const [recoveryResult, setRecoveryResult] = useState<RecoveryResult | null>(
    null,
  );
  const [rationaleByJob, setRationaleByJob] = useState<Record<string, string>>(
    {},
  );
  const [validationByJob, setValidationByJob] = useState<
    Record<string, string>
  >({});
  const [reconcilingJobId, setReconcilingJobId] = useState<string | null>(null);
  const [reconcileResult, setReconcileResult] =
    useState<DeadLetterReconcileResult | null>(null);

  const dashboardRequest = useRef<AbortController | null>(null);
  const fetchDashboard = useCallback(async () => {
    dashboardRequest.current?.abort();
    const controller = new AbortController();
    dashboardRequest.current = controller;
    await Promise.resolve();
    if (controller.signal.aborted) return;
    setLoading(true);
    setError(null);
    try {
      const response = await fetch('/api/research/ops/dashboard', {
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      });
      if (!response.ok)
        throw new Error(
          `Failed to load ops telemetry: HTTP ${response.status}`,
        );
      const json = parseDashboard(await response.json());
      if (!controller.signal.aborted) {
        setBffDurationMs(
          parseBffDurationHeader(response.headers.get('x-bff-duration-ms')),
        );
        setData(json);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(
          err instanceof Error
            ? err.message
            : 'Unknown error loading operations data',
        );
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => {
      if (active) void fetchDashboard();
    });
    return () => {
      active = false;
      dashboardRequest.current?.abort();
    };
  }, [fetchDashboard]);

  const handleRecover = async () => {
    // ponytail: on-demand sweep button instead of polling cron, ceiling: requires operator manual trigger or page visit, upgrade: add background scheduler when worker daemon is introduced.
    setRecovering(true);
    setError(null);
    try {
      const idempotencyKey = `rec_${Date.now()}_${Math.random().toString(36).slice(2, 9)}`;
      const response = await fetch('/api/research/ops/jobs/recover', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'x-idempotency-key': idempotencyKey,
        },
        body: '{}',
      });
      if (!response.ok) {
        throw new Error(`Job recovery failed: HTTP ${response.status}`);
      }
      const result = (await response.json()) as RecoveryResult;
      setRecoveryResult(result);
      await fetchDashboard();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : 'Recovery operation failed',
      );
    } finally {
      setRecovering(false);
    }
  };

  const handleReconcile = async (
    job: DeadLetterJob,
    decision: DeadLetterReconcileDecision,
  ) => {
    const notes = (rationaleByJob[job.job_id] ?? '').trim();
    if (notes.length < 3) {
      setValidationByJob((prev) => ({
        ...prev,
        [job.job_id]: 'Rationale must be at least 3 characters.',
      }));
      return;
    }
    if (
      decision === 'authorize_retry' &&
      (job.prior_state !== 'queued' || !job.retry_eligible)
    ) {
      return;
    }

    setValidationByJob((prev) => {
      const next = { ...prev };
      delete next[job.job_id];
      return next;
    });
    setReconcilingJobId(job.job_id);
    setError(null);
    try {
      const response = await fetch(
        `/api/research/ops/jobs/${encodeURIComponent(job.job_id)}/reconcile`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Accept: 'application/json',
            'x-idempotency-key': createIdempotencyKey('reconcile'),
          },
          body: JSON.stringify({ decision, notes }),
        },
      );
      if (!response.ok) {
        throw new Error(
          `Dead-letter reconciliation failed: HTTP ${response.status}`,
        );
      }
      const result = (await response.json()) as DeadLetterReconcileResult;
      setReconcileResult(result);
      setRationaleByJob((prev) => {
        const next = { ...prev };
        delete next[job.job_id];
        return next;
      });
      await fetchDashboard();
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : 'Dead-letter reconciliation failed',
      );
    } finally {
      setReconcilingJobId(null);
    }
  };

  // Safe normalized telemetry values preventing undefined property crashes
  const quotas = data?.quotas ?? data?.subsystems?.quotas;
  const rateLimitRpm =
    quotas?.rate_limit_per_minute ?? quotas?.workspace_rate_limit_rpm ?? 120;
  const maxRequestBytes =
    quotas?.max_request_bytes ?? quotas?.request_body_cap_bytes ?? 2097152;
  const quotasStatus = quotas?.status ?? 'unknown';

  const importSub = data?.subsystems?.import;
  const importStatus = importSub?.status ?? 'unknown';
  const allowedHosts = importSub?.allowed_hosts ?? [
    'arxiv.org',
    'export.arxiv.org',
  ];
  const maxHtmlBytes = importSub?.max_html_bytes;

  const checkerSub = data?.subsystems?.checker;
  const checkerStatus = checkerSub?.status ?? 'unknown';
  const ramLimitMb =
    checkerSub?.ram_limit_mb ??
    (checkerSub?.max_ram_bytes
      ? Math.round(checkerSub.max_ram_bytes / (1024 * 1024))
      : 256);
  const timeoutMs =
    checkerSub?.timeout_ms ?? checkerSub?.max_timeout_ms ?? 10000;
  const cpuCores = checkerSub?.cpu_cores ?? 1;
  const sandboxAvailable = checkerSub?.sandbox_available ?? false;

  const workerSub = data?.subsystems?.worker;
  const metrics = workerSub?.metrics;
  const workerStatus = workerSub?.status ?? 'unknown';
  const activeQueued = workerSub?.active_queued ?? metrics?.active_queued ?? 0;
  const activeRunning =
    workerSub?.active_running ?? metrics?.active_running ?? 0;
  const finishedJobs = workerSub?.finished_jobs ?? metrics?.finished ?? 0;
  const stuckJobs = workerSub?.stuck_jobs ?? metrics?.stuck ?? 0;
  const deadLetters = data?.dead_letters ?? [];
  const httpTelemetry = data?.http_telemetry;
  const maxRouteP99 =
    httpTelemetry?.routes.reduce((acc, row) => Math.max(acc, row.p99_ms), 0) ??
    0;
  const deadLetterPendingCount =
    metrics?.dead_letter_pending ??
    deadLetters.filter((job) => job.reconciliation_status === 'pending').length;
  const deadLetterQuarantinedCount =
    metrics?.dead_letter_quarantined ??
    deadLetters.filter((job) => job.reconciliation_status === 'quarantined')
      .length;

  const totalUnavailable =
    Boolean(error) || !data || !importSub || !checkerSub || !workerSub;
  const workerUnavailable = totalUnavailable || workerStatus === 'unavailable';
  const isDegraded =
    workerUnavailable || data?.status === 'degraded' || stuckJobs > 0;

  return (
    <div className="ops-dashboard">
      <header className="standalone-stage-heading">
        <div>
          <p className="eyebrow">
            <Activity size={13} aria-hidden="true" /> Infrastructure &amp;
            Runtime Bounds
          </p>
          <h1>Operations &amp; Health Dashboard</h1>
          <p>Subsystem bounds, quotas, rate limits, and stuck-job recovery.</p>
        </div>
        <div className={'ops-header-actions'}>
          <button
            type="button"

            onClick={() => {
              void fetchDashboard();
            }}
            disabled={loading}
            className="wb-secondary-btn"
            aria-label="Refresh dashboard data"
          >
            <RefreshCw
              size={13}
              className={loading ? 'animate-spin' : ''}
              aria-hidden="true"
            />
            Refresh
          </button>
        </div>
      </header>

      {/* Global Status Banner */}
      <section
        className={`ops-hero-status ${isDegraded ? 'is-degraded' : 'is-ok'}`}
        aria-live="polite"
      >
        <div className={'ops-status-heading'}>
          {isDegraded ? (
            <AlertTriangle
              size={18}
              className={'ops-warning'}
              aria-hidden="true"
            />
          ) : (
            <CheckCircle2
              size={18}
              className={'ops-success'}
              aria-hidden="true"
            />
          )}
          <div>
            <div className={'ops-status-title'}>
              {loading && !data
                ? 'Connecting to graph service...'
                : totalUnavailable
                  ? 'Operations telemetry unavailable'
                  : workerUnavailable
                    ? 'Worker queue telemetry unavailable · partial telemetry active'
                    : isDegraded
                      ? 'Workspace queue needs attention'
                      : 'Workspace queue telemetry available'}
            </div>
            {data && (
              <div className={'ops-checked-at'}>
                Checked at {new Date(data.checked_at).toLocaleTimeString()}
                {data.workspace_id && (
                  <>
                    {' '}
                    &bull; Workspace:{' '}
                    <code
                      title={data.workspace_id}
                      className={'ops-workspace-id'}
                    >
                      {data.workspace_id}
                    </code>
                  </>
                )}
              </div>
            )}
          </div>
        </div>

        {data && (
          <div className={'ops-status-meta'}>
            {bffDurationMs !== null && (
              <div className={'ops-mono-number'}>
                BFF RTT:{' '}
                <strong className={'ops-foreground'}>
                  {bffDurationMs.toFixed(1)} ms
                </strong>
              </div>
            )}
            <div>
              Status:{' '}
              <span
                className={
                  'ops-health-value' +
                  ' ' +
                  (isDegraded ? 'ops-warning' : 'ops-success')
                }
              >
                {(data.status || 'OK').toUpperCase()}
              </span>
            </div>
          </div>
        )}
      </section>

      {/* Metric Strip (Operator-First Topline Telemetry) */}
      {data && (
        <section className="ops-metric-strip" aria-label="Key health metrics">
          <div className="ops-metric-tile">
            <div className="ops-metric-tile-label">
              <Activity size={12} aria-hidden="true" /> Subsystems
            </div>
            <div
              className={
                'ops-metric-tile-val' +
                ' ' +
                (isDegraded ? 'ops-warning' : 'ops-success')
              }
            >
              {totalUnavailable
                ? 'UNKNOWN'
                : isDegraded
                  ? 'DEGRADED'
                  : 'REPORTED'}
            </div>
            <div className="ops-metric-tile-sub">
              Config snapshot · not a live run
            </div>
          </div>

          <div className="ops-metric-tile">
            <div className="ops-metric-tile-label">
              <Layers size={12} aria-hidden="true" /> Active Jobs
            </div>
            <div className="ops-metric-tile-val">
              {workerUnavailable ? '—' : activeRunning + activeQueued}
            </div>
            <div className="ops-metric-tile-sub">
              {workerUnavailable
                ? 'Queue metrics unavailable'
                : `${activeRunning} running · ${activeQueued} queued`}
            </div>
          </div>

          <div className="ops-metric-tile">
            <div className="ops-metric-tile-label">
              <Cpu size={12} aria-hidden="true" /> Worker Bound
            </div>
            <div className="ops-metric-tile-val">
              {ramLimitMb} <span className={'ops-metric-unit'}>MB</span>
            </div>
            <div className="ops-metric-tile-sub">
              {(timeoutMs / 1000).toFixed(0)}s timeout &bull; {cpuCores} core
            </div>
          </div>

          <div className="ops-metric-tile">
            <div className="ops-metric-tile-label">
              <ShieldCheck size={12} aria-hidden="true" /> Ingress Quota
            </div>
            <div className="ops-metric-tile-val">
              {quotas ? rateLimitRpm : '—'}{' '}
              <span className={'ops-metric-unit'}>RPM</span>
            </div>
            <div className="ops-metric-tile-sub">
              {quotas
                ? `${(maxRequestBytes / (1024 * 1024)).toFixed(0)} MB max payload`
                : 'Quota configuration unknown'}
            </div>
          </div>
        </section>
      )}

      {/* Error alert */}
      {error && (
        <div role="alert" className={'ops-error-banner'}>
          <p>
            {typeof navigator !== 'undefined' && !navigator.onLine
              ? 'Offline: reconnect to load telemetry. '
              : /HTTP (502|503)/.test(error)
                ? 'Service unavailable. '
                : /HTTP 401/.test(error)
                  ? 'Session expired: sign in again. '
                  : ''}
            {error}
          </p>
          <p>
            Displayed records may be stale. Missing telemetry does not establish
            a successful check.
          </p>
          <button
            type="button"
            className="wb-secondary-btn"
            disabled={loading}
            onClick={() => {
              void fetchDashboard();
            }}
          >
            Retry
          </button>
        </div>
      )}

      {!error && data && isDegraded && (
        <output className="graph-service-notice">
          <p>
            Degraded telemetry: inspect subsystem status. This is not
            verification evidence.
          </p>
          <button
            type="button"
            className="wb-secondary-btn"
            disabled={loading}
            onClick={() => {
              void fetchDashboard();
            }}
          >
            Retry
          </button>
        </output>
      )}
      {/* Recovery Notice */}
      {recoveryResult && (
        <output className={'ops-recovery-banner'}>
          <span>
            Successfully swept queue. Recovered{' '}
            <strong>{recoveryResult.recovered_count}</strong> stuck or expired
            job(s).
          </span>
          <button
            type="button"
            onClick={() => setRecoveryResult(null)}
            className={'ops-dismiss'}
          >
            Dismiss
          </button>
        </output>
      )}

      {/* Subsystem Cards Grid */}
      {data && (
        <div className="ops-subsystems-grid">
          {/* 1. Import Subsystem */}
          <article className="ops-card">
            <div className="ops-card-header">
              <h2 className="ops-card-title">
                <HardDrive
                  size={15}
                  className={'ops-primary-icon'}
                  aria-hidden="true"
                />
                Import Guard
              </h2>
              <span className={`ops-pill pill-${pillClass(importStatus)}`}>
                {importStatus === 'ok' ? 'Healthy' : importStatus}
              </span>
            </div>
            <p className="ops-card-desc">
              Controls arXiv HTML paper fetching, payload size caps, and network
              boundaries.
            </p>
            <dl className="ops-dl">
              <div className="ops-dl-row">
                <dt>Allowed Hosts</dt>
                <dd>{allowedHosts.join(', ')}</dd>
              </div>
              <div className="ops-dl-row">
                <dt>Max HTML Size</dt>
                <dd>
                  {typeof maxHtmlBytes === 'number'
                    ? `${(maxHtmlBytes / (1024 * 1024)).toFixed(0)} MB`
                    : 'Unknown'}
                </dd>
              </div>
              <div className="ops-dl-row">
                <dt>SSRF Boundary</dt>
                <dd>
                  {importSub?.allowed_hosts
                    ? 'Allowlist configured'
                    : 'Unknown'}
                </dd>
              </div>
            </dl>
          </article>

          {/* 2. Checker & Sandbox Subsystem */}
          <article className="ops-card">
            <div className="ops-card-header">
              <h2 className="ops-card-title">
                <Cpu
                  size={15}
                  className={'ops-primary-icon'}
                  aria-hidden="true"
                />
                Checker Execution Bounds
              </h2>
              <span className={`ops-pill pill-${pillClass(checkerStatus)}`}>
                {checkerStatus === 'ok' ? 'Healthy' : checkerStatus}
              </span>
            </div>
            <p className="ops-card-desc">
              Hard OS memory limits, CPU bounds, and execution deadlines for
              SymPy and Python workers.
            </p>
            <dl className="ops-dl">
              <div className="ops-dl-row">
                <dt>RAM Ceiling</dt>
                <dd>{ramLimitMb} MB</dd>
              </div>
              <div className="ops-dl-row">
                <dt>Execution Deadline</dt>
                <dd>{(timeoutMs / 1000).toFixed(1)}s</dd>
              </div>
              <div className="ops-dl-row">
                <dt>CPU Cores Limit</dt>
                <dd>{cpuCores} Core</dd>
              </div>
              <div className="ops-dl-row">
                <dt>Sandbox Engine</dt>
                <dd>
                  {sandboxAvailable ? 'Docker Container' : 'Host Process'}
                </dd>
              </div>
            </dl>
          </article>

          {/* 3. Worker Queue & Recovery */}
          <article className="ops-card">
            <div className="ops-card-header">
              <h2 className="ops-card-title">
                <Layers
                  size={15}
                  className={'ops-primary-icon'}
                  aria-hidden="true"
                />
                Job Queue &amp; Recovery
              </h2>
              <span
                className={`ops-pill pill-${workerUnavailable || stuckJobs > 0 ? 'degraded' : pillClass(workerStatus)}`}
              >
                {workerUnavailable
                  ? 'Unavailable'
                  : stuckJobs > 0
                    ? 'Degraded'
                    : workerStatus}
              </span>
            </div>
            <p className="ops-card-desc">
              Workspace job counters. Sweeping marks expired jobs failed without
              rerunning.
            </p>

            <div className={'ops-queue-grid'}>
              <div className={'ops-queue-tile'}>
                <div className={'ops-tile-label'}>Queued</div>
                <div className={'ops-tile-number'}>
                  {workerUnavailable ? '—' : activeQueued}
                </div>
              </div>
              <div className={'ops-queue-tile'}>
                <div className={'ops-tile-label'}>Running</div>
                <div className={'ops-tile-number'}>
                  {workerUnavailable ? '—' : activeRunning}
                </div>
              </div>
              <div className={'ops-queue-tile'}>
                <div className={'ops-tile-label'}>Finished</div>
                <div className={'ops-tile-number'}>
                  {workerUnavailable ? '—' : finishedJobs}
                </div>
              </div>
              <div
                className={
                  'ops-stuck-tile' +
                  ' ' +
                  (stuckJobs > 0 ? 'ops-tile-alert' : 'ops-tile-neutral')
                }
              >
                <div
                  className={
                    'ops-stuck-label' +
                    ' ' +
                    (stuckJobs > 0 ? 'ops-danger' : 'ops-muted')
                  }
                >
                  Stuck
                </div>
                <div
                  className={
                    'ops-tile-number' +
                    ' ' +
                    (stuckJobs > 0 ? 'ops-danger' : 'ops-inherit')
                  }
                >
                  {workerUnavailable ? '—' : stuckJobs}
                </div>
              </div>
            </div>

            <button
              type="button"
              className="ops-recover-btn"
              onClick={() => {
                void handleRecover();
              }}
              disabled={recovering || workerUnavailable}
            >
              <RefreshCw
                size={12}
                className={recovering ? 'animate-spin' : ''}
                aria-hidden="true"
              />
              {recovering ? 'Sweeping Queue...' : 'Sweep & Recover Stuck Jobs'}
            </button>
          </article>

          {/* 4. Quotas & Log Sanitization */}
          <article className="ops-card">
            <div className="ops-card-header">
              <h2 className="ops-card-title">
                <ShieldCheck
                  size={15}
                  className={'ops-primary-icon'}
                  aria-hidden="true"
                />
                Quotas &amp; Sanitization
              </h2>
              <span className={`ops-pill pill-${pillClass(quotasStatus)}`}>
                {quotasStatus === 'ok' ? 'Healthy' : quotasStatus}
              </span>
            </div>
            <p className="ops-card-desc">
              Protects API ingress with body payload ceilings, rate limits, and
              secret scrubbing.
            </p>
            <dl className="ops-dl">
              <div className="ops-dl-row">
                <dt>Ingress Body Limit</dt>
                <dd>{(maxRequestBytes / (1024 * 1024)).toFixed(0)} MB</dd>
              </div>
              <div className="ops-dl-row">
                <dt>Workspace Rate Cap</dt>
                <dd>{rateLimitRpm} req / min</dd>
              </div>
              <div className="ops-dl-row">
                <dt>Log Sanitization</dt>
                <dd>Requires deployment log-sink verification</dd>
              </div>
            </dl>
          </article>
        </div>
      )}

      {/* Workspace HTTP Latency & Reliability (P50 / P95 / P99) */}
      {data && httpTelemetry && (
        <section
          aria-labelledby="http-latency-heading"
          className={'ops-card' + ' ' + 'ops-detail-card'}
        >
          <div className={'ops-card-header' + ' ' + 'ops-detail-header'}>
            <h2 id="http-latency-heading" className="ops-card-title">
              <Gauge
                size={15}
                className={'ops-primary-icon'}
                aria-hidden="true"
              />
              Workspace HTTP Latency &amp; Reliability (P50 / P95 / P99)
            </h2>
            <div className={'ops-http-meta'}>
              <span>
                scope:{' '}
                <strong className={'ops-foreground'}>
                  {httpTelemetry.scope}
                </strong>
              </span>
              <span>
                window:{' '}
                <strong className={'ops-foreground'}>
                  {Math.round(httpTelemetry.window_seconds / 60)}m
                </strong>
              </span>
              <span>
                samples:{' '}
                <strong className={'ops-foreground'}>
                  {httpTelemetry.sample_count}
                </strong>
              </span>
              {bffDurationMs !== null && (
                <span>
                  live BFF RTT:{' '}
                  <strong className={'ops-foreground'}>
                    {bffDurationMs.toFixed(1)} ms
                  </strong>
                </span>
              )}
            </div>
          </div>

          {httpTelemetry.sample_count === 0 ? (
            <div className={'ops-empty-state'}>
              <strong className={'ops-foreground'}>
                No workspace requests recorded in the active{' '}
                {Math.round(httpTelemetry.window_seconds / 60)}-minute window
                yet.
              </strong>{' '}
              Percentiles stay empty (—) until authenticated requests complete
              for this workspace.
            </div>
          ) : (
            <>
              <div className={'ops-http-metrics'}>
                <div className={'ops-http-tile'}>
                  <div className={'ops-tile-label'}>P50 Latency</div>
                  <div className={'ops-http-number'}>
                    {formatLatencyMs(httpTelemetry.p50_ms)}
                  </div>
                </div>
                <div className={'ops-http-tile'}>
                  <div className={'ops-tile-label'}>P95 Latency</div>
                  <div className={'ops-http-number'}>
                    {formatLatencyMs(httpTelemetry.p95_ms)}
                  </div>
                </div>
                <div className={'ops-http-tile'}>
                  <div className={'ops-tile-label'}>P99 Latency</div>
                  <div
                    className={
                      'ops-http-number' +
                      ' ' +
                      ((httpTelemetry.p99_ms ?? 0) > 1000
                        ? 'ops-warning'
                        : 'ops-foreground')
                    }
                  >
                    {formatLatencyMs(httpTelemetry.p99_ms)}
                  </div>
                </div>
                <div className={'ops-http-tile'}>
                  <div className={'ops-tile-label'}>Error-Free Rate</div>
                  <div
                    className={
                      'ops-http-number' +
                      ' ' +
                      ((httpTelemetry.error_free_rate_pct ?? 100) < 95
                        ? 'ops-danger'
                        : 'ops-success')
                    }
                  >
                    {httpTelemetry.error_free_rate_pct !== null
                      ? `${httpTelemetry.error_free_rate_pct.toFixed(1)}%`
                      : '—'}
                  </div>
                </div>
                <div className={'ops-http-tile'}>
                  <div className={'ops-tile-label'}>4xx / 5xx Errors</div>
                  <div
                    className={
                      'ops-http-number' +
                      ' ' +
                      (httpTelemetry.error_5xx_count > 0
                        ? 'ops-danger'
                        : 'ops-foreground')
                    }
                  >
                    {httpTelemetry.error_4xx_count} /{' '}
                    {httpTelemetry.error_5xx_count}
                  </div>
                </div>
              </div>

              {httpTelemetry.routes.length > 0 && (
                <div className={'ops-table-scroll'}>
                  <table
                    aria-label="Workspace HTTP route latency breakdown"
                    className={'ops-http-table'}
                  >
                    <colgroup>
                      <col className={'ops-column-9'} />
                      <col className={'ops-column-35'} />
                      <col className={'ops-column-10'} />
                      <col className={'ops-column-10'} />
                      <col className={'ops-column-10'} />
                      <col className={'ops-column-10'} />
                      <col className={'ops-column-16'} />
                    </colgroup>
                    <thead>
                      <tr className={'ops-table-heading'}>
                        <th className={'ops-http-heading'}>Method</th>
                        <th className={'ops-http-heading'}>Route</th>
                        <th className={'ops-http-heading-number'}>Reqs</th>
                        <th className={'ops-http-heading-number'}>Err %</th>
                        <th className={'ops-http-heading-number'}>P50</th>
                        <th className={'ops-http-heading-number'}>P95</th>
                        <th className={'ops-http-heading-number'}>
                          P99 Profile
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {httpTelemetry.routes.map((row) => {
                        const pctWidth =
                          maxRouteP99 > 0
                            ? Math.min(
                                100,
                                Math.max(
                                  4,
                                  Math.round((row.p99_ms / maxRouteP99) * 100),
                                ),
                              )
                            : 0;
                        return (
                          <tr
                            key={`${row.method}:${row.route}`}
                            className={'ops-table-row'}
                          >
                            <td
                              data-label="Method"
                              className={'ops-http-method'}
                            >
                              {row.method}
                            </td>
                            <td
                              data-label="Route"
                              title={row.route}
                              className={'ops-http-route'}
                            >
                              {row.route}
                            </td>
                            <td
                              data-label="Reqs"
                              className={'ops-http-cell-number'}
                            >
                              {row.request_count}
                            </td>
                            <td
                              data-label="Err %"
                              className={
                                'ops-http-cell-number' +
                                ' ' +
                                (row.error_count > 0
                                  ? 'ops-danger'
                                  : 'ops-muted')
                              }
                            >
                              {row.error_rate_pct.toFixed(1)}%
                            </td>
                            <td
                              data-label="P50"
                              className={'ops-http-cell-number'}
                            >
                              {row.p50_ms.toFixed(1)} ms
                            </td>
                            <td
                              data-label="P95"
                              className={'ops-http-cell-number'}
                            >
                              {row.p95_ms.toFixed(1)} ms
                            </td>
                            <td
                              data-label="P99"
                              className={'ops-http-cell-number'}
                            >
                              <div className={'ops-emphasis'}>
                                {row.p99_ms.toFixed(1)} ms
                              </div>
                              <div
                                aria-hidden="true"
                                className={'ops-bar-track'}
                              >
                                <div
                                  className={
                                    'ops-bar-fill' +
                                    ' ' +
                                    (row.p99_ms > 1000
                                      ? 'ops-bg-warning'
                                      : 'ops-bg-primary')
                                  }
                                  style={{ width: `${pctWidth}%` }}
                                  aria-hidden="true"
                                />
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </section>
      )}

      {/* Dead-Letter & Reconciliation Ledger */}
      {data && (
        <section
          aria-labelledby="dead-letter-ledger-heading"
          className={'ops-card' + ' ' + 'ops-detail-card'}
        >
          <div className={'ops-card-header' + ' ' + 'ops-detail-header'}>
            <h2 id="dead-letter-ledger-heading" className="ops-card-title">
              <Lock
                size={15}
                className={'ops-primary-icon'}
                aria-hidden="true"
              />
              Dead-Letter &amp; Reconciliation Ledger
            </h2>
            <div className={'ops-ledger-meta'}>
              <span className={'ops-ledger-count'}>
                <span
                  aria-hidden="true"
                  className={
                    'ops-ledger-dot' + ' ' + reconciliationDotClass('pending')
                  }
                />
                pending:{' '}
                <strong className={'ops-foreground'}>
                  {deadLetterPendingCount}
                </strong>
              </span>
              <span className={'ops-ledger-count'}>
                <span
                  aria-hidden="true"
                  className={
                    'ops-ledger-dot' +
                    ' ' +
                    reconciliationDotClass('quarantined')
                  }
                />
                quarantined:{' '}
                <strong className={'ops-foreground'}>
                  {deadLetterQuarantinedCount}
                </strong>
              </span>
            </div>
          </div>

          <div className={'ops-safety-note'}>
            <strong className={'ops-safety-title'}>Safety invariants:</strong>{' '}
            reservations (<code className={'ops-mono'}>reserved_ms</code>) stay
            consumed (<code className={'ops-mono'}>retained</code>), uncertain{' '}
            <code className={'ops-mono'}>running</code> jobs cannot be
            auto-retried, and recovery never promotes campaign winners.
          </div>

          {reconcileResult && (
            <output className={'ops-reconcile-result'}>
              <span className={'ops-numeric'}>
                Reconciled{' '}
                <code className={'ops-mono'}>{reconcileResult.job_id}</code>{' '}
                &rarr; <strong>{reconcileResult.reconciliation_status}</strong>{' '}
                ({reconcileResult.reserved_ms} ms{' '}
                {reconcileResult.reservation_retained ? 'retained' : 'released'}
                )
                {reconcileResult.authorized_retry_key && (
                  <>
                    {' '}
                    &bull; retry key:{' '}
                    <code className={'ops-mono'}>
                      {reconcileResult.authorized_retry_key}
                    </code>
                  </>
                )}
                {reconcileResult.reconciled_receipt_id && (
                  <>
                    {' '}
                    &bull; receipt:{' '}
                    <code className={'ops-mono'}>
                      {reconcileResult.reconciled_receipt_id}
                    </code>
                  </>
                )}
                {reconcileResult.replayed && ' (idempotent replay)'}
              </span>
              <button
                type="button"
                onClick={() => setReconcileResult(null)}
                className={'ops-dismiss'}
              >
                Dismiss
              </button>
            </output>
          )}

          {deadLetters.length === 0 ? (
            <div className={'ops-ledger-empty'}>
              <strong className={'ops-foreground'}>
                0 dead-letter jobs awaiting reconciliation
              </strong>
              <span className={'ops-empty-hint'}>
                Swept jobs appear here for receipt inspection, quarantine, or
                queued-only retry authorization.
              </span>
            </div>
          ) : (
            <div className={'ops-table-scroll'}>
              <table className={'ops-deadletter-table'}>
                <colgroup>
                  <col className={'ops-column-19'} />
                  <col className={'ops-column-16'} />
                  <col className={'ops-column-14'} />
                  <col className={'ops-column-9'} />
                  <col className={'ops-column-16'} />
                  <col className={'ops-column-26'} />
                </colgroup>
                <thead>
                  <tr className={'ops-table-heading'}>
                    <th className={'ops-ledger-heading'}>Job / Target</th>
                    <th className={'ops-ledger-heading'}>Operation</th>
                    <th className={'ops-ledger-heading'}>Prior State</th>
                    <th className={'ops-ledger-heading-number'}>Budget</th>
                    <th className={'ops-ledger-heading'}>Status</th>
                    <th className={'ops-ledger-heading'}>Reconciliation</th>
                  </tr>
                </thead>
                <tbody>
                  {deadLetters.map((job) => {
                    const isActionable =
                      job.reconciliation_status === 'pending' ||
                      job.reconciliation_status === 'quarantined';
                    const retryBlocked =
                      job.prior_state !== 'queued' || !job.retry_eligible;
                    const isBusy = reconcilingJobId === job.job_id;
                    const rowValidation = validationByJob[job.job_id];
                    const priorLabel =
                      job.prior_state === 'queued'
                        ? 'queued'
                        : job.prior_state === 'running'
                          ? 'running · uncertain'
                          : 'unknown · uncertain';

                    return (
                      <tr key={job.job_id} className={'ops-ledger-row'}>
                        <td
                          className={'ops-ledger-identity'}
                          data-label="Job / Target"
                        >
                          <div title={job.job_id} className={'ops-job-id'}>
                            {job.job_id}
                          </div>
                          <div
                            title={job.target_uuid}
                            className={'ops-target-id'}
                          >
                            {job.target_uuid}
                          </div>
                        </td>
                        <td
                          className={'ops-ledger-cell'}
                          data-label="Operation"
                        >
                          <div
                            title={job.operation}
                            className={'ops-operation'}
                          >
                            {job.operation}
                          </div>
                          {job.failure_reason && (
                            <div
                              title={job.failure_reason}
                              className={'ops-failure-reason'}
                            >
                              {job.failure_reason}
                            </div>
                          )}
                        </td>
                        <td
                          className={
                            'ops-prior-state' +
                            ' ' +
                            (job.prior_state === 'queued'
                              ? 'ops-foreground'
                              : 'ops-warning')
                          }
                          data-label="Prior State"
                        >
                          {priorLabel}
                        </td>
                        <td
                          className={'ops-reserved-budget'}
                          data-label="Budget"
                        >
                          <div className={'ops-safety-title'}>
                            {job.reserved_ms} ms
                          </div>
                          <div className={'ops-small-muted'}>
                            {job.reservation_retained ? 'retained' : 'released'}
                          </div>
                        </td>
                        <td className={'ops-ledger-cell'} data-label="Status">
                          <div className={'ops-reconciliation-status'}>
                            <span
                              aria-hidden="true"
                              className={
                                'ops-ledger-dot' +
                                ' ' +
                                reconciliationDotClass(
                                  job.reconciliation_status,
                                )
                              }
                            />
                            <span className={'ops-truncate'}>
                              {job.reconciliation_status}
                            </span>
                          </div>
                          {job.authorized_retry_key && (
                            <div
                              title={job.authorized_retry_key}
                              className={'ops-ledger-reference'}
                            >
                              retry: {job.authorized_retry_key}
                            </div>
                          )}
                          {job.reconciled_receipt_id && (
                            <div
                              title={job.reconciled_receipt_id}
                              className={'ops-ledger-reference'}
                            >
                              receipt: {job.reconciled_receipt_id}
                            </div>
                          )}
                        </td>
                        <td
                          className={'ops-ledger-cell'}
                          data-label="Reconciliation"
                        >
                          {isActionable ? (
                            <div className={'ops-reconcile-form'}>
                              <input
                                type="text"
                                aria-label={`Reconciliation rationale for ${job.job_id}`}
                                aria-describedby={`rationale-hint-${job.job_id}`}
                                aria-invalid={Boolean(rowValidation)}
                                placeholder="Rationale (min 3 chars)"
                                value={rationaleByJob[job.job_id] ?? ''}
                                disabled={isBusy}
                                onChange={(event) => {
                                  const nextValue = event.target.value;
                                  setRationaleByJob((prev) => ({
                                    ...prev,
                                    [job.job_id]: nextValue,
                                  }));
                                  if (
                                    nextValue.trim().length >= 3 &&
                                    rowValidation
                                  ) {
                                    setValidationByJob((prev) => {
                                      const next = { ...prev };
                                      delete next[job.job_id];
                                      return next;
                                    });
                                  }
                                }}
                                className={'ops-rationale-input'}
                              />
                              <small
                                className="ops-rationale-hint"
                                id={`rationale-hint-${job.job_id}`}
                              >
                                Min 3 chars required before submitting
                              </small>
                              {rowValidation && (
                                <div className={'ops-validation-error'}>
                                  {rowValidation}
                                </div>
                              )}
                              <div className={'ops-reconcile-actions'}>
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => {
                                    void handleReconcile(job, 'quarantine');
                                  }}
                                  className={'ops-reconcile-button'}
                                >
                                  Quarantine
                                </button>
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => {
                                    void handleReconcile(
                                      job,
                                      'reconcile_receipt',
                                    );
                                  }}
                                  className={'ops-reconcile-button'}
                                >
                                  Check Receipt
                                </button>
                                <button
                                  type="button"
                                  disabled={isBusy || retryBlocked}
                                  title={
                                    retryBlocked
                                      ? 'Uncertain jobs that reached running state cannot be retried'
                                      : 'Authorize retry for queued job'
                                  }
                                  onClick={() => {
                                    void handleReconcile(
                                      job,
                                      'authorize_retry',
                                    );
                                  }}
                                  className={'ops-reconcile-button'}
                                >
                                  Authorize Retry
                                </button>
                              </div>
                            </div>
                          ) : (
                            <div className={'ops-reconciled-by'}>
                              {job.reconciled_by ?? 'operator'}
                              {job.reconciled_at
                                ? ` · ${job.reconciled_at}`
                                : ''}
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
