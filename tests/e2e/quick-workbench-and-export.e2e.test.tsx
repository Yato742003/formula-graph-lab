// @vitest-environment jsdom

import '../setup';

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EvolutionPanel from '@/app/evolution-panel';
import ResearchStagePage from '@/app/research-stage-page';
import ResearchWorkspace from '@/app/research-workspace';
import BatchContractReviewPanel from '@/components/batch-contract-review-panel';
import QuickVerifyPanel from '@/components/quick-verify-panel';
import { downloadTextReport, escapeLatexText } from '@/lib/report-export';
import {
  ARXIV_IMPORT_RESPONSE_FIXTURE,
  AUTO_INFERRED_VERDICT_FIXTURE,
  CANDIDATE_ID_1,
  CANDIDATE_HISTORY_RAW_FIXTURE,
  COMPAT_MAPPINGS_RAW_FIXTURE,
  CONTRACT_ITEMS_DRAFT_FIXTURE,
  CONTRACT_ITEMS_REVIEWED_FIXTURE,
  EVO_ID_1,
  EVOLUTION_CAMPAIGN_RAW_FIXTURE,
  EVOLUTION_REPORT_RAW_FIXTURE,
  GRAPH_SNAPSHOT_FIXTURE,
  HEX_A,
  HEX_B,
  HEX_C,
  PAPER_SHA256,
  PROBLEM_SPEC_FIXTURE,
  REPLAY_BUNDLE_RAW_FIXTURE,
  REPLAY_REPORT_RAW_FIXTURE,
  SPEC_ID_1,
  SYMBOLIC_CHAIN_VERDICT_FIXTURE,
  TEX_GRAPH_SNAPSHOT_FIXTURE,
  TEX_IMPORT_RESPONSE_FIXTURE,
  TEX_PAPER_ID,
  TEX_SHA256,
  getCapturedDownloads,
  getRevokedObjectUrls,
  installBrowserTestEnv,
  installFetchRouter,
  resetBrowserTestEnv,
  resetWorkspaceUrl,
} from './harness';

vi.mock('@/app/graph-3d-viewport', () => ({
  default: () => <div className="graph-3d-viewport" data-testid="mock-3d-viewport">3D lineage</div>,
}));

const TEST_USER = { displayName: 'Ada Lovelace', email: 'ada@sites.test' };

beforeEach(() => {
  installBrowserTestEnv('/graph');
});

afterEach(() => {
  cleanup();
  resetBrowserTestEnv();
});

