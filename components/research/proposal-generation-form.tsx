'use client';

import { useEffect, useRef, useState } from 'react';
import {
  clearPendingProposalKey,
  getProposalGenerationKey,
  parseProposalGenerationCapability,
  PendingProposalIntentMismatch,
  record,
} from './move-panel-parsers';
import type {
  ProblemOption,
  ProposalEquationSource,
  ProposalGenerationCapability,
} from './move-panel-types';

export function ProposalGenerationForm({
  spec,
  onCreated,
}: {
  spec?: ProblemOption;
  onCreated: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [sources, setSources] = useState<ProposalEquationSource[]>([]);
  const [sourceState, setSourceState] = useState<'idle' | 'loading' | 'loaded' | 'unavailable'>('idle');
  const [capability, setCapability] = useState<ProposalGenerationCapability | null>(null);
  const [capabilityState, setCapabilityState] = useState<'idle' | 'loading' | 'loaded' | 'unavailable'>('idle');
  const [selected, setSelected] = useState<string[]>([]);
  const [question, setQuestion] = useState('');
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [uncertain, setUncertain] = useState(false);
  const inFlight = useRef(false);
  const pendingKey = useRef<string | null>(null);

  useEffect(() => {
    if (!expanded || !spec) return;
    const controller = new AbortController();
    void (async () => {
      setCapabilityState('loading');
      setCapability(null);
      setSourceState('idle');
      setSources([]);
      setSelected([]);
      try {
        const capabilityResponse = await fetch(
          '/api/research/proposals/capabilities',
          { cache: 'no-store', signal: controller.signal },
        );
        if (!capabilityResponse.ok) throw new Error('Proposal provider readiness unavailable.');
        const parsedCapability = parseProposalGenerationCapability(
          await capabilityResponse.json(),
        );
        if (controller.signal.aborted) return;
        setCapability(parsedCapability);
        setCapabilityState('loaded');
        if (parsedCapability.state !== 'configured') return;

        setSourceState('loading');
        const response = await fetch(
          '/api/research/lineage/sources?kind=equation&limit=100&offset=0',
          { cache: 'no-store', signal: controller.signal },
        );
        if (!response.ok) throw new Error('Equation source list unavailable.');
        const value: unknown = await response.json();
        if (!record(value) || !Array.isArray(value.items)) throw new Error('Invalid equation source list.');
        const parsed = value.items.flatMap((item): ProposalEquationSource[] => {
          if (
            !record(item) || typeof item.id !== 'string' || typeof item.paper_id !== 'string' ||
            !Number.isInteger(item.version) || typeof item.anchor !== 'string' ||
            typeof item.source_span_id !== 'string' ||
            !/^span_[A-Za-z0-9_-]{1,600}$/.test(item.source_span_id) ||
            typeof item.latex !== 'string' || !Array.isArray(item.symbol_refs)
          ) return [];
          const symbols = item.symbol_refs.flatMap((symbol): ProposalEquationSource['symbols'] =>
            record(symbol) && typeof symbol.id === 'string' && typeof symbol.notation === 'string'
              ? [{ id: symbol.id, notation: symbol.notation }]
              : [],
          );
          return [{
            id: item.id,
            paperId: item.paper_id,
            version: item.version as number,
            anchor: item.anchor,
            sourceSpanId: item.source_span_id,
            latex: item.latex,
            symbols,
          }];
        });
        if (!controller.signal.aborted) {
          setSources(parsed);
          setSourceState('loaded');
        }
      } catch {
        if (!controller.signal.aborted) {
          setCapability(null);
          setCapabilityState('unavailable');
          setSourceState('unavailable');
        }
      }
    })();
    return () => controller.abort();
  }, [expanded, spec]);

  async function generate() {
    if (inFlight.current || !consent || !spec || selected.length < 2 || !question.trim()) return;
    inFlight.current = true;
    setBusy(true);
    setNotice('Sending the selected context to OpenAI for one bounded proposal attempt sequence…');
    setUncertain(false);
    let requestOutcomeUncertain = false;
    let preservePendingRequest = false;
    try {
      const selectedSources = sources.filter((source) => selected.includes(source.id));
      const body = JSON.stringify({
        spec_id: spec.specId,
        parent_ids: selectedSources.map((source) => source.id),
        source_span_ids: selectedSources.map((source) => source.sourceSpanId),
        research_question: question.trim(),
      });
      let idempotencyKey: string;
      try {
        idempotencyKey = pendingKey.current ?? await getProposalGenerationKey(body);
      } catch (error) {
        if (error instanceof PendingProposalIntentMismatch) preservePendingRequest = true;
        throw error;
      }
      pendingKey.current = idempotencyKey;
      requestOutcomeUncertain = true;
      const response = await fetch('/api/research/proposals/generate', {
        method: 'POST',
        headers: {
          'content-type': 'application/json',
          'x-idempotency-key': idempotencyKey,
        },
        body,
      });
      const result: unknown = await response.json().catch(() => null);
      if (!response.ok || !record(result) || !record(result.proposal) ||
          typeof result.proposal.proposal_id !== 'string' ||
          result.proposal.review_state !== 'pending') {
        const reason = record(result) && record(result.detail) && typeof result.detail.reason === 'string'
          ? result.detail.reason
          : null;
        const code = record(result) && record(result.detail) && typeof result.detail.code === 'string'
          ? result.detail.code
          : null;
        const noProviderCall = reason !== null && [
          'PROPOSAL_GENERATION_DISABLED',
          'PROPOSAL_PROVIDER_NOT_CONFIGURED',
          'PROPOSAL_COST_LIMIT_NOT_CONFIGURED',
          'PROPOSAL_COST_CAP_WOULD_BE_EXCEEDED',
          'PROPOSAL_DAILY_CAP_WOULD_BE_EXCEEDED',
          'PROPOSAL_PROMPT_SIZE_INVALID',
          'PROPOSAL_TOKEN_LIMIT_INVALID',
        ].includes(reason) || code === 'PROPOSAL_DAILY_CAP_EXCEEDED' ||
          (typeof result === 'object' && result !== null && 'detail' in result &&
            typeof result.detail === 'string' && result.detail.toLowerCase().includes('disabled'));
        requestOutcomeUncertain = response.ok ||
          code === 'PROPOSAL_GENERATION_IN_PROGRESS' ||
          code === 'PROPOSAL_RETRY_LIMIT_REACHED' ||
          (response.status >= 500 && !noProviderCall);
        const detail = record(result) && record(result.detail) && typeof result.detail.code === 'string'
          ? reason ?? result.detail.code
          : record(result) && typeof result.detail === 'string'
            ? result.detail
            : `Proposal generation unavailable (${response.status}).`;
        throw new Error(detail);
      }
      pendingKey.current = null;
      clearPendingProposalKey();
      setNotice('Saved as an untrusted proposal · pending human review. No proof, benchmark, or verification was created.');
      setQuestion('');
      setSelected([]);
      setConsent(false);
      onCreated();
    } catch (error) {
      setUncertain(requestOutcomeUncertain);
      if (!requestOutcomeUncertain && !preservePendingRequest) {
        pendingKey.current = null;
        clearPendingProposalKey();
      }
      const detail = error instanceof Error ? error.message : 'Proposal generation failed.';
      setNotice(preservePendingRequest
        ? detail
        : requestOutcomeUncertain
          ? `${detail} Check proposal history before requesting another generation; the provider may have completed the request.`
          : `${detail} No provider request was made. Review the inputs or server configuration before trying again.`);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  const ready = Boolean(spec && capability?.state === 'configured' &&
    sourceState === 'loaded' && selected.length >= 2 &&
    question.trim() && consent && !busy && !uncertain);
  function allowNewPaidAttempt() {
    pendingKey.current = null;
    clearPendingProposalKey();
    setUncertain(false);
    setNotice('A new request will have a new key and may incur another provider charge. Reconfirm consent before sending.');
    setConsent(false);
  }
  return (
    <section className="research-proposal-generator" aria-label="Generate an AI proposal">
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}
        disabled={busy}
      >
        {expanded ? 'Close AI proposal generator' : 'Draft a research hypothesis with AI'}
      </button>
      {!expanded ? (
        <p>Optional AI draft · no automatic approval, verification, or experiment.</p>
      ) : <>
      <h3>Explore a research hypothesis</h3>
      <p>
        The model may suggest one declared feature-map mixture. It cannot approve it,
        verify it, alter your ProblemSpec, or run an experiment.
      </p>
      {!spec ? <output>No frozen ProblemSpec with this transformation is available.</output> : (
        <p>Frozen scope: <code>{spec.specId}</code> · {spec.task}</p>
      )}
      {!spec ? <output>No equation sources were loaded or sent.</output> : null}
      {spec && capabilityState === 'loading' ? (
        <output aria-live="polite">Checking provider configuration and request cap…</output>
      ) : null}
      {spec && capabilityState === 'unavailable' ? (
        <output aria-live="polite">Provider readiness is unavailable. Equation sources were not loaded or sent.</output>
      ) : null}
      {spec && capabilityState === 'loaded' && capability?.state !== 'configured' ? (
        <div className="space-y-1">
          <output aria-live="polite">
            AI proposal generation is {capability?.state === 'disabled'
              ? 'disabled'
              : capability?.state === 'provider_not_configured'
                ? 'missing provider configuration'
                : capability?.state === 'budget_not_configured'
                  ? 'missing its cost limits'
                  : 'not fully configured'}. No equation sources were loaded or sent.
          </output>
          <p className="text-xs text-muted-foreground">
            Continue using the deterministic Candidate builder above without an AI model. Operators can enable AI drafting by setting <code>FGL_ENABLE_PROPOSALS</code>, <code>FGL_ENABLE_PROPOSAL_GENERATION</code>, model, and cost limits.
          </p>
        </div>
      ) : null}
      {capability?.state === 'configured' ? (
        <>
      <p className="research-proposal-cost-disclosure">
        OpenAI · <code>{capability.model}</code> · per-generation ceiling ${capability.maxGenerationCostUsd}
        {' '}(includes up to 3 provider calls) · daily workspace ceiling ${capability.dailyMaxCostUsd}.
        {' '}Available daily budget may be lower. Configuration is present; credentials are checked only when a request is sent.
      </p>
      <fieldset disabled={busy || uncertain || sourceState !== 'loaded' || !spec}>
        <legend>Select 2–8 stored equation parents</legend>
        {sourceState === 'loading' ? <output>Loading source equations…</output> : null}
        {sourceState === 'unavailable' ? <output>Equation sources are unavailable; nothing was sent.</output> : null}
        {sourceState === 'loaded' && sources.length === 0 ? <output>No equations with stored HTML anchors are available.</output> : null}
        <ul>
          {sources.map((source) => {
            const checked = selected.includes(source.id);
            return (
              <li key={source.id}>
                <label>
                  <input
                    type="checkbox"
                    aria-label={`${source.paperId} v${source.version} ${source.anchor}`}
                    checked={checked}
                    disabled={!checked && selected.length >= 8}
                    onChange={() => setSelected((current) => checked
                      ? current.filter((id) => id !== source.id)
                      : [...current, source.id])}
                  />
                  <span>
                    <strong>{source.paperId} v{source.version} · {source.anchor}</strong>
                    <code>{source.latex}</code>
                    <small>{source.symbols.map((symbol) => symbol.notation).join(', ') || 'No linked symbols'}</small>
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
      </fieldset>
      <label htmlFor="proposal-gen-question">
        Research question
        <textarea
          id="proposal-gen-question"
          name="research_question"
          value={question}
          maxLength={1000}
          onChange={(event) => setQuestion(event.target.value)}
          disabled={busy || uncertain || !spec}
          placeholder="What mathematical hypothesis should this mixture explore?"
        />
      </label>
      <label className="research-proposal-consent">
        <input
          type="checkbox"
          checked={consent}
          onChange={(event) => setConsent(event.target.checked)}
          disabled={busy || uncertain || !spec || selected.length < 2 || !question.trim()}
        />
        <span>
          I agree to send this question, the selected equations and symbol IDs, and the
          frozen ProblemSpec summary to OpenAI. I will not include confidential material.
        </span>
      </label>
      <p className="research-move-note">
        The ceiling above is checked before provider calls. The model response is only
        a proposal; review its sources and assumptions yourself. It has no calibrated
        confidence score; only the separate checker can report scoped verification evidence.
      </p>
      <button type="button" disabled={!ready} onClick={() => void generate()}>
        {busy ? 'Generating proposal…' : uncertain ? 'Check proposal history before retrying' : 'Generate one proposal'}
      </button>
      {uncertain ? (
        <button type="button" disabled={busy} onClick={allowNewPaidAttempt}>
          I checked history — allow a new paid attempt
        </button>
      ) : null}
      {notice ? <output aria-live="polite">{notice}</output> : null}
        </>
      ) : null}
      </>}
    </section>
  );
}
