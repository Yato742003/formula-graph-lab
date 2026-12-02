// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import BatchContractReviewPanel from '../components/batch-contract-review-panel';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
it('keeps presets in the draft until approval, then reloads the persisted decision', async () => {
  let approved = false;
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      expect(new Headers(init.headers).get('idempotency-key')).toBeTruthy();
      expect(JSON.parse(init.body as string).items[0].reviewed_contract.domain).toBe('positive');
      approved = true;
    }
    const value = {name:'x', category:'scalar', domain:'real', constraints:[], shape:[]};
    return Response.json({items:[{symbol:'x', inferred:{...value,inference_confidence:0.8},
      latest_review:approved ? {decision:'accepted', reviewed_contract:value} : null}]});
  });
  vi.stubGlobal('fetch', fetcher);
  render(<BatchContractReviewPanel equation="eq" />);
  fireEvent.click(screen.getByText('Batch Review'));
  await screen.findByLabelText('Shape');
  fireEvent.click(screen.getByText('Positive scalars'));
  expect(fetcher).toHaveBeenCalledTimes(1);
  fireEvent.change(screen.getByLabelText('Rationale'), {target:{value:'Reviewed source'}});
  fireEvent.click(screen.getByRole('button', {name:'Approve 1 reviewed contracts'}));
  await waitFor(() => expect(screen.getByText(/Reviewed/)).toBeTruthy());
});

it('displays LaCASt context hints and applies them via Apply Context Hints button', async () => {
  const fetcher = vi.fn(async () => Response.json({
    items: [
      {
        symbol: 'Delta_g',
        inferred: { name: 'Delta_g', category: 'vector', domain: 'real', constraints: [], shape: ['?'], inference_confidence: 0.5 },
        latest_review: null,
        context_hint: {
          symbol: 'Delta_g',
          category: 'scalar',
          domain: 'positive',
          shape: [],
          constraints: ['Delta_g > 0'],
          evidence_span: 'learned quantization step Delta_g > 0',
        },
        w3c_intent: 'positive-scalar(Delta_g)',
      },
    ],
  }));
  vi.stubGlobal('fetch', fetcher);
  render(<BatchContractReviewPanel equation="eq-hint" />);
  fireEvent.click(screen.getByText('Batch Review'));
  expect(await screen.findByText(/learned quantization step/)).toBeTruthy();
  expect(screen.getByText(/intent: positive-scalar\(Delta_g\)/)).toBeTruthy();
  fireEvent.click(screen.getByText('Apply Context Hints'));
  expect(screen.getByDisplayValue('scalar')).toBe(screen.getByLabelText('category'));
  expect(screen.getByDisplayValue('positive')).toBe(screen.getByLabelText('domain'));
});

it('shows a clear unsupported-syntax notice and hides empty approval controls on HTTP 422', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({detail: 'Source equation could not be parsed.'}), {status: 422})));
  render(<BatchContractReviewPanel equation="eq-422" />);
  fireEvent.click(screen.getByText('Batch Review'));
  expect(await screen.findByText(/outside the contract parser subset/i)).toBeTruthy();
  expect(screen.queryByRole('button', {name: /Approve \d+ reviewed contracts/i})).toBeNull();
});

it('shows Shape/Rationale placeholders and inline disabled-reason hints linked via aria-describedby', async () => {
  const baseValue = {name: 's0', category: 'scalar', domain: 'real', constraints: [], shape: []};
  const items = Array.from({length: 33}, (_, idx) => ({
    symbol: `s${idx}`,
    inferred: {...baseValue, name: `s${idx}`, inference_confidence: 0.75},
    latest_review: null,
  }));
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({items})));
  render(<BatchContractReviewPanel equation="eq-hints" />);
  fireEvent.click(screen.getByText('Batch Review'));

  const shapeInputs = await screen.findAllByPlaceholderText('Shape e.g. n, d');
  expect(shapeInputs.length).toBe(33);
  const rationaleInput = screen.getByPlaceholderText('e.g. Verified against Section 3.2 definitions');
  expect(rationaleInput).toBeTruthy();

  const getApproveBtn = () => screen.getByRole('button', {name: /Approve \d+ reviewed contracts/i});
  expect(getApproveBtn().hasAttribute('disabled')).toBe(true);
  const noSelectionHintId = getApproveBtn().getAttribute('aria-describedby');
  expect(noSelectionHintId).toBeTruthy();
  expect(document.getElementById(noSelectionHintId!)?.textContent).toBe('Select at least 1 symbol to approve');

  fireEvent.click(screen.getByLabelText('s0'));
  const rationaleHintId = getApproveBtn().getAttribute('aria-describedby');
  expect(rationaleHintId).toBeTruthy();
  expect(document.getElementById(rationaleHintId!)?.textContent).toBe('Add a rationale (>= 3 chars) to approve');

  fireEvent.change(rationaleInput, {target: {value: '  ab  '}});
  expect(document.getElementById(getApproveBtn().getAttribute('aria-describedby')!)?.textContent).toBe(
    'Add a rationale (>= 3 chars) to approve',
  );

  fireEvent.change(rationaleInput, {target: {value: 'Verified in Section 3.2'}});
  expect(getApproveBtn().hasAttribute('disabled')).toBe(false);
  expect(getApproveBtn().getAttribute('aria-describedby')).toBeNull();

  fireEvent.click(screen.getByText('Scalar reals'));
  const maxBatchHintId = getApproveBtn().getAttribute('aria-describedby');
  expect(getApproveBtn().hasAttribute('disabled')).toBe(true);
  expect(document.getElementById(maxBatchHintId!)?.textContent).toBe('Select at most 32 symbols per batch');
});

