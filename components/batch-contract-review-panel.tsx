'use client';

import { useEffect, useId, useRef, useState } from 'react';
import QuickVerifyPanel from './quick-verify-panel';
import type { PaperProvenanceContext, QuickContractSummary } from '@/lib/report-export';
import { GRAPH_API_ENUMS } from '@/lib/generated/graph-api-types';
import type { ReviewedContractInput } from '@/lib/server/contract-review';

type ContextHint = {
  symbol: string;
  category?: ReviewedContractInput['category'] | 'unknown' | null;
  domain?: ReviewedContractInput['domain'] | null;
  shape?: (string | number)[] | null;
  constraints?: string[];
  semantic_role?: string | null;
  evidence_span?: string | null;
  confidence?: number;
};

type Entry = {
  symbol: string;
  inferred: ReviewedContractInput & { inference_confidence: number };
  latest_review: {decision: string; reviewed_contract: ReviewedContractInput | null} | null;
  context_hint?: ContextHint | null;
  w3c_intent?: string | null;
};
type Row = {symbol: string; value: ReviewedContractInput; shape: string; selected: boolean;
  approved: boolean; confidence: number; contextHint: ContextHint | null; w3cIntent: string | null};
const categories = GRAPH_API_ENUMS.ReviewedFormulaContract.category;
const domains = GRAPH_API_ENUMS.ReviewedFormulaContract.domain;

export interface BatchContractReviewPanelProps {
  equation: string;
  paperProvenance?: PaperProvenanceContext;
  onContractsApproved?: () => void;
  onContractsLoaded?: (summaries: QuickContractSummary[]) => void;
}

