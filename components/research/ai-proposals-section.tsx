'use client';

import type { ProposalView } from '@/lib/research-view';
import type { ProblemOption } from './move-panel-types';
import { ProposalGenerationForm } from './proposal-generation-form';
import { ProposalSourceEvidence } from './proposal-source-evidence';

export function AiProposalsSection({
  proposalState,
  proposalTotal,
  proposals,
  selectedSpec,
  onRefreshProposals,
  proposalReviewNotes,
  onChangeProposalReviewNote,
  proposalReviewBusy,
  onReviewProposal,
  busy,
  onCompileProposal,
  proposalReviewNotices,
}: {
  proposalState: 'loading' | 'loaded' | 'unavailable';
  proposalTotal: number;
  proposals: ProposalView[];
  selectedSpec?: ProblemOption;
  onRefreshProposals: () => void;
  proposalReviewNotes: Record<string, string>;
  onChangeProposalReviewNote: (proposalId: string, notes: string) => void;
  proposalReviewBusy: string | null;
  onReviewProposal: (
    proposal: ProposalView,
    decision: 'accept_for_compilation' | 'reject',
  ) => Promise<void>;
  busy: boolean;
  onCompileProposal: (proposal: ProposalView) => Promise<void>;
  proposalReviewNotices: Record<string, string>;
}) {
  return (
    <section
      className="research-candidate-history"
      aria-label="Saved AI proposals"
    >
      <header>
        <div>
          <strong>AI proposals</strong>
          <small aria-live="polite">
            {proposalState === 'loaded'
              ? `${proposalTotal} recorded · unreviewed drafts`
              : proposalState === 'loading'
                ? 'Loading proposal history…'
                : 'Proposal history unavailable'}
          </small>
        </div>
        <button
          type="button"
          className="research-history-refresh"
          disabled={proposalState === 'loading'}
          onClick={onRefreshProposals}
        >
          Refresh
        </button>
      </header>
      <ProposalGenerationForm
        spec={selectedSpec}
        onCreated={onRefreshProposals}
      />
      {proposalState === 'loading' ? (
        <output aria-live="polite">Loading saved AI proposals…</output>
      ) : proposalState === 'unavailable' ? (
        <output aria-live="polite">
          Proposal history is unavailable. Existing candidates and checks are unchanged.
        </output>
      ) : proposals.length === 0 ? (
        <output aria-live="polite">
          No saved proposals yet. Generated drafts will appear here for human review.
        </output>
      ) : (
        <ul>
          {proposals.map((proposal) => (
            <li key={proposal.proposalId}>
              <article>
                <p>
                  <strong>
                    {proposal.review?.decision === 'accept_for_compilation'
                      ? 'Human accepted for compilation only'
                      : proposal.review?.decision === 'reject'
                        ? 'Human rejected · final for this proposal'
                        : 'AI-proposed · pending human review'}
                  </strong>{' '}
                  <code>{proposal.proposalId}</code>
                </p>
                <p>
                  {proposal.operator} v{proposal.operatorVersion} ·{' '}
                  {proposal.semantics.replaceAll('_', ' ')}
                </p>
                <p>ProblemSpec: <code>{proposal.specId}</code></p>
                <p className="research-parent-chips">Parents: {proposal.parents.map((parent) => <code key={parent}>{parent}</code>)}</p>
                <details>
                  <summary>Proposal rationale, assumptions, and source IDs</summary>
                  <p>{proposal.rationale}</p>
                  <p>Expected effect: {proposal.expectedEffect}</p>
                  <p>Proposed assumptions — not discharged:</p>
                  {proposal.assumptions.length ? (
                    <ul>{proposal.assumptions.map((assumption) => <li key={assumption}>{assumption}</li>)}</ul>
                  ) : <p>None stated.</p>}
                  <p>Source evidence:</p>
                  <ul>
                    {proposal.sourceRefs.map((source) => (
                      <ProposalSourceEvidence key={source.id} source={source} />
                    ))}
                  </ul>
                  <pre>{JSON.stringify(proposal.transform, null, 2)}</pre>
                </details>
                <p>
                  This is an untrusted proposal, not a candidate or verification result. It does not alter policy or authorize a run.
                </p>
                <p>
                  No calibrated confidence score is available; use the separate scoped checker and review the cited sources.
                </p>
                {proposal.review ? (
                  <p>
                    Review by {proposal.review.reviewerRole} ·{' '}
                    {proposal.review.reviewedAt}: {proposal.review.notes}
                  </p>
                ) : (
                  <div className="research-proposal-review">
                    <label htmlFor={`proposal-review-notes-${proposal.proposalId}`}>
                      Human review rationale
                      <textarea
                        id={`proposal-review-notes-${proposal.proposalId}`}
                        name="proposal_review_notes"
                        value={proposalReviewNotes[proposal.proposalId] ?? ''}
                        maxLength={2000}
                        placeholder="State why this draft is acceptable for bounded compilation or why it is rejected…"
                        onChange={(event) =>
                          onChangeProposalReviewNote(proposal.proposalId, event.target.value)
                        }
                        disabled={proposalReviewBusy === proposal.proposalId}
                      />
                    </label>
                    {!proposalReviewNotes[proposal.proposalId]?.trim() ? (
                      <small className="text-muted-foreground">
                        Enter a brief rationale above to enable Accept or Reject.
                      </small>
                    ) : null}
                    <div>
                      <button
                        type="button"
                        disabled={!proposalReviewNotes[proposal.proposalId]?.trim() || proposalReviewBusy !== null}
                        onClick={() => void onReviewProposal(proposal, 'accept_for_compilation')}
                      >
                        Accept for compilation only
                      </button>
                      <button
                        type="button"
                        disabled={!proposalReviewNotes[proposal.proposalId]?.trim() || proposalReviewBusy !== null}
                        onClick={() => void onReviewProposal(proposal, 'reject')}
                      >
                        Reject proposal
                      </button>
                    </div>
                  </div>
                )}
                {proposal.review?.decision === 'accept_for_compilation' ? (
                  <button
                    type="button"
                    disabled={busy || proposalReviewBusy !== null}
                    onClick={() => void onCompileProposal(proposal)}
                  >
                    Compile this stored proposal
                  </button>
                ) : null}
                {proposalReviewNotices[proposal.proposalId] ? (
                  <output aria-live="polite">
                    {proposalReviewNotices[proposal.proposalId]}
                  </output>
                ) : null}
              </article>
            </li>
          ))}
        </ul>
      )}
      {proposalState === 'loaded' && proposalTotal > proposals.length ? (
        <p className="research-move-note">
          Showing the newest {proposals.length} of {proposalTotal} proposals.
        </p>
      ) : null}
    </section>
  );
}
