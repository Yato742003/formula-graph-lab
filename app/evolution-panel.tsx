'use client';

import { useEffect, useRef, useState } from 'react';
import { FileText, GitBranch, RefreshCw, ShieldAlert, Square } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import {
  buildEvolutionCampaignReport,
  downloadTextReport,
  type EvolutionCampaignReportInput,
  type EvolutionCandidateEvaluationSummary,
} from '@/lib/report-export';

type EvolutionCampaignView = {
  evolutionId: string;
  specId: string;
  status: 'active' | 'search_stopped' | 'finalists_frozen' | 'stopped';
  searchStopReason: string;
  stopReason: string;
  generation: number;
  comparedCount: number;
  paretoCount: number;
  finalistCount: number;
  winnerCount: number;
  paretoIds: string[];
};

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function parseEvolutionCampaign(value: unknown): EvolutionCampaignView {
  if (
    !record(value) ||
    typeof value.evolution_id !== 'string' ||
    !/^evo_[a-f0-9]{32}$/.test(value.evolution_id) ||
    !record(value.spec) ||
    typeof value.spec.spec_id !== 'string' ||
    !['active', 'search_stopped', 'finalists_frozen', 'stopped'].includes(
      String(value.status),
    ) ||
    typeof value.search_stop_reason !== 'string' ||
    typeof value.stop_reason !== 'string' ||
    typeof value.generation !== 'number' ||
    !Number.isInteger(value.generation) ||
    value.generation < 0 ||
    !Array.isArray(value.evaluations) ||
    !Array.isArray(value.pareto_archive) ||
    !Array.isArray(value.finalist_ids) ||
    !Array.isArray(value.winner_ids) ||
    ![value.pareto_archive, value.finalist_ids, value.winner_ids].every(items =>
      items.every(item => typeof item === 'string'),
    )
  ) {
    throw new Error('Invalid evolution campaign response.');
  }
  return {
    evolutionId: value.evolution_id,
    specId: value.spec.spec_id,
    status: value.status as EvolutionCampaignView['status'],
    searchStopReason: value.search_stop_reason,
    stopReason: value.stop_reason,
    generation: value.generation,
    comparedCount: value.evaluations.length,
    paretoCount: value.pareto_archive.length,
    finalistCount: value.finalist_ids.length,
    winnerCount: value.winner_ids.length,
    paretoIds: value.pareto_archive as string[],
  };
}

function statusLabel(campaign: EvolutionCampaignView | null) {
  if (!campaign) return 'Not started';
  return campaign.status.replaceAll('_', ' ');
}

function formatStopReason(reason: string) {
  const labels: Record<string, string> = {
    none: 'none',
    candidate_budget_exhausted: 'candidate budget reached',
    generation_budget_exhausted: 'generation budget reached',
    compute_budget_exhausted: 'compute budget reached',
    wall_time_exhausted: 'wall-time budget reached',
    user_stop: 'stopped by user',
    confirmation_completed: 'confirmation completed',
  };
  return labels[reason] ?? reason.replaceAll('_', ' ');
}

type SeedCandidateOption = {
  candidateId: string;
  operator: string;
  reviewed: boolean;
};

function parseSeedCandidateOptions(raw: unknown, specId: string): SeedCandidateOption[] {
  if (!record(raw) || !Array.isArray(raw.items)) return [];
  return raw.items.flatMap((item): SeedCandidateOption[] => {
    if (!record(item)) return [];
    const candidateId = typeof item.candidate_id === 'string' ? item.candidate_id : '';
    const itemSpecId = typeof item.spec_id === 'string' ? item.spec_id : '';
    if (!/^cand_[a-f0-9]{32}$/.test(candidateId) || itemSpecId !== specId) return [];
    const operator =
      typeof item.operator === 'string'
        ? item.operator
        : record(item.transform) && typeof item.transform.operator === 'string'
          ? item.transform.operator
          : 'candidate';
    const researchCase = record(item.research_case) ? item.research_case : null;
    const reviewed = Boolean(researchCase && researchCase.protocol_reviewed === true);
    return [{ candidateId, operator, reviewed }];
  });
}