export default function BatchContractReviewPanel({
  equation,
  paperProvenance,
  onContractsApproved,
  onContractsLoaded,
}: BatchContractReviewPanelProps) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<Row[]>([]);
  const [rationale, setRationale] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [revision, refresh] = useState(0);
  const previous = useRef({body: '', key: ''});
  const hasRowsRef = useRef(false);
  const onContractsLoadedRef = useRef(onContractsLoaded);
  useEffect(() => {
    onContractsLoadedRef.current = onContractsLoaded;
  }, [onContractsLoaded]);
  const approveHintId = useId();
  useEffect(() => {
    hasRowsRef.current = rows.length > 0;
  }, [rows.length]);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    async function load() {
      if (hasRowsRef.current) setRefreshing(true);
      try {
        const response = await fetch('/api/contract-reviews/batch?equation_uuid=' + equation,
          {signal: controller.signal});
        if (!response.ok) {
          const errMsg = response.status === 422
            ? 'Equation syntax is outside the contract parser subset — symbol contracts cannot be extracted for this formula.'
            : 'Could not load symbol contracts.';
          if (!controller.signal.aborted) { setRows([]); setNotice(errMsg); }
          return;
        }
        const data = await response.json() as {items: Entry[]};
        const next = data.items.map(({symbol, inferred, latest_review, context_hint, w3c_intent}) => {
          const approved = latest_review?.decision === 'accepted';
          const value = approved && latest_review.reviewed_contract ? latest_review.reviewed_contract : {
            name: symbol, category: inferred.category, domain: inferred.domain, shape: inferred.shape,
            constraints: inferred.constraints, ...(inferred.scope ? {scope: inferred.scope} : {}),
          };
          return {symbol, value, shape: value.shape?.join(', ') ?? '', selected: false,
            approved, confidence: inferred.inference_confidence,
            contextHint: context_hint ?? null, w3cIntent: w3c_intent ?? null};
        });
        if (!controller.signal.aborted) {
          setRows(next);
          setNotice(next.length ? '' : 'No symbols in this equation.');
          onContractsLoadedRef.current?.(next.map(row => ({
            symbol: row.symbol,
            category: row.value.category,
            domain: row.value.domain,
            shape: row.shape || (row.value.shape?.join(', ') ?? ''),
            constraints: row.value.constraints,
            approved: row.approved,
            confidence: row.confidence,
            w3cIntent: row.w3cIntent,
          })));
        }
      } catch { if (!controller.signal.aborted) {setRows([]); setNotice('Could not load symbol contracts.');} }
      finally { if (!controller.signal.aborted) setRefreshing(false); }
    }
    void load();
    return () => controller.abort();
  }, [equation, open, revision]);

  const count = rows.filter(row => row.selected).length;
  const approveDisabledReason = !count
    ? 'Select at least 1 symbol to approve'
    : count > 32
      ? 'Select at most 32 symbols per batch'
      : rationale.trim().length < 3
        ? 'Add a rationale (>= 3 chars) to approve'
        : null;
  const hasContextHints = rows.some(row => Boolean(row.contextHint));
  function update(index: number, changes: Partial<Row>) {
    setRows(current => current.map((row, i) => i === index ? {...row, ...changes} : row));
  }
  function applyContextHints() {
    setRows(current => current.map(row => {
      const hint = row.contextHint;
      if (!hint) return row;
      const category = (hint.category && hint.category !== 'unknown' ? hint.category : row.value.category);
      const domain = hint.domain ?? row.value.domain;
      const shapeStr = hint.shape && hint.shape.length > 0 ? hint.shape.join(', ') : (category === 'scalar' ? '' : row.shape);
      const constraints = hint.constraints && hint.constraints.length > 0 ? hint.constraints : row.value.constraints;
      return {
        ...row,
        selected: true,
        approved: false,
        shape: shapeStr,
        value: {...row.value, category, domain, constraints, shape: hint.shape ?? null},
      };
    }));
  }
  function preset(name: string) {
    setRows(current => current.map(row => {
      const attention = ['Q','K','V'].includes(row.symbol);
      if (name === 'Attention Q/K/V' && !attention && row.symbol !== 'd_k') return row;
      const matrix = name === 'Attention Q/K/V' && attention;
      const vector = name === 'Probability weights';
      return {...row, selected: true, approved: false, shape: matrix ? 'n, d' : vector ? 'n' : '',
        value: {name: row.symbol, category: matrix ? 'matrix' : vector ? 'vector' : 'scalar',
          domain: vector ? 'non_negative' : name === 'Positive scalars' || (name === 'Attention Q/K/V' && !matrix) ? 'positive' : 'real',
          constraints: row.value.constraints, shape: null}};
    }));
  }
  async function approve() {
    setBusy(true);
    try {
      const items = rows.filter(row => row.selected).map(row => ({
        symbol: row.symbol, reviewed_contract: {...row.value, shape: row.shape.trim()
          ? row.shape.split(',').map(s => /^\d+$/.test(s.trim()) ? Number(s.trim()) : s.trim())
          : row.value.category === 'scalar' ? [] : null},
      }));
      const body = JSON.stringify({equation_uuid: equation, rationale: rationale.trim(), items});
      if (previous.current.body !== body) previous.current = {body, key: crypto.randomUUID()};
      const response = await fetch('/api/contract-reviews/batch', {method: 'POST', body,
        headers: {'content-type': 'application/json', 'idempotency-key': previous.current.key}});
      if (!response.ok) throw new Error();
      previous.current.body = '';
      refresh(n => n + 1);
      onContractsApproved?.();
    } catch { setNotice('Approval failed. Review the values and retry.'); }
    finally { setBusy(false); }
  }
  const contractSummaries: QuickContractSummary[] = rows.map(row => ({
    symbol: row.symbol,
    category: row.value.category,
    domain: row.value.domain,
    shape: row.shape || (row.value.shape?.join(', ') ?? ''),
    constraints: row.value.constraints,
    approved: row.approved,
    confidence: row.confidence,
    w3cIntent: row.w3cIntent,
  }));
  return <><section id="batch-contract-review" className="inspector-section inspector-contracts">
    <button type="button" aria-expanded={open} onClick={() => { if (open) setRefreshing(false); setOpen(!open); }}>Batch Review</button>
    {open && <fieldset disabled={busy || refreshing}>
      <legend>Symbol contracts</legend>
      {refreshing && (
        <output className="m-0 text-[11px] text-muted-foreground">
          Refreshing symbol contracts…
        </output>
      )}
      {rows.length > 0 && <>
        <div>{['Scalar reals','Positive scalars','Attention Q/K/V','Probability weights'].map(name =>
          <button type="button" key={name} onClick={() => preset(name)}>{name}</button>)}
          {hasContextHints && (
            <button type="button" onClick={applyContextHints}>Apply Context Hints</button>
          )}
        </div>
        {rows.map((row, i) => {
          const slug = `${i}-${row.symbol.replace(/[^a-zA-Z0-9_-]/g, '_')}`;
          return <fieldset key={row.symbol}><legend>
          <label><input id={`batch-select-${slug}`} name={`select_${slug}`} type="checkbox" checked={row.selected} onChange={e => update(i, {selected: e.target.checked})}/>
            {row.symbol}</label> · {row.approved ? 'Reviewed' : 'Draft · ' + row.confidence.toFixed(2)}</legend>
          {(row.contextHint || row.w3cIntent) && (
            <div className="batch-review-hint">
              {row.contextHint && (
                <span>LaCASt: {row.contextHint.category ?? 'infer'}/{row.contextHint.domain ?? 'real'}
                  {row.contextHint.evidence_span ? ` — "${row.contextHint.evidence_span.slice(0, 72)}"` : ''}</span>
              )}
              {row.w3cIntent && <code>intent: {row.w3cIntent}</code>}
            </div>
          )}
          {(['category','domain'] as const).map(field => <label key={field}>{field}
            <select id={`batch-${field}-${slug}`} name={`${field}_${slug}`} value={row.value[field]} onChange={e => update(i, {approved: false,
              value: field === 'category'
                ? {...row.value, category: e.target.value as ReviewedContractInput['category']}
                : {...row.value, domain: e.target.value as ReviewedContractInput['domain']}})}>
              {Array.from(new Set<string>([row.value[field], ...(field === 'category' ? categories : domains)])).map(v =>
                <option key={v}>{v}</option>)}</select></label>)}
          <label>Shape<input id={`batch-shape-${slug}`} name={`shape_${slug}`} value={row.shape} placeholder="Shape e.g. n, d" onChange={e => update(i, {approved: false, shape: e.target.value})}/></label>
        </fieldset>;
        })}
        <label>Rationale<input id="batch-review-rationale" name="batch_review_rationale" value={rationale} maxLength={500} placeholder="e.g. Verified against Section 3.2 definitions" onChange={e => setRationale(e.target.value)}/></label>
        <button type="button" disabled={Boolean(approveDisabledReason)}
          aria-describedby={approveDisabledReason ? approveHintId : undefined}
          onClick={() => void approve()}>Approve {count} reviewed contracts</button>
        {approveDisabledReason && (
          <p id={approveHintId} className="m-0 text-[11px] text-muted-foreground">
            {approveDisabledReason}
          </p>
        )}
      </>}
      <output>{notice}</output>
    </fieldset>}
  </section><QuickVerifyPanel equation={equation} contracts={contractSummaries} paperProvenance={paperProvenance} onReview={() => {
    setOpen(true);
    const target = document.getElementById('batch-contract-review');
    if (typeof target?.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'nearest' });
    }
  }}/></>;
}
