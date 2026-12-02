import { existsSync, readdirSync, readFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  buildCampaignSpecReport,
  buildQuickWorkbenchReport,
  escapeLatexText,
} from '@/lib/report-export';
import {
  CANDIDATE_ID_1,
  ACTIVITY_ID_1,
  CHECK_ID_1,
  EXP_ID_1,
  BIND_ID_1,
  HEX_A,
  HEX_B,
  HEX_C,
  NUM_ID_1,
  POLICY_ID_1,
  SPEC_ID_1,
} from './harness';

const mocks = vi.hoisted(() => ({
  headers: vi.fn(async () => new Headers()),
  env: {
    APP_ENV: 'production',
    FGL_TRUST_SITES_IDENTITY: 'false',
    GRAPH_API_URL: '',
    GRAPH_API_SERVICE_TOKEN: '',
  },
}));

vi.mock('next/headers', () => ({ headers: mocks.headers }));
vi.mock('cloudflare:workers', () => ({ env: mocks.env }));

import { GET as getGraphRoute } from '@/app/api/graph/route';
import { POST as postSymbolicCheckRoute } from '@/app/api/checks/symbolic/route';
import { proxy } from '@/proxy';

const ROOT = process.cwd();

function readWorkspaceFile(relativePath: string): string {
  return readFileSync(resolve(ROOT, relativePath), 'utf8');
}

// Private research is intentionally untracked: a clean checkout has neither directory.
// If any local archive is present, its complete file set and bytes must match the manifest.
function assertProtectedResearch(root: string, expected: Record<string, string>): boolean {
  const directories = ['reports/entropy-attention', 'reports/llm-2026-combination'];
  if (directories.every(dir => !existsSync(resolve(root, dir)))) return false;
  const actual: Record<string, string> = {};
  for (const dir of directories) {
    expect(existsSync(resolve(root, dir)), `Missing protected archive: ${dir}`).toBe(true);
    for (const file of readdirSync(resolve(root, dir))) {
      actual[`${dir}/${file}`] = createHash('sha256').update(readFileSync(resolve(root, dir, file))).digest('hex');
    }
  }
  expect(actual).toEqual(expected);
  return true;
}
const protectedHashes: Record<string, string> = JSON.parse(readWorkspaceFile('tests/fixtures/protected-research-hashes.json'));

function linearize(value: number): number {
  return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
}

function luminance(rgb: [number, number, number]): number {
  return rgb.map(linearize).reduce((sum, ch, idx) => sum + ch * [0.2126, 0.7152, 0.0722][idx], 0);
}

