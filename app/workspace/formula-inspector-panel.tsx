'use client';

import Link from 'next/link';
import type { Dispatch, SetStateAction } from 'react';
import {
  BookOpenText,
  Braces,
  Check,
  Copy,
  FileCode2,
  GitBranch,
  PanelRightClose,
  ShieldCheck,
} from 'lucide-react';
import BatchContractReviewPanel from '@/components/batch-contract-review-panel';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { withContext } from '@/components/workspace-shell';
import { renderFormulaHtml } from '@/app/evidence-graph-viewport';
import type { EvidenceGraphNode, EvidenceSearchHit } from '@/lib/import-types';
import type { PaperProvenanceContext } from '@/lib/report-export';
import type { LineageView } from '@/lib/research-view';
import { LineageSourceRefs } from './lineage-source-refs';
import type { InspectorRecord } from './types';

export function FormulaInspectorPanel({
  stage,
  inspector,
  hasPersistedGraph,
  isQuickGraph,
  activeViewTab,
  paperId,
  copiedLatex,
  onCopyLatex,
  onCollapseRight,
  workspaceParams,
  selectCompatibilityView,
  selectPrimaryView,
  selectedEquationUuid,
  selectedEvidence,
  selectedSearchHit,
  acceptedContractsByEq,
  onUpdateAcceptedContracts,
  onRefreshPersistedGraph,
  onBumpContractSyncTick,
  paperProvenance,
  lineageRelations,
  selectedLineageId,
  onSelectLineageId,
  reviewNotes,
  onChangeReviewNote,
  isReviewingLineageId,
  onReviewLineage,
}: {
  stage?: 'graph' | 'spec' | 'compatibility';
  inspector: InspectorRecord | null;
  hasPersistedGraph: boolean;
  isQuickGraph: boolean;
  activeViewTab: 'lineage' | 'spec' | 'compat';
  paperId: string;
  copiedLatex: boolean;
  onCopyLatex: (copied: boolean) => void;
  onCollapseRight: () => void;
  workspaceParams: URLSearchParams;
  selectCompatibilityView: () => void;
  selectPrimaryView: (view: 'papers' | 'research') => void;
  selectedEquationUuid: string | null;
  selectedEvidence: EvidenceGraphNode | null;
  selectedSearchHit: EvidenceSearchHit | null;
  acceptedContractsByEq: Record<string, Record<string, { category: string; shape: string }>>;
  onUpdateAcceptedContracts: Dispatch<
    SetStateAction<Record<string, Record<string, { category: string; shape: string }>>>
  >;
  onRefreshPersistedGraph: () => void;
  onBumpContractSyncTick: () => void;
  paperProvenance?: PaperProvenanceContext;
  lineageRelations: LineageView[];
  selectedLineageId: string | null;
  onSelectLineageId: (id: string) => void;
  reviewNotes: Record<string, string>;
  onChangeReviewNote: (edgeId: string, note: string) => void;
  isReviewingLineageId: string | null;
  onReviewLineage: (lineageId: string, decision: 'reviewed' | 'rejected') => Promise<void>;
}) {
  const handleContractsLoaded = (
    equationUuid: string,
    summaries: Array<{
      symbol: string;
      approved: boolean;
      category: string;
      shape?: string | null;
    }>,
  ) => {
    const accepted: Record<string, { category: string; shape: string }> = {};
    for (const row of summaries) {
      if (row.approved) {
        accepted[row.symbol] = {
          category: row.category,
          shape: row.shape ? `[${row.shape}]` : row.category === 'scalar' ? 'scalar' : 'n/a',
        };
      }
    }
    onUpdateAcceptedContracts((prev) => ({
      ...prev,
      [equationUuid]: accepted,
    }));
  };

  return (
    <>
      {inspector ? (
        <>
          {!stage ? (
            <div className="panel-heading inspector-heading">
              <div>
                <p className="eyebrow">Inspector</p>
                <h2>{inspector.label}</h2>
              </div>
              <div className="panel-heading-actions">
                <span className={`type-token type-${inspector.tone}`}>
                  {inspector.kind}
                </span>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="panel-collapse-btn"
                  onClick={onCollapseRight}
                  title="Collapse inspector"
                  aria-label="Collapse inspector"
                >
                  <PanelRightClose size={15} />
                </Button>
              </div>
            </div>
          ) : null}

          <div className="formula-display">
            <div className="flex items-center justify-between pb-1">
              <p className="m-0">
                {hasPersistedGraph
                  ? 'Extracted expression'
                  : 'Canonical expression'}
              </p>
              {inspector.expression ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="h-6 px-2 text-[11px] gap-1 text-muted-foreground hover:text-foreground hover:bg-background/80"
                  onClick={() => {
                    navigator.clipboard?.writeText(inspector.expression)
                      .then(() => {
                        onCopyLatex(true);
                        setTimeout(() => onCopyLatex(false), 1500);
                      })
                      .catch(() => onCopyLatex(false));
                  }}
                  title="Copy LaTeX / expression to clipboard"
                >
                  {copiedLatex ? (
                    <>
                      <Check size={12} className="text-emerald-800" />
                      <span className="text-emerald-800 font-medium">Copied</span>
                    </>
                  ) : (
                    <>
                      <Copy size={12} />
                      <span>Copy LaTeX</span>
                    </>
                  )}
                </Button>
              ) : null}
            </div>
            {(() => {
              const isMath =
                inspector.kind === 'Equation' || !hasPersistedGraph;
              const latexHtml = isMath
                ? renderFormulaHtml(inspector.expression)
                : null;
              return latexHtml ? (
                <div
                  className="inspector-latex-math"
                  dangerouslySetInnerHTML={{ __html: latexHtml }}
                />
              ) : (
                <code>{inspector.expression}</code>
              );
            })()}
            {!isQuickGraph ? (
              <div className="flex items-center gap-1.5 pt-2 border-t border-border/40 mt-2.5">
                {stage ? (
                  <>
                    {stage !== 'compatibility' && (
                      <Link
                        href={withContext('/compatibility', workspaceParams)}
                        className="inline-flex items-center justify-center h-7 px-2 rounded-md border border-border/60 bg-background hover:bg-muted text-xs gap-1.5 flex-1 font-medium hover:border-primary/50 transition-colors whitespace-nowrap min-w-0"
                        title="Open compatibility; select and review a mapping there"
                      >
                        <ShieldCheck size={13} className="text-primary shrink-0" />
                        <span className="truncate">Port Check</span>
                      </Link>
                    )}
                    <Link
                      href={withContext('/spec', workspaceParams)}
                      className="inline-flex items-center justify-center h-7 px-2 rounded-md border border-border/60 bg-background hover:bg-muted text-xs gap-1.5 flex-1 font-medium hover:border-primary/50 transition-colors whitespace-nowrap min-w-0"
                      title="Open the research question and experiment manifest"
                    >
                      <FileCode2 size={13} className="text-primary shrink-0" />
                      <span className="truncate">Spec</span>
                    </Link>
                  </>
                ) : (
                  <>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-7 px-2 text-xs gap-1.5 flex-1 font-medium hover:border-primary/50 transition-colors whitespace-nowrap min-w-0"
                      onClick={() => {
                        selectCompatibilityView();
                      }}
                      title="Open compatibility; select and review a mapping there"
                    >
                      <ShieldCheck size={13} className="text-primary shrink-0" />
                      <span className="truncate">Port Check</span>
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-7 px-2 text-xs gap-1.5 flex-1 font-medium hover:border-primary/50 transition-colors whitespace-nowrap min-w-0"
                      onClick={() => {
                        selectPrimaryView('research');
                      }}
                      title="Open the research question and experiment manifest"
                    >
                      <FileCode2 size={13} className="text-primary shrink-0" />
                      <span className="truncate">Spec</span>
                    </Button>
                  </>
                )}
              </div>
            ) : null}
          </div>

          {inspector.formulaAnalysis ? (() => {
            const formulaAnalysis = inspector.formulaAnalysis;
            const acceptedMap = selectedEquationUuid
              ? (acceptedContractsByEq[selectedEquationUuid] ?? {})
              : {};
            const displayedContracts = formulaAnalysis.contracts.map((contract) => {
              const reviewed = acceptedMap[contract.name];
              return reviewed
                ? {
                    ...contract,
                    category: reviewed.category,
                    shape: reviewed.shape,
                    reviewRequired: false,
                    reviewed: true,
                  }
                : { ...contract, reviewed: false };
            });
            const allReviewed =
              displayedContracts.length > 0 && displayedContracts.every((c) => c.reviewed);
            const anyReviewed = displayedContracts.some((c) => c.reviewed);
            const anyPendingReview = displayedContracts.some((c) => c.reviewRequired);
            const headerStatus = allReviewed
              ? 'reviewed'
              : anyPendingReview
                ? formulaAnalysis.status
                : anyReviewed
                  ? 'partially reviewed'
                  : formulaAnalysis.status;
            return (
              <section className="inspector-section formula-identity">
                <div className="section-title">
                  <h2>Formula identity</h2>
                  <span>{headerStatus}</span>
                </div>
                <code
                  className="canonical-hash"
                  title="Stable canonical SHA-256"
                >
                  {formulaAnalysis.canonicalHash}
                </code>
                <div
                  className="contract-grid"
                  aria-label="Inferred symbol contracts"
                >
                  {displayedContracts.map((contract) => (
                    <div key={contract.name}>
                      <code>{contract.name}</code>
                      <span>{contract.category}</span>
                      <b>{contract.shape}</b>
                      <i
                        title={
                          contract.reviewed
                            ? 'Human-reviewed symbol contract accepted'
                            : `${Math.round(contract.inferenceConfidence * 100)}% inference confidence`
                        }
                      >
                        {contract.reviewed
                          ? 'reviewed'
                          : contract.reviewRequired
                            ? 'review required'
                            : 'inferred'}
                      </i>
                    </div>
                  ))}
                </div>
                <p className="formula-readiness">
                  {allReviewed
                    ? 'Human-reviewed symbol contracts recorded; immutable extraction snapshot preserved.'
                    : anyPendingReview || (formulaAnalysis.requiresReview && !anyReviewed)
                      ? 'The inferred contract needs human review; confidence never counts as confirmation.'
                      : formulaAnalysis.issueCount > 0
                        ? `${formulaAnalysis.issueCount} unresolved type or domain ${isQuickGraph ? 'condition(s)' : 'obligation(s)'}.`
                        : `Domain ${formulaAnalysis.domainStatus}; no human confirmation is implied.`}
                </p>
              </section>
            );
          })() : null}

          {isQuickGraph ? (
            selectedEvidence?.kind === 'Equation' ? (
              <section className="inspector-section space-y-2" aria-label="Quick workbench steps">
                <div className="section-title">
                  <h2>Step 2 &amp; Step 3 · Variables &amp; Derivation</h2>
                  <span className="wb-inline-note">Step 4 · Export Report below</span>
                </div>
                <BatchContractReviewPanel
                  key={selectedEvidence.uuid}
                  equation={selectedEvidence.uuid}
                  paperProvenance={paperProvenance}
                  onContractsApproved={() => {
                    onBumpContractSyncTick();
                    onRefreshPersistedGraph();
                  }}
                  onContractsLoaded={(summaries) =>
                    handleContractsLoaded(selectedEvidence.uuid, summaries)
                  }
                />
              </section>
            ) : (
              <section className="inspector-section" aria-label="Quick workbench guide">
                <div className="section-title">
                  <h2>Quick Workbench Guide</h2>
                  <span>4 steps</span>
                </div>
                <p className="text-xs text-muted-foreground leading-relaxed m-0">
                  {hasPersistedGraph
                    ? 'Click an Equation node in the graph to review its variables (Step 2), verify a rewrite or derivation chain (Step 3), and export a Markdown or LaTeX report (Step 4).'
                    : 'Import an arXiv HTML paper or local .tex file above (Step 1), then click an Equation node to review variables (Step 2), verify derivations (Step 3), and export a Markdown or LaTeX report (Step 4).'}
                </p>
              </section>
            )
          ) : (
            selectedEvidence?.kind === 'Equation' && (
              <BatchContractReviewPanel
                key={selectedEvidence.uuid}
                equation={selectedEvidence.uuid}
                paperProvenance={paperProvenance}
                onContractsApproved={() => {
                  onBumpContractSyncTick();
                  onRefreshPersistedGraph();
                }}
                onContractsLoaded={(summaries) =>
                  handleContractsLoaded(selectedEvidence.uuid, summaries)
                }
              />
            )
          )}
          <section className="inspector-section">
            <div className="section-title">
              <h2>Relation</h2>
              <span title="Extraction confidence is not type confidence, human review, or verification.">
                {inspector.confidence === null
                  ? 'Extraction confidence not reported'
                  : `Extraction confidence ${Math.round(inspector.confidence * 100)}%`}
              </span>
            </div>
            <div className="relation-card">
              <GitBranch size={17} />
              <div>
                <p>{inspector.relation}</p>
                <strong>{inspector.source}</strong>
              </div>
            </div>
          </section>

          <section className="inspector-section">
            <div className="section-title">
              <h2>
                {hasPersistedGraph ? 'Source context' : 'Symbol contract'}
              </h2>
              <span>
                {hasPersistedGraph ? 'immutable snapshot' : '4 symbols'}
              </span>
            </div>
            <div className="symbol-table">
              {hasPersistedGraph || selectedSearchHit ? (
                <>
                  <div>
                    <code>#</code>
                    <span>anchor</span>
                    <b>{inspector.anchor}</b>
                  </div>
                  <div>
                    <code>§</code>
                    <span>section</span>
                    <b>{inspector.section}</b>
                  </div>
                  <div>
                    <code>↳</code>
                    <span>extractor</span>
                    <b>{inspector.extractionMethod}</b>
                  </div>
                  <div>
                    <code>◫</code>
                    <span>episodes</span>
                    <b>{inspector.episodeCount}</b>
                  </div>
                </>
              ) : (
                <>
                  <div>
                    <code>Q</code>
                    <span>query tensor</span>
                    <b>n × dₖ</b>
                  </div>
                  <div>
                    <code>K</code>
                    <span>key tensor</span>
                    <b>m × dₖ</b>
                  </div>
                  <div>
                    <code>V</code>
                    <span>value tensor</span>
                    <b>m × dᵥ</b>
                  </div>
                  <div>
                    <code>dₖ</code>
                    <span>key dimension</span>
                    <b>ℕ⁺</b>
                  </div>
                </>
              )}
            </div>
            {inspector.sourceText ? (
              inspector.sourceText.length > 160 ? (
                <details className="source-context-details">
                  <summary>Source excerpt ({inspector.sourceText.length} chars)</summary>
                  <p className="source-context-text">{inspector.sourceText}</p>
                </details>
              ) : (
                <p className="source-context-text">{inspector.sourceText}</p>
              )
            ) : null}
          </section>

          <details className="inspector-section inspector-disclosure">
            <summary className="section-title">
              <span>Relation history</span>
              <span>{inspector.relations.length} visible</span>
            </summary>
            {inspector.relations.length > 0 ? (
              <ol className="relation-history">
                {inspector.relations.map((relation) => (
                  <li key={relation.id}>
                    <span>
                      {relation.direction === 'incoming' ? '←' : '→'}
                    </span>
                    <div>
                      <strong>{relation.relation}</strong>
                      <small>{relation.neighbor}</small>
                    </div>
                    <i>{relation.episodeCount} ep.</i>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="history-empty">
                No visible relations for this node.
              </p>
            )}
          </details>

          <details className="inspector-section inspector-disclosure">
            <summary className="section-title">
              <span>Provenance episodes</span>
              <span>{inspector.paperLabel}</span>
            </summary>
            <ul className="episode-list">
              {inspector.episodeIds.map((episodeId) => (
                <li key={episodeId}>
                  <code>{episodeId}</code>
                </li>
              ))}
            </ul>
          </details>

          <details className="inspector-section inspector-disclosure">
            <summary className="section-title">
              <span>Validation</span>
              <span>{inspector.verificationStatus}</span>
            </summary>
            <ul className="check-list">
              <li>
                <Check size={14} />
                Exact source snapshot retained
              </li>
              <li>
                <Check size={14} />
                Paper revision pinned · {inspector.paperLabel}
              </li>
              <li>
                <Check size={14} />
                {!inspector.anchorIsSource
                  ? 'Generated anchor marked for review'
                  : 'Source anchor resolved'}
              </li>
              <li>
                <Check size={14} />
                {inspector.superseded
                  ? 'Superseded by a newer revision'
                  : 'No newer revision in view'}
              </li>
            </ul>
          </details>

          {paperId.startsWith('tex_') ? (
            <span className="source-link">local .tex · {inspector.anchor}</span>
          ) : (
            <a
              className="source-link"
              href={inspector.sourceHref}
              target="_blank"
              rel="noopener noreferrer"
            >
              <BookOpenText size={16} />
              {inspector.anchorIsSource
                ? 'Open evidence in source'
                : 'Open paper source'}
              <span>↗</span>
            </a>
          )}
        </>
      ) : (
        <>
          {!stage ? (
            <div className="panel-heading inspector-heading">
              <div>
                <p className="eyebrow">Inspector</p>
                <h2>Abstract</h2>
              </div>
              <div className="panel-heading-actions">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="panel-collapse-btn"
                  onClick={onCollapseRight}
                  title="Collapse inspector"
                  aria-label="Collapse inspector"
                >
                  <PanelRightClose size={15} />
                </Button>
              </div>
            </div>
          ) : null}
          <div className="inspector-empty">
            <Braces size={22} />
            <strong>No formula selected</strong>
            <span>
              Import a paper containing display equations to inspect one.
            </span>
          </div>
          {isQuickGraph ? (
            <section className="inspector-section" aria-label="Quick workbench guide">
              <div className="section-title">
                <h2>Quick Workbench Guide</h2>
                <span>4 steps</span>
              </div>
              <p className="text-xs text-muted-foreground leading-relaxed m-0">
                {hasPersistedGraph
                  ? 'Click an Equation node in the graph to review its variables (Step 2), verify a rewrite or derivation chain (Step 3), and export a Markdown or LaTeX report (Step 4).'
                  : 'Import an arXiv HTML paper or local .tex file above (Step 1), then click an Equation node to review variables (Step 2), verify derivations (Step 3), and export a Markdown or LaTeX report (Step 4).'}
              </p>
            </section>
          ) : null}
        </>
      )}
      {!isQuickGraph && activeViewTab === 'lineage' && lineageRelations.length > 0 ? (
        <section className="inspector-section lineage-evidence-drawer">
          <div className="section-title">
            <h2>Lineage & Derivations</h2>
            <Badge variant="outline" className="text-[10px]">
              Multi-paper Evidence
            </Badge>
          </div>
          <div className="space-y-2 mt-2">
            {lineageRelations.map((edge) => (
              <div
                key={edge.id}
                className={`p-2.5 rounded-lg border text-xs transition-colors ${
                  selectedLineageId === edge.id
                    ? 'border-primary/60 bg-primary/5'
                    : 'border-border/40 hover:bg-muted/20'
                }`}
              >
                <button
                  type="button"
                  className="w-full text-left rounded focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
                  onClick={() => onSelectLineageId(edge.id)}
                >
                  <div className="flex items-center justify-between font-medium">
                    <span className="capitalize">
                      {edge.relationType.replaceAll('_', ' ')}
                    </span>
                    <Badge
                      variant={
                        edge.status === 'reviewed'
                          ? 'default'
                          : edge.status === 'rejected'
                            ? 'destructive'
                            : 'secondary'
                      }
                      className={`text-[9px] py-0 h-4 ${
                        edge.status === 'reviewed'
                          ? 'bg-emerald-700 text-white'
                          : ''
                      }`}
                    >
                      {edge.status}
                    </Badge>
                  </div>
                  <p className="text-[11px] text-muted-foreground mt-0.5 font-mono">
                    {edge.source} &rarr; {edge.target}
                  </p>
                </button>
                {selectedLineageId === edge.id ? (
                  <div className="mt-2 pt-2 border-t border-border/40 space-y-2 text-[11px]">
                    <p className="italic text-muted-foreground bg-muted/30 p-2 rounded">
                      Assertion rationale: {edge.evidence.quote}
                    </p>
                    <div className="text-[10px] text-muted-foreground space-y-0.5">
                      <p>
                        <strong>Source Paper:</strong> {edge.evidence.paper}
                      </p>
                      <p>
                        <strong>Section Anchor:</strong>{' '}
                        {edge.evidence.section}
                      </p>
                    </div>
                    <LineageSourceRefs refs={edge.evidence.refs} />
                    {edge.status !== 'reviewed' ? (
                      <div className="space-y-2 pt-1">
                        <label htmlFor={`lineage-review-note-${edge.id}`} className="block">
                          Source review rationale and scope
                          <textarea
                            id={`lineage-review-note-${edge.id}`}
                            name="lineage_review_rationale"
                            maxLength={1000}
                            value={reviewNotes[edge.id] ?? ''}
                            onChange={(e) => onChangeReviewNote(edge.id, e.target.value)}
                            className="block w-full border rounded p-2 mt-1"
                          />
                        </label>
                        <div className="flex items-center gap-1.5">
                          <Button
                            size="sm"
                            className="h-6 text-[11px] px-2 flex items-center gap-1"
                            disabled={isReviewingLineageId === edge.id}
                            onClick={(e) => {
                              e.stopPropagation();
                              void onReviewLineage(edge.id, 'reviewed');
                            }}
                          >
                            <Check size={11} />
                            {isReviewingLineageId === edge.id
                              ? 'Reviewing…'
                              : 'Review & Approve'}
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-6 text-[11px] px-2 text-destructive border-destructive/30 hover:bg-destructive/10"
                            disabled={isReviewingLineageId === edge.id}
                            onClick={(e) => {
                              e.stopPropagation();
                              void onReviewLineage(edge.id, 'rejected');
                            }}
                          >
                            Reject
                          </Button>
                        </div>
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        </section>
      ) : null}
    </>
  );
}
