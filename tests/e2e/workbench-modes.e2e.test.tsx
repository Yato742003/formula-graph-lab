// @vitest-environment jsdom

import '../setup';

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useRouter } from 'next/navigation';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import Home from '@/app/page';
import ResearchStagePage from '@/app/research-stage-page';
import ResearchWorkspace from '@/app/research-workspace';
import { WORKBENCH_MODE_STORAGE_KEY } from '@/components/workspace-shell';
import {
  ACTIVITY_ID_1,
  ARXIV_IMPORT_RESPONSE_FIXTURE,
  CANDIDATE_ID_1,
  CANDIDATE_HISTORY_RAW_FIXTURE,
  CHECK_ID_1,
  COMPAT_MAPPINGS_RAW_FIXTURE,
  EVOLUTION_CAMPAIGN_RAW_FIXTURE,
  GRAPH_SNAPSHOT_FIXTURE,
  HEX_A,
  HEX_B,
  HEX_C,
  HEX_D,
  POLICY_ID_1,
  PROBLEM_SPEC_FIXTURE,
  REPLAY_BUNDLE_RAW_FIXTURE,
  REPLAY_REPORT_RAW_FIXTURE,
  SEARCH_RESPONSE_FIXTURE,
  SPEC_ID_1,
  TEX_GRAPH_SNAPSHOT_FIXTURE,
  TEX_IMPORT_RESPONSE_FIXTURE,
  TEX_PAPER_ID,
  getCapturedDownloads,
  installBrowserTestEnv,
  installFetchRouter,
  resetBrowserTestEnv,
  resetWorkspaceUrl,
} from './harness';

vi.mock('@/app/graph-3d-viewport', () => ({
  default: () => <div className="graph-3d-viewport" data-testid="mock-3d-viewport">3D lineage</div>,
}));

const TEST_USER = { displayName: 'Ada Lovelace', email: 'ada@sites.test' };

const EMPTY_GRAPH = {
  paper: null,
  nodes: [],
  edges: [],
  truncated: false,
};

function defaultSourcesPayload(kind: string | null) {
  if (kind === 'paper') {
    return {
      items: [
        {
          id: 'pv-1706',
          kind: 'paper',
          paper_id: '1706.03762',
          version: 7,
          latex: 'Attention Is All You Need',
          text: 'Attention Is All You Need',
          anchor: 'S3',
          source_span_id: null,
          source_hash: HEX_A,
          symbols: [],
        },
      ],
      has_more: false,
    };
  }
  if (kind === 'section') {
    return {
      items: [
        {
          id: 'sec-3',
          kind: 'section',
          paper_id: '1706.03762',
          version: 7,
          latex: 'Model Architecture',
          text: 'Model Architecture',
          anchor: 'S3',
          source_span_id: null,
          source_hash: HEX_A,
          symbols: [],
        },
      ],
      has_more: false,
    };
  }
  return {
    items: [
      {
        id: 'eq-att-1',
        kind: 'equation',
        paper_id: '1706.03762',
        version: 7,
        latex: '\\phi_{\\exp}(q)',
        text: 'Producer feature map',
        anchor: 'S3.E1',
        source_span_id: null,
        source_hash: HEX_A,
        symbols: ['phi_exp'],
      },
      {
        id: 'eq-att-2',
        kind: 'equation',
        paper_id: '1706.03762',
        version: 7,
        latex: '\\phi_{\\mathrm{elu}}(k)',
        text: 'Consumer feature map',
        anchor: 'S3.E4',
        source_span_id: null,
        source_hash: HEX_B,
        symbols: ['phi_elu'],
      },
    ],
    has_more: false,
  };
}

