'use client';

import Link from 'next/link';
import type { RefObject } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  Braces,
  Check,
  FileCode2,
  Network,
  PanelLeftOpen,
  PanelRightOpen,
  Plus,
  ShieldCheck,
} from 'lucide-react';
import EvidenceGraphViewport, {
  type GraphViewportEdge,
  type GraphViewportNode,
} from '@/app/evidence-graph-viewport';
import ProblemSpecPanel from '@/app/problem-spec-panel';
import ResearchCreatePanel from '@/app/research-create-panel';
import ResearchMovePanel from '@/app/research-move-panel';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { withContext } from '@/components/workspace-shell';
import type { CompatibilityView } from '@/lib/research-view';
import { shortEntityId } from './helpers';

export function GraphWorkspacePanel({
  stage,
  userEmail,
  workspaceParams,
  isLeftCollapsed,
  onExpandLeft,
  isRightCollapsed,
  onExpandRight,
  activeViewTab,
  isQuickGraph,
  hasPersistedGraph,
  equationCount,
  evidenceNodeCount,
  compatMappings,
  selectPrimaryView,
  selectCompatibilityView,
  focusResearchMove,
  onResearchCreated,
  graphFailure,
  isGraphLoading,
  onRetryGraph,
  graphNodes,
  graphConnections,
  selectedId,
  onSelectGraphNode,
  isZenMode,
  onToggleZen,
  onOpenInspector,
  graphNotice,
  researchMoveRef,
  researchRecordsState,
  researchRecordsPartial,
  researchLoadNotice,
  isReviewingCompatId,
  onReviewBinding,
  reviewNotes,
  onChangeReviewNote,
}: {
  stage?: 'graph' | 'spec' | 'compatibility';
  userEmail: string;
  workspaceParams: URLSearchParams;
  isLeftCollapsed: boolean;
  onExpandLeft: () => void;
  isRightCollapsed: boolean;
  onExpandRight: () => void;
  activeViewTab: 'lineage' | 'spec' | 'compat';
  isQuickGraph: boolean;
  hasPersistedGraph: boolean;
  equationCount: number;
  evidenceNodeCount: number;
  compatMappings: CompatibilityView[];
  selectPrimaryView: (view: 'papers' | 'research') => void;
  selectCompatibilityView: () => void;
  focusResearchMove: () => void;
  onResearchCreated: () => void;
  graphFailure: string | null;
  isGraphLoading: boolean;
  onRetryGraph: () => void;
  graphNodes: GraphViewportNode[];
  graphConnections: GraphViewportEdge[];
  selectedId: string | null;
  onSelectGraphNode: (nodeId: string) => void;
  isZenMode: boolean;
  onToggleZen: () => void;
  onOpenInspector: () => void;
  graphNotice: string;
  researchMoveRef: RefObject<HTMLDivElement | null>;
  researchRecordsState: 'loading' | 'loaded' | 'unavailable';
  researchRecordsPartial: boolean;
  researchLoadNotice: string;
  isReviewingCompatId: string | null;
  onReviewBinding: (mappingId: string) => Promise<void>;
  reviewNotes: Record<string, string>;
  onChangeReviewNote: (mappingId: string, note: string) => void;
}) {
  return (
    <section
      className="graph-panel"
      aria-label="Formula relationship graph"
    >
      <div className="graph-header">
        <div className="graph-header-left">
          {!stage && isLeftCollapsed && activeViewTab !== 'spec' ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="sidebar-expand-btn"
              onClick={onExpandLeft}
              title="Expand paper sources"
              aria-label="Expand paper sources"
            >
              <PanelLeftOpen size={14} className="mr-1.5" />
              Sources
            </Button>
          ) : null}
          <div>
            <p className="eyebrow">
              {activeViewTab === 'spec'
                ? 'Step 02 of 05 · Research setup'
                : activeViewTab === 'compat'
                  ? 'Step 03 of 05 · Symbol compatibility'
                  : isQuickGraph
                    ? 'Paper formulas & derivation check'
                    : 'Step 01 of 05 · Temporal formula graph'}
            </p>
            <h1>
              {activeViewTab === 'spec'
                ? 'Start with your research question'
                : activeViewTab === 'compat'
                  ? 'Check candidate compatibility'
                  : hasPersistedGraph
                    ? equationCount > 0
                      ? 'Exact evidence snapshot'
                      : 'Paper snapshot'
                    : 'Attention lineage'}
            </h1>
          </div>
          {!stage ? (
            <div
              className="flex flex-wrap items-center gap-1 ml-0 sm:ml-4 bg-muted/60 p-1 rounded-xl border border-border/60 max-w-full min-h-9 shadow-inner"
              role="tablist"
              aria-label="Research Workspace Views"
            >
              <button
                type="button"
                role="tab"
                aria-selected={activeViewTab === 'lineage'}
                className={`px-3 h-7 text-xs font-medium rounded-lg transition-all whitespace-nowrap shrink-0 flex items-center gap-1.5 ${
                  activeViewTab === 'lineage'
                    ? 'bg-background text-foreground shadow-xs font-semibold'
                    : 'text-muted-foreground hover:text-foreground hover:bg-background/40'
                }`}
                onClick={() => selectPrimaryView('papers')}
              >
                <Network size={13} className={activeViewTab === 'lineage' ? 'text-primary' : 'text-muted-foreground'} />
                <span>Lineage Graph</span>
                <span className="ml-1 px-1.5 py-0.5 text-[10px] font-mono rounded-full bg-muted text-muted-foreground">
                  {evidenceNodeCount}
                </span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeViewTab === 'spec'}
                className={`px-3 h-7 text-xs font-medium rounded-lg transition-all inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 ${
                  activeViewTab === 'spec'
                    ? 'bg-background text-foreground shadow-xs font-semibold'
                    : 'text-muted-foreground hover:text-foreground hover:bg-background/40'
                }`}
                onClick={() => selectPrimaryView('research')}
              >
                <FileCode2 size={13} className={activeViewTab === 'spec' ? 'text-primary' : 'text-muted-foreground'} />
                <span>Problem Spec (G1)</span>
                <span className="ml-1 px-1.5 py-0.5 text-[10px] font-mono rounded-full bg-primary/10 text-primary font-medium">
                  G1
                </span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeViewTab === 'compat'}
                className={`px-3 h-7 text-xs font-medium rounded-lg transition-all inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 ${
                  activeViewTab === 'compat'
                    ? 'bg-background text-foreground shadow-xs font-semibold'
                    : 'text-muted-foreground hover:text-foreground hover:bg-background/40'
                }`}
                onClick={selectCompatibilityView}
              >
                <ShieldCheck size={13} className={activeViewTab === 'compat' ? 'text-primary' : 'text-muted-foreground'} />
                <span>Compatibility (G3)</span>
                <span className="ml-1 px-1.5 py-0.5 text-[10px] font-mono rounded-full bg-muted text-muted-foreground">
                  {compatMappings.length}
                </span>
              </button>
            </div>
          ) : null}
        </div>
        <div className="graph-header-right">
          {activeViewTab === 'lineage' ? (
            <div className="legend" aria-label="Graph legend">
              <span title="Evidence nodes">
                <i className="legend-dot evidence-dot" />
                Evidence
              </span>
              <span title="Citation edges (dashed line)">
                <i className="legend-dot concept-dot" />
                Citation
              </span>
              <span title="Derivation edges (solid line)">
                <i className="legend-dot hypothesis-dot" />
                Derivation
              </span>
            </div>
          ) : null}
          {!stage && isRightCollapsed &&
          activeViewTab !== 'spec' &&
          activeViewTab !== 'compat' ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="sidebar-expand-btn"
              onClick={onExpandRight}
              title="Expand inspector"
              aria-label="Expand inspector"
            >
              <PanelRightOpen size={14} className="mr-1.5" />
              Inspector
            </Button>
          ) : null}
        </div>
      </div>

      {!stage ? (
        <nav className="workspace-flow" aria-label="Research workflow">
          <div className="workspace-flow-status" aria-live="polite">
            <span className="eyebrow">Current stage</span>
            <strong>
              {activeViewTab === 'spec'
                ? '01 · Scope'
                : activeViewTab === 'compat'
                  ? '03 · Verify'
                  : '02 · Trace'}
            </strong>
            <small>
              {activeViewTab === 'spec'
                ? 'G1'
                : activeViewTab === 'compat'
                  ? 'G3'
                  : 'G2'}
            </small>
          </div>
          {!stage ? (
            <button
              type="button"
              className="workspace-flow-action"
              aria-label="Open research move"
              onClick={focusResearchMove}
            >
              <Braces size={14} aria-hidden="true" />
              <span className="workspace-flow-action-copy">
                <strong>Open move</strong>
                <small>Hypothesis only</small>
              </span>
              <ArrowRight size={14} aria-hidden="true" />
            </button>
          ) : null}
        </nav>
      ) : null}

      {!isQuickGraph ? (
        <>
          <div
            hidden={activeViewTab !== 'spec'}
            className="flex-1 overflow-y-auto"
          >
            <ProblemSpecPanel showEvolution={stage !== 'spec'} />
          </div>
          <div hidden={activeViewTab === 'spec'} className="shrink-0 mb-2">
            <ResearchCreatePanel
              draftScope={userEmail}
              key={activeViewTab === 'compat' ? 'compat' : 'lineage'}
              id={activeViewTab === 'compat' ? 'compatibility-add-evidence' : 'graph-add-evidence'}
              defaultMode={activeViewTab === 'compat' ? 'compatibility' : 'lineage'}
              onCreated={onResearchCreated}
            />
          </div>
        </>
      ) : null}
      {activeViewTab === 'lineage' ? (
        <>
          {graphFailure && (
            <div className="graph-service-notice" role="alert">
              <p>{graphFailure}: previously loaded evidence is retained. Missing data is not a successful check.</p>
              <button type="button" className="wb-secondary-btn" disabled={isGraphLoading} onClick={onRetryGraph}>Retry</button>
            </div>
          )}
          <div className="graph-stage">
            <EvidenceGraphViewport
              nodes={graphNodes}
              edges={graphConnections}
              selectedId={selectedId}
              onSelect={onSelectGraphNode}
              loading={isGraphLoading}
              hasSnapshot={hasPersistedGraph}
              isZenMode={isZenMode}
              onToggleZen={onToggleZen}
              onOpenInspector={onOpenInspector}
            />
            <output
              className="graph-status"
              aria-live="polite"
              aria-atomic="true"
            >
              <span className="pulse-dot" />
              {hasPersistedGraph
                ? 'Paper snapshot persisted'
                : 'Version-aware demo'}
              <span>{graphNotice}</span>
            </output>
          </div>

          {!stage ? (
            <div className="hypothesis-dock shrink-0" ref={researchMoveRef}>
              <div className="hypothesis-icon">
                <Braces size={18} />
              </div>
              <div>
                <p>Research move</p>
                <strong>
                  A candidate is a hypothesis—not a verification result
                </strong>
              </div>
              <ResearchMovePanel
                mappings={compatMappings}
                mappingsState={researchRecordsState}
                mappingsPartial={researchRecordsPartial}
              />
            </div>
          ) : null}
        </>
      ) : activeViewTab === 'spec' ? null : (
        <div className="flex-1 p-5 overflow-y-auto bg-card/20 space-y-4">
          <div className="p-4 rounded-xl border border-border/60 bg-card shadow-xs space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-0.5">
                <div className="flex items-center gap-2">
                  <h2 className="text-base font-semibold tracking-tight">
                    Port Compatibility (G3)
                  </h2>
                  <Badge variant="outline" className="text-[11px]">
                    Versioned policy
                  </Badge>
                </div>
                <p className="text-xs text-muted-foreground">
                  Scoped checks for shape, domain, normalization, masks,
                  causality and reviewed symbol bindings.
                </p>
              </div>
              <button
                type="button"
                className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg border border-primary/40 bg-primary/8 text-primary hover:bg-primary/15 text-xs font-semibold transition-colors cursor-pointer"
                onClick={() => {
                  const panel = document.getElementById('compatibility-add-evidence') as HTMLDetailsElement | null;
                  if (panel) {
                    panel.open = true;
                    panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
                    document.getElementById('create-record-type')?.focus();
                  }
                }}
              >
                <Plus size={13} aria-hidden="true" />
                <span>Map two formula symbols</span>
              </button>
            </div>
            <ol className="grid gap-2 sm:grid-cols-3 pt-2 border-t border-border/40 text-[11px] text-muted-foreground">
              <li className="rounded-lg bg-muted/30 px-2.5 py-1.5">
                <strong className="text-foreground">1. Pick two symbols</strong> — Open Add evidence above and choose a producer &amp; consumer formula.
              </li>
              <li className="rounded-lg bg-muted/30 px-2.5 py-1.5">
                <strong className="text-foreground">2. Automatic 6-gate check</strong> — Server checks shape, domain, normalization, masks, causality, and binding.
              </li>
              <li className="rounded-lg bg-muted/30 px-2.5 py-1.5">
                <strong className="text-foreground">3. Confirm binding</strong> — Record a review rationale to unlock Step 4 (Proposals).
              </li>
            </ol>
          </div>

          <div className="space-y-3">
            {compatMappings.length === 0 ? (
              <div className="space-y-4">
                {researchRecordsState === 'loading' ? (
                  <output className="block rounded-lg border border-border/60 bg-card p-3 text-sm text-muted-foreground">
                    Loading research records…
                  </output>
                ) : researchRecordsState === 'unavailable' ? (
                  <output role="alert" className="block rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
                    {researchLoadNotice}
                  </output>
                ) : (
                  <>
                    <output className="block rounded-lg border border-border/60 bg-card p-3 text-sm text-muted-foreground">
                      {researchLoadNotice ===
                        'Research records loaded from the workspace.' ||
                      researchLoadNotice ===
                        'No saved research records in this workspace.'
                        ? 'No saved port mappings in this workspace.'
                        : researchLoadNotice}
                    </output>

                    <div className="compatibility-empty-card rounded-xl border border-border/60 bg-card/60 p-4 space-y-4 shadow-xs">
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-center gap-2">
                          <ShieldCheck size={18} className="text-primary" />
                          <div>
                            <h3 className="text-sm font-semibold text-foreground">No mapping yet</h3>
                            <p className="text-xs text-muted-foreground">Not run · gates need a reviewed mapping.</p>
                          </div>
                        </div>
                        <Badge variant="outline" className="text-[10px]">G3</Badge>
                      </div>
                      <div className="compatibility-gate-chips" aria-label="Compatibility gates">
                        {['Shape', 'Domain', 'Normalization', 'Mask', 'Causality', 'Binding'].map((gate) => (
                          <span key={gate} title={`${gate}: not run`}>{gate}</span>
                        ))}
                      </div>

                      <div className="flex items-center justify-between gap-3 pt-2 border-t border-border/40">
                        <span className="text-xs text-muted-foreground">Select a formula pair to add a mapping.</span>
                        {stage ? (
                          <Link
                            href={withContext('/graph', workspaceParams)}
                            className="inline-flex items-center h-8 px-3 rounded-md border border-border/60 bg-background hover:bg-muted text-xs font-medium gap-1.5 transition-colors"
                          >
                            <Network size={13} />
                            <span>Open Graph</span>
                            <ArrowRight size={13} />
                          </Link>
                        ) : (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            className="h-8 text-xs gap-1.5"
                            onClick={() => selectPrimaryView('papers')}
                          >
                            <Network size={13} />
                            <span>Open Graph</span>
                            <ArrowRight size={13} />
                          </Button>
                        )}
                      </div>
                    </div>
                  </>
                )}
              </div>
            ) : null}
            {compatMappings.map((m) => (
              <div
                key={m.mappingId}
                className="p-4 rounded-xl border border-border/50 bg-card space-y-3 shadow-xs"
              >
                {m.freshness === 'stale' ? (
                  <div
                    className="p-2.5 rounded-lg bg-destructive/10 border border-destructive/30 text-red-700 text-xs font-medium flex items-center gap-2"
                    role="alert"
                  >
                    <AlertTriangle size={15} />
                    Dependency changed since assessment — re-verification
                    required
                  </div>
                ) : null}

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 min-w-0">
                    <span className="font-mono text-xs font-semibold truncate" title={m.mappingId}>
                      {shortEntityId(m.mappingId)}
                    </span>
                    <Badge
                      variant={
                        m.freshness === 'stale'
                          ? 'secondary'
                          : m.status === 'compatible'
                            ? 'default'
                            : m.status === 'incompatible'
                              ? 'destructive'
                              : 'secondary'
                      }
                      className={`text-[10px] font-semibold uppercase ${
                        m.freshness === 'current' &&
                        m.status === 'compatible'
                          ? 'bg-emerald-700 text-white'
                          : m.status === 'unknown'
                            ? 'bg-amber-500/20 text-amber-800 dark:text-amber-300 border-amber-500/40'
                            : ''
                      }`}
                    >
                      {m.freshness === 'stale'
                        ? `historical ${m.status}`
                        : m.status}
                    </Badge>
                    <Badge variant="outline" className="text-[10px]">
                      {m.freshness}
                    </Badge>
                    <span className="text-[10px] text-muted-foreground">
                      {m.policyVersion}
                    </span>
                  </div>

                  {m.freshness === 'current' &&
                  m.status === 'unknown' &&
                  !m.isReviewed ? (
                    <Button
                      size="sm"
                      className="h-7 text-xs flex items-center gap-1"
                      disabled={isReviewingCompatId === m.mappingId}
                      onClick={() => {
                        void onReviewBinding(m.mappingId);
                      }}
                    >
                      <Check size={13} />
                      {isReviewingCompatId === m.mappingId
                        ? 'Reviewing…'
                        : 'Review Binding'}
                    </Button>
                  ) : null}
                </div>

                {m.freshness === 'current' &&
                m.status === 'unknown' &&
                !m.isReviewed ? (
                  <label htmlFor={`binding-review-note-${m.mappingId}`} className="block text-xs mt-2">
                    Binding review rationale and evidence scope
                    <textarea
                      id={`binding-review-note-${m.mappingId}`}
                      name="binding_review_rationale"
                      maxLength={1000}
                      placeholder="Explain why these two reviewed ports match in shape, domain, and causality…"
                      value={reviewNotes[m.mappingId] ?? ''}
                      onChange={(e) => onChangeReviewNote(m.mappingId, e.target.value)}
                      className="block w-full border rounded p-2 mt-1"
                    />
                  </label>
                ) : null}

                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs bg-muted/20 p-3 rounded-lg border border-border/40 font-mono">
                  <div className="min-w-0">
                    <span className="text-muted-foreground block font-sans text-[11px] mb-1">
                      Producer port
                    </span>
                    <p className="font-semibold text-foreground truncate" title={`${m.producer.equation} · ${m.producer.symbol}`}>
                      {shortEntityId(m.producer.equation)} · {m.producer.symbol}
                    </p>
                    <p className="text-muted-foreground text-[11px] mt-0.5 truncate">
                      Domain: {m.producer.domain} | Shape:{' '}
                      {m.producer.shape}
                    </p>
                  </div>
                  <div className="min-w-0">
                    <span className="text-muted-foreground block font-sans text-[11px] mb-1">
                      Consumer port
                    </span>
                    <p className="font-semibold text-foreground truncate" title={`${m.consumer.equation} · ${m.consumer.symbol}`}>
                      {shortEntityId(m.consumer.equation)} · {m.consumer.symbol}
                    </p>
                    <p className="text-muted-foreground text-[11px] mt-0.5 truncate">
                      Domain: {m.consumer.domain} | Shape:{' '}
                      {m.consumer.shape}
                    </p>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5 pt-1">
                  <span className="text-[11px] text-muted-foreground">
                    Reasons:
                  </span>
                  {m.reasons.length > 0 ? (
                    m.reasons.map((r) => (
                      <Badge
                        key={r}
                        variant="outline"
                        className="text-[10px] font-mono"
                      >
                        {r}
                      </Badge>
                    ))
                  ) : (
                    <span className="text-[11px] text-muted-foreground italic">
                      none
                    </span>
                  )}
                  {m.unresolved.length > 0 ? (
                    <>
                      <span className="text-[11px] text-amber-800 dark:text-amber-400 ml-2">
                        Unresolved:
                      </span>
                      {m.unresolved.slice(0, 3).map((u) => (
                        <Badge
                          key={u}
                          variant="outline"
                          className="text-[10px] font-mono border-amber-500/40 text-amber-800 dark:text-amber-400"
                        >
                          {u}
                        </Badge>
                      ))}
                      {m.unresolved.length > 3 ? (
                        <details className="inline-flex flex-wrap items-center gap-1">
                          <summary className="cursor-pointer list-none text-[10px] font-mono font-medium px-1.5 py-0.5 rounded border border-amber-500/35 bg-amber-500/10 text-amber-800 dark:text-amber-300">
                            +{m.unresolved.length - 3} more
                          </summary>
                          <span className="inline-flex flex-wrap gap-1 mt-1 w-full">
                            {m.unresolved.slice(3).map((u) => (
                              <Badge
                                key={u}
                                variant="outline"
                                className="text-[10px] font-mono border-amber-500/40 text-amber-800 dark:text-amber-400"
                              >
                                {u}
                              </Badge>
                            ))}
                          </span>
                        </details>
                      ) : null}
                    </>
                  ) : null}
                </div>

                {m.status === 'compatible' && m.freshness === 'current' ? (
                  <div className="flex items-center justify-between pt-2 border-t border-border/40">
                    <span className="text-xs text-emerald-800 dark:text-emerald-400 font-medium flex items-center gap-1.5">
                      <Check size={14} /> Approved for candidate compilation
                    </span>
                    <Link
                      href={withContext(`/proposals?${new URLSearchParams({
                        mapping_id: m.mappingId, source_equation_id: m.producer.equationId,
                        target_equation_id: m.consumer.equationId,
                      })}`, workspaceParams)}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-primary text-primary-foreground text-xs font-semibold hover:bg-primary/90 transition-colors shadow-xs"
                    >
                      <span>Proceed to Step 4: Proposals</span>
                      <ArrowRight size={13} />
                    </Link>
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
