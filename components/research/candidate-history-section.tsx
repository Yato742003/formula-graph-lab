'use client';

import Link from 'next/link';
import { withContext } from '@/components/workspace-shell';
import { comparisonEvidence } from './move-panel-parsers';
import type { CandidateReceipt } from './move-panel-types';

export function CandidateHistorySection({
  candidateHistoryTotal,
  comparison,
  candidateHistoryState,
  onRefreshHistory,
  candidateHistory,
  params,
  receipt,
  busy,
  onSelectCandidate,
  onToggleComparison,
  requestedCandidateId,
  onLoadOlder,
  onClearComparison,
}: {
  candidateHistoryTotal: number;
  comparison: CandidateReceipt[];
  candidateHistoryState: 'loading' | 'loaded' | 'unavailable';
  onRefreshHistory: () => void;
  candidateHistory: CandidateReceipt[];
  params: URLSearchParams;
  receipt: CandidateReceipt | null;
  busy: boolean;
  onSelectCandidate: (candidate: CandidateReceipt) => void;
  onToggleComparison: (candidate: CandidateReceipt) => void;
  requestedCandidateId: string;
  onLoadOlder: () => void;
  onClearComparison: () => void;
}) {
  return (
    <section
      className="research-candidate-history"
      aria-label="Saved candidate history"
    >
      <header>
        <div>
          <strong>Saved candidates</strong>
          <small aria-live="polite">
            {candidateHistoryTotal} recorded · {comparison.length}/2
            selected to compare
          </small>
        </div>
        <button
          type="button"
          className="research-history-refresh"
          disabled={candidateHistoryState === 'loading'}
          onClick={onRefreshHistory}
        >
          Refresh
        </button>
      </header>
      {candidateHistoryState === 'loading' ? (
        <output aria-live="polite">Loading saved candidates…</output>
      ) : candidateHistoryState === 'unavailable' ? (
        <output aria-live="polite">
          Saved history is unavailable. No candidate was created by this
          request.
        </output>
      ) : candidateHistory.length === 0 ? (
        <div className="research-history-empty">
          <output aria-live="polite">No saved candidates yet.</output>
          <Link href={withContext('/proposals', params)}>Create a candidate</Link>
        </div>
      ) : (
        <ul>
          {candidateHistory.map((item) => (
            <li
              key={item.candidateId}
              className="research-candidate-row"
            >
              <button
                type="button"
                className="research-candidate-open"
                aria-pressed={receipt?.candidateId === item.candidateId}
                disabled={busy}
                onClick={() => onSelectCandidate(item)}
              >
                <span>
                  <strong>{item.operator.replaceAll('_', ' ')}</strong>
                  <small>
                    {item.semantics.replaceAll('_', ' ')} ·{' '}
                    {item.candidateId}
                  </small>
                  <time dateTime={item.createdAt}>
                    Recorded{' '}
                    {item.createdAt
                      .replace('T', ' ')
                      .replace(/\.\d{3}Z$/, ' UTC')}
                  </time>
                  {item.sourceProposalId ? (
                    <small>Compiled from proposal {item.sourceProposalId}</small>
                  ) : null}
                </span>
                <span>
                  {item.check
                    ? `Check: ${item.check.outcome}`
                    : 'No check'}
                  {' · '}
                  {item.admission
                    ? `Policy recorded: ${item.admission.outcome}`
                    : 'No policy decision'}
                  {item.numericalFixture
                    ? ` · Fixture: ${item.numericalFixture.outcome}`
                    : ''}
                </span>
              </button>
              <button
                type="button"
                className="research-candidate-compare-toggle"
                aria-pressed={comparison.some(
                  (selected) =>
                    selected.candidateId === item.candidateId,
                )}
                aria-label={`${comparison.some((selected) => selected.candidateId === item.candidateId) ? 'Remove' : 'Add'} ${item.operator.replaceAll('_', ' ')} candidate ${item.candidateId} to comparison`}
                disabled={
                  comparison.length >= 2 &&
                  !comparison.some(
                    (selected) =>
                      selected.candidateId === item.candidateId,
                  )
                }
                onClick={() => onToggleComparison(item)}
              >
                {comparison.some(
                  (selected) =>
                    selected.candidateId === item.candidateId,
                )
                  ? 'Selected'
                  : 'Compare'}
              </button>
            </li>
          ))}
        </ul>
      )}
      {requestedCandidateId && candidateHistoryState === 'loaded' ? (
        <output aria-live="polite">The linked candidate is not in the loaded history. Load older candidates to find it.</output>
      ) : null}
      {candidateHistoryState === 'loaded' &&
      candidateHistory.length < candidateHistoryTotal ? (
        <button
          type="button"
          className="research-history-more"
          disabled={busy}
          onClick={onLoadOlder}
        >
          Load older candidates
        </button>
      ) : null}
      {comparison.length ? (
        <section
          className="research-candidate-comparison"
          aria-label="Candidate comparison"
        >
          <header>
            <div>
              <strong>Evidence comparison</strong>
              <small>
                Recorded structure and checks · no quality ranking
              </small>
            </div>
            <button type="button" onClick={onClearComparison}>
              Clear
            </button>
          </header>
          {comparison.length === 1 ? (
            <p>
              Select one more saved candidate to compare its lineage and
              recorded evidence.
            </p>
          ) : null}
          {comparison.length === 2 ? (
            <div className="research-benchmark-scorecard" aria-label="Candidate comparison scorecard">
              <div className="research-scorecard-header">
                <div>
                  <strong>Verification & Protocol Scorecard</strong>
                  <small>Side-by-side delta between selected candidates</small>
                </div>
                <span className="research-scorecard-badge">2 Candidates Active</span>
              </div>
              <div className="research-scorecard-grid">
                <div className="scorecard-metric-card">
                  <span className="scorecard-metric-label">Checker Outcome</span>
                  <div className="scorecard-metric-comparison">
                    <span className="metric-val">{comparison[0].check?.outcome ?? 'None'}</span>
                    <span className="metric-sep">vs</span>
                    <span className="metric-val">{comparison[1].check?.outcome ?? 'None'}</span>
                  </div>
                  <span className="scorecard-metric-status">
                    {comparison[0].check?.outcome === comparison[1].check?.outcome
                      ? 'Identical check outcome'
                      : 'Different verification outcomes'}
                  </span>
                </div>
                <div className="scorecard-metric-card">
                  <span className="scorecard-metric-label">Unresolved Obligations</span>
                  <div className="scorecard-metric-comparison">
                    <span className="metric-val">{comparison[0].obligations.filter((o) => o.status === 'unresolved').length}</span>
                    <span className="metric-sep">vs</span>
                    <span className="metric-val">{comparison[1].obligations.filter((o) => o.status === 'unresolved').length}</span>
                  </div>
                  <span className="scorecard-metric-status">
                    Delta: {comparison[1].obligations.filter((o) => o.status === 'unresolved').length - comparison[0].obligations.filter((o) => o.status === 'unresolved').length} unresolved
                  </span>
                </div>
                <div className="scorecard-metric-card">
                  <span className="scorecard-metric-label">Holdout Eval</span>
                  <div className="scorecard-metric-comparison">
                    <span className="metric-val font-mono">{comparison[0].researchCase?.holdoutMean ?? 'Locked'}</span>
                    <span className="metric-sep">vs</span>
                    <span className="metric-val font-mono">{comparison[1].researchCase?.holdoutMean ?? 'Locked'}</span>
                  </div>
                  <span className="scorecard-metric-status">Protocol search holdout</span>
                </div>
              </div>
            </div>
          ) : null}
          <div className="research-candidate-comparison-grid">
            {comparison.map((item, index) => (
              <article
                key={item.candidateId}
                aria-label={`Candidate ${index + 1}`}
              >
                <header>
                  <div>
                    <p>Candidate {index + 1}</p>
                    <code>{item.candidateId}</code>
                  </div>
                  <span className="research-candidate-semantics">
                    {item.semantics.replaceAll('_', ' ')}
                  </span>
                </header>
                <section
                  className="research-evidence-summary"
                  aria-label="Evidence status"
                >
                  {comparisonEvidence(item).map((status) => (
                    <div key={status.label} data-state={status.state}>
                      <small>{status.label}</small>
                      <strong>{status.value}</strong>
                    </div>
                  ))}
                </section>
                <dl>
                  <div>
                    <dt>Transformation</dt>
                    <dd>{item.operator.replaceAll('_', ' ')}</dd>
                  </div>
                  <div>
                    <dt>Frozen ProblemSpec</dt>
                    <dd>{item.specId}</dd>
                  </div>
                  <div>
                    <dt>Reviewed mapping</dt>
                    <dd>{item.mappingId ?? 'Not recorded'}</dd>
                  </div>
                  <div>
                    <dt>Parents</dt>
                    <dd className="research-parent-chips">
                      {item.parents.length
                        ? item.parents.map((parent) => (
                            <code key={parent}>{parent}</code>
                          ))
                        : 'None recorded'}
                    </dd>
                  </div>
                  <div>
                    <dt>Open obligations</dt>
                    <dd>
                      {item.obligations.length ? (
                        <ul className="research-obligation-list">
                          {item.obligations.map((entry) => (
                            <li key={entry.name}>
                              <span>
                                {entry.name.replaceAll('_', ' ')}
                              </span>
                              <span className="research-obligation-status" data-state={entry.status}>
                                {entry.status.replaceAll('_', ' ')}
                              </span>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        'None recorded'
                      )}
                    </dd>
                  </div>
                  {item.check ? (
                    <div>
                      <dt>Check scope</dt>
                      <dd>
                        {item.check.scope.replaceAll('_', ' ')} · domain{' '}
                        {item.check.domain.replaceAll('_', ' ')}
                      </dd>
                    </div>
                  ) : null}
                  {item.admission ? (
                    <div>
                      <dt>Recorded policy rule</dt>
                      <dd>{item.admission.ruleId}</dd>
                    </div>
                  ) : null}
                </dl>
              </article>
            ))}
          </div>
          {new Set(comparison.map((item) => item.specId)).size > 1 ? (
            <p role="note">
              Different frozen ProblemSpecs are selected. Their outcomes
              are not directly comparable across objectives.
            </p>
          ) : null}
          <p>
            These records do not establish model quality, latency,
            memory, or a winning candidate.
          </p>
        </section>
      ) : null}
    </section>
  );
}
