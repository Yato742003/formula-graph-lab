'use client';

import { useId, useRef, useState } from 'react';
import { renderFormulaHtml } from '@/lib/graph-formula-render';
import {
  buildQuickWorkbenchReport,
  downloadTextReport,
  type PaperProvenanceContext,
  type QuickContractSummary,
  type QuickVerifyVerdict,
} from '@/lib/report-export';
import './quick-verify-panel.css';

export interface QuickVerifyPanelProps {
  equation: string;
  onReview: () => void;
  contracts?: QuickContractSummary[];
  paperProvenance?: PaperProvenanceContext;
}

type ChainStepDraft = {
  id: string;
  latex: string;
};

function createChainStep(seq: number): ChainStepDraft {
  return { id: `step-${seq}`, latex: '' };
}

export default function QuickVerifyPanel({
  equation,
  onReview,
  contracts,
  paperProvenance,
}: QuickVerifyPanelProps) {
  const [mode, setMode] = useState<'single' | 'chain'>('single');
  const [track, setTrack] = useState<'certified' | 'auto_inferred'>('certified');
  const [formula, setFormula] = useState('');
  const nextStepSeq = useRef(3);
  const [chainSteps, setChainSteps] = useState<ChainStepDraft[]>(() => [
    createChainStep(1),
    createChainStep(2),
  ]);
  const [includeLean, setIncludeLean] = useState(false);
  const [busy, setBusy] = useState(false);
  const [copiedLean, setCopiedLean] = useState(false);
  const [exportNotice, setExportNotice] = useState('');
  const [requestError, setRequestError] = useState('');
  const [result, setResult] = useState<QuickVerifyVerdict | null>(null);
  const retryKey = useRef('');
  const verifyHintId = useId();

  const trimmedSteps = chainSteps.map(step => step.latex.trim()).filter(Boolean);
  const canRun = mode === 'single' ? Boolean(formula.trim()) : trimmedSteps.length > 0;
  const verifyDisabledReason = !busy && !canRun
    ? mode === 'chain'
      ? 'Enter at least 1 derivation step to verify'
      : 'Enter a proposed rewrite to verify'
    : null;

  async function verify() {
    setBusy(true);
    setCopiedLean(false);
    setExportNotice('');
    setRequestError('');
    if (!retryKey.current) retryKey.current = crypto.randomUUID();
    try {
      const requestBody: Record<string, unknown> = mode === 'single'
        ? { target_uuid: equation, formula_b: formula }
        : { target_uuid: equation, steps: trimmedSteps };
      if (track === 'auto_inferred') {
        requestBody.allow_auto_inferred = true;
      } else if (includeLean) {
        requestBody.include_lean_export = true;
      }
      const response = await fetch('/api/checks/symbolic', {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'idempotency-key': retryKey.current },
        body: JSON.stringify(requestBody),
      });
      if (!response.ok) {
        if (response.status === 503) {
          throw new Error('Symbolic sandbox checks are unavailable or disabled in this environment; no verification was performed.');
        }
        const payload: unknown = await response.json().catch(() => null);
        const code = payload && typeof payload === 'object' && 'error_code' in payload
          && typeof payload.error_code === 'string' && /^[A-Z][A-Z0-9_]{0,79}$/.test(payload.error_code)
          ? ` (${payload.error_code})` : '';
        throw new Error(`Symbolic check request failed${code}; no verification was performed. Retry or review the request.`);
      }
      const data = await response.json() as QuickVerifyVerdict;
      if (data.scope !== 'ad_hoc_check_not_frozen_campaign') throw new Error('The check receipt could not be validated; no verified result is available.');
      setResult(data);
      retryKey.current = '';
    } catch (error) {
      setRequestError(error instanceof Error && error.message ? error.message : 'The symbolic check could not be reached; no verification was performed. Retry when the service is available.');
      setResult({ outcome: 'unavailable' });
    } finally {
      setBusy(false);
    }
  }

  function updateStep(id: string, value: string) {
    setChainSteps(prev => prev.map(step => (step.id === id ? { ...step, latex: value } : step)));
    setResult(null);
    retryKey.current = '';
  }

  function addStep() {
    if (chainSteps.length >= 8) return;
    const nextStep = createChainStep(nextStepSeq.current);
    nextStepSeq.current += 1;
    setChainSteps(prev => [...prev, nextStep]);
    setResult(null);
    retryKey.current = '';
  }

  function removeStep(id: string) {
    if (chainSteps.length <= 1) return;
    setChainSteps(prev => prev.filter(step => step.id !== id));
    setResult(null);
    retryKey.current = '';
  }

  async function copyLeanCode(code: string) {
    try {
      await navigator.clipboard.writeText(code);
      setCopiedLean(true);
    } catch {
      setCopiedLean(false);
    }
  }

  function exportReport(format: 'md' | 'tex') {
    const bundle = buildQuickWorkbenchReport({
      equationId: equation,
      paperProvenance,
      contracts,
      mode,
      track,
      proposedFormula: formula.trim() || undefined,
      chainSteps: trimmedSteps.length > 0 ? trimmedSteps : undefined,
      result,
    });
    if (format === 'md') {
      downloadTextReport(`${bundle.filenameBase}.md`, bundle.markdown, 'text/markdown;charset=utf-8');
      setExportNotice(`Exported ${bundle.filenameBase}.md`);
    } else {
      downloadTextReport(`${bundle.filenameBase}.tex`, bundle.latex, 'application/x-tex;charset=utf-8');
      setExportNotice(`Exported ${bundle.filenameBase}.tex`);
    }
  }

  const reason = result?.reason_code ?? result?.error_code;
  const preview = mode === 'single' ? renderFormulaHtml(formula) : '';

  return (
    <section className="inspector-section inspector-contracts">
      <h3>Quick Verify</h3>
      <small>ad-hoc check · not frozen campaign</small>

      <div className="quick-verify-mode-bar">
        <button
          type="button"
          aria-pressed={track === 'certified'}
          className={track === 'certified' ? 'is-active' : undefined}
          disabled={busy}
          onClick={() => { setTrack('certified'); setResult(null); retryKey.current = ''; }}
        >
          Certified (Reviewed)
        </button>
        <button
          type="button"
          aria-pressed={track === 'auto_inferred'}
          className={track === 'auto_inferred' ? 'is-active' : undefined}
          disabled={busy}
          onClick={() => { setTrack('auto_inferred'); setIncludeLean(false); setResult(null); retryKey.current = ''; }}
        >
          Auto-Check (Context-Inferred)
        </button>
      </div>

      <div className="quick-verify-mode-bar">
        <button
          type="button"
          aria-pressed={mode === 'single'}
          className={mode === 'single' ? 'is-active' : undefined}
          disabled={busy}
          onClick={() => { setMode('single'); setResult(null); retryKey.current = ''; }}
        >
          Single rewrite
        </button>
        <button
          type="button"
          aria-pressed={mode === 'chain'}
          className={mode === 'chain' ? 'is-active' : undefined}
          disabled={busy}
          onClick={() => { setMode('chain'); setResult(null); retryKey.current = ''; }}
        >
          Derivation chain
        </button>
      </div>

      {mode === 'single' ? (
        <>
          <label htmlFor="quick-verify-rewrite">
            Proposed rewrite
            <textarea
              id="quick-verify-rewrite"
              name="proposed_rewrite"
              value={formula}
              maxLength={2048}
              disabled={busy}
              placeholder={'Proposed rewrite e.g. \\frac{1}{\\sqrt{d_k}} Q K^\\top'}
              onChange={e => {
                setFormula(e.target.value);
                setResult(null);
                retryKey.current = '';
              }}
            />
          </label>
          {formula && preview && (
            <div className="inspector-latex-math" dangerouslySetInnerHTML={{ __html: preview }} />
          )}
        </>
      ) : (
        <div className="quick-verify-chain-list">
          {chainSteps.map((step, index) => {
            const stepPreview = renderFormulaHtml(step.latex);
            return (
              <div key={step.id} className="quick-verify-chain-step">
                <div className="quick-verify-chain-step-head">
                  <label htmlFor={`qv-step-${step.id}`}>Step {index + 1}</label>
                  {chainSteps.length > 1 && (
                    <button type="button" disabled={busy} onClick={() => removeStep(step.id)}>
                      Remove
                    </button>
                  )}
                </div>
                <input
                  id={`qv-step-${step.id}`}
                  value={step.latex}
                  maxLength={2048}
                  disabled={busy}
                  placeholder={`Intermediate or target expression E_${index + 1}`}
                  onChange={e => updateStep(step.id, e.target.value)}
                />
                {step.latex && stepPreview && (
                  <div className="inspector-latex-math" dangerouslySetInnerHTML={{ __html: stepPreview }} />
                )}
              </div>
            );
          })}
          {chainSteps.length < 8 && (
            <button type="button" className="quick-verify-add-step" disabled={busy} onClick={addStep}>
              + Add derivation step
            </button>
          )}
        </div>
      )}

      <label className="quick-verify-lean-toggle" htmlFor="quick-verify-include-lean">
        <input
          id="quick-verify-include-lean"
          name="include_lean_export"
          type="checkbox"
          checked={includeLean}
          disabled={busy || track === 'auto_inferred'}
          onChange={e => { setIncludeLean(e.target.checked); setResult(null); retryKey.current = ''; }}
        />
        <span>
          {track === 'auto_inferred'
            ? 'Lean 4 export (Certified only)'
            : 'Export audited Lean 4 statement'}
        </span>
      </label>

      <button
        type="button"
        disabled={busy || !canRun}
        aria-describedby={verifyDisabledReason ? verifyHintId : undefined}
        onClick={() => void verify()}
      >
        {busy ? 'Checking…' : mode === 'chain' ? 'Verify Chain in Sandbox' : 'Verify in Sandbox'}
      </button>
      {verifyDisabledReason && (
        <p id={verifyHintId} className="m-0 text-[11px] text-muted-foreground">
          {verifyDisabledReason}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="wb-secondary-btn"
          disabled={busy}
          onClick={() => exportReport('md')}
        >
          Export .md
        </button>
        <button
          type="button"
          className="wb-secondary-btn"
          disabled={busy}
          onClick={() => exportReport('tex')}
        >
          Export .tex
        </button>
      </div>
      {exportNotice ? (
        <p className="m-0 text-[11px] text-muted-foreground">{exportNotice}</p>
      ) : null}

      {result && (
        <div aria-live="polite">
          <div>
            <strong>{result.outcome}</strong>
            {result.epistemic_track === 'auto_inferred_exploratory' && (
              <span className="quick-verify-pill is-unresolved"> · AUTO-INFERRED CONTEXT · UNREVIEWED</span>
            )}
            {result.epistemic_track === 'human_certified' && result.outcome === 'supported' && (
              <span className="quick-verify-pill is-discharged"> · HUMAN-CERTIFIED</span>
            )}
            {result.duration_ms !== undefined && <span> · {result.duration_ms} ms</span>}
            {result.failed_step_index != null && (
              <span> · failed at step {result.failed_step_index}</span>
            )}
          </div>
          {result.epistemic_track === 'auto_inferred_exploratory' && (
            <div className="quick-verify-exploratory-banner">
              <small>Exploratory only · not persisted as certified CheckResult · review symbols to lock</small>
              {result.inferred_assumptions && result.inferred_assumptions.length > 0 && (
                <div className="quick-verify-pills">
                  {result.inferred_assumptions.map(item => (
                    <span key={item.symbol} className="quick-verify-pill is-conditional">
                      {item.symbol}: {item.category}/{item.domain} ({item.source})
                    </span>
                  ))}
                </div>
              )}
              <button type="button" onClick={onReview}>Review &amp; Lock in Batch Review</button>
            </div>
          )}
          {result.outcome === 'unavailable' && requestError && (
            <div role="alert">
              <p>{requestError}</p>
              <button type="button" disabled={busy || !canRun} onClick={() => void verify()}>Retry</button>
            </div>
          )}
          {reason && <p>{reason} {result.missing_symbols?.join(', ')}</p>}

          {result.applied_assumptions && result.applied_assumptions.length > 0 && (
            <div className="quick-verify-pills">
              {result.applied_assumptions.map(item => (
                <span key={item} className="quick-verify-pill is-assumption">{item}</span>
              ))}
            </div>
          )}

          {result.domain_obligations && result.domain_obligations.length > 0 && (
            <div className="quick-verify-obligations">
              {result.domain_obligations.map(ob => (
                <div key={ob.obligation_id} className="quick-verify-obligation-row">
                  <code>{ob.predicate}({ob.expression})</code>
                  <span className={`quick-verify-pill is-${ob.status}`}>{ob.status}</span>
                </div>
              ))}
            </div>
          )}

          {result.steps && result.steps.length > 0 && (
            <ol className="quick-verify-trace">
              {result.steps.map(step => (
                <li key={step.step_index} className={`is-${step.outcome}`}>
                  <div>
                    <strong>Step {step.step_index} · {step.outcome}</strong>
                    <span> · {step.duration_ms} ms</span>
                  </div>
                  <code>{step.from_formula} ⇒ {step.to_formula}</code>
                  {step.error_code && <small>{step.error_code}</small>}
                  {step.counterexample != null && (
                    <pre>{JSON.stringify(step.counterexample, null, 2)}</pre>
                  )}
                </li>
              ))}
            </ol>
          )}

          {result.witness != null && <pre>{JSON.stringify(result.witness, null, 2)}</pre>}
          {result.counterexample != null && <pre>{JSON.stringify(result.counterexample, null, 2)}</pre>}

          {result.lean_export && (
            <div className="quick-verify-lean-card">
              <div className="quick-verify-lean-head">
                <strong>Lean 4 Statement Audit</strong>
                {result.lean_export.audit && (
                  <span className={`quick-verify-pill is-proof-${result.lean_export.audit.proof_status.toLowerCase()}`}>
                    {result.lean_export.audit.proof_status}
                  </span>
                )}
              </div>
              {result.lean_export.status === 'unsupported' ? (
                <p>{result.lean_export.error_code}: {result.lean_export.error_message}</p>
              ) : (
                <>
                  {result.lean_export.audit && (
                    <div className="quick-verify-pills">
                      <span className={`quick-verify-pill is-${result.lean_export.audit.declaration_fidelity.toLowerCase()}`}>
                        DECLARATION_FIDELITY: {result.lean_export.audit.declaration_fidelity}
                      </span>
                      <span className={`quick-verify-pill is-${result.lean_export.audit.draft_allowlist.toLowerCase()}`}>
                        DRAFT_ALLOWLIST: {result.lean_export.audit.draft_allowlist}
                      </span>
                    </div>
                  )}
                  {result.lean_export.audit && result.lean_export.audit.binder_table.length > 0 && (
                    <div className="quick-verify-binder-wrap">
                      <table className="quick-verify-binder-table">
                        <thead>
                          <tr><th>Binder</th><th>Type</th><th>Bin</th></tr>
                        </thead>
                        <tbody>
                          {result.lean_export.audit.binder_table.map((row, idx) => (
                            <tr key={`${row.name}-${idx}`}>
                              <td><code>{row.name}</code></td>
                              <td><code>{row.type_expr}</code></td>
                              <td><code>{row.bin}</code></td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  {result.lean_export.lean_code && (
                    <>
                      <pre>{result.lean_export.lean_code}</pre>
                      <button
                        type="button"
                        onClick={() => void copyLeanCode(result.lean_export?.lean_code ?? '')}
                      >
                        {copiedLean ? 'Copied Lean 4' : 'Copy Lean 4 draft'}
                      </button>
                    </>
                  )}
                </>
              )}
            </div>
          )}

          {(reason?.startsWith('UNRESOLVED_') || reason === 'CONTRADICTORY_DOMAIN') && (
            <button type="button" onClick={onReview}>Open Batch Review</button>
          )}
        </div>
      )}
    </section>
  );
}
