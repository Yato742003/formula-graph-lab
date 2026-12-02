// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import QuickVerifyPanel from '../components/quick-verify-panel';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('sends only the proposed rewrite and opens review on a blocked verdict', async () => {
  const review = vi.fn();
  vi.stubGlobal('fetch', async (_: string, init: RequestInit) => {
    expect(JSON.parse(init.body as string)).toEqual({ target_uuid: 'eq', formula_b: 'x+x' });
    return Response.json({
      outcome: 'unknown',
      reason_code: 'UNRESOLVED_SHAPE',
      missing_symbols: ['x'],
      scope: 'ad_hoc_check_not_frozen_campaign',
    });
  });
  render(<QuickVerifyPanel equation="eq" onReview={review} />);
  fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'x+x' } });
  fireEvent.click(screen.getByText('Verify in Sandbox'));
  fireEvent.click(await screen.findByText('Open Batch Review'));
  expect(review).toHaveBeenCalledOnce();
  expect(screen.getByText('ad-hoc check · not frozen campaign')).toBeTruthy();
});

it('runs multi-step derivation chains and renders domain discharge + Lean 4 five-bin audit', async () => {
  const review = vi.fn();
  vi.stubGlobal('fetch', async (_: string, init: RequestInit) => {
    expect(JSON.parse(init.body as string)).toEqual({
      target_uuid: 'eq-chain',
      steps: ['x + (a + b) - b', 'x + a'],
      include_lean_export: true,
    });
    return Response.json({
      outcome: 'supported',
      scope: 'ad_hoc_check_not_frozen_campaign',
      duration_ms: 412,
      failed_step_index: null,
      applied_assumptions: ['x:scalar:positive', 'a:scalar:real'],
      domain_obligations: [
        {
          obligation_id: 'ob-1',
          predicate: 'non_negative',
          expression: 'x**2',
          location: 'root.sqrt_argument',
          status: 'discharged',
          discharged_by: ['sympy_discharge_1234'],
          conditions: [],
        },
      ],
      steps: [
        {
          step_index: 1,
          from_formula: '\\sqrt{x^2} + (a + b) - b',
          to_formula: 'x + (a + b) - b',
          outcome: 'supported',
          duration_ms: 210,
        },
        {
          step_index: 2,
          from_formula: 'x + (a + b) - b',
          to_formula: 'x + a',
          outcome: 'supported',
          duration_ms: 202,
        },
      ],
      lean_export: {
        status: 'audited_draft',
        theorem_name: 'fgl_chain_abcd1234',
        lean_code: 'theorem fgl_chain_abcd1234 (x : ℝ) (h_x_pos : 0 < x) : Real.sqrt (x ^ 2) = x := by\n  sorry\n',
        audit: {
          declaration_fidelity: 'PASS',
          draft_allowlist: 'PASS',
          proof_status: 'FROZEN_UNPROVED',
          kernel_checked: false,
          sorry_count: 1,
          binder_table: [
            { name: 'x', type_expr: 'ℝ', bin: 'TYPING', citation: 'review:r1:x' },
            { name: 'h_x_pos', type_expr: '0 < x', bin: 'SOURCE', citation: 'review:r1:x:positive' },
          ],
          bin_counts: { SOURCE: 1, STANDING: 0, TYPING: 1, RULED: 0, EXCESS: 0 },
          failure_reasons: [],
        },
      },
    });
  });

  render(<QuickVerifyPanel equation="eq-chain" onReview={review} />);
  fireEvent.click(screen.getByText('Derivation chain'));
  fireEvent.change(screen.getByLabelText('Step 1'), { target: { value: 'x + (a + b) - b' } });
  fireEvent.change(screen.getByLabelText('Step 2'), { target: { value: 'x + a' } });
  fireEvent.click(screen.getByLabelText('Export audited Lean 4 statement'));
  fireEvent.click(screen.getByText('Verify Chain in Sandbox'));

  expect(await screen.findByText('Step 1 · supported')).toBeTruthy();
  expect(screen.getByText('Step 2 · supported')).toBeTruthy();
  expect(screen.getByText('discharged')).toBeTruthy();
  expect(screen.getByText('DECLARATION_FIDELITY: PASS')).toBeTruthy();
  expect(screen.getByText('DRAFT_ALLOWLIST: PASS')).toBeTruthy();
  expect(screen.getByText('FROZEN_UNPROVED')).toBeTruthy();
});

