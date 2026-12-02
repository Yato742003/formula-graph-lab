// @vitest-environment jsdom

import '../setup';

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EvidenceGraphViewport, {
  type GraphViewportEdge,
  type GraphViewportNode,
} from '@/app/evidence-graph-viewport';
import ResearchStagePage from '@/app/research-stage-page';
import ResearchWorkspace from '@/app/research-workspace';
import { OpsDashboard } from '@/components/ops-dashboard';
import { HelpCenter } from '@/components/research-help';
import { WorkspaceShell } from '@/components/workspace-shell';
import {
  CONTRACT_ITEMS_DRAFT_FIXTURE,
  GRAPH_SNAPSHOT_FIXTURE,
  OPS_DASHBOARD_FIXTURE,
  OPS_DEAD_LETTERS_FIXTURE,
  PROBLEM_SPEC_FIXTURE,
  SYMBOLIC_CHAIN_VERDICT_FIXTURE,
  getCapturedDownloads,
  installBrowserTestEnv,
  installFetchRouter,
  makeReconcileReceipt,
  resetBrowserTestEnv,
  resetWorkspaceUrl,
  setViewportMatchMedia,
} from './harness';

vi.mock('@/app/graph-3d-viewport', () => ({
  default: () => <div className="graph-3d-viewport" data-testid="mock-3d-viewport">3D lineage</div>,
}));

const TEST_USER = { displayName: 'Ada Lovelace', email: 'ada@sites.test' };

const VIEWPORT_NODES: GraphViewportNode[] = [
  {
    id: 'pv-1706',
    kind: 'PaperVersion',
    label: 'Attention v7',
    expression: '1706.03762v7',
    meta: '2023-08-02',
  },
  {
    id: 'eq-att-1',
    kind: 'Equation',
    label: 'Equation 1',
    expression: '\\mathrm{Attention}(Q,K,V)',
    meta: '#S3.E1',
  },
];

const VIEWPORT_EDGES: GraphViewportEdge[] = [
  {
    id: 'edge-1',
    source: 'pv-1706',
    target: 'eq-att-1',
    relation: 'contains',
  },
];

beforeEach(() => {
  installBrowserTestEnv('/graph');
});

afterEach(() => {
  cleanup();
  resetBrowserTestEnv();
});

