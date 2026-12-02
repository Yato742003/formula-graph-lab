// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  buildCampaignSpecReport,
  buildEvolutionCampaignReport,
  buildQuickWorkbenchReport,
  downloadTextReport,
  escapeLatexText,
} from '../lib/report-export';

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('escapeLatexText', () => {
  it('escapes special LaTeX characters in prose, IDs, and hashes', () => {
    const escaped = escapeLatexText('a_b % # $ & {x} \\ ^ ~ < > |');
    expect(escaped).toBe(
      'a\\_b \\% \\# \\$ \\& \\{x\\} \\textbackslash{} \\textasciicircum{} \\textasciitilde{} \\textless{} \\textgreater{} \\textbar{}',
    );
  });
});

describe('buildQuickWorkbenchReport', () => {
  it('builds a pre-check draft report preserving provenance, symbols, and unescaped math', () => {
    const out = buildQuickWorkbenchReport({
      equationId: 'eq_att_1',
      paperProvenance: {
        paperId: '1706.03762',
        version: '7',
        title: 'Attention & Scaling 100% _Draft',
        sourceUrl: 'https://arxiv.org/html/1706.03762v7#S3.E1',
        sourceSha256: 'deadbeef_1234',
        equationLabel: 'Eq. (1)',
        equationLatex: '$$\\mathrm{Attention}(Q, K, V) = \\mathrm{softmax}\\left(\\frac{Q K^\\top}{\\sqrt{d_k}}\\right) V$$',
        anchor: 'S3.E1',
        section: 'Section 3.2_Scaled',
        canonicalHash: 'canon_hash_#1',
      },
      contracts: [
        {
          symbol: 'Q',
          category: 'matrix',
          domain: 'real',
          shape: 'n, d_k',
          constraints: ['rank(Q) <= d_k'],
          approved: true,
        },
        {
          symbol: 'd_k',
          category: 'scalar',
          domain: 'positive',
          shape: '',
          constraints: ['d_k > 0'],
          approved: false,
          confidence: 0.72,
        },
      ],
      mode: 'single',
      track: 'certified',
      proposedFormula: '$\\frac{1}{\\sqrt{d_k}} Q K^\\top$',
      result: null,
      exportedAt: '2026-12-01T14:30:00Z',
    });

    expect(out.filenameBase).toBe('fgl-quick-1706.03762-v7-eq_att_1');
    expect(out.markdown).toContain('ad-hoc check · not frozen campaign');
    expect(out.markdown).toContain('ad_hoc_check_not_frozen_campaign');
    expect(out.markdown).toContain('PRE-CHECK DRAFT · NOT VERIFIED');
    expect(out.markdown).toContain('deadbeef_1234');
    expect(out.markdown).toContain('canon_hash_#1');
    expect(out.markdown).toContain('| `Q` | matrix | real | n, d_k |');
    expect(out.markdown).toContain('Draft (0.72)');
    expect(out.markdown).not.toMatch(/:\s*Verified\b/);
    expect(out.markdown).not.toMatch(/\bPROVED\b/);

    expect(out.latex).toContain('Attention \\& Scaling 100\\% \\_Draft');
    expect(out.latex).toContain('\\texttt{deadbeef\\_1234}');
    expect(out.latex).toContain('\\texttt{canon\\_hash\\_\\#1}');
    expect(out.latex).toContain(
      '\\begin{equation}\n\\mathrm{Attention}(Q, K, V) = \\mathrm{softmax}\\left(\\frac{Q K^\\top}{\\sqrt{d_k}}\\right) V\n\\end{equation}',
    );
    expect(out.latex).toContain('\\[\n\\frac{1}{\\sqrt{d_k}} Q K^\\top\n\\]');
    expect(out.latex).not.toContain('$$');
  });

  it('builds a post-check certified chain report with FROZEN_UNPROVED Lean 4 audit and conditional obligations', () => {
    const out = buildQuickWorkbenchReport({
      equationId: 'eq-chain_2',
      mode: 'chain',
      track: 'certified',
      chainSteps: ['x + (a + b) - b', 'x + a'],
      result: {
        outcome: 'supported',
        scope: 'ad_hoc_check_not_frozen_campaign',
        epistemic_track: 'human_certified',
        duration_ms: 412,
        contract_review_hash: 'rev_hash_abc',
        request_hash: 'req_hash_def',
        job_id: 'job_999',
        replayed: true,
        source_formula: '\\sqrt{x^2} + (a + b) - b',
        domain_status: 'conditional',
        domain_obligations: [
          {
            obligation_id: 'ob_1',
            predicate: 'non_negative',
            expression: 'x^2',
            location: 'root.sqrt',
            status: 'discharged',
            discharged_by: ['sympy_discharge_1234'],
          },
          {
            obligation_id: 'ob_2',
            predicate: 'positive',
            expression: 'd_k',
            location: 'denom.sqrt',
            status: 'conditional',
            conditions: ['d_k > 0'],
          },
          {
            obligation_id: 'ob_3',
            predicate: 'invertible',
            expression: 'M',
            location: 'inverse',
            status: 'unresolved',
          },
        ],
        steps: [
          {
            step_index: 1,
            from_formula: '\\sqrt{x^2} + (a + b) - b',
            to_formula: 'x + (a + b) - b',
            outcome: 'supported',
            domain_status: 'discharged',
            duration_ms: 210,
            witness: { note: 'x > 0' },
          },
          {
            step_index: 2,
            from_formula: 'x + (a + b) - b',
            to_formula: 'x + a',
            outcome: 'supported',
            domain_status: 'conditional',
            duration_ms: 202,
          },
        ],
        lean_export: {
          status: 'audited_draft',
          theorem_name: 'fgl_chain_abcd1234',
          lean_code: 'theorem fgl_chain_abcd1234 : True := by\n  -- \\end{verbatim}\n  sorry\n',
          audit: {
            declaration_fidelity: 'PASS',
            draft_allowlist: 'PASS',
            proof_status: 'FROZEN_UNPROVED',
            kernel_checked: false,
            sorry_count: 1,
            binder_table: [
              { name: 'h_x_pos', type_expr: '0 < x', bin: 'SOURCE', citation: 'review:r1:x_pos' },
            ],
            bin_counts: { SOURCE: 1 },
            failure_reasons: [],
          },
        },
      },
      exportedAt: '2026-12-01T14:31:00Z',
    });

    expect(out.markdown).toContain('ad-hoc check · not frozen campaign');
    expect(out.markdown).toContain('**contract_review_hash**: `rev_hash_abc`');
    expect(out.markdown).toContain('**request_hash**: `req_hash_def`');
    expect(out.markdown).toContain('**job_id**: `job_999`');
    expect(out.markdown).toContain('**replayed**: `true`');
    expect(out.markdown).toContain('`discharged`');
    expect(out.markdown).toContain('`conditional`');
    expect(out.markdown).toContain('`unresolved`');
    expect(out.markdown).toContain('`FROZEN_UNPROVED`');
    expect(out.markdown).not.toContain('Verified');
    expect(out.markdown).not.toMatch(/\bPROVED\b/);

    expect(out.latex).toContain('\\begin{align*}');
    expect(out.latex).toContain('\\sqrt{x^2} + (a + b) - b \\implies x + (a + b) - b');
    expect(out.latex).toContain('\\texttt{FROZEN\\_UNPROVED}');
    expect(out.latex).toContain('\\texttt{0 \\textless{} x}');
    expect(out.latex).toContain('\\begin{verbatim}');
    expect(out.latex).toContain('-- \\end {verbatim}');
    expect(out.latex).not.toContain('Verified');
    expect(out.latex).not.toMatch(/\bPROVED\b/);
  });

  it('stamps AUTO-INFERRED CONTEXT · UNREVIEWED · EXPLORATORY ONLY for exploratory checks', () => {
    const out = buildQuickWorkbenchReport({
      equationId: 'eq-auto',
      mode: 'single',
      track: 'auto_inferred',
      proposedFormula: 'y = x',
      result: {
        outcome: 'supported',
        scope: 'ad_hoc_check_not_frozen_campaign',
        epistemic_track: 'auto_inferred_exploratory',
        persisted: false,
        inferred_assumptions: [
          {
            symbol: 'x',
            category: 'scalar',
            domain: 'positive',
            source: 'lacast_prose_context',
            evidence_span: 'for x > 0 in Sec. 2',
          },
        ],
      },
      exportedAt: '2026-12-01T14:32:00Z',
    });

    expect(out.markdown).toContain('AUTO-INFERRED CONTEXT · UNREVIEWED · EXPLORATORY ONLY');
    expect(out.markdown).toContain('persisted: false');
    expect(out.markdown).toContain('lacast_prose_context');
    expect(out.markdown).not.toContain('Verified');
    expect(out.markdown).not.toMatch(/\bPROVED\b/);

    expect(out.latex).toContain('AUTO-INFERRED CONTEXT');
    expect(out.latex).toContain('\\texttt{lacast\\_prose\\_context}');
    expect(out.latex).not.toContain('Verified');
  });

  it('keeps multi-delimiter math balanced, escapes % and newlines in align*, and dynamically widens Markdown code fences', () => {
    const out = buildQuickWorkbenchReport({
      equationId: 'eq-multi-delim',
      paperProvenance: {
        paperId: '1706.03762',
        version: '7',
        equationLatex: '$a$ + $b$',
      },
      mode: 'single',
      track: 'certified',
      proposedFormula: '\\[a\\] + \\[b\\]',
      result: null,
      exportedAt: '2026-12-01T15:00:00Z',
    });

    expect(out.latex).not.toMatch(/(?<!\$)a\$ \+ \$b(?!\$)/);
    expect(out.latex).not.toContain('a\\] + \\[b');
    expect(out.latex).toContain('$a$ + $b$');
    expect(out.latex).not.toContain('\\begin{equation}\n$a$');
    expect(out.latex).not.toContain('\\[\n\\[a\\]');

    const displayMulti = buildQuickWorkbenchReport({
      equationId: 'eq-display-multi',
      paperProvenance: {
        paperId: '1706.03762',
        version: '7',
        equationLatex: '$$a$$ + $$b$$',
      },
      mode: 'single',
      track: 'certified',
      proposedFormula: '\\(x + y\\)',
      result: null,
      exportedAt: '2026-12-01T15:00:00Z',
    });

    expect(displayMulti.latex).not.toContain('a$$ + $$b');
    expect(displayMulti.latex).toContain('$a$ + $b$');
    expect(displayMulti.latex).toContain('\\[\nx + y\n\\]');

    const chainAndFence = buildQuickWorkbenchReport({
      equationId: 'eq-percent-fence',
      mode: 'chain',
      track: 'certified',
      chainSteps: ['x + y % trailing comment\nz', '$a$ + $b$'],
      result: null,
      exportedAt: '2026-12-01T15:00:00Z',
    });

    expect(chainAndFence.latex).toContain('x + y \\% trailing comment z \\\\');
    expect(chainAndFence.latex).toContain('\\text{$a$ + $b$}');

    const postCheck = buildQuickWorkbenchReport({
      equationId: 'eq-fence-and-steps',
      mode: 'chain',
      track: 'certified',
      result: {
        outcome: 'supported',
        scope: 'ad_hoc_check_not_frozen_campaign',
        epistemic_track: 'human_certified',
        steps: [
          {
            step_index: 1,
            from_formula: '$a$ + $b$',
            to_formula: 'y % step comment\n+ 1',
            outcome: 'supported',
            duration_ms: 15,
            witness: { note: 'has ``` embedded fence' },
            counterexample: { note: 'also ```` four ticks' },
          },
        ],
        witness: { outer: '```json\nfake\n```' },
        counterexample: { outer: '```counter```' },
        lean_export: {
          status: 'audited_draft',
          theorem_name: 'fgl_fence_test',
          lean_code: '/--\n```lean\nfake\n```\n-/\ntheorem fgl_fence_test : True := by\n  sorry',
          audit: {
            declaration_fidelity: 'PASS',
            draft_allowlist: 'PASS',
            proof_status: 'FROZEN_UNPROVED',
            kernel_checked: false,
            sorry_count: 1,
            binder_table: [],
            bin_counts: {},
            failure_reasons: [],
          },
        },
      },
      exportedAt: '2026-12-01T15:00:00Z',
    });

    expect(postCheck.latex).toContain('\\text{$a$ + $b$} \\implies y \\% step comment + 1');
    expect(postCheck.markdown).toContain('````json\n{\n  "note": "has ``` embedded fence"\n}\n````');
    expect(postCheck.markdown).toContain('`````json\n{\n  "note": "also ```` four ticks"\n}\n`````');
    expect(postCheck.markdown).toContain('````json\n{\n  "outer": "```json\\nfake\\n```"\n}\n````');
    expect(postCheck.markdown).toContain('````json\n{\n  "outer": "```counter```"\n}\n````');
    expect(postCheck.markdown).toContain('````lean\n/--\n```lean\nfake\n```\n-/\ntheorem fgl_fence_test : True := by\n  sorry\n````');
  });

  it('downgrades PROVED Lean proof_status when kernel_checked is false or sorry_count > 0', () => {
    const unverifiedKernel = buildQuickWorkbenchReport({
      equationId: 'eq-proved-guard-1',
      mode: 'single',
      track: 'certified',
      proposedFormula: 'x = x',
      result: {
        outcome: 'supported',
        scope: 'ad_hoc_check_not_frozen_campaign',
        epistemic_track: 'human_certified',
        lean_export: {
          status: 'audited_draft',
          theorem_name: 'fgl_guard_1',
          audit: {
            declaration_fidelity: 'PASS',
            draft_allowlist: 'PASS',
            proof_status: 'PROVED',
            kernel_checked: false,
            sorry_count: 0,
            binder_table: [],
            bin_counts: {},
            failure_reasons: [],
          },
        },
      },
      exportedAt: '2026-12-01T15:00:00Z',
    });

    expect(unverifiedKernel.markdown).toContain(
      'UNVERIFIED_AUDIT_MISMATCH (reported PROVED without kernel_checked & 0 sorry)',
    );
    expect(unverifiedKernel.latex).toContain(
      '\\texttt{UNVERIFIED\\_AUDIT\\_MISMATCH (reported PROVED without kernel\\_checked \\& 0 sorry)}',
    );

    const sorryLeak = buildQuickWorkbenchReport({
      equationId: 'eq-proved-guard-2',
      mode: 'single',
      track: 'certified',
      proposedFormula: 'x = x',
      result: {
        outcome: 'supported',
        scope: 'ad_hoc_check_not_frozen_campaign',
        epistemic_track: 'human_certified',
        lean_export: {
          status: 'audited_draft',
          theorem_name: 'fgl_guard_2',
          audit: {
            declaration_fidelity: 'PASS',
            draft_allowlist: 'PASS',
            proof_status: 'PROVED',
            kernel_checked: true,
            sorry_count: 1,
            binder_table: [],
            bin_counts: {},
            failure_reasons: [],
          },
        },
      },
      exportedAt: '2026-12-01T15:00:00Z',
    });

    expect(sorryLeak.markdown).toContain(
      'UNVERIFIED_AUDIT_MISMATCH (reported PROVED without kernel_checked & 0 sorry)',
    );
    expect(sorryLeak.latex).toContain(
      '\\texttt{UNVERIFIED\\_AUDIT\\_MISMATCH (reported PROVED without kernel\\_checked \\& 0 sorry)}',
    );
  });
});