it('runs Auto-Check exploratory mode with amber warning and disables Lean 4 export', async () => {
  const review = vi.fn();
  vi.stubGlobal('fetch', async (_: string, init: RequestInit) => {
    expect(JSON.parse(init.body as string)).toEqual({
      target_uuid: 'eq-auto',
      formula_b: 'y = x',
      allow_auto_inferred: true,
    });
    return Response.json({
      outcome: 'supported',
      scope: 'ad_hoc_check_not_frozen_campaign',
      epistemic_track: 'auto_inferred_exploratory',
      persisted: false,
      duration_ms: 85,
      inferred_assumptions: [
        { symbol: 'x', category: 'scalar', domain: 'positive', source: 'lacast_prose_context' },
      ],
    });
  });
  render(<QuickVerifyPanel equation="eq-auto" onReview={review} />);
  fireEvent.click(screen.getByText('Auto-Check (Context-Inferred)'));
  fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'y = x' } });
  fireEvent.click(screen.getByText('Verify in Sandbox'));

  expect(await screen.findByText(/AUTO-INFERRED CONTEXT/)).toBeTruthy();
  expect(screen.getByText(/lacast_prose_context/)).toBeTruthy();
  fireEvent.click(screen.getByText('Review & Lock in Batch Review'));
  expect(review).toHaveBeenCalledOnce();
});

it('exports .md and .tex reports from QuickVerifyPanel with provenance and epistemic status', async () => {
  const blobs: Blob[] = [];
  const origCreate = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
  const origRevoke = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');
  Object.defineProperty(URL, 'createObjectURL', {
    configurable: true,
    value: vi.fn((blob: Blob) => {
      blobs.push(blob);
      return `blob:quick-${blobs.length}`;
    }),
  });
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() });
  const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

  vi.stubGlobal('fetch', async () =>
    Response.json({
      outcome: 'supported',
      scope: 'ad_hoc_check_not_frozen_campaign',
      epistemic_track: 'human_certified',
      domain_status: 'conditional',
      domain_obligations: [
        {
          obligation_id: 'ob-cond',
          predicate: 'positive',
          expression: 'd_k',
          location: 'denom',
          status: 'conditional',
          conditions: ['d_k > 0'],
        },
      ],
      lean_export: {
        status: 'audited_draft',
        theorem_name: 'fgl_quick_test',
        lean_code: 'theorem fgl_quick_test : True := by\n  sorry\n',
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
    }),
  );

  try {
    render(
      <QuickVerifyPanel
        equation="eq-export-1"
        onReview={vi.fn()}
        paperProvenance={{
          paperId: '1706.03762',
          version: '7',
          title: 'Attention Is All You Need',
          sourceSha256: 'sha256_paper_1',
          anchor: 'S3.E1',
          canonicalHash: 'canon_eq_1',
        }}
        contracts={[
          {
            symbol: 'd_k',
            category: 'scalar',
            domain: 'positive',
            shape: '',
            constraints: ['d_k > 0'],
            approved: true,
          },
        ]}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect((clickSpy.mock.contexts[0] as HTMLAnchorElement).download).toBe(
      'fgl-quick-1706.03762-v7-eq-export-1.md',
    );
    const preCheckMd = await blobs[0]!.text();
    expect(preCheckMd).toContain('PRE-CHECK DRAFT · NOT VERIFIED');
    expect(preCheckMd).toContain('ad-hoc check · not frozen campaign');
    expect(preCheckMd).toContain('sha256_paper_1');

    fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'Q K^\\top' } });
    fireEvent.click(screen.getByText('Verify in Sandbox'));
    expect(await screen.findByText('FROZEN_UNPROVED')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));
    expect(clickSpy).toHaveBeenCalledTimes(2);
    expect((clickSpy.mock.contexts[1] as HTMLAnchorElement).download).toBe(
      'fgl-quick-1706.03762-v7-eq-export-1.tex',
    );
    const postCheckTex = await blobs[1]!.text();
    expect(postCheckTex).toContain('ad-hoc check · not frozen campaign');
    expect(postCheckTex).toContain('\\texttt{FROZEN\\_UNPROVED}');
    expect(postCheckTex).toContain('\\texttt{conditional}');
    expect(postCheckTex).not.toContain('Verified');
  } finally {
    clickSpy.mockRestore();
    if (origCreate) Object.defineProperty(URL, 'createObjectURL', origCreate);
    if (origRevoke) Object.defineProperty(URL, 'revokeObjectURL', origRevoke);
  }
});