function createWorkspaceRouter(options?: {
  graph?: unknown;
  compatibility?: unknown;
  problems?: unknown;
  candidates?: unknown;
  evolution?: unknown;
  replayReport?: unknown;
  replayBundle?: unknown;
  capabilities?: unknown;
}) {
  return installFetchRouter((call) => {
    if (call.pathname === '/api/graph') {
      return Response.json(options?.graph ?? EMPTY_GRAPH);
    }
    if (call.pathname === '/api/imports' && call.method === 'POST') {
      return Response.json(ARXIV_IMPORT_RESPONSE_FIXTURE);
    }
    if (call.pathname === '/api/imports/tex' && call.method === 'POST') {
      return Response.json(TEX_IMPORT_RESPONSE_FIXTURE);
    }
    if (call.pathname === '/api/search' && call.method === 'POST') {
      return Response.json(SEARCH_RESPONSE_FIXTURE);
    }
    if (call.pathname === '/api/research/lineage/coverage') {
      return Response.json({ indexed_papers: [] });
    }
    if (call.pathname === '/api/research/lineage/sources') {
      const kind = new URLSearchParams(call.search).get('kind');
      return Response.json(defaultSourcesPayload(kind));
    }
    if (call.pathname === '/api/research/lineage') {
      return Response.json({ items: [], total: 0 });
    }
    if (call.pathname === '/api/research/compatibility') {
      if (call.method === 'POST') {
        return Response.json(COMPAT_MAPPINGS_RAW_FIXTURE.items[0]);
      }
      return Response.json(options?.compatibility ?? COMPAT_MAPPINGS_RAW_FIXTURE);
    }
    if (call.pathname.endsWith('/reviews') && call.pathname.includes('/compatibility/')) {
      return Response.json({
        ...COMPAT_MAPPINGS_RAW_FIXTURE.items[0],
        mapping: {
          ...COMPAT_MAPPINGS_RAW_FIXTURE.items[0].mapping,
          explicit_binding_reviewed: true,
        },
        assessment: {
          ...COMPAT_MAPPINGS_RAW_FIXTURE.items[0].assessment,
          status: 'compatible',
          unresolved_requirements: [],
        },
      });
    }
    if (call.pathname === '/api/research/problems') {
      if (call.method === 'POST') {
        return Response.json(PROBLEM_SPEC_FIXTURE);
      }
      return Response.json(options?.problems ?? { items: [PROBLEM_SPEC_FIXTURE], total: 1 });
    }
    if (call.pathname.includes('/readiness')) {
      return Response.json({ ready: false, blockers: ['No verified runtime artifact yet'] });
    }
    if (call.pathname === '/api/research/proposals/capabilities') {
      return Response.json(options?.capabilities ?? { state: 'disabled' });
    }
    if (call.pathname === '/api/research/proposals') {
      return Response.json({ items: [], total: 0 });
    }
    if (call.pathname === '/api/research/candidates/compile' && call.method === 'POST') {
      return Response.json({
        candidate: {
          candidate_id: CANDIDATE_ID_1,
          operator: 'mix_positive_feature_maps',
          semantics_class: 'preserving',
          obligations: [{ name: 'positive_feature_map', status: 'conditional' }],
          parents: [{ entity_id: 'eq-att-1' }, { entity_id: 'eq-att-2' }],
        },
        activity: {
          activity_id: ACTIVITY_ID_1,
          created_at: '2026-12-01T12:00:00.000Z',
          source_proposal_id: null,
        },
      });
    }
    if (call.pathname.endsWith('/verify') && call.method === 'POST') {
      return Response.json({
        check: {
          check_id: CHECK_ID_1,
          candidate_id: CANDIDATE_ID_1,
          checker_version: 'candidate-static.v4',
          outcome: 'supported',
          scope: 'feature_kernel_identity',
          claim: 'Bilinear concatenation reproduces weighted positive kernel mixture.',
          vector: { parse: 'supported', type: 'well_typed', domain: 'conditional' },
          assumptions: ['phi_exp(x) >= 0'],
          input_hashes: [HEX_A],
        },
      });
    }
    if (call.pathname.endsWith('/admission') && call.method === 'POST') {
      return Response.json({
        decision: {
          decision_id: POLICY_ID_1,
          allowed: true,
          outcome: 'conditional',
          rule_id: 'policy-num-v1',
          reasons: ['unresolved_obligation'],
          input_result_ids: [CHECK_ID_1],
        },
      });
    }
    if (call.pathname === '/api/research/candidates') {
      return Response.json(options?.candidates ?? CANDIDATE_HISTORY_RAW_FIXTURE);
    }
    if (call.pathname.includes('/activities/') && call.pathname.endsWith('/report')) {
      return Response.json(options?.replayReport ?? REPLAY_REPORT_RAW_FIXTURE);
    }
    if (call.pathname.includes('/activities/') && call.pathname.endsWith('/bundle')) {
      return Response.json(options?.replayBundle ?? REPLAY_BUNDLE_RAW_FIXTURE);
    }
    if (call.pathname === '/api/research/evolution') {
      return Response.json(
        options?.evolution ?? {
          items: [EVOLUTION_CAMPAIGN_RAW_FIXTURE],
          total: 1,
          limit: 50,
          offset: 0,
        },
      );
    }
    if (call.pathname.includes('/contracts')) {
      return Response.json({ equation_id: 'eq-att-1', contracts: [] });
    }
    if (call.pathname.startsWith('/api/contract-reviews/batch')) {
      return Response.json({ items: [] });
    }
    return Response.json({ items: [], total: 0 });
  });
}

const pushSpy = vi.fn<(href: string) => void>();

beforeEach(() => {
  installBrowserTestEnv('/graph');
  const router = useRouter();
  pushSpy.mockClear();
  vi.spyOn(router, 'push').mockImplementation(pushSpy);
});

afterEach(() => {
  cleanup();
  resetBrowserTestEnv();
});