describe('buildCampaignSpecReport', () => {
  it('preserves hashes, obligations, policy decisions, research cases, and synthetic claim scope', () => {
    const out = buildCampaignSpecReport({
      candidateId: 'cand_' + '1'.repeat(32),
      activityId: 'act_' + '2'.repeat(32),
      specId: 'spec_attention_01',
      specTask: 'Compare positive feature map approximations (100% synthetic)',
      specVersion: 2,
      createdAt: '2026-12-01T10:00:00Z',
      operator: 'mix_positive_feature_maps',
      operatorVersion: '1',
      semantics: 'hypothesis_changing',
      compatibilityMappingId: 'map_reviewed_1',
      parents: ['eq-a'],
      sourceProposalId: 'prop_01',
      obligations: [
        { name: 'positivity_of_phi', status: 'discharged' },
        { name: 'bounded_norm', status: 'conditional' },
        { name: 'spectral_gap', status: 'unresolved' },
      ],
      reportHash: 'a'.repeat(64),
      bundleHash: 'b'.repeat(64),
      proposalReviewStatus: 'accepted_for_compilation',
      sourceRefs: [
        {
          equationId: 'eq-a',
          paperId: '1706.03762',
          version: 7,
          anchor: 'S3.E1',
          url: 'https://arxiv.org/html/1706.03762v7#S3.E1',
        },
      ],
      checks: [
        {
          checkId: 'chk_' + 'c'.repeat(32),
          checkerVersion: 'candidate-static.v4',
          claim: 'Convex mixture stays positive on domain',
          scope: 'feature_kernel_identity',
          replayStatus: 'replayed',
          outcome: 'supported',
          typeStatus: 'well_typed',
          domainStatus: 'conditional',
          numericalStatus: 'passed_suite',
          empiricalStatus: 'supported_on_protocol',
        },
      ],
      policyDecisions: [
        {
          decisionId: 'pol_' + 'd'.repeat(32),
          action: 'can_run_numerical',
          outcome: 'allowed',
          reasons: ['scoped_check_passed'],
          replayStatus: 'replayed',
        },
      ],
      researchCases: [
        {
          resultId: 'exp_' + 'e'.repeat(32),
          bindingId: 'bind_' + 'f'.repeat(32),
          evaluationRole: 'search',
          outcome: 'supported_on_protocol',
          holdoutMean: null,
          holdoutCi95Low: null,
          holdoutCi95High: null,
          claimScope: 'synthetic_operator_only_no_product_claim',
          performanceClaim: false,
          replayStatus: 'replayed',
        },
      ],
      empiricalExperiment: 'supported_on_protocol',
      limitations: ['Synthetic CPU protocol only', 'No product claim', 'Bounded domain'],
      exportedAt: '2026-12-01T14:33:00Z',
    });

    expect(out.filenameBase).toContain('fgl-campaign-cand_');
    expect(out.markdown).toContain('a'.repeat(64));
    expect(out.markdown).toContain('b'.repeat(64));
    expect(out.markdown).toContain('synthetic_operator_only_no_product_claim');
    expect(out.markdown).toContain('| bounded_norm | `conditional` |');
    expect(out.markdown).toContain('| spectral_gap | `unresolved` |');
    expect(out.markdown).not.toContain('Verified');

    expect(out.latex).toContain('\\texttt{synthetic\\_operator\\_only\\_no\\_product\\_claim}');
    expect(out.latex).toContain('\\texttt{map\\_reviewed\\_1}');
    expect(out.latex).toContain('\\texttt{conditional}');
    expect(out.latex).toContain('\\texttt{unresolved}');
  });
});