it('shows Proposed rewrite placeholder and inline disabled-reason hints in single and chain modes', () => {
  render(<QuickVerifyPanel equation="eq-hints" onReview={vi.fn()} />);

  const rewriteInput = screen.getByPlaceholderText('Proposed rewrite e.g. \\frac{1}{\\sqrt{d_k}} Q K^\\top');
  expect(rewriteInput).toBeTruthy();

  const singleBtn = screen.getByRole('button', { name: 'Verify in Sandbox' });
  expect(singleBtn.hasAttribute('disabled')).toBe(true);
  const singleHintId = singleBtn.getAttribute('aria-describedby');
  expect(singleHintId).toBeTruthy();
  expect(document.getElementById(singleHintId!)?.textContent).toBe('Enter a proposed rewrite to verify');

  fireEvent.change(rewriteInput, { target: { value: 'x + y' } });
  expect(singleBtn.hasAttribute('disabled')).toBe(false);
  expect(singleBtn.getAttribute('aria-describedby')).toBeNull();
  expect(screen.queryByText('Enter a proposed rewrite to verify')).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: 'Derivation chain' }));
  const chainBtn = screen.getByRole('button', { name: 'Verify Chain in Sandbox' });
  expect(chainBtn.hasAttribute('disabled')).toBe(true);
  const chainHintId = chainBtn.getAttribute('aria-describedby');
  expect(chainHintId).toBeTruthy();
  expect(document.getElementById(chainHintId!)?.textContent).toBe('Enter at least 1 derivation step to verify');

  fireEvent.change(screen.getByLabelText('Step 1'), { target: { value: 'x + y' } });
  expect(chainBtn.hasAttribute('disabled')).toBe(false);
  expect(chainBtn.getAttribute('aria-describedby')).toBeNull();
  expect(screen.queryByText('Enter at least 1 derivation step to verify')).toBeNull();
});

it('preserves surviving step values and stable DOM ids when removing an earlier chain step', async () => {
  const fetchSpy = vi.fn(async (_: string, init: RequestInit) => {
    expect(JSON.parse(init.body as string)).toEqual({
      target_uuid: 'eq-chain-remove',
      steps: ['x + 2', 'x + 3'],
    });
    return Response.json({
      outcome: 'supported',
      scope: 'ad_hoc_check_not_frozen_campaign',
      duration_ms: 42,
      steps: [],
    });
  });
  vi.stubGlobal('fetch', fetchSpy);

  render(<QuickVerifyPanel equation="eq-chain-remove" onReview={vi.fn()} />);
  fireEvent.click(screen.getByRole('button', { name: 'Derivation chain' }));
  fireEvent.click(screen.getByRole('button', { name: '+ Add derivation step' }));

  const step1Before = screen.getByLabelText('Step 1') as HTMLInputElement;
  const step2Before = screen.getByLabelText('Step 2') as HTMLInputElement;
  const step3Before = screen.getByLabelText('Step 3') as HTMLInputElement;
  const step2IdBefore = step2Before.id;
  const step3IdBefore = step3Before.id;
  expect(step2IdBefore).not.toBe(step1Before.id);
  expect(step3IdBefore).not.toBe(step2IdBefore);

  fireEvent.change(step1Before, { target: { value: 'x + 1' } });
  fireEvent.change(step2Before, { target: { value: 'x + 2' } });
  fireEvent.change(step3Before, { target: { value: 'x + 3' } });

  const removeButtons = screen.getAllByRole('button', { name: 'Remove' });
  expect(removeButtons).toHaveLength(3);
  fireEvent.click(removeButtons[0]!);

  expect(screen.queryByLabelText('Step 3')).toBeNull();
  const step1After = screen.getByLabelText('Step 1') as HTMLInputElement;
  const step2After = screen.getByLabelText('Step 2') as HTMLInputElement;
  expect(step1After.value).toBe('x + 2');
  expect(step2After.value).toBe('x + 3');
  expect(step1After.id).toBe(step2IdBefore);
  expect(step2After.id).toBe(step3IdBefore);

  fireEvent.click(screen.getByRole('button', { name: 'Verify Chain in Sandbox' }));
  expect(await screen.findByText('ad-hoc check · not frozen campaign')).toBeTruthy();
  expect(fetchSpy).toHaveBeenCalledOnce();
});