function oklchToRgb(lInput: number, chroma: number, hue: number): [number, number, number] {
  const angle = (hue * Math.PI) / 180;
  const a = chroma * Math.cos(angle);
  const b = chroma * Math.sin(angle);
  const l = (lInput + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (lInput - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (lInput - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ].map((ch) => {
    const bounded = Math.max(0, Math.min(1, ch));
    return bounded <= 0.0031308 ? 12.92 * bounded : 1.055 * bounded ** (1 / 2.4) - 0.055;
  }) as [number, number, number];
}

function contrastRatio(fg: [number, number, number], bg: [number, number, number]): number {
  const [hi, lo] = [luminance(fg), luminance(bg)].sort((a, b) => b - a);
  return (hi + 0.05) / (lo + 0.05);
}

afterEach(() => {
  mocks.env.APP_ENV = 'production';
  mocks.env.FGL_TRUST_SITES_IDENTITY = 'false';
  mocks.headers.mockImplementation(async () => new Headers());
  vi.clearAllMocks();
});

describe('F3 (Pure Export Epistemic & Escaping) + F4 (Security, CSP, Contrast, Responsive CSS & Protected Reports)', () => {
  it('E2E-T1-F4-03: WCAG AA contrast tokens (UI-05) and >= 44px narrow/coarse touch targets (UI-06) hold across CSS & components', () => {
    const css = readWorkspaceFile('app/globals.css');
    const root = css.match(/:root\s*\{([^}]*)\}/)?.[1] ?? '';
    const fgNums = root
      .match(/--muted-foreground:\s*oklch\(([^)]+)\)/)?.[1]
      .trim()
      .split(/\s+/)
      .map(Number);
    expect(fgNums).toHaveLength(3);
    const muted = oklchToRgb(fgNums![0]!, fgNums![1]!, fgNums![2]!);
    expect(contrastRatio(muted, [1, 1, 1])).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(muted, [247 / 255, 248 / 255, 252 / 255])).toBeGreaterThanOrEqual(4.5);

    const opsSource = readWorkspaceFile('components/ops-dashboard.tsx');
    expect(opsSource).not.toContain('#d97706');
    expect(opsSource).not.toContain('#059669');
    expect(opsSource).not.toContain('oklch(72% 0.13 75)');

    const workspaceSource = readWorkspaceFile('app/research-workspace.tsx');
    expect(workspaceSource).not.toContain('text-emerald-500');

    expect(css).toMatch(/@media\s*\(max-width:\s*1024px\)\s*,\s*\(pointer:\s*coarse\)/);
    expect(css).toContain('min-height: 44px');
  });

  it('E2E-T1-F4-05: proxy.ts enforces non-bypassable security headers & strict CSP directives, and /api/graph returns 401 anonymously', async () => {
    const res = proxy(
      new Request('https://fgl.example.com/graph', {
        headers: {
          'x-nonce': 'attacker',
          'content-security-policy': "script-src 'unsafe-inline'",
        },
      }),
    );

    expect(res.headers.get('x-content-type-options')).toBe('nosniff');
    expect(res.headers.get('referrer-policy')).toBe('no-referrer');
    expect(res.headers.get('permissions-policy')).toBe('camera=(), microphone=(), geolocation=()');
    expect(res.headers.get('cache-control')).toBe('no-store');
    expect(res.headers.get('x-frame-options')).toBe('DENY');
    expect(res.headers.get('strict-transport-security')).toBe('max-age=31536000');

    const proxySource = readWorkspaceFile('proxy.ts');
    expect(proxySource).toContain("script-src 'self' 'nonce-${nonce}' 'strict-dynamic' 'wasm-unsafe-eval'");
    expect(proxySource).toContain("script-src-attr 'none'");
    expect(proxySource).toContain("object-src 'none'");
    expect(proxySource).toContain("base-uri 'none'");
    expect(proxySource).toContain("frame-ancestors 'none'");
    expect(proxySource).not.toMatch(/script-src[^,\n;]*'unsafe-inline'/);
    expect(proxySource).not.toMatch(/script-src[^,\n;]*'unsafe-eval'/);

    const apiRes = await getGraphRoute(new Request('https://fgl.example.com/api/graph'));
    expect(apiRes.status).toBe(401);
    expect(await apiRes.json()).toEqual({ code: 'AUTH_REQUIRED' });
  });

  it('E2E-T1-F4-06: validates private local archives when present; clean checkouts contain neither', () => {
    const present = assertProtectedResearch(ROOT, protectedHashes);
    expect(present).toBe(existsSync(resolve(ROOT, 'reports/entropy-attention')));
  });

  it('the protected-archive guard detects partial, modified and extra files without private CI data', () => {
    const root = mkdtempSync(resolve(tmpdir(), 'fgl-protected-guard-'));
    try {
      const expected: Record<string, string> = {};
      expect(assertProtectedResearch(root, expected)).toBe(false);
      for (const dir of ['reports/entropy-attention', 'reports/llm-2026-combination']) {
        mkdirSync(resolve(root, dir), {recursive: true});
        writeFileSync(resolve(root, dir, 'fixture.txt'), 'fixture');
        expected[`${dir}/fixture.txt`] = createHash('sha256').update('fixture').digest('hex');
      }
      expect(assertProtectedResearch(root, expected)).toBe(true);
      const file = resolve(root, 'reports/entropy-attention/fixture.txt');
      writeFileSync(file, 'changed');
      expect(() => assertProtectedResearch(root, expected)).toThrow();
      writeFileSync(file, 'fixture');
      writeFileSync(resolve(root, 'reports/entropy-attention/extra.txt'), 'extra');
      expect(() => assertProtectedResearch(root, expected)).toThrow();
      rmSync(resolve(root, 'reports/entropy-attention/extra.txt'));
      rmSync(file);
      expect(() => assertProtectedResearch(root, expected)).toThrow();
    } finally {
      // Only the unique test-created directory inside the OS temp directory is removed.
      expect(root.startsWith(resolve(tmpdir(), 'fgl-protected-guard-'))).toBe(true);
      rmSync(root, {recursive: true, force: true});
    }
  });

  it('E2E-T2-F1-05 (API boundary): POST /api/checks/symbolic rejects allow_auto_inferred && include_lean_export with 400', async () => {
    mocks.env.FGL_TRUST_SITES_IDENTITY = 'true';
    mocks.headers.mockImplementation(
      async () =>
        new Headers({
          'oai-authenticated-user-id': 'ada',
          'oai-authenticated-user-email': 'ada@sites.test',
        }),
    );
    const res = await postSymbolicCheckRoute(
      new Request('http://localhost/api/checks/symbolic', {
        method: 'POST',
        headers: {
          'content-type': 'application/json',
          'idempotency-key': 'e2e-symbolic-key-123456',
        },
        body: JSON.stringify({
          target_uuid: '00000000-0000-4000-8000-000000000001',
          formula_b: 'x',
          allow_auto_inferred: true,
          include_lean_export: true,
        }),
      }),
    );
    expect(res.status).toBe(400);
  });

  it('E2E-T2-F3-02: buildQuickWorkbenchReport & buildCampaignSpecReport escape LaTeX special chars _ % $ & # { } in prose while preserving math', () => {
    const quick = buildQuickWorkbenchReport({
      equationId: 'eq_esc_1',
      paperProvenance: {
        paperId: '1706.03762',
        version: '7',
        title: 'attn_v2 100% $cost & #1 {draft}',
        equationLatex: '$\\alpha + \\beta$',
      },
      contracts: [
        {
          symbol: 'q_1',
          category: 'vector',
          domain: 'real',
          shape: 'n_1',
          constraints: ['sum_i q_i = 100% & #1'],
          approved: true,
        },
      ],
      mode: 'single',
      track: 'certified',
      proposedFormula: '$\\beta + \\alpha$',
      result: null,
    });

    expect(quick.latex).toContain('attn\\_v2 100\\% \\$cost \\& \\#1 \\{draft\\}');
    expect(quick.latex).toContain('\\alpha + \\beta');
    expect(quick.markdown).toContain('attn_v2 100% $cost & #1 {draft}');

    const campaign = buildCampaignSpecReport({
      candidateId: CANDIDATE_ID_1,
      activityId: ACTIVITY_ID_1,
      specId: SPEC_ID_1,
      specTask: 'Test_Task 50% $budget & #2 {scope}',
      createdAt: '2026-12-01T12:00:00.000Z',
      operator: 'mix_positive_feature_maps',
      semantics: 'preserving',
      compatibilityMappingId: 'map_1',
      parents: ['eq_1'],
      sourceProposalId: null,
      obligations: [{ name: 'den_nonzero_#1', status: 'conditional' }],
      reportHash: HEX_A,
      bundleHash: HEX_B,
      sourceRefs: [],
      checks: [],
      policyDecisions: [],
      researchCases: [],
      limitations: ['100% synthetic & #1 {limit}'],
    });
    expect(campaign.latex).toContain('Test\\_Task 50\\% \\$budget \\& \\#2 \\{scope\\}');
    expect(campaign.latex).toContain('100\\% synthetic \\& \\#1 \\{limit\\}');
  });

  it('E2E-T2-F3-03: Quick Workbench auto_inferred_exploratory + conditional/unresolved obligations never emit Verified or PROVED', () => {
    const out = buildQuickWorkbenchReport({
      equationId: 'eq_auto_1',
      mode: 'single',
      track: 'auto_inferred',
      proposedFormula: 'x',
      result: {
        outcome: 'supported',
        scope: 'ad_hoc_check_not_frozen_campaign',
        epistemic_track: 'auto_inferred_exploratory',
        persisted: false,
        domain_status: 'conditional',
        domain_obligations: [
          {
            obligation_id: 'ob-1',
            predicate: 'positive',
            expression: 'x',
            location: 'sqrt',
            status: 'conditional',
            conditions: ['x > 0'],
          },
          {
            obligation_id: 'ob-2',
            predicate: 'nonzero',
            expression: 'y',
            location: 'div',
            status: 'unresolved',
          },
        ],
      },
    });

    for (const content of [out.markdown, out.latex]) {
      expect(content).toContain('ad-hoc check · not frozen campaign');
      expect(content).toContain('AUTO-INFERRED CONTEXT');
      expect(content).toContain('UNREVIEWED');
      expect(content).toContain('conditional');
      expect(content).toContain('unresolved');
      expect(content).not.toMatch(/\bVerified\b/);
      expect(content).not.toMatch(/\bPROVED\b/);
    }
  });

  it('E2E-T2-F3-04: Quick Workbench FROZEN_UNPROVED + forged PROVED/sorry>0 + unapproved draft contracts cannot claim PROVED or Verified', () => {
    const out = buildQuickWorkbenchReport({
      equationId: 'eq_lean_1',
      mode: 'single',
      track: 'certified',
      contracts: [
        {
          symbol: 'x',
          category: 'scalar',
          domain: 'real',
          shape: '[]',
          constraints: [],
          approved: false,
          confidence: 0.72,
        },
      ],
      result: {
        outcome: 'supported',
        scope: 'ad_hoc_check_not_frozen_campaign',
        lean_export: {
          status: 'audited_draft',
          theorem_name: 'draft_thm',
          lean_code: 'theorem draft_thm : True := by sorry',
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
    });

    expect(out.markdown).toContain('Draft (0.72)');
    expect(out.markdown).toContain('FROZEN_UNPROVED');
    expect(out.markdown).toContain('sorry_count');
    expect(out.markdown).not.toMatch(/\bPROVED\b/);
    expect(out.markdown).not.toMatch(/\bVerified\b/);

    expect(out.latex).toContain('Draft (0.72)');
    expect(out.latex).toContain(escapeLatexText('FROZEN_UNPROVED'));
    expect(out.latex).toContain(escapeLatexText('sorry_count'));
    expect(out.latex).not.toMatch(/\bPROVED\b/);
    expect(out.latex).not.toMatch(/\bVerified\b/);

    const forged = buildQuickWorkbenchReport({
      equationId: 'eq_lean_forged',
      mode: 'single',
      track: 'certified',
      result: {
        outcome: 'supported',
        scope: 'ad_hoc_check_not_frozen_campaign',
        lean_export: {
          status: 'audited_draft',
          audit: {
            declaration_fidelity: 'PASS',
            draft_allowlist: 'PASS',
            proof_status: 'PROVED',
            kernel_checked: false,
            sorry_count: 1,
            binder_table: [],
            bin_counts: {},
            failure_reasons: [],
          },
        },
      },
    });
    expect(forged.markdown).toContain('UNVERIFIED_AUDIT_MISMATCH');
  });

  it('E2E-T2-F3-05: buildCampaignSpecReport preserves synthetic_operator_only_no_product_claim and conditional policy outcome', () => {
    const out = buildCampaignSpecReport({
      candidateId: CANDIDATE_ID_1,
      activityId: ACTIVITY_ID_1,
      specId: SPEC_ID_1,
      createdAt: '2026-12-01T12:00:00.000Z',
      operator: 'lower_mixture_to_concatenation',
      semantics: 'preserving',
      compatibilityMappingId: 'map_1',
      parents: ['eq-att-1'],
      sourceProposalId: null,
      obligations: [{ name: 'positive_feature_map', status: 'conditional' }],
      reportHash: HEX_A,
      bundleHash: HEX_B,
      sourceRefs: [
        {
          equationId: 'eq-att-1',
          paperId: '1706.03762',
          version: 7,
          anchor: 'S3.E1',
          url: 'https://arxiv.org/html/1706.03762v7',
        },
      ],
      checks: [
        {
          checkId: CHECK_ID_1,
          checkerVersion: 'candidate-static.v4',
          claim: 'Scoped identity check',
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
          decisionId: POLICY_ID_1,
          action: 'can_run_numerical',
          outcome: 'conditional',
          reasons: ['unresolved_obligation'],
          replayStatus: 'replayed',
        },
      ],
      numericalFixtures: [
        { resultId: NUM_ID_1, outcome: 'passed_suite', seed: 42, replayStatus: 'replayed' },
      ],
      researchCases: [
        {
          resultId: EXP_ID_1,
          bindingId: BIND_ID_1,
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
      limitations: ['No product-performance claim.'],
    });

    expect(out.markdown).toContain('synthetic_operator_only_no_product_claim');
    expect(out.markdown).toContain('conditional');
    expect(out.markdown).toContain('No product-performance claim');
    expect(out.markdown).toContain(HEX_A);
    expect(out.markdown).toContain(HEX_B);

    expect(out.latex).toContain(escapeLatexText('synthetic_operator_only_no_product_claim'));
    expect(out.latex).toContain('conditional');
    expect(out.latex).toContain('No product-performance claim');
    expect(out.latex).toContain(HEX_A);
    expect(out.latex).toContain(HEX_B);
  });

  it('E2E-T2-F4-04 & E2E-T2-F4-05 & E2E-T2-F4-06: CSS & component static invariants (UI-02, UI-03, UI-07, UI-08, UI-10, UI-11, UI-13)', () => {
    const css = readWorkspaceFile('app/globals.css');

    // UI-07: Dead CSS & duplicate .help-recipe-card cleanup
    expect(css).not.toContain('.research-move-dialog-proposals');
    expect(css).not.toContain('.research-move-dialog-reports');
    const helpCardBlocks = css.match(/^\.help-recipe-card\s*\{/gm) ?? [];
    expect(helpCardBlocks.length).toBeLessThanOrEqual(1);

    // UI-02: Strip static non-geometry inline styles in ops-dashboard, research-help, evidence-graph-viewport
    const opsSource = readWorkspaceFile('components/ops-dashboard.tsx');
    expect(opsSource).not.toMatch(/style=\{\{\s*(?:display|padding|border|fontSize|color|background):/);

    const helpSource = readWorkspaceFile('components/research-help.tsx');
    expect(helpSource).not.toMatch(/style=\{\{/);
    // UI-03: Next <Link> used for internal routes in research-help.tsx
    expect(helpSource).toMatch(/from\s+['"]next\/link['"]/);
    expect(helpSource).not.toMatch(/<a\s+href=\{withContext\(/);

    // UI-10: .spatial-legend-bar & .graph-status must not collide at bottom-left
    const legendBlock = css.match(/\.spatial-legend-bar\s*\{([^}]*)\}/)?.[1] ?? '';
    expect(legendBlock).not.toMatch(/bottom:\s*0\.9rem;\s*left:\s*0\.85rem;/);

    // UI-11: Mobile <= 820px .spatial-control-dock must not hardcode top: 4rem
    expect(css).not.toMatch(/\.spatial-control-dock\s*\{\s*top:\s*4rem;/);

    // UI-13: .graph-filter-popover must not clip past right edge with negative right: -2.75rem
    expect(css).not.toContain('right: -2.75rem');

    // UI-08: .tex-import-fields should constrain height so .graph-stage is not crushed on 1280x720
    expect(css).toMatch(/\.tex-import-fields[^{]*\{[^}]*(max-height|grid-template)/);
  });

  it('E2E-T3-06 (F3 x F4): Production CSP permits Blob downloads while special-char unavailable report escapes LaTeX cleanly', () => {
    const proxySource = readWorkspaceFile('proxy.ts');
    expect(proxySource).toContain("img-src 'self' data: blob:");
    expect(proxySource).toContain("worker-src 'self' blob:");
    expect(proxySource).not.toMatch(/script-src[^,\n;]*'unsafe-inline'/);

    const out = buildQuickWorkbenchReport({
      equationId: 'eq_t3_06',
      paperProvenance: {
        paperId: '1706.03762',
        version: '7',
        title: 'Special_Chars 100% $Cost & #1 {Tag}',
        sourceSha256: HEX_C,
      },
      mode: 'single',
      track: 'certified',
      result: {
        outcome: 'unavailable',
        scope: 'ad_hoc_check_not_frozen_campaign',
        domain_status: 'conditional',
      },
    });

    expect(out.latex).toContain('Special\\_Chars 100\\% \\$Cost \\& \\#1 \\{Tag\\}');
    expect(out.latex).toContain('unavailable');
    expect(out.latex).toContain('conditional');
    expect(out.markdown).toContain('ad-hoc check · not frozen campaign');
  });

  it('E2E-T4-06: Combined Production Security, Contrast, Touch Targets & Protected reports/ Verification Gate', async () => {
    const res = proxy(new Request('https://fgl.example.com/ops'));
    expect(res.headers.get('x-content-type-options')).toBe('nosniff');
    expect(res.headers.get('cache-control')).toBe('no-store');
    expect(res.headers.get('x-frame-options')).toBe('DENY');

    const anonApi = await getGraphRoute(new Request('https://fgl.example.com/api/graph'));
    expect(anonApi.status).toBe(401);

    const css = readWorkspaceFile('app/globals.css');
    expect(css).toContain('min-height: 44px');
    assertProtectedResearch(ROOT, protectedHashes);
  });
});