describe('buildEvolutionCampaignReport', () => {
  it('renders full server evolution report and honest summary fallback', () => {
    const full = buildEvolutionCampaignReport({
      evolutionId: 'evo_' + 'a'.repeat(32),
      specId: 'spec_one',
      specHash: '1'.repeat(64),
      reportHash: '2'.repeat(64),
      status: 'finalists_frozen',
      searchStopReason: 'candidate_budget_exhausted',
      stopReason: 'none',
      generation: 2,
      comparedCount: 1,
      paretoIds: ['cand_1'],
      finalistIds: ['cand_1'],
      winnerIds: [],
      searchComputeCost: 12.5,
      confirmationComputeCost: 0,
      computeUnit: 'cpu_seconds',
      comparedCandidates: [
        {
          evaluationId: 'eval_1',
          candidateId: 'cand_1',
          candidateHash: '3'.repeat(64),
          operator: 'mix_positive_feature_maps',
          semanticsClass: 'hypothesis_changing',
          outcome: 'eligible',
          failureReason: null,
          dataRole: 'search',
          metrics: [{ name: 'l2_err', value: 0.01, unit: 'rmse', direction: 'minimize' }],
        },
      ],
      confirmationEvaluations: [],
      reportSource: 'server_evolution_report',
      claimScope: 'synthetic_operator_only_no_product_claim',
      exportedAt: '2026-12-01T14:34:00Z',
    });

    expect(full.markdown).toContain('2'.repeat(64));
    expect(full.markdown).toContain('server_evolution_report');
    expect(full.markdown).toContain('synthetic_operator_only_no_product_claim');
    expect(full.latex).toContain('\\texttt{server\\_evolution\\_report}');
    expect(full.latex).toContain('\\texttt{synthetic\\_operator\\_only\\_no\\_product\\_claim}');

    const fallback = buildEvolutionCampaignReport({
      evolutionId: 'evo_' + 'b'.repeat(32),
      specId: 'spec_two',
      status: 'active',
      searchStopReason: 'none',
      stopReason: 'none',
      generation: 1,
      comparedCount: 2,
      paretoIds: ['cand_a'],
      finalistIds: [],
      winnerIds: [],
      reportSource: 'summary_fallback_report_unavailable',
      claimScope: 'synthetic_operator_only_no_product_claim',
      exportedAt: '2026-12-01T14:35:00Z',
    });

    expect(fallback.markdown).toContain('summary_fallback_report_unavailable');
    expect(fallback.markdown).toContain('synthetic_operator_only_no_product_claim');
    expect(fallback.markdown).toContain('unavailable');
    expect(fallback.latex).toContain('summary\\_fallback\\_report\\_unavailable');
    expect(fallback.latex).toContain('synthetic\\_operator\\_only\\_no\\_product\\_claim');

    const fallbackWithCounts = buildEvolutionCampaignReport({
      evolutionId: 'evo_' + 'c'.repeat(32),
      specId: 'spec_three',
      status: 'finalists_frozen',
      searchStopReason: 'candidate_budget_exhausted',
      stopReason: 'confirmation_completed',
      generation: 3,
      comparedCount: 5,
      paretoIds: ['cand_a', 'cand_b'],
      finalistIds: [],
      winnerIds: [],
      finalistCount: 2,
      winnerCount: 1,
      reportSource: 'summary_fallback_report_unavailable',
      claimScope: 'synthetic_operator_only_no_product_claim',
      exportedAt: '2026-12-01T14:36:00Z',
    });

    expect(fallbackWithCounts.markdown).toContain(
      '- **finalistIds**: unavailable in summary fallback (2 finalists recorded in campaign summary)',
    );
    expect(fallbackWithCounts.markdown).toContain(
      '- **winnerIds**: unavailable in summary fallback (1 winners recorded in campaign summary)',
    );
    expect(fallbackWithCounts.markdown).not.toContain('**finalistIds**: none');
    expect(fallbackWithCounts.markdown).not.toContain('**winnerIds**: none');
    expect(fallbackWithCounts.latex).toContain(
      '\\textbf{finalistIds:} unavailable in summary fallback (2 finalists recorded in campaign summary)',
    );
    expect(fallbackWithCounts.latex).toContain(
      '\\textbf{winnerIds:} unavailable in summary fallback (1 winners recorded in campaign summary)',
    );
  });
});

describe('downloadTextReport', () => {
  it('triggers CSP-safe Blob download and schedules URL revocation', () => {
    vi.useFakeTimers();
    const createObjectURL = vi.fn(() => 'blob:report-test-url');
    const revokeObjectURL = vi.fn();
    const origCreate = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
    const origRevoke = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    try {
      downloadTextReport('sample.md', '# Hello', 'text/markdown;charset=utf-8');
      expect(createObjectURL).toHaveBeenCalledOnce();
      expect(clickSpy).toHaveBeenCalledOnce();
      const anchor = clickSpy.mock.contexts[0] as HTMLAnchorElement;
      expect(anchor.download).toBe('sample.md');
      expect(anchor.href).toBe('blob:report-test-url');
      expect(revokeObjectURL).not.toHaveBeenCalled();
      vi.advanceTimersByTime(1000);
      expect(revokeObjectURL).toHaveBeenCalledWith('blob:report-test-url');
    } finally {
      if (origCreate) Object.defineProperty(URL, 'createObjectURL', origCreate);
      if (origRevoke) Object.defineProperty(URL, 'revokeObjectURL', origRevoke);
    }
  });
});