it('wraps Lean 4 binder_table in .quick-verify-binder-wrap for horizontal scroll containment', async () => {
  vi.stubGlobal('fetch', async () =>
    Response.json({
      outcome: 'supported',
      scope: 'ad_hoc_check_not_frozen_campaign',
      duration_ms: 55,
      lean_export: {
        status: 'audited_draft',
        theorem_name: 'fgl_binder_wrap_test',
        lean_code: 'theorem fgl_binder_wrap_test : True := by\n  sorry\n',
        audit: {
          declaration_fidelity: 'PASS',
          draft_allowlist: 'PASS',
          proof_status: 'FROZEN_UNPROVED',
          kernel_checked: false,
          sorry_count: 1,
          binder_table: [
            { name: 'd_k', type_expr: 'ℝ', bin: 'TYPING', citation: 'review:r1:d_k' },
          ],
          bin_counts: { SOURCE: 0, STANDING: 0, TYPING: 1, RULED: 0, EXCESS: 0 },
          failure_reasons: [],
        },
      },
    }),
  );

  const { container } = render(<QuickVerifyPanel equation="eq-binder-wrap" onReview={vi.fn()} />);
  fireEvent.change(screen.getByLabelText('Proposed rewrite'), { target: { value: 'd_k' } });
  fireEvent.click(screen.getByLabelText('Export audited Lean 4 statement'));
  fireEvent.click(screen.getByRole('button', { name: 'Verify in Sandbox' }));

  expect(await screen.findByText('FROZEN_UNPROVED')).toBeTruthy();
  const wrappedTable = container.querySelector('.quick-verify-binder-wrap > table.quick-verify-binder-table');
  expect(wrappedTable).toBeTruthy();
  expect(wrappedTable?.textContent).toContain('d_k');
});


it('labels native fields and retries unavailable checks with the same idempotency key', async () => {
  const keys: (string | null)[] = [];
  const fetcher = vi.fn(async (_url: string, init: RequestInit) => {
    keys.push(new Headers(init.headers).get('idempotency-key'));
    return Response.json({error_code: 'INSPECTOR_REQUEST_FAILED'}, {status: 503});
  });
  vi.stubGlobal('fetch', fetcher);
  render(<QuickVerifyPanel equation="eq-retry" onReview={vi.fn()} />);
  const rewrite = screen.getByLabelText('Proposed rewrite');
  expect(rewrite.id).toBe('quick-verify-rewrite');
  expect(rewrite.getAttribute('name')).toBe('proposed_rewrite');
  const lean = screen.getByLabelText('Export audited Lean 4 statement');
  expect(lean.id).toBe('quick-verify-include-lean');
  expect(lean.getAttribute('name')).toBe('include_lean_export');
  fireEvent.change(rewrite, {target: {value: 'x'}});
  fireEvent.click(screen.getByRole('button', {name: 'Verify in Sandbox'}));
  expect(await screen.findByText('Symbolic sandbox checks are unavailable or disabled in this environment; no verification was performed.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name: 'Retry'}));
  await screen.findByRole('button', {name: 'Retry'});
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
});

it.each(['UNRESOLVED_SHAPE', '<script>untrusted server detail</script>'])('bounds failed-request error codes (%s)', async code => {
  vi.stubGlobal('fetch', async () => Response.json({error_code: code}, {status: 422}));
  render(<QuickVerifyPanel equation="eq-request-error" onReview={vi.fn()} />);
  fireEvent.change(screen.getByLabelText('Proposed rewrite'), {target: {value: 'x'}});
  fireEvent.click(screen.getByRole('button', {name: 'Verify in Sandbox'}));
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('no verification was performed');
  if (code === 'UNRESOLVED_SHAPE') expect(alert.textContent).toContain(code);
  else expect(alert.textContent).not.toContain(code);
});