it('keeps rows mounted with refreshing indicator during post-approval reload', async () => {
  const value = {name: 'x', category: 'scalar', domain: 'real', constraints: [], shape: []};
  let callCount = 0;
  let resolveSecondGet!: (res: Response) => void;
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => {
    callCount += 1;
    if (init?.method === 'POST') {
      return Response.json({ok: true});
    }
    if (callCount === 1) {
      return Response.json({
        items: [{symbol: 'x', inferred: {...value, inference_confidence: 0.8}, latest_review: null}],
      });
    }
    return await new Promise<Response>(resolve => {
      resolveSecondGet = resolve;
    });
  });
  vi.stubGlobal('fetch', fetcher);

  render(<BatchContractReviewPanel equation="eq-refresh" />);
  fireEvent.click(screen.getByText('Batch Review'));
  await screen.findByLabelText('Shape');

  fireEvent.click(screen.getByLabelText('x'));
  fireEvent.change(screen.getByLabelText('Rationale'), {target: {value: 'Checked section 3.2'}});
  fireEvent.click(screen.getByRole('button', {name: 'Approve 1 reviewed contracts'}));

  expect(await screen.findByText('Refreshing symbol contracts…')).toBeTruthy();
  expect(screen.getByLabelText('Shape')).toBeTruthy();
  expect(screen.getByLabelText('Rationale')).toBeTruthy();
  expect(screen.getByRole('button', {name: 'Approve 1 reviewed contracts'})).toBeTruthy();

  resolveSecondGet(
    Response.json({
      items: [
        {
          symbol: 'x',
          inferred: {...value, inference_confidence: 0.8},
          latest_review: {decision: 'accepted', reviewed_contract: value},
        },
      ],
    }),
  );

  await waitFor(() => expect(screen.queryByText('Refreshing symbol contracts…')).toBeNull());
  const reviewSection = document.getElementById('batch-contract-review');
  expect(reviewSection).toBeTruthy();
  expect(within(reviewSection!).getByText(/Reviewed/)).toBeTruthy();
});


it.each([200, 422, 500])('notifies the workspace only after a successful approval (%s)', async status => {
  const onContractsApproved = vi.fn();
  const value = {name: 'x', category: 'scalar', domain: 'real', constraints: [], shape: []};
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => init?.method === 'POST'
    ? Response.json({ok: status === 200}, {status})
    : Response.json({items: [{symbol: 'x', inferred: {...value, inference_confidence: 0.8}, latest_review: null}]})));
  render(<BatchContractReviewPanel equation="eq-callback" onContractsApproved={onContractsApproved} />);
  fireEvent.click(screen.getByRole('button', {name: 'Batch Review'}));
  await screen.findByLabelText('Shape');
  fireEvent.click(screen.getByLabelText('x'));
  fireEvent.change(screen.getByLabelText('Rationale'), {target: {value: 'Checked source'}});
  fireEvent.click(screen.getByRole('button', {name: 'Approve 1 reviewed contracts'}));
  if (status === 200) {
    await waitFor(() => expect(onContractsApproved).toHaveBeenCalledOnce());
  } else {
    expect(await screen.findByText('Approval failed. Review the values and retry.')).toBeTruthy();
    expect(onContractsApproved).not.toHaveBeenCalled();
  }
});

it('exposes explicit id/name attributes and reports loaded contracts to workspace overlay', async () => {
  const onContractsLoaded = vi.fn();
  const value = {name: 'E', category: 'scalar', domain: 'positive', constraints: [], shape: []};
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    items: [{symbol: 'E', inferred: {...value, inference_confidence: 0.9},
      latest_review: {decision: 'accepted', reviewed_contract: value}}],
  })));
  render(<BatchContractReviewPanel equation="eq-overlay" onContractsLoaded={onContractsLoaded} />);
  fireEvent.click(screen.getByRole('button', {name: 'Batch Review'}));
  const shapeInput = await screen.findByLabelText('Shape') as HTMLInputElement;
  expect(shapeInput.id).toBeTruthy();
  expect(shapeInput.name).toBeTruthy();
  const rationaleInput = screen.getByLabelText('Rationale') as HTMLInputElement;
  expect(rationaleInput.id).toBe('batch-review-rationale');
  expect(rationaleInput.name).toBe('batch_review_rationale');
  await waitFor(() => expect(onContractsLoaded).toHaveBeenCalledWith([
    expect.objectContaining({symbol: 'E', category: 'scalar', domain: 'positive', approved: true}),
  ]));
});