describe('F1 & F2 — Workbench Modes, Import, Search, 2D/3D, Spec, Compatibility, Proposals & Reports', () => {
  it('E2E-T1-F1-01: / redirects to /graph and /graph defaults to Quick Workbench hiding Campaign/Spec surfaces', async () => {
    const redirectMock = vi.mocked((await import('next/navigation')).redirect);
    redirectMock.mockImplementation(() => {
      throw new Error('NEXT_REDIRECT:/graph');
    });
    await expect(Home()).rejects.toThrow('NEXT_REDIRECT:/graph');
    expect(redirectMock).toHaveBeenCalledWith('/graph');

    createWorkspaceRouter({ graph: EMPTY_GRAPH });
    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);

    const shell = container.querySelector('.wb-shell');
    expect(shell?.getAttribute('data-workbench-mode')).toBe('quick');

    const quickNav = screen.getByRole('navigation', { name: 'Quick workbench flow' });
    expect(within(quickNav).getByText('1. Import Paper')).toBeTruthy();
    expect(within(quickNav).getByText('2. Review Variables')).toBeTruthy();
    expect(within(quickNav).getByText('3. Verify Derivation')).toBeTruthy();
    expect(within(quickNav).getByText('4. Export Report')).toBeTruthy();

    expect(screen.queryByRole('navigation', { name: 'Research stages' })).toBeNull();
    expect(container.querySelector('#graph-add-evidence')).toBeNull();
    expect(screen.queryByRole('link', { name: /Next: Step 2/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /Sample walkthrough/i })).toBeNull();

    const text = container.textContent ?? '';
    for (const advancedConcept of [
      'ProblemSpec',
      'Frozen manifest',
      '13 JSON',
      'Compatibility binding',
      'Domain obligations',
      'ExecutionProfile',
      'Holdout',
      'Dead-letter',
      'Port Check',
      'Lineage & Derivations',
    ]) {
      expect(text).not.toContain(advancedConcept);
    }
  });

  it('E2E-T1-F1-02: /graph imports arXiv HTML paper via POST /api/imports and updates active paper banner and inspector', async () => {
    let activeGraph: unknown = EMPTY_GRAPH;
    const { calls } = installFetchRouter((call) => {
      if (call.pathname === '/api/imports' && call.method === 'POST') {
        activeGraph = GRAPH_SNAPSHOT_FIXTURE;
        return Response.json(ARXIV_IMPORT_RESPONSE_FIXTURE);
      }
      if (call.pathname === '/api/graph') return Response.json(activeGraph);
      if (call.pathname.startsWith('/api/contract-reviews/batch')) return Response.json({ items: [] });
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      return Response.json({ items: [], total: 0 });
    });

    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    const importStrip = container.querySelector('#paper-import') as HTMLElement;
    const urlInput = within(importStrip).getByLabelText('arXiv HTML paper URL') as HTMLInputElement;
    fireEvent.change(urlInput, { target: { value: 'https://arxiv.org/html/1706.03762' } });
    fireEvent.click(within(importStrip).getByRole('button', { name: 'Import paper' }));

    await waitFor(() => {
      expect(calls.some((c) => c.pathname === '/api/imports' && c.method === 'POST')).toBe(true);
    });
    const importCall = calls.find((c) => c.pathname === '/api/imports' && c.method === 'POST');
    expect(JSON.parse(importCall?.bodyText ?? '{}')).toEqual({
      url: 'https://arxiv.org/html/1706.03762',
    });

    expect(await screen.findByText('Exact evidence snapshot')).toBeTruthy();
    const inspector = container.querySelector('#formula-inspector');
    expect(inspector?.textContent).toContain('Equation 1');
    expect(inspector?.textContent).toContain(HEX_C);
  });

  it('E2E-T1-F1-03: /graph imports local .tex source via POST /api/imports/tex and shows local .tex anchor in inspector', async () => {
    let activeGraph: unknown = EMPTY_GRAPH;
    const { calls } = installFetchRouter((call) => {
      if (call.pathname === '/api/imports/tex' && call.method === 'POST') {
        activeGraph = TEX_GRAPH_SNAPSHOT_FIXTURE;
        return Response.json(TEX_IMPORT_RESPONSE_FIXTURE);
      }
      if (call.pathname === '/api/graph') return Response.json(activeGraph);
      if (call.pathname.startsWith('/api/contract-reviews/batch')) return Response.json({ items: [] });
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      return Response.json({ items: [], total: 0 });
    });

    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    const importStrip = container.querySelector('#paper-import') as HTMLElement;
    fireEvent.click(within(importStrip).getByRole('button', { name: '.tex / LaTeX' }));
    fireEvent.change(within(importStrip).getByLabelText('Paste LaTeX source'), {
      target: { value: '\\begin{equation} \\sqrt{x^2} = x \\end{equation}' },
    });
    fireEvent.change(within(importStrip).getByLabelText('Optional document title'), {
      target: { value: 'Linear Map' },
    });
    fireEvent.click(within(importStrip).getByRole('button', { name: 'Import paper' }));

    await waitFor(() => {
      expect(calls.some((c) => c.pathname === '/api/imports/tex' && c.method === 'POST')).toBe(true);
    });
    const texCall = calls.find((c) => c.pathname === '/api/imports/tex' && c.method === 'POST');
    expect(JSON.parse(texCall?.bodyText ?? '{}')).toMatchObject({
      tex_source: '\\begin{equation} \\sqrt{x^2} = x \\end{equation}',
      title: 'Linear Map',
    });

    await waitFor(() => {
      expect(container.querySelector('#formula-inspector')?.textContent).toContain('local .tex · L4-L6');
    });
    expect(container.querySelector('#formula-inspector')?.textContent).toContain(TEX_PAPER_ID);
  });

  it('E2E-T1-F1-06: /graph Ctrl+K search modal, hit selection, Compact/Detailed toggle, and 3D Space mount work end-to-end', async () => {
    createWorkspaceRouter({ graph: GRAPH_SNAPSHOT_FIXTURE });
    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);

    await screen.findByText('Exact evidence snapshot');

    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    const dialog = await screen.findByRole('dialog', { name: 'Search evidence graph' });
    fireEvent.change(within(dialog).getByLabelText('Formula or research concept'), {
      target: { value: 'd_k' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: /Search evidence/i }));

    const hitBtn = await within(dialog).findByRole('button', { name: /Scaled Dot-Product Attention/i });
    expect(hitBtn.textContent).toContain('lexical');
    expect(hitBtn.textContent).toContain('score 0.94');
    fireEvent.click(hitBtn);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close graph search' }));

    const inspector = container.querySelector('#formula-inspector');
    expect(inspector?.textContent).toContain(HEX_C);
    expect(inspector?.querySelector('.inspector-latex-math')).toBeTruthy();

    const densityBtn = screen.getByRole('button', { name: 'Compact Nodes' });
    fireEvent.click(densityBtn);
    expect(screen.getByRole('button', { name: 'Detailed Cards' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '3D Space' }));
    expect(await screen.findByTestId('mock-3d-viewport')).toBeTruthy();
  });

  it('E2E-T1-F2-01: Mode switcher toggles /graph to Campaign / Spec and ?mode=campaign persists full 5-stage UI', async () => {
    createWorkspaceRouter({ graph: EMPTY_GRAPH });
    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);

    fireEvent.click(screen.getByRole('button', { name: 'Campaign / Spec' }));

    const shell = container.querySelector('.wb-shell');
    expect(shell?.getAttribute('data-workbench-mode')).toBe('campaign');
    expect(window.location.search).toContain('mode=campaign');
    expect(screen.getByRole('navigation', { name: 'Research stages' })).toBeTruthy();
    expect(screen.getByRole('link', { name: /Next: Step 2 · Spec/i })).toBeTruthy();
    expect(container.querySelector('#graph-add-evidence')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Port Check' })).toBeTruthy();
    const inspectorEl = container.querySelector('#formula-inspector') as HTMLElement;
    expect(within(inspectorEl).getByRole('link', { name: 'Spec' })).toBeTruthy();

    cleanup();
    resetWorkspaceUrl('/graph?mode=campaign');
    const second = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    expect(second.container.querySelector('.wb-shell')?.getAttribute('data-workbench-mode')).toBe('campaign');
    expect(second.getByRole('navigation', { name: 'Research stages' })).toBeTruthy();
  });

  it('E2E-T1-F2-02: Alt+2 performs SPA navigation preserving paper_id & mode and /spec offers 1-click return to Quick Workbench', () => {
    resetWorkspaceUrl('/graph?mode=campaign&paper_id=1706.03762');
    createWorkspaceRouter({ graph: EMPTY_GRAPH });
    render(<ResearchWorkspace user={TEST_USER} stage="graph" />);

    fireEvent.keyDown(window, { key: '2', altKey: true });
    expect(pushSpy).toHaveBeenCalledWith('/spec?paper_id=1706.03762&mode=campaign');

    cleanup();
    resetWorkspaceUrl('/spec?paper_id=1706.03762');
    render(<ResearchWorkspace user={TEST_USER} stage="spec" />);
    const quickLink = screen.getByRole('link', { name: 'Quick Workbench' });
    expect(quickLink.getAttribute('href')).toBe('/graph?mode=quick&paper_id=1706.03762');
  });

  it('E2E-T1-F2-03: /spec loads Linear Attention preset, collapses 13-JSON <details> by default (UI-18), and freezes spec', async () => {
    resetWorkspaceUrl('/spec');
    const { calls } = createWorkspaceRouter({ problems: { items: [], total: 0 } });
    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="spec" />);

    fireEvent.click(screen.getByRole('button', { name: /Linear Attention CPU Pilot/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Continue to manifest' }));

    const summary = await screen.findByText('Advanced raw JSON manifest (13 sections)');
    const details = summary.closest('details') as HTMLDetailsElement | null;
    expect(details).toBeTruthy();
    expect(details?.open).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Review and freeze' }));
    const confirmCheckbox = screen.getByRole('checkbox', {
      name: /I confirm these inputs should be frozen/i,
    });
    fireEvent.click(confirmCheckbox);
    fireEvent.click(screen.getByRole('button', { name: 'Freeze Spec' }));

    await waitFor(() => {
      expect(calls.some((c) => c.pathname === '/api/research/problems' && c.method === 'POST')).toBe(true);
    });
    expect(await screen.findByText(/ProblemSpec frozen and committed into SHA-256 ledger/i)).toBeTruthy();
    expect(container.textContent).toContain(SPEC_ID_1);
  });

  it('E2E-T1-F2-04: /compatibility creates a typed port mapping, reviews unknown binding, and exposes Step 4 link with context', async () => {
    resetWorkspaceUrl('/compatibility?paper_id=1706.03762&spec_id=' + SPEC_ID_1);
    const unknownMapping = {
      items: [
        {
          mapping: {
            ...COMPAT_MAPPINGS_RAW_FIXTURE.items[0].mapping,
            explicit_binding_reviewed: false,
          },
          assessment: {
            ...COMPAT_MAPPINGS_RAW_FIXTURE.items[0].assessment,
            status: 'unknown',
            unresolved_requirements: ['explicit_binding_review_required'],
          },
        },
      ],
      total: 1,
    };
    let reviewed = false;
    const { calls } = installFetchRouter((call) => {
      if (call.pathname === '/api/graph') return Response.json(GRAPH_SNAPSHOT_FIXTURE);
      if (call.pathname === '/api/research/compatibility' && call.method === 'GET') {
        return Response.json(reviewed ? COMPAT_MAPPINGS_RAW_FIXTURE : unknownMapping);
      }
      if (call.pathname === '/api/research/compatibility' && call.method === 'POST') {
        return Response.json(unknownMapping.items[0]);
      }
      if (call.pathname === '/api/research/compatibility/map_compat_1' && call.method === 'GET') {
        return Response.json(COMPAT_MAPPINGS_RAW_FIXTURE.items[0]);
      }
      if (call.pathname === '/api/research/compatibility/map_compat_1/reviews' && call.method === 'POST') {
        reviewed = true;
        return Response.json({
          mapping_id: 'map_compat_1',
          decision: 'reviewed',
          review_id: 'rev_compat_1',
        });
      }
      if (call.pathname === '/api/research/lineage/sources') {
        return Response.json(defaultSourcesPayload(new URLSearchParams(call.search).get('kind')));
      }
      if (call.pathname === '/api/research/lineage/coverage') return Response.json({ indexed_papers: [] });
      if (call.pathname === '/api/research/lineage') return Response.json({ items: [], total: 0 });
      return Response.json({ items: [], total: 0 });
    });

    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="compatibility" />);

    const addPanel = container.querySelector('#compatibility-add-evidence') as HTMLDetailsElement | null;
    expect(addPanel).toBeTruthy();
    if (addPanel) addPanel.open = true;

    await waitFor(() => {
      expect(screen.getByLabelText('Source / producer equation').querySelectorAll('option').length).toBeGreaterThan(1);
    });
    fireEvent.change(screen.getByLabelText('Source / producer equation'), { target: { value: 'eq-att-1' } });
    fireEvent.change(screen.getByLabelText('Target / consumer equation'), { target: { value: 'eq-att-2' } });
    fireEvent.change(screen.getByLabelText('Producer symbol'), { target: { value: 'phi_exp' } });
    fireEvent.change(screen.getByLabelText('Consumer symbol'), { target: { value: 'phi_elu' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save research record' }));

    await waitFor(() => {
      expect(calls.some((c) => c.pathname === '/api/research/compatibility' && c.method === 'POST')).toBe(true);
    });

    const noteInput = await screen.findByLabelText(/Binding review rationale and evidence scope/i);
    fireEvent.change(noteInput, { target: { value: 'Shapes [B,H,N,16] and positive domains align.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Review Binding' }));

    expect(await screen.findByText('Approved for candidate compilation')).toBeTruthy();
    const nextStep = screen.getByRole('link', { name: /Proceed to Step 4: Proposals/i });
    expect(nextStep.getAttribute('href')).toContain('/proposals?');
    expect(nextStep.getAttribute('href')).toContain('paper_id=1706.03762');
    expect(nextStep.getAttribute('href')).toContain(`spec_id=${SPEC_ID_1}`);
  });

  it('E2E-T1-F2-05: /proposals conditionally omits Reports DOM (UI-19) and compiles candidate with View in Reports link', async () => {
    resetWorkspaceUrl(`/proposals?spec_id=${SPEC_ID_1}`);
    const { calls } = createWorkspaceRouter();
    const { container } = render(<ResearchStagePage user={TEST_USER} surface="proposals" />);

    expect(container.querySelector('#proposal-builder')).toBeTruthy();
    expect(screen.queryByLabelText('Saved candidate history')).toBeNull();
    expect(screen.queryByLabelText('Compiler replay report')).toBeNull();
    expect(screen.queryByLabelText('Evolution campaign')).toBeNull();

    await waitFor(() => {
      expect(within(screen.getByLabelText('Reviewed compatible mapping')).getAllByRole('option').length).toBeGreaterThan(1);
    });
    fireEvent.change(screen.getByLabelText('Reviewed compatible mapping'), { target: { value: 'map_compat_1' } });
    await waitFor(() => {
      expect((screen.getByRole('button', { name: 'Compile hypothesis' }) as HTMLButtonElement).disabled).toBe(false);
    });
    fireEvent.click(screen.getByRole('button', { name: 'Compile hypothesis' }));

    await waitFor(() => {
      expect(calls.some((c) => c.pathname === '/api/research/candidates/compile' && c.method === 'POST')).toBe(true);
    });
    const viewLink = await screen.findByRole('link', { name: 'View in Reports' });
    expect(viewLink.getAttribute('href')).toContain(`/reports?`);
    expect(viewLink.getAttribute('href')).toContain(`candidate_id=${CANDIDATE_ID_1}`);
  });

  it('E2E-T1-F2-06: /reports omits Proposals DOM (UI-19), loads replay report, downloads verified JSON bundle, and renders Evolution panel', async () => {
    resetWorkspaceUrl(`/reports?spec_id=${SPEC_ID_1}&candidate_id=${CANDIDATE_ID_1}`);
    createWorkspaceRouter();
    const { container } = render(<ResearchStagePage user={TEST_USER} surface="reports" />);

    expect(container.querySelector('#report-view')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Compile hypothesis' })).toBeNull();
    expect(screen.queryByLabelText('Saved AI proposals')).toBeNull();

    const replayBtn = await screen.findByRole('button', { name: 'Open replay report' });
    fireEvent.click(replayBtn);

    expect(await screen.findByText(HEX_A)).toBeTruthy();
    expect(screen.getByText(HEX_B)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Download replay bundle JSON' }));
    expect(await screen.findByText(/Bundle downloaded\./i)).toBeTruthy();
    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(1);
    expect(downloads[0]?.filename).toBe(`fgl-${CANDIDATE_ID_1}-${ACTIVITY_ID_1}-replay-bundle.json`);
    expect(JSON.parse(downloads[0]?.text ?? '{}')).toMatchObject({ bundle_hash: HEX_B });

    const evoSection = screen.getByLabelText('Evolution campaign');
    expect(evoSection.textContent).toContain('finalists frozen');
    expect(within(evoSection).getByRole('link', { name: 'Open campaign report' })).toBeTruthy();
  });

  it('E2E-T2-F1-01: /graph?mode=bogus and corrupted localStorage safely normalize to Quick Workbench', () => {
    window.localStorage.setItem(WORKBENCH_MODE_STORAGE_KEY, 'corrupted_invalid_mode');
    resetWorkspaceUrl('/graph?mode=bogus');
    createWorkspaceRouter({ graph: EMPTY_GRAPH });
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});

    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    expect(container.querySelector('.wb-shell')?.getAttribute('data-workbench-mode')).toBe('quick');
    expect(screen.queryByRole('navigation', { name: 'Research stages' })).toBeNull();
    expect(consoleError).not.toHaveBeenCalled();
  });

  it('E2E-T2-F1-02: invalid arXiv URLs are rejected client-side with PaperUrlError and zero /api/imports requests', async () => {
    const { calls } = createWorkspaceRouter({ graph: EMPTY_GRAPH });
    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    const importStrip = container.querySelector('#paper-import') as HTMLElement;
    const input = within(importStrip).getByLabelText('arXiv HTML paper URL');
    const submit = within(importStrip).getByRole('button', { name: 'Import paper' });

    const invalidCases: Array<[string, RegExp]> = [
      ['', /Paper URL is required\./],
      ['http://arxiv.org/html/1706.03762', /Only HTTPS paper URLs are accepted\./],
      ['https://example.com/html/1706.03762', /Only arxiv\.org HTML papers are supported/],
      ['https://arxiv.org:8443/html/1706.03762', /Custom ports are not allowed\./],
      ['https://arxiv.org/html/1706%2e03762', /Encoded or ambiguous URLs are not accepted\./],
    ];

    for (const [badUrl, expectedMsg] of invalidCases) {
      fireEvent.change(input, { target: { value: badUrl } });
      fireEvent.click(submit);
      expect(await screen.findByText(expectedMsg)).toBeTruthy();
    }
    expect(calls.filter((c) => c.pathname === '/api/imports')).toHaveLength(0);
  });

  it('E2E-T2-F1-03: .tex payload exceeding 512 KiB is rejected client-side without POST /api/imports/tex', async () => {
    const { calls } = createWorkspaceRouter({ graph: EMPTY_GRAPH });
    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    const importStrip = container.querySelector('#paper-import') as HTMLElement;

    fireEvent.click(within(importStrip).getByRole('button', { name: '.tex / LaTeX' }));
    const oversized = 'x'.repeat(512 * 1024 + 1);
    fireEvent.change(within(importStrip).getByLabelText('Paste LaTeX source'), { target: { value: oversized } });
    fireEvent.click(within(importStrip).getByRole('button', { name: 'Import paper' }));

    expect(await screen.findByText('LaTeX source exceeds 512 KiB.')).toBeTruthy();
    expect(calls.filter((c) => c.pathname === '/api/imports/tex')).toHaveLength(0);
  });

  it('E2E-T2-F2-01: /spec corrupt JSON keeps 13-JSON <details> open with role="alert" and disables Freeze Spec until confirmed', async () => {
    resetWorkspaceUrl('/spec');
    createWorkspaceRouter({ problems: { items: [], total: 0 } });
    render(<ResearchWorkspace user={TEST_USER} stage="spec" />);

    fireEvent.click(screen.getByRole('button', { name: /Linear Attention CPU Pilot/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Continue to manifest' }));

    const details = screen.getByText('Advanced raw JSON manifest (13 sections)').closest('details') as HTMLDetailsElement;
    expect(details.open).toBe(false);

    const metricsField = screen.getByLabelText(/Metrics and directions \(JSON\)/i);
    fireEvent.change(metricsField, { target: { value: '[{bad' } });

    await waitFor(() => {
      expect(details.open).toBe(true);
    });
    expect(screen.getByRole('alert').textContent).toBeTruthy();
    expect(screen.getByText(/Metrics JSON cannot be parsed right now/i)).toBeTruthy();

    fireEvent.change(metricsField, {
      target: { value: JSON.stringify([{ name: 'regret', unit: 'nats', direction: 'minimize' }]) },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Review and freeze' }));
    const freezeBtn = screen.getByRole('button', { name: 'Freeze Spec' }) as HTMLButtonElement;
    expect(freezeBtn.disabled).toBe(true);
  });

  it('E2E-T2-F2-02: /spec 3DGS preset warns on placeholder SHA-256 hashes and never shows Verified', () => {
    resetWorkspaceUrl('/spec');
    createWorkspaceRouter({ problems: { items: [], total: 0 } });
    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="spec" />);

    fireEvent.click(screen.getByRole('button', { name: /3DGS Compression/i }));
    expect(screen.getByText(/contains placeholder SHA-256 hashes; replace before real experiments/i)).toBeTruthy();
    expect(container.textContent).not.toMatch(/\bVerified\b/);
  });

  it('E2E-T2-F2-03: /compatibility stale mapping shows alert without Step 4 link and empty rationale blocks Review Binding', async () => {
    resetWorkspaceUrl('/compatibility');
    const mixedMappings = {
      items: [
        {
          mapping: {
            ...COMPAT_MAPPINGS_RAW_FIXTURE.items[0].mapping,
            mapping_id: 'map_stale_1',
          },
          assessment: {
            ...COMPAT_MAPPINGS_RAW_FIXTURE.items[0].assessment,
            mapping_id: 'map_stale_1',
            freshness: 'stale',
            status: 'compatible',
          },
        },
        {
          mapping: {
            ...COMPAT_MAPPINGS_RAW_FIXTURE.items[0].mapping,
            mapping_id: 'map_unknown_1',
            explicit_binding_reviewed: false,
          },
          assessment: {
            ...COMPAT_MAPPINGS_RAW_FIXTURE.items[0].assessment,
            mapping_id: 'map_unknown_1',
            freshness: 'current',
            status: 'unknown',
          },
        },
      ],
      total: 2,
    };
    const { calls } = createWorkspaceRouter({
      graph: EMPTY_GRAPH,
      compatibility: mixedMappings,
    });
    render(<ResearchWorkspace user={TEST_USER} stage="compatibility" />);

    const alertEl = await screen.findByRole('alert');
    expect(alertEl.textContent).toContain('Dependency changed since assessment — re-verification required');
    expect(screen.getByText('historical compatible')).toBeTruthy();
    expect(screen.queryByRole('link', { name: /Proceed to Step 4: Proposals/i })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Review Binding' }));
    expect(await screen.findByText('Enter the binding and evidence scope before review.')).toBeTruthy();
    expect(calls.filter((c) => c.pathname.endsWith('/reviews'))).toHaveLength(0);
  });

  it('E2E-T2-F2-04: /proposals shows fail-closed AI disabled notice without fetching equation sources', async () => {
    resetWorkspaceUrl(`/proposals?spec_id=${SPEC_ID_1}`);
    const { calls } = createWorkspaceRouter({ capabilities: { state: 'disabled' } });
    render(<ResearchStagePage user={TEST_USER} surface="proposals" />);

    fireEvent.click(screen.getByRole('button', { name: 'Draft a research hypothesis with AI' }));
    expect(
      await screen.findByText(/AI proposal generation is disabled\. No equation sources were loaded or sent\./i),
    ).toBeTruthy();
    expect(calls.filter((c) => c.pathname === '/api/research/lineage/sources')).toHaveLength(0);
    expect(screen.getByRole('button', { name: 'Compile hypothesis' })).toBeTruthy();
  });

  it('E2E-T2-F2-05: /reports locks holdout mean during search and disables Run next generation for malformed seed ID', async () => {
    resetWorkspaceUrl(`/reports?spec_id=${SPEC_ID_1}&candidate_id=${CANDIDATE_ID_1}`);
    createWorkspaceRouter({
      evolution: {
        items: [
          {
            ...EVOLUTION_CAMPAIGN_RAW_FIXTURE,
            status: 'active',
            generation: 0,
            finalist_ids: [],
          },
        ],
        total: 1,
        limit: 50,
        offset: 0,
      },
    });
    render(<ResearchStagePage user={TEST_USER} surface="reports" />);

    expect(await screen.findByText('Locked until finalist freeze')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Confirm on locked holdout' })).toBeNull();

    const seedInput = screen.getByLabelText('Reviewed search seed');
    fireEvent.change(seedInput, { target: { value: 'not-a-valid-cand-id' } });
    const runBtn = screen.getByRole('button', { name: 'Run next generation' }) as HTMLButtonElement;
    expect(runBtn.disabled).toBe(true);
  });

  it('E2E-T2-F2-06: /reports aborts bundle download on bundle_hash mismatch and writes zero files', async () => {
    resetWorkspaceUrl(`/reports?spec_id=${SPEC_ID_1}&candidate_id=${CANDIDATE_ID_1}`);
    createWorkspaceRouter({
      replayBundle: {
        ...REPLAY_BUNDLE_RAW_FIXTURE,
        bundle_hash: HEX_D,
      },
    });
    render(<ResearchStagePage user={TEST_USER} surface="reports" />);

    fireEvent.click(await screen.findByRole('button', { name: 'Open replay report' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Download replay bundle JSON' }));

    expect(
      await screen.findByText(
        'Bundle unavailable or changed since this report. Refresh the report and try again; no file was downloaded.',
      ),
    ).toBeTruthy();
    expect(await getCapturedDownloads()).toHaveLength(0);
  });

  it('E2E-T3-01 (F1 x F2): Quick -> Campaign -> Alt+2 (/spec) -> Quick preserves paper_id and re-hides Campaign UI', async () => {
    createWorkspaceRouter({ graph: GRAPH_SNAPSHOT_FIXTURE });
    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);

    await screen.findByText('Exact evidence snapshot');
    resetWorkspaceUrl('/graph?paper_id=1706.03762');

    fireEvent.click(screen.getByRole('button', { name: 'Campaign / Spec' }));
    expect(container.querySelector('.wb-shell')?.getAttribute('data-workbench-mode')).toBe('campaign');

    fireEvent.keyDown(window, { key: '2', altKey: true });
    expect(pushSpy).toHaveBeenCalledWith('/spec?paper_id=1706.03762&mode=campaign');

    fireEvent.click(screen.getByRole('button', { name: 'Quick Workbench' }));
    expect(container.querySelector('.wb-shell')?.getAttribute('data-workbench-mode')).toBe('quick');
    expect(window.location.search).toContain('paper_id=1706.03762');
    expect(window.location.search).toContain('mode=quick');
    expect(screen.queryByRole('navigation', { name: 'Research stages' })).toBeNull();
    expect(container.querySelector('#graph-add-evidence')).toBeNull();
  });

  it('E2E-T3-05 (F2 x F4): /spec -> /compatibility -> /proposals preserves context and recovers from compatibility 503', async () => {
    resetWorkspaceUrl(`/spec?paper_id=1706.03762&spec_id=${SPEC_ID_1}`);
    createWorkspaceRouter({ problems: { items: [PROBLEM_SPEC_FIXTURE], total: 1 } });
    render(<ResearchWorkspace user={TEST_USER} stage="spec" />);

    const nextCompat = screen.getByRole('link', { name: /Next: Step 3 · Compatibility/i });
    expect(nextCompat.getAttribute('href')).toContain('paper_id=1706.03762');
    expect(nextCompat.getAttribute('href')).toContain(`spec_id=${SPEC_ID_1}`);

    cleanup();
    resetWorkspaceUrl(`/proposals?paper_id=1706.03762&spec_id=${SPEC_ID_1}`);
    let compatFails = true;
    installFetchRouter((call) => {
      if (call.pathname === '/api/research/compatibility') {
        if (compatFails) {
          return Response.json({ code: 'UPSTREAM_UNAVAILABLE' }, { status: 503 });
        }
        return Response.json(COMPAT_MAPPINGS_RAW_FIXTURE);
      }
      if (call.pathname === '/api/research/problems') {
        return Response.json({ items: [PROBLEM_SPEC_FIXTURE], total: 1 });
      }
      if (call.pathname === '/api/research/proposals') {
        return Response.json({ items: [], total: 0 });
      }
      return Response.json({ items: [], total: 0 });
    });

    render(<ResearchStagePage user={TEST_USER} surface="proposals" />);
    const issueAlert = await screen.findByRole('alert');
    expect(issueAlert.textContent).toContain('Service unavailable (503)');

    compatFails = false;
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => {
      expect(screen.queryByRole('alert')).toBeNull();
    });
    expect(screen.getByText(/1 current mapping ready/i)).toBeTruthy();
  });
});