describe('F1 (Review/Verify) & F3 (Markdown/LaTeX Export & Epistemic Integrity)', () => {
  it('E2E-T1-F1-04: Batch Review loads symbols, applies Attention Q/K/V, approves with idempotency-key, and keeps sticky inspector header (UI-17)', async () => {
    let reviewed = false;
    const { calls } = installFetchRouter((call) => {
      if (call.pathname === '/api/graph') return Response.json(GRAPH_SNAPSHOT_FIXTURE);
      if (call.pathname.startsWith('/api/contract-reviews/batch') && call.method === 'GET') {
        return Response.json({
          items: reviewed ? CONTRACT_ITEMS_REVIEWED_FIXTURE : CONTRACT_ITEMS_DRAFT_FIXTURE,
        });
      }
      if (call.pathname === '/api/contract-reviews/batch' && call.method === 'POST') {
        reviewed = true;
        return Response.json({ ok: true });
      }
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      if (call.pathname.startsWith('/api/research/lineage')) return Response.json({ items: [], total: 0 });
      if (call.pathname.startsWith('/api/research/compatibility')) return Response.json({ items: [], total: 0 });
      return Response.json({ items: [], total: 0 });
    });

    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    await screen.findByText('Exact evidence snapshot');

    const inspector = container.querySelector('#formula-inspector');
    expect(inspector?.querySelector('.wb-inspector-header')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Batch Review' }));
    expect(await screen.findByRole('button', { name: 'Attention Q/K/V' })).toBeTruthy();
    expect(screen.getAllByText(/Draft · 0\.88/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: 'Attention Q/K/V' }));
    fireEvent.change(screen.getByPlaceholderText(/Verified against Section 3\.2/i), {
      target: { value: 'Verified matrix shapes from Sec 3.2' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Approve 4 reviewed contracts/i }));

    await waitFor(() => {
      expect(calls.some((c) => c.pathname === '/api/contract-reviews/batch' && c.method === 'POST')).toBe(true);
    });
    const postCall = calls.find((c) => c.pathname === '/api/contract-reviews/batch' && c.method === 'POST');
    expect(postCall?.headers['idempotency-key']).toBeTruthy();
    expect(JSON.parse(postCall?.bodyText ?? '{}')).toMatchObject({
      equation_uuid: 'eq-att-1',
      rationale: 'Verified matrix shapes from Sec 3.2',
    });

    await waitFor(() => {
      expect(screen.getAllByText(/· Reviewed$/).length).toBeGreaterThanOrEqual(4);
    });
  });

  it('E2E-T1-F1-05: Quick Verify runs derivation chain with Lean 4 audit and renders FROZEN_UNPROVED + binder wrap (UI-16)', async () => {
    const { calls } = installFetchRouter((call) => {
      if (call.pathname === '/api/checks/symbolic' && call.method === 'POST') {
        return Response.json(SYMBOLIC_CHAIN_VERDICT_FIXTURE);
      }
      return Response.json({ items: [] });
    });

    const { container } = render(<QuickVerifyPanel equation="eq-att-1" onReview={vi.fn()} />);

    fireEvent.click(screen.getByRole('button', { name: 'Derivation chain' }));
    fireEvent.change(screen.getByLabelText('Step 1'), { target: { value: 'x + (a + b) - b' } });
    fireEvent.change(screen.getByLabelText('Step 2'), { target: { value: 'x + a' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Export audited Lean 4 statement' }));
    fireEvent.click(screen.getByRole('button', { name: 'Verify Chain in Sandbox' }));

    await waitFor(() => {
      expect(calls).toHaveLength(1);
    });
    expect(JSON.parse(calls[0]?.bodyText ?? '{}')).toEqual({
      target_uuid: 'eq-att-1',
      steps: ['x + (a + b) - b', 'x + a'],
      include_lean_export: true,
    });

    expect(await screen.findByText(/Step 1 · supported/i)).toBeTruthy();
    expect(screen.getByText(/Step 2 · supported/i)).toBeTruthy();
    expect(screen.getByText('ad-hoc check · not frozen campaign')).toBeTruthy();
    expect(screen.getByText('discharged')).toBeTruthy();
    expect(screen.getByText('DECLARATION_FIDELITY: PASS')).toBeTruthy();
    expect(screen.getByText('DRAFT_ALLOWLIST: PASS')).toBeTruthy();
    expect(screen.getByText('FROZEN_UNPROVED')).toBeTruthy();
    expect(container.querySelector('.quick-verify-binder-wrap .quick-verify-binder-table')).toBeTruthy();
  });

  it('E2E-T1-F3-01: Quick Workbench Export .md includes hashes, domain assumptions, derivation steps, and ad-hoc stamp', async () => {
    installFetchRouter(() => Response.json(SYMBOLIC_CHAIN_VERDICT_FIXTURE));

    render(
      <QuickVerifyPanel
        equation="eq-att-1"
        onReview={vi.fn()}
        paperProvenance={{
          paperId: '1706.03762',
          version: '7',
          title: 'Attention Is All You Need',
          sourceUrl: 'https://arxiv.org/html/1706.03762v7',
          sourceSha256: PAPER_SHA256,
          anchor: 'S3.E1',
          canonicalHash: HEX_C,
          equationLatex: '\\mathrm{Attention}(Q,K,V)',
        }}
        contracts={[
          {
            symbol: 'd_k',
            category: 'scalar',
            domain: 'positive',
            shape: '[]',
            constraints: ['d_k > 0'],
            approved: true,
          },
        ]}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Derivation chain' }));
    fireEvent.change(screen.getByLabelText('Step 1'), { target: { value: 'x + (a + b) - b' } });
    fireEvent.change(screen.getByLabelText('Step 2'), { target: { value: 'x + a' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Export audited Lean 4 statement' }));
    fireEvent.click(screen.getByRole('button', { name: 'Verify Chain in Sandbox' }));
    await screen.findByText('FROZEN_UNPROVED');

    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(1);
    expect(downloads[0]?.filename).toMatch(/^fgl-quick-1706\.03762-v7-eq-att-1\.md$/);
    expect(downloads[0]?.mimeType).toContain('text/markdown');
    const md = downloads[0]?.text ?? '';
    expect(md).toContain(PAPER_SHA256);
    expect(md).toContain(HEX_C);
    expect(md).toContain('discharged');
    expect(md).toContain('Step 1');
    expect(md).toContain('ad-hoc check · not frozen campaign');
    expect(md).toContain('FROZEN_UNPROVED');
    expect(md).not.toMatch(/\bPROVED\b/);
    expect(md).not.toMatch(/:\s*Verified\b/);
  });

  it('E2E-T1-F3-02: Quick Workbench Export .tex emits standalone LaTeX with hashes, domain status, steps, and ad-hoc stamp', async () => {
    installFetchRouter(() => Response.json(SYMBOLIC_CHAIN_VERDICT_FIXTURE));

    render(
      <QuickVerifyPanel
        equation="eq-att-1"
        onReview={vi.fn()}
        paperProvenance={{
          paperId: '1706.03762',
          version: '7',
          sourceSha256: PAPER_SHA256,
          canonicalHash: HEX_C,
        }}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Derivation chain' }));
    fireEvent.change(screen.getByLabelText('Step 1'), { target: { value: 'x + (a + b) - b' } });
    fireEvent.change(screen.getByLabelText('Step 2'), { target: { value: 'x + a' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify Chain in Sandbox' }));
    await screen.findByText(/Step 2 · supported/i);

    fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));
    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(1);
    expect(downloads[0]?.filename).toMatch(/^fgl-quick-1706\.03762-v7-eq-att-1\.tex$/);
    const tex = downloads[0]?.text ?? '';
    expect(tex).toContain('\\section*{FormulaGraph Lab');
    expect(tex).toContain('\\begin{align*}');
    expect(tex).toContain(PAPER_SHA256);
    expect(tex).toContain(HEX_C);
    expect(tex).toContain('discharged');
    expect(tex).toContain('ad-hoc check · not frozen campaign');
  });

  it('E2E-T1-F3-03 & E2E-T1-F3-04: /reports Campaign/Spec Export .md and .tex preserve hashes, obligations, and synthetic_operator_only_no_product_claim', async () => {
    resetWorkspaceUrl(`/reports?spec_id=${SPEC_ID_1}&candidate_id=${CANDIDATE_ID_1}`);
    installFetchRouter((call) => {
      if (call.pathname === '/api/research/compatibility') return Response.json(COMPAT_MAPPINGS_RAW_FIXTURE);
      if (call.pathname === '/api/research/problems') return Response.json({ items: [PROBLEM_SPEC_FIXTURE], total: 1 });
      if (call.pathname === '/api/research/candidates') return Response.json(CANDIDATE_HISTORY_RAW_FIXTURE);
      if (call.pathname.endsWith('/report') && call.pathname.includes('/activities/')) {
        return Response.json(REPLAY_REPORT_RAW_FIXTURE);
      }
      if (call.pathname === '/api/research/evolution') {
        return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
      }
      return Response.json({ items: [], total: 0 });
    });

    render(<ResearchStagePage user={TEST_USER} surface="reports" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open replay report' }));
    await screen.findByText(HEX_A);

    const replaySection = screen.getByLabelText('Compiler replay report');
    fireEvent.click(within(replaySection).getByRole('button', { name: 'Export .md' }));
    fireEvent.click(within(replaySection).getByRole('button', { name: 'Export .tex' }));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(2);

    const mdFile = downloads.find((d) => d.filename.endsWith('.md'));
    const texFile = downloads.find((d) => d.filename.endsWith('.tex'));
    expect(mdFile?.filename).toContain(CANDIDATE_ID_1);
    expect(texFile?.filename).toContain(CANDIDATE_ID_1);

    const mdText = mdFile?.text ?? '';
    expect(mdText).toContain(SPEC_ID_1);
    expect(mdText).toContain(CANDIDATE_ID_1);
    expect(mdText).toContain(HEX_A);
    expect(mdText).toContain(HEX_B);
    expect(mdText).toContain('discharged');
    expect(mdText).toContain('conditional');
    expect(mdText).toContain('synthetic_operator_only_no_product_claim');
    expect(mdText).not.toMatch(/\bPROVED\b/);

    const texText = texFile?.text ?? '';
    expect(texText).toContain(escapeLatexText(SPEC_ID_1));
    expect(texText).toContain(escapeLatexText(CANDIDATE_ID_1));
    expect(texText).toContain(HEX_A);
    expect(texText).toContain(HEX_B);
    expect(texText).toContain('discharged');
    expect(texText).toContain('conditional');
    expect(texText).toContain(escapeLatexText('synthetic_operator_only_no_product_claim'));
    expect(texText).not.toMatch(/\bPROVED\b/);
  });

  it('E2E-T1-F3-05: EvolutionPanel Export .md and .tex include evolutionId, specId, Pareto/finalists, and synthetic scope', async () => {
    installFetchRouter((call) => {
      if (call.pathname === '/api/research/evolution') {
        return Response.json({
          items: [EVOLUTION_CAMPAIGN_RAW_FIXTURE],
          total: 1,
          limit: 50,
          offset: 0,
        });
      }
      if (call.pathname === `/api/research/evolution/${EVO_ID_1}/report`) {
        return Response.json(EVOLUTION_REPORT_RAW_FIXTURE);
      }
      return Response.json({ items: [], total: 0 });
    });

    render(<EvolutionPanel specId={SPEC_ID_1} />);
    await screen.findByText(EVO_ID_1);

    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    await screen.findByText(new RegExp(`Exported fgl-evolution-${EVO_ID_1}\\.md`));
    fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));
    await screen.findByText(new RegExp(`Exported fgl-evolution-${EVO_ID_1}\\.tex`));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(2);
    const evoMd = downloads.find((d) => d.filename.endsWith('.md'))?.text ?? '';
    const evoTex = downloads.find((d) => d.filename.endsWith('.tex'))?.text ?? '';
    for (const id of [EVO_ID_1, SPEC_ID_1, CANDIDATE_ID_1, 'finalists_frozen', 'synthetic_operator_only_no_product_claim']) {
      expect(evoMd).toContain(id);
      expect(evoTex).toContain(escapeLatexText(id));
    }
  });

  it('E2E-T1-F3-06: downloadTextReport triggers CSP-safe Blob download without inline script elements and revokes URL', async () => {
    vi.useFakeTimers();
    const initialScripts = document.querySelectorAll('script').length;

    downloadTextReport('appendix.md', '# Appendix\n\n`ad-hoc check · not frozen campaign`\n', 'text/markdown;charset=utf-8');
    vi.runAllTimers();
    vi.useRealTimers();

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(1);
    expect(downloads[0]?.filename).toBe('appendix.md');
    expect(downloads[0]?.mimeType).toBe('text/markdown;charset=utf-8');
    expect(getRevokedObjectUrls().length).toBe(1);
    expect(document.querySelectorAll('script').length).toBe(initialScripts);
    expect(document.body.querySelectorAll('a[download]').length).toBe(0);
  });

  it('E2E-T2-F1-04: Batch Review handles 422 parser subset, disables Approve on <3 char rationale, and keeps rows visible during refresh (UI-15)', async () => {
    let return422 = true;
    let resolveDelayedGet: ((res: Response) => void) | null = null;
    installFetchRouter((call) => {
      if (call.pathname.startsWith('/api/contract-reviews/batch') && call.method === 'GET') {
        if (return422) {
          return Response.json({ detail: 'unsupported' }, { status: 422 });
        }
        if (resolveDelayedGet) {
          return new Promise<Response>((resolve) => {
            resolveDelayedGet = resolve;
          });
        }
        return Response.json({ items: CONTRACT_ITEMS_DRAFT_FIXTURE });
      }
      if (call.pathname === '/api/contract-reviews/batch' && call.method === 'POST') {
        return new Promise<Response>((resolve) => {
          resolveDelayedGet = resolve;
        });
      }
      return Response.json({ items: [] });
    });

    const { rerender } = render(<BatchContractReviewPanel equation="eq-att-1" />);
    fireEvent.click(screen.getByRole('button', { name: 'Batch Review' }));
    expect(
      await screen.findByText(/Equation syntax is outside the contract parser subset/i),
    ).toBeTruthy();

    return422 = false;
    fireEvent.click(screen.getByRole('button', { name: 'Batch Review' }));
    fireEvent.click(screen.getByRole('button', { name: 'Batch Review' }));

    await screen.findByRole('button', { name: 'Attention Q/K/V' });
    const approveBtn = screen.getByRole('button', { name: /Approve 0 reviewed contracts/i }) as HTMLButtonElement;
    expect(approveBtn.disabled).toBe(true);
    expect(screen.getByText(/Select at least 1 symbol to approve/i)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Attention Q/K/V' }));
    fireEvent.change(screen.getByPlaceholderText(/Verified against Section 3\.2/i), {
      target: { value: 'ab' },
    });
    expect((screen.getByRole('button', { name: /Approve 4 reviewed contracts/i }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/Add a rationale \(>= 3 chars\) to approve/i)).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText(/Verified against Section 3\.2/i), {
      target: { value: 'Valid rationale' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Approve 4 reviewed contracts/i }));
    expect(screen.getAllByText(/Draft · 0\.88/).length).toBeGreaterThan(0);

    if (resolveDelayedGet) {
      const done = resolveDelayedGet as (res: Response) => void;
      done(Response.json({ ok: true }));
    }
    rerender(<BatchContractReviewPanel equation="eq-att-1" />);
  });

  it('E2E-T2-F1-05: Quick Verify Auto-Check disables Lean 4 export, omits include_lean_export, and shows unreviewed warning', async () => {
    const { calls } = installFetchRouter(() => Response.json(AUTO_INFERRED_VERDICT_FIXTURE));
    const onReview = vi.fn();

    render(<QuickVerifyPanel equation="eq-tex-1" onReview={onReview} />);
    fireEvent.click(screen.getByRole('button', { name: 'Auto-Check (Context-Inferred)' }));

    const leanCheckbox = screen.getByRole('checkbox', { name: /Lean 4 export \(Certified only\)/i }) as HTMLInputElement;
    expect(leanCheckbox.disabled).toBe(true);
    expect(leanCheckbox.checked).toBe(false);

    fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));

    await waitFor(() => {
      expect(calls).toHaveLength(1);
    });
    const payload = JSON.parse(calls[0]?.bodyText ?? '{}') as Record<string, unknown>;
    expect(payload.allow_auto_inferred).toBe(true);
    expect(payload.include_lean_export).toBeUndefined();

    expect(await screen.findByText(/AUTO-INFERRED CONTEXT · UNREVIEWED/i)).toBeTruthy();
    expect(screen.getByText(/Exploratory only · not persisted as certified CheckResult/i)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Review & Lock in Batch Review/i }));
    expect(onReview).toHaveBeenCalledOnce();
  });

  it('E2E-T2-F1-06: Quick Verify chain caps at 8 steps, disables empty submission, and highlights failed step with Open Batch Review', async () => {
    installFetchRouter(() =>
      Response.json({
        outcome: 'unknown',
        scope: 'ad_hoc_check_not_frozen_campaign',
        failed_step_index: 2,
        reason_code: 'UNRESOLVED_DOMAIN',
        steps: [
          { step_index: 1, from_formula: 'a', to_formula: 'b', outcome: 'supported', duration_ms: 5 },
          {
            step_index: 2,
            from_formula: 'b',
            to_formula: 'c',
            outcome: 'unknown',
            error_code: 'UNRESOLVED_DOMAIN',
            duration_ms: 8,
          },
        ],
      }),
    );
    const onReview = vi.fn();
    render(<QuickVerifyPanel equation="eq-att-1" onReview={onReview} />);

    fireEvent.click(screen.getByRole('button', { name: 'Derivation chain' }));
    const verifyBtn = screen.getByRole('button', { name: 'Verify Chain in Sandbox' }) as HTMLButtonElement;
    expect(verifyBtn.disabled).toBe(true);

    for (let i = 0; i < 6; i += 1) {
      fireEvent.click(screen.getByRole('button', { name: '+ Add derivation step' }));
    }
    expect(screen.queryByRole('button', { name: '+ Add derivation step' })).toBeNull();
    expect(screen.getByLabelText('Step 8')).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Step 1'), { target: { value: 'a' } });
    fireEvent.change(screen.getByLabelText('Step 2'), { target: { value: 'c' } });
    fireEvent.click(verifyBtn);

    expect(await screen.findByText(/failed at step 2/i)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Open Batch Review' }));
    expect(onReview).toHaveBeenCalledOnce();
  });

  it('E2E-T2-F1-07: Quick Verify Lean 4 FROZEN_UNPROVED with sorry_count=1 and 6 binder rows never renders PROVED or Verified', async () => {
    installFetchRouter(() => Response.json(SYMBOLIC_CHAIN_VERDICT_FIXTURE));
    const { container } = render(<QuickVerifyPanel equation="eq-att-1" onReview={vi.fn()} />);

    fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'x + a' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Export audited Lean 4 statement' }));
    fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));

    expect(await screen.findByText('FROZEN_UNPROVED')).toBeTruthy();
    expect(container.querySelectorAll('.quick-verify-binder-table tbody tr')).toHaveLength(6);
    expect(container.textContent).not.toMatch(/\bPROVED\b/);
    expect(container.textContent).not.toMatch(/\bVerified\b/);
  });

  it('E2E-T2-F3-01: Quick Workbench export without sourceSha256 or canonicalHash succeeds without fabricating hashes', async () => {
    render(
      <QuickVerifyPanel
        equation="eq-no-hash"
        onReview={vi.fn()}
        paperProvenance={{ paperId: '1706.03762', version: '7' }}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(2);
    for (const d of downloads) {
      expect(d.text).not.toMatch(/[a-f0-9]{64}/);
      expect(d.text).toContain('PRE-CHECK DRAFT · NOT VERIFIED');
    }
  });

  it('E2E-T2-F3-06: Quick Workbench export on unavailable/timeout outcome records failure honestly with zero equivalence claim', async () => {
    installFetchRouter(() => Response.json({ detail: 'sandbox down' }, { status: 503 }));
    render(<QuickVerifyPanel equation="eq-att-1" onReview={vi.fn()} />);

    fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));
    await screen.findByText('unavailable');

    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(2);
    for (const d of downloads) {
      expect(d.text).toContain('unavailable');
      expect(d.text).toContain('ad-hoc check · not frozen campaign');
      expect(d.text).not.toContain('supported');
      expect(d.text).not.toMatch(/\bVerified\b/);
    }
  });

  it('E2E-T3-02 (F1 x F3): Quick Workbench on /graph forwards paperProvenance SHA-256 and Reviewed contracts into .md/.tex export', async () => {
    let reviewed = false;
    installFetchRouter((call) => {
      if (call.pathname === '/api/graph') return Response.json(GRAPH_SNAPSHOT_FIXTURE);
      if (call.pathname.startsWith('/api/contract-reviews/batch') && call.method === 'GET') {
        return Response.json({
          items: reviewed ? CONTRACT_ITEMS_REVIEWED_FIXTURE : CONTRACT_ITEMS_DRAFT_FIXTURE,
        });
      }
      if (call.pathname === '/api/contract-reviews/batch' && call.method === 'POST') {
        reviewed = true;
        return Response.json({ ok: true });
      }
      if (call.pathname === '/api/checks/symbolic' && call.method === 'POST') {
        return Response.json(SYMBOLIC_CHAIN_VERDICT_FIXTURE);
      }
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      if (call.pathname.startsWith('/api/research/lineage')) return Response.json({ items: [], total: 0 });
      if (call.pathname.startsWith('/api/research/compatibility')) return Response.json({ items: [], total: 0 });
      return Response.json({ items: [] });
    });

    render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    await screen.findByText('Exact evidence snapshot');

    fireEvent.click(screen.getByRole('button', { name: 'Batch Review' }));
    await screen.findByRole('button', { name: 'Attention Q/K/V' });
    fireEvent.click(screen.getByRole('button', { name: 'Attention Q/K/V' }));
    fireEvent.change(screen.getByPlaceholderText(/Verified against Section 3\.2/i), {
      target: { value: 'Sec 3.2 shape check' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Approve 4 reviewed contracts/i }));
    await screen.findAllByText(/· Reviewed$/);

    fireEvent.click(screen.getByRole('button', { name: 'Derivation chain' }));
    fireEvent.change(screen.getByLabelText('Step 1'), { target: { value: 'x + (a + b) - b' } });
    fireEvent.change(screen.getByLabelText('Step 2'), { target: { value: 'x + a' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Export audited Lean 4 statement' }));
    fireEvent.click(screen.getByRole('button', { name: 'Verify Chain in Sandbox' }));
    await screen.findByText('FROZEN_UNPROVED');

    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(2);
    const mdOut = downloads.find((d) => d.filename.endsWith('.md'))?.text ?? '';
    const texOut = downloads.find((d) => d.filename.endsWith('.tex'))?.text ?? '';
    expect(mdOut).toContain('1706.03762');
    expect(mdOut).toContain(PAPER_SHA256);
    expect(mdOut).toContain('ad-hoc check · not frozen campaign');
    expect(mdOut).toContain('FROZEN_UNPROVED');
    expect(mdOut).toContain('Reviewed');
    expect(texOut).toContain('1706.03762');
    expect(texOut).toContain(PAPER_SHA256);
    expect(texOut).toContain('ad-hoc check · not frozen campaign');
    expect(texOut).toContain(escapeLatexText('FROZEN_UNPROVED'));
    expect(texOut).toContain('Reviewed');
  });

  it('E2E-T3-04 (F2 x F3): /reports exports .md and .tex from both ResearchMovePanel and EvolutionPanel', async () => {
    resetWorkspaceUrl(`/reports?spec_id=${SPEC_ID_1}&candidate_id=${CANDIDATE_ID_1}`);
    installFetchRouter((call) => {
      if (call.pathname === '/api/research/compatibility') return Response.json(COMPAT_MAPPINGS_RAW_FIXTURE);
      if (call.pathname === '/api/research/problems') return Response.json({ items: [PROBLEM_SPEC_FIXTURE], total: 1 });
      if (call.pathname === '/api/research/candidates') return Response.json(CANDIDATE_HISTORY_RAW_FIXTURE);
      if (call.pathname.endsWith('/report') && call.pathname.includes('/activities/')) {
        return Response.json(REPLAY_REPORT_RAW_FIXTURE);
      }
      if (call.pathname === '/api/research/evolution') {
        return Response.json({ items: [EVOLUTION_CAMPAIGN_RAW_FIXTURE], total: 1, limit: 50, offset: 0 });
      }
      if (call.pathname === `/api/research/evolution/${EVO_ID_1}/report`) {
        return Response.json(EVOLUTION_REPORT_RAW_FIXTURE);
      }
      return Response.json({ items: [] });
    });

    render(<ResearchStagePage user={TEST_USER} surface="reports" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open replay report' }));
    await screen.findByText(HEX_A);

    const replaySection = screen.getByLabelText('Compiler replay report');
    fireEvent.click(within(replaySection).getByRole('button', { name: 'Export .md' }));
    fireEvent.click(within(replaySection).getByRole('button', { name: 'Export .tex' }));

    const evoSection = screen.getByLabelText('Evolution campaign');
    await within(evoSection).findByText(EVO_ID_1);
    fireEvent.click(within(evoSection).getByRole('button', { name: 'Export .md' }));
    await within(evoSection).findByText(new RegExp(`Exported fgl-evolution-${EVO_ID_1}\\.md`));
    fireEvent.click(within(evoSection).getByRole('button', { name: 'Export .tex' }));
    await within(evoSection).findByText(new RegExp(`Exported fgl-evolution-${EVO_ID_1}\\.tex`));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(4);
    expect(downloads.some((d) => d.filename.startsWith('fgl-campaign-') && d.filename.endsWith('.md'))).toBe(true);
    expect(downloads.some((d) => d.filename.startsWith('fgl-campaign-') && d.filename.endsWith('.tex'))).toBe(true);
    expect(downloads.some((d) => d.filename.startsWith('fgl-evolution-') && d.filename.endsWith('.md'))).toBe(true);
    expect(downloads.some((d) => d.filename.startsWith('fgl-evolution-') && d.filename.endsWith('.tex'))).toBe(true);
  });

  it('E2E-T3-07 (F1 x F2 x F3): Quick Workbench export vs Campaign/Spec export keep epistemic provenance distinct', async () => {
    installFetchRouter((call) => {
      if (call.pathname === '/api/checks/symbolic') return Response.json(SYMBOLIC_CHAIN_VERDICT_FIXTURE);
      if (call.pathname === '/api/research/compatibility') return Response.json(COMPAT_MAPPINGS_RAW_FIXTURE);
      if (call.pathname === '/api/research/problems') return Response.json({ items: [PROBLEM_SPEC_FIXTURE], total: 1 });
      if (call.pathname === '/api/research/candidates') return Response.json(CANDIDATE_HISTORY_RAW_FIXTURE);
      if (call.pathname.endsWith('/report') && call.pathname.includes('/activities/')) {
        return Response.json(REPLAY_REPORT_RAW_FIXTURE);
      }
      if (call.pathname === '/api/research/evolution') {
        return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
      }
      return Response.json({ items: [] });
    });

    render(<QuickVerifyPanel equation="eq-att-1" onReview={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'x + a' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));
    await screen.findByText('supported');
    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));

    cleanup();
    resetWorkspaceUrl(`/reports?spec_id=${SPEC_ID_1}&candidate_id=${CANDIDATE_ID_1}`);
    render(<ResearchStagePage user={TEST_USER} surface="reports" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open replay report' }));
    await screen.findByText(HEX_A);
    fireEvent.click(within(screen.getByLabelText('Compiler replay report')).getByRole('button', { name: 'Export .md' }));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(2);
    const quickMd = downloads[0]?.text ?? '';
    const campaignMd = downloads[1]?.text ?? '';

    expect(quickMd).toContain('ad-hoc check · not frozen campaign');
    expect(quickMd).not.toContain('bundleHash');
    expect(campaignMd).toContain('bundleHash');
    expect(campaignMd).toContain(SPEC_ID_1);
    expect(campaignMd).toContain('synthetic_operator_only_no_product_claim');
  });

  it('E2E-T4-01: Quick Workbench arXiv researcher end-to-end (import 1706.03762 -> Batch Review -> Quick Verify chain + Lean 4 -> .md & .tex)', async () => {
    let activeGraph: unknown = null;
    let reviewed = false;
    installFetchRouter((call) => {
      if (call.pathname === '/api/imports' && call.method === 'POST') {
        activeGraph = GRAPH_SNAPSHOT_FIXTURE;
        return Response.json(ARXIV_IMPORT_RESPONSE_FIXTURE);
      }
      if (call.pathname === '/api/graph') {
        return Response.json(activeGraph ?? { paper: null, nodes: [], edges: [], truncated: false });
      }
      if (call.pathname.startsWith('/api/contract-reviews/batch') && call.method === 'GET') {
        return Response.json({
          items: reviewed ? CONTRACT_ITEMS_REVIEWED_FIXTURE : CONTRACT_ITEMS_DRAFT_FIXTURE,
        });
      }
      if (call.pathname === '/api/contract-reviews/batch' && call.method === 'POST') {
        reviewed = true;
        return Response.json({ ok: true });
      }
      if (call.pathname === '/api/checks/symbolic' && call.method === 'POST') {
        return Response.json(SYMBOLIC_CHAIN_VERDICT_FIXTURE);
      }
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      if (call.pathname.startsWith('/api/research/lineage')) return Response.json({ items: [], total: 0 });
      if (call.pathname.startsWith('/api/research/compatibility')) return Response.json({ items: [], total: 0 });
      return Response.json({ items: [] });
    });

    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    expect(container.querySelector('.wb-shell')?.getAttribute('data-workbench-mode')).toBe('quick');

    const importStrip = container.querySelector('#paper-import') as HTMLElement;
    fireEvent.change(within(importStrip).getByLabelText('arXiv HTML paper URL'), {
      target: { value: 'https://arxiv.org/html/1706.03762' },
    });
    fireEvent.click(within(importStrip).getByRole('button', { name: 'Import paper' }));
    await screen.findByText('Exact evidence snapshot');

    fireEvent.click(screen.getByRole('button', { name: 'Batch Review' }));
    await screen.findByRole('button', { name: 'Attention Q/K/V' });
    fireEvent.click(screen.getByRole('button', { name: 'Attention Q/K/V' }));
    fireEvent.change(screen.getByPlaceholderText(/Verified against Section 3\.2/i), {
      target: { value: 'Q,K,V attention matrices' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Approve 4 reviewed contracts/i }));
    await screen.findAllByText(/· Reviewed$/);

    fireEvent.click(screen.getByRole('button', { name: 'Derivation chain' }));
    fireEvent.change(screen.getByLabelText('Step 1'), { target: { value: 'x + (a + b) - b' } });
    fireEvent.change(screen.getByLabelText('Step 2'), { target: { value: 'x + a' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Export audited Lean 4 statement' }));
    fireEvent.click(screen.getByRole('button', { name: 'Verify Chain in Sandbox' }));
    await screen.findByText(/Step 2 · supported/i);
    expect(screen.getByText('FROZEN_UNPROVED')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(2);
    const mdT401 = downloads.find((d) => d.filename.endsWith('.md'))?.text ?? '';
    const texT401 = downloads.find((d) => d.filename.endsWith('.tex'))?.text ?? '';
    expect(mdT401).toContain(PAPER_SHA256);
    expect(mdT401).toContain('ad-hoc check · not frozen campaign');
    expect(mdT401).toContain('FROZEN_UNPROVED');
    expect(mdT401).toContain('discharged');
    expect(texT401).toContain(PAPER_SHA256);
    expect(texT401).toContain('ad-hoc check · not frozen campaign');
    expect(texT401).toContain(escapeLatexText('FROZEN_UNPROVED'));
    expect(texT401).toContain('discharged');
  });

  it('E2E-T4-02: Quick Workbench .tex upload -> Auto-Check exploratory .md -> Review & Lock -> Certified .tex export with escaped chars', async () => {
    let activeGraph: unknown = { paper: null, nodes: [], edges: [], truncated: false };
    let reviewed = false;
    const texDraftContracts = [
      {
        symbol: 'x',
        inferred: {
          name: 'x',
          category: 'scalar',
          domain: 'real',
          shape: [],
          constraints: [],
          inference_confidence: 0.72,
        },
        latest_review: null,
        context_hint: null,
        w3c_intent: null,
      },
    ];
    const texReviewedContracts = [
      {
        ...texDraftContracts[0],
        latest_review: {
          decision: 'accepted',
          reviewed_contract: { name: 'x', category: 'scalar', domain: 'positive', shape: [], constraints: ['x > 0'] },
        },
      },
    ];

    installFetchRouter((call) => {
      if (call.pathname === '/api/imports/tex' && call.method === 'POST') {
        activeGraph = TEX_GRAPH_SNAPSHOT_FIXTURE;
        return Response.json(TEX_IMPORT_RESPONSE_FIXTURE);
      }
      if (call.pathname === '/api/graph') return Response.json(activeGraph);
      if (call.pathname.startsWith('/api/contract-reviews/batch') && call.method === 'GET') {
        return Response.json({ items: reviewed ? texReviewedContracts : texDraftContracts });
      }
      if (call.pathname === '/api/contract-reviews/batch' && call.method === 'POST') {
        reviewed = true;
        return Response.json({ ok: true });
      }
      if (call.pathname === '/api/checks/symbolic' && call.method === 'POST') {
        const body = JSON.parse(call.bodyText ?? '{}') as { allow_auto_inferred?: boolean };
        return Response.json(body.allow_auto_inferred ? AUTO_INFERRED_VERDICT_FIXTURE : SYMBOLIC_CHAIN_VERDICT_FIXTURE);
      }
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      if (call.pathname.startsWith('/api/research/lineage')) return Response.json({ items: [], total: 0 });
      if (call.pathname.startsWith('/api/research/compatibility')) return Response.json({ items: [], total: 0 });
      return Response.json({ items: [] });
    });

    const { container } = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    const importStrip = container.querySelector('#paper-import') as HTMLElement;
    fireEvent.click(within(importStrip).getByRole('button', { name: '.tex / LaTeX' }));
    fireEvent.change(within(importStrip).getByLabelText('Paste LaTeX source'), {
      target: { value: '\\begin{equation} \\sqrt{x^2} = x \\end{equation}' },
    });
    fireEvent.change(within(importStrip).getByLabelText('Optional document title'), {
      target: { value: 'Sqrt_Identities 100% $Cost & #1 {Draft}' },
    });
    fireEvent.click(within(importStrip).getByRole('button', { name: 'Import paper' }));
    await waitFor(() => expect(container.querySelector('#formula-inspector')?.textContent).toContain(TEX_PAPER_ID));

    fireEvent.click(screen.getByRole('button', { name: 'Auto-Check (Context-Inferred)' }));
    fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));
    await screen.findByText(/AUTO-INFERRED CONTEXT · UNREVIEWED/i);
    await screen.findByText('supported');
    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));

    fireEvent.click(screen.getByRole('button', { name: /Review & Lock in Batch Review/i }));
    await screen.findByRole('button', { name: 'Positive scalars' });
    fireEvent.click(screen.getByRole('button', { name: 'Positive scalars' }));
    fireEvent.change(screen.getByPlaceholderText(/Verified against Section 3\.2/i), {
      target: { value: 'Domain x > 0 from Sec 1' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Approve 1 reviewed contracts/i }));
    await screen.findAllByText(/· Reviewed$/);

    fireEvent.click(screen.getByRole('button', { name: 'Certified (Reviewed)' }));
    fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));
    await screen.findByText(/HUMAN-CERTIFIED/i);
    fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(2);
    const autoMd = downloads[0]?.text ?? '';
    const certifiedTex = downloads[1]?.text ?? '';

    expect(autoMd).toContain('auto_inferred_exploratory');
    expect(autoMd).not.toMatch(/\bVerified\b/);

    expect(certifiedTex).toContain(TEX_SHA256);
    expect(certifiedTex).toContain('Sqrt\\_Identities 100\\% \\$Cost \\& \\#1 \\{Draft\\}');
    expect(certifiedTex).toContain(escapeLatexText('human_certified'));
    expect(certifiedTex).toContain('ad-hoc check · not frozen campaign');
  });

  it('E2E-T4-03: Full 5-stage Campaign / Spec pipeline (/graph -> /spec -> /proposals -> /reports export)', async () => {
    installFetchRouter((call) => {
      if (call.pathname === '/api/graph') return Response.json(GRAPH_SNAPSHOT_FIXTURE);
      if (call.pathname === '/api/research/compatibility') return Response.json(COMPAT_MAPPINGS_RAW_FIXTURE);
      if (call.pathname === '/api/research/problems') {
        if (call.method === 'POST') return Response.json(PROBLEM_SPEC_FIXTURE);
        return Response.json({ items: [PROBLEM_SPEC_FIXTURE], total: 1 });
      }
      if (call.pathname === '/api/research/proposals') return Response.json({ items: [], total: 0 });
      if (call.pathname === '/api/research/candidates/compile') {
        return Response.json({
          candidate: CANDIDATE_HISTORY_RAW_FIXTURE.items[0].candidate,
          activity: CANDIDATE_HISTORY_RAW_FIXTURE.items[0].activity,
        });
      }
      if (call.pathname.endsWith('/verify')) {
        return Response.json({ check: CANDIDATE_HISTORY_RAW_FIXTURE.items[0].check });
      }
      if (call.pathname.endsWith('/admission')) {
        return Response.json({ decision: CANDIDATE_HISTORY_RAW_FIXTURE.items[0].admission });
      }
      if (call.pathname === '/api/research/candidates') return Response.json(CANDIDATE_HISTORY_RAW_FIXTURE);
      if (call.pathname.endsWith('/report') && call.pathname.includes('/activities/')) {
        return Response.json(REPLAY_REPORT_RAW_FIXTURE);
      }
      if (call.pathname.endsWith('/bundle')) return Response.json(REPLAY_BUNDLE_RAW_FIXTURE);
      if (call.pathname === '/api/research/evolution') {
        return Response.json({ items: [EVOLUTION_CAMPAIGN_RAW_FIXTURE], total: 1, limit: 50, offset: 0 });
      }
      if (call.pathname === `/api/research/evolution/${EVO_ID_1}/report`) {
        return Response.json(EVOLUTION_REPORT_RAW_FIXTURE);
      }
      if (call.pathname.startsWith('/api/research/lineage/coverage')) return Response.json({ indexed_papers: [] });
      if (call.pathname.startsWith('/api/research/lineage')) return Response.json({ items: [], total: 0 });
      if (call.pathname.startsWith('/api/contract-reviews/batch')) return Response.json({ items: [] });
      return Response.json({ items: [] });
    });

    resetWorkspaceUrl('/graph?mode=campaign&paper_id=1706.03762');
    const graphView = render(<ResearchWorkspace user={TEST_USER} stage="graph" />);
    expect(graphView.container.querySelector('.wb-shell')?.getAttribute('data-workbench-mode')).toBe('campaign');
    cleanup();

    resetWorkspaceUrl('/spec?paper_id=1706.03762');
    render(<ResearchWorkspace user={TEST_USER} stage="spec" />);
    fireEvent.click(screen.getByRole('button', { name: /Linear Attention CPU Pilot/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Continue to manifest' }));
    expect((screen.getByText('Advanced raw JSON manifest (13 sections)').closest('details') as HTMLDetailsElement).open).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Review and freeze' }));
    fireEvent.click(screen.getByRole('checkbox', { name: /I confirm these inputs should be frozen/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Freeze Spec' }));
    expect((await screen.findAllByText(/ProblemSpec frozen/i)).length).toBeGreaterThan(0);
    cleanup();

    resetWorkspaceUrl(`/proposals?paper_id=1706.03762&spec_id=${SPEC_ID_1}`);
    render(<ResearchStagePage user={TEST_USER} surface="proposals" />);
    expect(screen.queryByLabelText('Compiler replay report')).toBeNull();
    await waitFor(() => {
      expect(within(screen.getByLabelText('Reviewed compatible mapping')).getAllByRole('option').length).toBeGreaterThan(1);
    });
    fireEvent.change(screen.getByLabelText('Reviewed compatible mapping'), { target: { value: 'map_compat_1' } });
    await waitFor(() => {
      expect((screen.getByRole('button', { name: 'Compile hypothesis' }) as HTMLButtonElement).disabled).toBe(false);
    });
    fireEvent.click(screen.getByRole('button', { name: 'Compile hypothesis' }));
    expect(await screen.findByRole('link', { name: 'View in Reports' })).toBeTruthy();
    cleanup();

    resetWorkspaceUrl(`/reports?paper_id=1706.03762&spec_id=${SPEC_ID_1}&candidate_id=${CANDIDATE_ID_1}`);
    render(<ResearchStagePage user={TEST_USER} surface="reports" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open replay report' }));
    await screen.findByText(HEX_A);

    const replaySection = screen.getByLabelText('Compiler replay report');
    fireEvent.click(within(replaySection).getByRole('button', { name: 'Export .md' }));
    fireEvent.click(within(replaySection).getByRole('button', { name: 'Export .tex' }));
    fireEvent.click(within(replaySection).getByRole('button', { name: 'Download replay bundle JSON' }));
    await screen.findByText(/Bundle downloaded\./i);

    const downloads = await getCapturedDownloads();
    expect(downloads).toHaveLength(3);
    expect(downloads.some((d) => d.filename.endsWith('.md') && d.text.includes(HEX_B))).toBe(true);
    expect(downloads.some((d) => d.filename.endsWith('.tex') && d.text.includes(escapeLatexText('synthetic_operator_only_no_product_claim')))).toBe(true);
    expect(downloads.some((d) => d.filename.endsWith('-replay-bundle.json'))).toBe(true);
  });
});