function parseEvaluationSummaryList(raw: unknown): EvolutionCandidateEvaluationSummary[] {
  if (!Array.isArray(raw)) {
    throw new Error('Invalid evolution evaluation list.');
  }
  return raw.map((item) => {
    if (
      !record(item) ||
      typeof item.evaluation_id !== 'string' ||
      typeof item.candidate_id !== 'string' ||
      typeof item.candidate_hash !== 'string' ||
      typeof item.operator !== 'string' ||
      typeof item.semantics_class !== 'string' ||
      typeof item.outcome !== 'string' ||
      (item.failure_reason !== null && typeof item.failure_reason !== 'string') ||
      !['search', 'validation', 'holdout'].includes(String(item.data_role)) ||
      !Array.isArray(item.metrics)
    ) {
      throw new Error('Invalid evolution evaluation item.');
    }
    const metrics = item.metrics.map((metric) => {
      if (
        !record(metric) ||
        typeof metric.name !== 'string' ||
        typeof metric.value !== 'number' ||
        !Number.isFinite(metric.value) ||
        typeof metric.unit !== 'string' ||
        !['minimize', 'maximize'].includes(String(metric.direction))
      ) {
        throw new Error('Invalid evolution evaluation metric.');
      }
      return {
        name: metric.name,
        value: metric.value,
        unit: metric.unit,
        direction: metric.direction as 'minimize' | 'maximize',
      };
    });
    return {
      evaluationId: item.evaluation_id,
      candidateId: item.candidate_id,
      candidateHash: item.candidate_hash,
      operator: item.operator,
      semanticsClass: item.semantics_class,
      outcome: item.outcome,
      failureReason: item.failure_reason,
      dataRole: item.data_role as 'search' | 'validation' | 'holdout',
      metrics,
    };
  });
}

function parseEvolutionReportPayload(
  raw: unknown,
  campaign: EvolutionCampaignView,
): EvolutionCampaignReportInput {
  if (
    !record(raw) ||
    raw.schema_version !== 'evolution-report.v1' ||
    raw.evolution_id !== campaign.evolutionId ||
    raw.problem_spec_id !== campaign.specId ||
    typeof raw.report_hash !== 'string' ||
    !/^[a-f0-9]{64}$/.test(raw.report_hash) ||
    typeof raw.problem_spec_hash !== 'string' ||
    !/^[a-f0-9]{64}$/.test(raw.problem_spec_hash) ||
    !['active', 'search_stopped', 'finalists_frozen', 'stopped'].includes(String(raw.status)) ||
    typeof raw.search_stop_reason !== 'string' ||
    typeof raw.stop_reason !== 'string' ||
    typeof raw.search_compute_cost !== 'number' ||
    !Number.isFinite(raw.search_compute_cost) ||
    typeof raw.confirmation_compute_cost !== 'number' ||
    !Number.isFinite(raw.confirmation_compute_cost) ||
    typeof raw.compute_unit !== 'string' ||
    !Array.isArray(raw.pareto_archive) ||
    !Array.isArray(raw.finalist_ids) ||
    !Array.isArray(raw.winner_ids) ||
    ![raw.pareto_archive, raw.finalist_ids, raw.winner_ids].every((ids) =>
      ids.every((id) => typeof id === 'string'),
    )
  ) {
    throw new Error('Invalid evolution report response.');
  }
  const comparedCandidates = parseEvaluationSummaryList(raw.compared_candidates);
  const confirmationEvaluations =
    raw.confirmation_evaluations !== undefined
      ? parseEvaluationSummaryList(raw.confirmation_evaluations)
      : [];
  return {
    evolutionId: raw.evolution_id,
    specId: raw.problem_spec_id,
    specHash: raw.problem_spec_hash,
    reportHash: raw.report_hash,
    status: raw.status as EvolutionCampaignView['status'],
    searchStopReason: raw.search_stop_reason,
    stopReason: raw.stop_reason,
    generation: campaign.generation,
    comparedCount: Math.max(campaign.comparedCount, comparedCandidates.length),
    paretoIds: raw.pareto_archive as string[],
    finalistIds: raw.finalist_ids as string[],
    winnerIds: raw.winner_ids as string[],
    finalistCount: (raw.finalist_ids as string[]).length,
    winnerCount: (raw.winner_ids as string[]).length,
    searchComputeCost: raw.search_compute_cost,
    confirmationComputeCost: raw.confirmation_compute_cost,
    computeUnit: raw.compute_unit,
    comparedCandidates,
    confirmationEvaluations,
    reportSource: 'server_evolution_report',
    claimScope: 'synthetic_operator_only_no_product_claim',
  };
}