describe('F4 — Cross-App Routes, A11y, Responsive 2D/3D/Mobile, /ops, /help & Offline Recovery', () => {
  it('E2E-T1-F4-01: /help uses SPA Next <Link> preserving paper_id, persists checklist, and distinguishes Quick Workbench vs Campaign/Spec (UI-03, UI-23)', () => {
    resetWorkspaceUrl('/help?paper_id=1706.03762');

    const first = render(
      <WorkspaceShell user={TEST_USER}>
        <HelpCenter />
      </WorkspaceShell>,
    );

    fireEvent.click(screen.getByRole('button', { name: /Show steps/i }));
    const stepCheckbox = screen.getByRole('checkbox', { name: /Import an HTML paper/i }) as HTMLInputElement;
    expect(stepCheckbox.checked).toBe(false);
    fireEvent.click(stepCheckbox);
    expect(stepCheckbox.checked).toBe(true);

    const openGraphLink = screen.getByRole('link', { name: 'Open Graph' });
    const openOpsLink = screen.getByRole('link', { name: /Operations & Health Dashboard/i });
    expect(openGraphLink.getAttribute('href')).toContain('paper_id=1706.03762');
    expect(openOpsLink.getAttribute('href')).toContain('paper_id=1706.03762');

    const graphClickNotPrevented = fireEvent.click(openGraphLink);
    const opsClickNotPrevented = fireEvent.click(openOpsLink);
    expect(graphClickNotPrevented).toBe(false);
    expect(opsClickNotPrevented).toBe(false);

    expect(first.container.textContent).toContain('Quick Workbench');

    first.unmount();
    render(
      <WorkspaceShell user={TEST_USER}>
        <HelpCenter />
      </WorkspaceShell>,
    );
    fireEvent.click(screen.getByRole('button', { name: /Show steps/i }));
    expect((screen.getByRole('checkbox', { name: /Import an HTML paper/i }) as HTMLInputElement).checked).toBe(true);
  });

  it('E2E-T1-F4-02: /ops Refresh uses .wb-secondary-btn (UI-22), strips static inline styles (UI-02), and quarantines dead-letter job', async () => {
    resetWorkspaceUrl('/ops');
    let quarantined = false;
    const { calls } = installFetchRouter((call) => {
      if (call.pathname === '/api/research/ops/dashboard') {
        const jobs = quarantined
          ? OPS_DEAD_LETTERS_FIXTURE.map((j) =>
              j.job_id === 'job_dl_queued_1'
                ? {
                    ...j,
                    reconciliation_status: 'quarantined',
                    reconciled_by: 'ada@sites.test',
                    reconciled_at: '2026-12-01T14:05:00.000Z',
                  }
                : j,
            )
          : OPS_DEAD_LETTERS_FIXTURE;
        return Response.json({ ...OPS_DASHBOARD_FIXTURE, dead_letters: jobs });
      }
      if (call.pathname === '/api/research/ops/jobs/job_dl_queued_1/reconcile' && call.method === 'POST') {
        quarantined = true;
        return Response.json(makeReconcileReceipt(OPS_DEAD_LETTERS_FIXTURE[0], 'quarantine'));
      }
      return Response.json({ items: [] });
    });

    const { container } = render(<OpsDashboard />);
    await screen.findByText('job_dl_queued_1');

    const refreshBtn = screen.getByRole('button', { name: 'Refresh dashboard data' });
    expect(refreshBtn.className).toContain('wb-secondary-btn');
    fireEvent.click(refreshBtn);
    await waitFor(() => {
      expect(calls.filter((c) => c.pathname === '/api/research/ops/dashboard').length).toBeGreaterThanOrEqual(2);
    });

    const staticInlineElements = [...container.querySelectorAll('[style]')].filter(
      (el) => !(el instanceof HTMLElement && el.style.width && el.getAttribute('aria-hidden') === 'true'),
    );
    expect(staticInlineElements).toHaveLength(0);

    const rationaleInput = screen.getByLabelText('Reconciliation rationale for job_dl_queued_1');
    fireEvent.change(rationaleInput, { target: { value: 'Quarantining stale queued job for audit' } });
    const row = rationaleInput.closest('tr') ?? rationaleInput.closest('article') ?? container;
    fireEvent.click(within(row as HTMLElement).getByRole('button', { name: 'Quarantine' }));

    expect(await screen.findByText(/2500 ms retained/i)).toBeTruthy();
  });

  it('E2E-T1-F4-04: narrow EvidenceGraphViewport exposes List | 2D Map | 3D Space switcher (UI-09) and button View selected evidence (UI-12)', async () => {
    setViewportMatchMedia(390, true);
    const { container } = render(
      <EvidenceGraphViewport
        nodes={VIEWPORT_NODES}
        edges={VIEWPORT_EDGES}
        selectedId="eq-att-1"
        onSelect={vi.fn()}
      />,
    );

    const switcher = screen.queryByRole('group', { name: /Viewport view/i });
    expect(switcher, 'UI-09: mobile List | 2D Map | 3D Space switcher must render').not.toBeNull();
    expect(within(switcher!).queryByRole('button', { name: /List/i })).not.toBeNull();
    expect(within(switcher!).queryByRole('button', { name: /2D Map/i })).not.toBeNull();
    const btn3d = within(switcher!).queryByRole('button', { name: /3D Space/i });
    expect(btn3d).not.toBeNull();

    fireEvent.click(btn3d!);
    expect(await screen.findByTestId('mock-3d-viewport')).toBeTruthy();

    const jumpEl = container.querySelector('.mobile-inspector-link');
    expect(jumpEl?.tagName).toBe('BUTTON');
  });

  it('E2E-T2-F4-01: /graph, /proposals, /reports, and /ops render actionable degraded/offline banners with Retry on 503 (UI-24)', async () => {
    installFetchRouter(() => Response.json({ code: 'UPSTREAM_UNAVAILABLE' }, { status: 503 }));

    const opsView = render(<OpsDashboard />);
    const opsAlert = await opsView.findByRole('alert');
    expect(opsAlert.textContent).toMatch(/503|unavailable/i);
    expect(opsView.container.textContent).not.toMatch(/\bHealthy\b/);
    expect(within(opsAlert).getByRole('button', { name: 'Retry' })).toBeTruthy();
    cleanup();

    resetWorkspaceUrl('/proposals');
    const propView = render(<ResearchStagePage user={TEST_USER} surface="proposals" />);
    const propAlert = await propView.findByRole('alert');
    expect(propAlert.textContent).toContain('Service unavailable (503)');
    expect(within(propView.container).getByRole('button', { name: 'Retry' })).toBeTruthy();
    cleanup();

    resetWorkspaceUrl('/reports');
    const repView = render(<ResearchStagePage user={TEST_USER} surface="reports" />);
    const repAlert = await repView.findByRole('alert');
    expect(repAlert.textContent).toContain('Service unavailable (503)');
    cleanup();

    resetWorkspaceUrl('/graph');
    const graphView = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    expect((await graphView.findByRole('alert')).textContent).toMatch(/temporarily unavailable|cannot be loaded|unavailable/i);
    const graphRetry = within(graphView.container).queryByRole('button', { name: /Retry/i });
    expect(graphRetry, 'UI-24: /graph 503 state must provide an actionable Retry button').not.toBeNull();
  });

  it('E2E-T2-F4-02: /graph at 390px collapses mobile inspector by default and View selected evidence opens & focuses #formula-inspector (UI-12)', async () => {
    setViewportMatchMedia(390, true);
    installFetchRouter((call) => {
      if (call.pathname === '/api/graph') return Response.json(GRAPH_SNAPSHOT_FIXTURE);
      if (call.pathname.startsWith('/api/contract-reviews/batch')) return Response.json({ items: [] });
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      if (call.pathname.startsWith('/api/research/lineage')) return Response.json({ items: [], total: 0 });
      if (call.pathname.startsWith('/api/research/compatibility')) return Response.json({ items: [], total: 0 });
      return Response.json({ items: [] });
    });

    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    await screen.findByText('Exact evidence snapshot');

    const shell = container.querySelector('.wb-shell');
    expect(shell?.className).toContain('is-right-collapsed');

    const jumpBtn = screen.queryByRole('button', { name: 'View selected evidence' });
    expect(jumpBtn, 'UI-12: View selected evidence must be a button').not.toBeNull();
    fireEvent.click(jumpBtn!);

    expect(shell?.className).not.toContain('is-right-collapsed');
    const inspector = container.querySelector('#formula-inspector');
    expect(inspector?.contains(document.activeElement)).toBe(true);
  });

  it('E2E-T2-F4-03: /ops blocks Authorize Retry on running job, validates <3 char rationale, and exposes responsive queue/dead-letter classes (UI-20, UI-21)', async () => {
    resetWorkspaceUrl('/ops');
    setViewportMatchMedia(390, true);
    const { calls } = installFetchRouter((call) => {
      if (call.pathname === '/api/research/ops/dashboard') {
        return Response.json(OPS_DASHBOARD_FIXTURE);
      }
      return Response.json({ items: [] });
    });

    const { container } = render(<OpsDashboard />);
    await screen.findByText('job_dl_running_1');

    expect(container.querySelector('.ops-queue-grid')).toBeTruthy();
    expect(container.querySelector('.ops-deadletter-table')).toBeTruthy();

    const runningInput = screen.getByLabelText('Reconciliation rationale for job_dl_running_1');
    const runningContainer = runningInput.closest('tr') ?? runningInput.closest('article') ?? container;
    const runningRetryBtn = within(runningContainer as HTMLElement).getByRole('button', {
      name: 'Authorize Retry',
    }) as HTMLButtonElement;
    expect(runningRetryBtn.disabled).toBe(true);

    const queuedInput = screen.getByLabelText('Reconciliation rationale for job_dl_queued_1');
    fireEvent.change(queuedInput, { target: { value: 'no' } });
    const queuedContainer = queuedInput.closest('tr') ?? queuedInput.closest('article') ?? container;
    fireEvent.click(within(queuedContainer as HTMLElement).getByRole('button', { name: 'Quarantine' }));

    expect(await screen.findByText('Rationale must be at least 3 characters.')).toBeTruthy();
    expect(calls.filter((c) => c.pathname.endsWith('/reconcile'))).toHaveLength(0);
  });

  it('E2E-T3-03 (F1 x F4): Narrow /graph Quick Workbench focuses #formula-inspector, handles 503 without wiping typed steps, and recovers on retry', async () => {
    setViewportMatchMedia(390, true);
    let failCheck = true;
    installFetchRouter((call) => {
      if (call.pathname === '/api/graph') return Response.json(GRAPH_SNAPSHOT_FIXTURE);
      if (call.pathname.startsWith('/api/contract-reviews/batch')) return Response.json({ items: CONTRACT_ITEMS_DRAFT_FIXTURE });
      if (call.pathname === '/api/checks/symbolic' && call.method === 'POST') {
        if (failCheck) return Response.json({ detail: 'sandbox down' }, { status: 503 });
        return Response.json(SYMBOLIC_CHAIN_VERDICT_FIXTURE);
      }
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      if (call.pathname.startsWith('/api/research/lineage')) return Response.json({ items: [], total: 0 });
      if (call.pathname.startsWith('/api/research/compatibility')) return Response.json({ items: [], total: 0 });
      return Response.json({ items: [] });
    });

    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    await screen.findByText('Exact evidence snapshot');

    const jumpBtn = screen.queryByRole('button', { name: 'View selected evidence' });
    expect(jumpBtn, 'UI-12: View selected evidence must be a button').not.toBeNull();
    fireEvent.click(jumpBtn!);
    const inspector = container.querySelector('#formula-inspector');
    expect(inspector?.contains(document.activeElement)).toBe(true);

    fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'x + a' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));
    expect(await screen.findByText('unavailable')).toBeTruthy();
    expect((screen.getByLabelText('Proposed rewrite') as HTMLTextAreaElement).value).toBe('x + a');

    failCheck = false;
    fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));
    expect(await screen.findByText('supported')).toBeTruthy();
  });

  it('E2E-T4-04: /help?paper_id=1706.03762 -> /ops Sweep & Authorize Retry (queued) -> /graph preserves context', async () => {
    resetWorkspaceUrl('/help?paper_id=1706.03762');
    let retried = false;
    const { calls } = installFetchRouter((call) => {
      if (call.pathname === '/api/research/ops/dashboard') {
        const jobs = retried
          ? OPS_DEAD_LETTERS_FIXTURE.map((j) =>
              j.job_id === 'job_dl_queued_1'
                ? {
                    ...j,
                    reconciliation_status: 'retry_authorized',
                    authorized_retry_key: 'retry_key_queued_1',
                  }
                : j,
            )
          : OPS_DEAD_LETTERS_FIXTURE;
        return Response.json({ ...OPS_DASHBOARD_FIXTURE, dead_letters: jobs });
      }
      if (call.pathname === '/api/research/ops/jobs/recover' && call.method === 'POST') {
        return Response.json({
          recovered_count: 1,
          recovered_job_ids: ['job_dl_queued_1'],
          recovered_at: '2026-12-01T14:04:00.000Z',
        });
      }
      if (call.pathname === '/api/research/ops/jobs/job_dl_queued_1/reconcile' && call.method === 'POST') {
        retried = true;
        return Response.json(makeReconcileReceipt(OPS_DEAD_LETTERS_FIXTURE[0], 'authorize_retry'));
      }
      if (call.pathname === '/api/graph') return Response.json(GRAPH_SNAPSHOT_FIXTURE);
      return Response.json({ items: [] });
    });

    const helpView = render(
      <WorkspaceShell user={TEST_USER}>
        <HelpCenter />
      </WorkspaceShell>,
    );
    fireEvent.click(screen.getByRole('button', { name: /Show steps/i }));
    fireEvent.click(screen.getByRole('checkbox', { name: /Import an HTML paper/i }));
    const opsLink = screen.getByRole('link', { name: /Operations & Health Dashboard/i });
    expect(opsLink.getAttribute('href')).toContain('paper_id=1706.03762');
    expect(fireEvent.click(opsLink)).toBe(false);
    helpView.unmount();

    resetWorkspaceUrl('/ops?paper_id=1706.03762');
    const opsView = render(
      <WorkspaceShell user={TEST_USER}>
        <OpsDashboard />
      </WorkspaceShell>,
    );
    await screen.findByText('job_dl_queued_1');
    fireEvent.click(screen.getByRole('button', { name: /Sweep & Recover Stuck Jobs/i }));
    expect(await screen.findByText(/Successfully swept queue/i)).toBeTruthy();

    const queuedInput = screen.getByLabelText('Reconciliation rationale for job_dl_queued_1');
    fireEvent.change(queuedInput, { target: { value: 'Worker OOM transient; safe queued retry' } });
    const queuedRow = queuedInput.closest('tr') ?? queuedInput.closest('article') ?? opsView.container;
    fireEvent.click(within(queuedRow as HTMLElement).getByRole('button', { name: 'Authorize Retry' }));
    expect(await screen.findByText('retry: retry_key_queued_1')).toBeTruthy();
    expect(calls.some((c) => c.pathname === '/api/research/ops/jobs/recover')).toBe(true);
    opsView.unmount();

    resetWorkspaceUrl('/graph?paper_id=1706.03762');
    const graphView = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    expect(graphView.container.querySelector('.wb-shell')?.getAttribute('data-workbench-mode')).toBe('quick');
    expect(graphView.container.textContent).toContain('arXiv:1706.03762');
  });

  it('E2E-T4-05: Narrow viewport (390x844) end-to-end across /graph (Quick Workbench + Export) and /ops', async () => {
    setViewportMatchMedia(390, true);
    installFetchRouter((call) => {
      if (call.pathname === '/api/graph') return Response.json(GRAPH_SNAPSHOT_FIXTURE);
      if (call.pathname.startsWith('/api/contract-reviews/batch')) return Response.json({ items: CONTRACT_ITEMS_DRAFT_FIXTURE });
      if (call.pathname === '/api/checks/symbolic') return Response.json(SYMBOLIC_CHAIN_VERDICT_FIXTURE);
      if (call.pathname === '/api/research/ops/dashboard') return Response.json(OPS_DASHBOARD_FIXTURE);
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      if (call.pathname.startsWith('/api/research/lineage')) return Response.json({ items: [], total: 0 });
      if (call.pathname.startsWith('/api/research/compatibility')) return Response.json(PROBLEM_SPEC_FIXTURE ? { items: [], total: 0 } : { items: [] });
      return Response.json({ items: [] });
    });

    const graphView = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    await screen.findByText('Exact evidence snapshot');

    const switcher = screen.queryByRole('group', { name: /Viewport view/i });
    expect(switcher, 'UI-09: mobile List | 2D Map | 3D Space switcher must render').not.toBeNull();
    fireEvent.click(within(switcher!).getByRole('button', { name: /List/i }));
    fireEvent.click(within(switcher!).getByRole('button', { name: /3D Space/i }));
    expect(await screen.findByTestId('mock-3d-viewport')).toBeTruthy();

    const jumpBtn = screen.queryByRole('button', { name: 'View selected evidence' });
    expect(jumpBtn, 'UI-12: View selected evidence must be a button').not.toBeNull();
    fireEvent.click(jumpBtn!);
    expect(graphView.container.querySelector('#formula-inspector')?.contains(document.activeElement)).toBe(true);

    fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'x + a' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));
    await screen.findByText('supported');
    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(2);
    graphView.unmount();

    resetWorkspaceUrl('/ops');
    const opsView = render(<OpsDashboard />);
    await screen.findByText('job_dl_queued_1');
    expect(opsView.container.querySelector('.ops-queue-grid')).toBeTruthy();
    expect(opsView.container.querySelector('.ops-deadletter-table')).toBeTruthy();
  });
});