export default function EvolutionPanel({ specId }: { specId: string }) {
  const [campaign, setCampaign] = useState<EvolutionCampaignView | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'unavailable'>('loading');
  const [notice, setNotice] = useState('Loading bounded-search history…');
  const [busy, setBusy] = useState(false);
  const [exportingSpecId, setExportingSpecId] = useState<string | null>(null);
  const exporting = exportingSpecId === specId;
  const [revision, setRevision] = useState(0);
  const exportAbortRef = useRef<{ specId: string; controller: AbortController } | null>(null);
  const activeSpecIdRef = useRef(specId);
  const startRetry = useRef<{ specId: string; key: string } | null>(null);
  const stopRetry = useRef<{ evolutionId: string; key: string } | null>(null);
  const [seedId, setSeedId] = useState('');
  const [seedCandidates, setSeedCandidates] = useState<SeedCandidateOption[]>([]);
  const [finalists, setFinalists] = useState<string[]>([]);
  const stepRetry = useRef<{ intent: string; key: string } | null>(null);
  const stepInFlight = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch('/api/research/evolution?limit=50&offset=0', {
          signal: controller.signal,
        });
        if (!response.ok) throw new Error('Evolution history is unavailable.');
        const raw: unknown = await response.json();
        if (
          !record(raw) ||
          !Array.isArray(raw.items) ||
          typeof raw.total !== 'number' ||
          !Number.isInteger(raw.total) ||
          raw.total < 0
        ) {
          throw new Error('Invalid evolution history response.');
        }
        const selected = raw.items.map(parseEvolutionCampaign).find(item => item.specId === specId) ?? null;
        if (controller.signal.aborted) return;
        setCampaign(selected);
        setState('ready');
        setNotice(
          selected
            ? 'Campaign ledger loaded. Browser controls cannot submit metrics or verification outcomes.'
            : 'No campaign for this frozen spec. Starting one creates only a durable budget ledger.',
        );
      } catch {
        if (controller.signal.aborted) return;
        setCampaign(null);
        setState('unavailable');
        setNotice('Evolution history is unavailable. No campaign state was changed.');
      }
    })();
    return () => controller.abort();
  }, [revision, specId]);

  useEffect(() => {
    if (campaign?.status !== 'active' || campaign.generation !== 0) return;
    const controller = new AbortController();
    void fetch('/api/research/candidates?limit=50&offset=0', { signal: controller.signal })
      .then(async (response) => (response.ok ? parseSeedCandidateOptions(await response.json(), specId) : []))
      .then((options) => {
        if (!controller.signal.aborted) setSeedCandidates(options);
      })
      .catch(() => {
        if (!controller.signal.aborted) setSeedCandidates([]);
      });
    return () => controller.abort();
  }, [campaign?.generation, campaign?.status, revision, specId]);

  async function start() {
    if (busy) return;
    setBusy(true);
    setNotice('Opening a bounded campaign ledger…');
    if (startRetry.current?.specId !== specId) {
      startRetry.current = { specId, key: crypto.randomUUID() };
    }
    try {
      const response = await fetch('/api/research/evolution', {
        method: 'POST',
        headers: {
          'content-type': 'application/json',
          'x-idempotency-key': startRetry.current.key,
        },
        body: JSON.stringify({ spec_id: specId }),
      });
      const raw: unknown = await response.json().catch(() => null);
      if (!response.ok || !record(raw) || !('campaign' in raw)) {
        throw new Error(`Campaign start rejected (${response.status}).`);
      }
      const saved = parseEvolutionCampaign(raw.campaign);
      if (saved.specId !== specId) throw new Error('Campaign scope mismatch.');
      startRetry.current = null;
      setCampaign(saved);
      setState('ready');
      setNotice('Campaign ledger opened. No proposal, verification, or experiment was run.');
    } catch (error) {
      setNotice(
        `${error instanceof Error ? error.message : 'Campaign start failed.'} Retry uses the same safe request key.`,
      );
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    if (!campaign || campaign.status === 'stopped' || busy) return;
    setBusy(true);
    setNotice('Stopping future search work…');
    if (stopRetry.current?.evolutionId !== campaign.evolutionId) {
      stopRetry.current = { evolutionId: campaign.evolutionId, key: crypto.randomUUID() };
    }
    try {
      const response = await fetch(
        `/api/research/evolution/${encodeURIComponent(campaign.evolutionId)}/stop`,
        {
          method: 'POST',
          headers: {
            'content-type': 'application/json',
            'x-idempotency-key': stopRetry.current.key,
          },
          body: '{}',
        },
      );
      const raw: unknown = await response.json().catch(() => null);
      if (!response.ok || !record(raw) || !('campaign' in raw)) {
        throw new Error(`Campaign stop rejected (${response.status}).`);
      }
      const saved = parseEvolutionCampaign(raw.campaign);
      if (saved.evolutionId !== campaign.evolutionId || saved.status !== 'stopped') {
        throw new Error('Campaign stop receipt mismatch.');
      }
      stopRetry.current = null;
      setCampaign(saved);
      setNotice('Campaign stopped. Recorded candidates and failures remain available.');
    } catch (error) {
      setNotice(
        `${error instanceof Error ? error.message : 'Campaign stop failed.'} Check history before retrying.`,
      );
    } finally {
      setBusy(false);
    }
  }

  async function advance(action: 'generation' | 'finalists' | 'confirm') {
    if (!campaign || busy || stepInFlight.current) return;
    const body = action === 'generation'
      ? campaign.generation === 0 ? { seed_candidate_id: seedId.trim() } : {}
      : action === 'finalists' ? { finalist_ids: finalists } : {};
    const intent = JSON.stringify([campaign.evolutionId, action, body]);
    if (stepRetry.current?.intent !== intent) stepRetry.current = { intent, key: crypto.randomUUID() };
    stepInFlight.current = true;
    setBusy(true);
    setNotice(action === 'confirm' ? 'Running locked holdout confirmation…' : 'Recording bounded search step…');
    try {
      const response = await fetch(`/api/research/evolution/${campaign.evolutionId}/${action}`, {
        method: 'POST', headers: { 'content-type': 'application/json',
          'x-idempotency-key': stepRetry.current.key }, body: JSON.stringify(body),
      });
      const raw: unknown = await response.json().catch(() => null);
      if (!response.ok || !record(raw)) throw new Error(`Step rejected (${response.status}).`);
      const saved = parseEvolutionCampaign(raw.campaign);
      if (saved.evolutionId !== campaign.evolutionId || saved.specId !== specId) {
        throw new Error('Campaign scope mismatch.');
      }
      stepRetry.current = null;
      setCampaign(saved);
      setFinalists([]);
      setNotice(action === 'confirm' ? 'Confirmation recorded. Winners remain synthetic-protocol results only.'
        : action === 'finalists' ? 'Finalists frozen. Search is closed; holdout can now run.'
        : 'Generation recorded from server receipts. No browser fitness was submitted.');
    } catch (error) {
      setNotice(`${error instanceof Error ? error.message : 'Step failed.'} Retry keeps the same request key.`);
    } finally {
      stepInFlight.current = false;
      setBusy(false);
    }
  }

  useEffect(() => {
    activeSpecIdRef.current = specId;
    return () => {
      if (exportAbortRef.current?.specId === specId) {
        exportAbortRef.current.controller.abort();
        exportAbortRef.current = null;
      }
      setExportingSpecId((current) => (current === specId ? null : current));
    };
  }, [specId]);

  async function exportReport(format: 'md' | 'tex') {
    const targetCampaign = campaign;
    const requestSpecId = specId;
    if (!targetCampaign || exporting) return;
    exportAbortRef.current?.controller.abort();
    const controller = new AbortController();
    exportAbortRef.current = { specId: requestSpecId, controller };
    setExportingSpecId(requestSpecId);
    try {
      let reportInput: EvolutionCampaignReportInput;
      let usedFallback = false;
      try {
        const response = await fetch(
          `/api/research/evolution/${encodeURIComponent(targetCampaign.evolutionId)}/report`,
          { cache: 'no-store', signal: controller.signal },
        );
        if (controller.signal.aborted || activeSpecIdRef.current !== requestSpecId) return;
        if (!response.ok) {
          throw new Error(`Report request rejected (${response.status}).`);
        }
        const raw: unknown = await response.json();
        if (controller.signal.aborted || activeSpecIdRef.current !== requestSpecId) return;
        reportInput = parseEvolutionReportPayload(raw, targetCampaign);
      } catch {
        if (controller.signal.aborted || activeSpecIdRef.current !== requestSpecId) return;
        usedFallback = true;
        reportInput = {
          evolutionId: targetCampaign.evolutionId,
          specId: targetCampaign.specId,
          specHash: null,
          reportHash: null,
          status: targetCampaign.status,
          searchStopReason: targetCampaign.searchStopReason,
          stopReason: targetCampaign.stopReason,
          generation: targetCampaign.generation,
          comparedCount: targetCampaign.comparedCount,
          paretoIds: targetCampaign.paretoIds,
          finalistIds: [],
          winnerIds: [],
          finalistCount: targetCampaign.finalistCount,
          winnerCount: targetCampaign.winnerCount,
          searchComputeCost: null,
          confirmationComputeCost: null,
          computeUnit: null,
          comparedCandidates: [],
          confirmationEvaluations: [],
          reportSource: 'summary_fallback_report_unavailable',
          claimScope: 'synthetic_operator_only_no_product_claim',
        };
      }
      if (controller.signal.aborted || activeSpecIdRef.current !== requestSpecId) return;
      const bundle = buildEvolutionCampaignReport(reportInput);
      if (format === 'md') {
        downloadTextReport(
          `${bundle.filenameBase}.md`,
          bundle.markdown,
          'text/markdown;charset=utf-8',
        );
      } else {
        downloadTextReport(
          `${bundle.filenameBase}.tex`,
          bundle.latex,
          'application/x-tex;charset=utf-8',
        );
      }
      setNotice(
        usedFallback
          ? `Full evolution report endpoint was unavailable; exported summary ledger (${bundle.filenameBase}.${format}) without evaluation breakdown or report hash.`
          : `Exported ${bundle.filenameBase}.${format} from server evolution report.`,
      );
    } finally {
      if (exportAbortRef.current?.controller === controller) {
        exportAbortRef.current = null;
      }
      if (!controller.signal.aborted && activeSpecIdRef.current === requestSpecId) {
        setExportingSpecId((current) => (current === requestSpecId ? null : current));
      }
    }
  }

  return (
    <section aria-label="Evolution campaign" className="rounded-xl border border-border/60 bg-card p-5 shadow-xs space-y-4">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-border/40 pb-3">
        <div className="flex items-start gap-2.5">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-primary/20 bg-primary/10 text-primary">
            <GitBranch size={17} />
          </span>
          <div>
            <h2 className="text-sm font-semibold text-foreground">Evolution search (E1)</h2>
            <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">
              Frozen budgets, Pareto lineage and locked confirmation—never browser-supplied fitness.
            </p>
          </div>
        </div>
        <Badge variant="outline" className="capitalize">{statusLabel(campaign)}</Badge>
      </header>

      {campaign ? (
        <>
          <dl className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
            {[
              ['Generation', campaign.generation],
              ['Compared', campaign.comparedCount],
              ['Pareto', campaign.paretoCount],
              ['Winners', campaign.winnerCount],
            ].map(([label, value]) => (
              <div key={label} className="rounded-lg border border-border/50 bg-background/60 p-3">
                <dt className="text-[10px] uppercase tracking-wider text-muted-foreground">{label}</dt>
                <dd className="mt-1 font-mono tabular-nums text-sm font-semibold text-foreground">{value}</dd>
              </div>
            ))}
          </dl>
          <code className="block break-all rounded-lg border border-border/50 bg-muted/20 p-2 text-[11px] text-muted-foreground">
            {campaign.evolutionId}
          </code>
          <p className="text-xs text-muted-foreground tabular-nums">
            Search stop: {formatStopReason(campaign.searchStopReason)} · terminal stop: {formatStopReason(campaign.stopReason)} · finalists: {campaign.finalistCount}
          </p>
        </>
      ) : null}

      <div className="flex items-start gap-2 rounded-lg border border-amber-500/25 bg-amber-500/5 p-3 text-xs text-amber-800 dark:text-amber-300">
        <ShieldAlert size={15} className="mt-0.5 shrink-0" />
        <p>
          Unbound diagnostics remain <code>empirical=not_run</code>. Scoped search requires passed receipts and human review; holdout stays locked until finalists are frozen. No product-performance claim.
        </p>
      </div>

      <output aria-live="polite" className="block text-xs text-muted-foreground">{notice}</output>

      {campaign?.status === 'active' && campaign.generation === 0 ? (
        <div className="space-y-2">
          {seedCandidates.length > 0 ? (
            <label htmlFor="evolution-seed-picker" className="block space-y-1 text-xs">
              <span className="font-medium text-foreground">Pick a saved candidate for this spec</span>
              <select
                id="evolution-seed-picker"
                name="seed_candidate_picker"
                value={seedCandidates.some((item) => item.candidateId === seedId.trim()) ? seedId.trim() : ''}
                disabled={busy}
                onChange={(event) => {
                  if (event.target.value) setSeedId(event.target.value);
                }}
                className="w-full rounded-lg border border-border/60 bg-background p-2 font-mono text-xs text-foreground"
              >
                <option value="">Choose a saved candidate…</option>
                {seedCandidates.map((item) => (
                  <option key={item.candidateId} value={item.candidateId}>
                    {item.candidateId} · {item.operator.replaceAll('_', ' ')}
                    {item.reviewed ? ' (scope reviewed)' : ''}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          <label htmlFor="evolution-seed-input" className="block space-y-1 text-xs">
            <span>Reviewed search seed</span>
            <input
              id="evolution-seed-input"
              name="seed_candidate_id"
              value={seedId}
              onChange={event => setSeedId(event.target.value)}
              disabled={busy}
              aria-label="Reviewed search seed"
              aria-invalid={seedId.trim().length > 0 && !/^cand_[a-f0-9]{32}$/.test(seedId.trim()) ? true : undefined}
              placeholder="cand_…"
              className="w-full rounded-lg border bg-background p-2 font-mono"
              aria-describedby="evolution-seed-help"
            />
            <span id="evolution-seed-help" className="block text-muted-foreground">
              {seedId.trim().length > 0 && !/^cand_[a-f0-9]{32}$/.test(seedId.trim())
                ? 'Expected a 37-character candidate ID starting with cand_ followed by 32 hex characters.'
                : 'Run search and review protocol scope in Proposals first.'}
            </span>
          </label>
        </div>
      ) : null}
      {campaign && ['active', 'search_stopped'].includes(campaign.status) && campaign.paretoIds.length > 0 ? (
        <details className="rounded-lg border border-border/60 p-3 text-xs">
          <summary>Choose finalists ({finalists.length})</summary>
          <fieldset className="mt-3 space-y-2" disabled={busy}>
            <legend className="sr-only">Pareto finalists</legend>
            {campaign.paretoIds.map(id => (
              <label key={id} className="flex items-center gap-2 break-all">
                <input type="checkbox" checked={finalists.includes(id)}
                  onChange={event => setFinalists(current => event.target.checked
                    ? [...current, id] : current.filter(value => value !== id))} />
                <code>{id}</code>
              </label>
            ))}
          </fieldset>
          <button type="button" disabled={busy || finalists.length === 0 || finalists.length > 4}
            onClick={() => void advance('finalists')} className="mt-3 rounded-lg border px-3 py-2 disabled:opacity-50">
            Freeze selected finalists
          </button>
        </details>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        {campaign?.status === 'active' ? (
          <button type="button" disabled={busy || (campaign.generation === 0 && !/^cand_[a-f0-9]{32}$/.test(seedId.trim()))}
            onClick={() => void advance('generation')}
            className="min-h-9 rounded-lg bg-primary px-3 py-2 text-xs font-semibold text-primary-foreground disabled:opacity-50">
            Run next generation
          </button>
        ) : campaign?.status === 'finalists_frozen' ? (
          <button type="button" disabled={busy} onClick={() => void advance('confirm')}
            className="min-h-9 rounded-lg bg-primary px-3 py-2 text-xs font-semibold text-primary-foreground disabled:opacity-50">
            Confirm on locked holdout
          </button>
        ) : null}
        {!campaign ? (
          <button
            type="button"
            disabled={busy || state !== 'ready'}
            onClick={() => void start()}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-lg bg-primary px-3 py-2 text-xs font-semibold text-primary-foreground disabled:cursor-not-allowed disabled:opacity-50"
          >
            <GitBranch size={13} />
            Open bounded campaign
          </button>
        ) : campaign.status !== 'stopped' ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => void stop()}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-border/60 px-3 py-2 text-xs font-semibold text-foreground disabled:opacity-50"
          >
            <Square size={12} />
            Stop campaign
          </button>
        ) : null}
        {campaign ? (
          <>
            <a
              href={`/api/research/evolution/${encodeURIComponent(campaign.evolutionId)}/report`}
              target="_blank"
              rel="noreferrer"
              className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-border/60 px-3 py-2 text-xs font-medium text-foreground"
            >
              <FileText size={12} />
              Open campaign report
            </a>
            <button
              type="button"
              disabled={busy || exporting}
              onClick={() => void exportReport('md')}
              className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-border/60 px-3 py-2 text-xs font-medium text-foreground disabled:opacity-50"
            >
              Export .md
            </button>
            <button
              type="button"
              disabled={busy || exporting}
              onClick={() => void exportReport('tex')}
              className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-border/60 px-3 py-2 text-xs font-medium text-foreground disabled:opacity-50"
            >
              Export .tex
            </button>
          </>
        ) : null}
        {campaign && campaign.comparedCount > 0 ? (
          <a href={`/api/research/evolution/${campaign.evolutionId}/bundle`} target="_blank" rel="noreferrer"
            className="min-h-9 rounded-lg border px-3 py-2 text-xs">Export campaign bundle</a>
        ) : null}
        <button
          type="button"
          disabled={busy || state === 'loading'}
          onClick={() => {
            setState('loading');
            setNotice('Loading bounded-search history…');
            setRevision(value => value + 1);
          }}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-border/60 px-3 py-2 text-xs font-medium text-foreground disabled:opacity-50"
        >
          <RefreshCw size={12} />
          Refresh
        </button>
      </div>
    </section>
  );
}
