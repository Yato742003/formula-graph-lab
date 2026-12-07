'use client';

import { Braces, Check, History, Pencil, ShieldCheck, Trash2 } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import type {
  EvidenceGraphNode,
  EvidenceGraphSnapshotResponse,
  WorkspaceImportResponse,
} from '@/lib/import-types';
import type { CoverageView } from '@/lib/research-view';
import { authorsLabel } from './helpers';

export function PaperSourcesSidebar({
  hasPersistedGraph,
  paperVersion,
  paperTitle,
  imported,
  paperAuthors,
  paperId,
  equationCount,
  evidenceNodes,
  multiPaperCoverage,
  isQuickGraph,
  lineageFilter,
  onLineageFilterChange,
  filteredCoverage,
  graphSnapshot,
  paperTitleOverrides,
  onPaperTitleOverride,
  editingPaperId,
  onEditingPaperIdChange,
  onSwitchActivePaper,
  onHidePaper,
  paperSections,
  onSelectGraphNode,
}: {
  hasPersistedGraph: boolean;
  paperVersion: number;
  paperTitle: string;
  imported: WorkspaceImportResponse | null;
  paperAuthors: string[];
  paperId: string;
  equationCount: number;
  evidenceNodes: EvidenceGraphNode[];
  multiPaperCoverage: CoverageView[];
  isQuickGraph: boolean;
  lineageFilter: string;
  onLineageFilterChange: (value: string) => void;
  filteredCoverage: CoverageView[];
  graphSnapshot: EvidenceGraphSnapshotResponse | null;
  paperTitleOverrides: Map<string, string>;
  onPaperTitleOverride: (paperId: string, title: string) => void;
  editingPaperId: string | null;
  onEditingPaperIdChange: (paperId: string | null) => void;
  onSwitchActivePaper: (paper: CoverageView) => void;
  onHidePaper: (paperId: string) => void;
  paperSections: Array<{
    id: string;
    graphId: string | null;
    label: string;
    count: number;
    active: boolean;
  }>;
  onSelectGraphNode: (nodeId: string) => void;
}) {
  return (
    <>
      <article className="paper-card">
        <div className="paper-index">P–01</div>
        <Badge className="version-badge">
          {hasPersistedGraph
            ? `v${paperVersion} · persisted`
            : 'v7 · curated demo'}
        </Badge>
        <p className="paper-card-title">{paperTitle}</p>
        <p>
          {hasPersistedGraph || imported
            ? `${authorsLabel(paperAuthors)} · ${paperId.startsWith('tex_') ? 'local .tex · ' : 'arXiv:'}${paperId}`
            : 'Vaswani et al. · arXiv:1706.03762'}
        </p>
        <div className="paper-meta">
          <span>
            <Braces size={14} />
            {equationCount} equations
          </span>
          <span>
            <History size={14} />
            {hasPersistedGraph
              ? `${evidenceNodes.length} evidence nodes`
              : imported
                ? `${imported.receipt.node_count} evidence nodes`
                : '6 versions'}
          </span>
        </div>
      </article>

      <details
        key={multiPaperCoverage.length > 0 ? 'lineage-populated' : 'lineage-empty'}
        className="source-section-disclosure mb-4"
        open={multiPaperCoverage.length > 0 || undefined}
      >
        <summary className="list-label">
          {isQuickGraph
            ? `Imported papers (${multiPaperCoverage.length})`
            : `Multi-paper lineage (${multiPaperCoverage.length} indexed)`}
          <span className="source-disclosure-hint">Filter</span>
        </summary>
        <div className="source-section-body">
          <Input
            id="source-lineage-filter"
            name="lineage_filter"
            aria-label={isQuickGraph ? 'Filter imported papers' : 'Filter multi-paper lineage'}
            value={lineageFilter}
            onChange={(event) => onLineageFilterChange(event.target.value)}
            placeholder="Filter papers"
            className="source-lineage-filter"
          />
        <div className="space-y-1.5">
          {filteredCoverage.map((p, idx) => {
            const isCurrentActive = graphSnapshot?.paper
              ? `${graphSnapshot.paper.paper_id}v${graphSnapshot.paper.version}` === p.id
              : paperId === p.id.replace(/v\d+$/, '');
            const displayTitle = paperTitleOverrides.get(p.id) ?? p.title;

            return (
              <div
                key={p.id}
                className={`p-2.5 rounded-lg border text-xs space-y-1.5 transition-all ${
                  isCurrentActive
                    ? 'border-primary/80 bg-primary/5 shadow-xs ring-1 ring-primary/20'
                    : 'border-border/60 bg-card/60 hover:bg-muted/30'
                }`}
              >
                {/* Row 1: Paper Number / ID & Eq Count Badge */}
                <div className="flex items-center justify-between gap-1">
                  <span className="font-semibold text-[11px] font-mono text-foreground truncate">
                    P–0{idx + 1} · {p.id.startsWith('tex_') ? 'local .tex · ' : 'arXiv:'}{p.id}
                  </span>
                  {p.hasHtml ? (
                    <Badge
                      variant="outline"
                      className="text-[9px] py-0 h-4 border-emerald-500/40 text-emerald-800 dark:text-emerald-400 bg-emerald-500/10 shrink-0 font-medium"
                    >
                      {p.id.startsWith('tex_') ? 'local .tex' : 'HTML'} ({p.eqCount} eq)
                    </Badge>
                  ) : (
                    <Badge
                      variant="outline"
                      className="text-[9px] py-0 h-4 border-amber-500/40 text-amber-800 dark:text-amber-400 bg-amber-500/10 shrink-0 font-medium"
                    >
                      Metadata Only
                    </Badge>
                  )}
                </div>

                {/* Row 2: Title or Inline Rename Input */}
                {editingPaperId === p.id ? (
                  <div className="space-y-1">
                    <input
                      id={`rename-paper-${p.id}`}
                      name="paper_display_title"
                      aria-label={`Rename ${p.id}`}
                      className="w-full text-xs px-2 py-1 rounded border border-primary bg-background text-foreground outline-none shadow-xs"
                      defaultValue={displayTitle}
                      onClick={(e) => e.stopPropagation()}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          const val = (e.target as HTMLInputElement).value.trim();
                          if (val && val !== p.title) {
                            onPaperTitleOverride(p.id, val);
                          }
                          onEditingPaperIdChange(null);
                        } else if (e.key === 'Escape') {
                          onEditingPaperIdChange(null);
                        }
                      }}
                      onBlur={(e) => {
                        const val = e.target.value.trim();
                        if (val && val !== p.title) {
                          onPaperTitleOverride(p.id, val);
                        }
                        onEditingPaperIdChange(null);
                      }}
                    />
                    <p className="text-[10px] text-muted-foreground">Press Enter to save, Esc to cancel</p>
                  </div>
                ) : (
                  <p className="text-[11px] text-muted-foreground line-clamp-2 leading-snug" title={displayTitle}>
                    {displayTitle}
                  </p>
                )}

                {!p.hasHtml ? (
                  <p className="text-[10px] text-muted-foreground/70 italic">
                    arXiv metadata only — equations not extracted. Import HTML to open its graph.
                  </p>
                ) : null}

                {/* Row 3: Action Toolbar (Select / Active, Rename, Hide) */}
                <div className="flex items-center justify-between gap-1 pt-1 border-t border-border/40 text-[11px]">
                  {isCurrentActive ? (
                    <span className="inline-flex items-center gap-1 font-semibold text-[10px] text-emerald-800 dark:text-emerald-400 bg-emerald-500/10 px-1.5 py-0.5 rounded border border-emerald-500/20">
                      <Check size={11} /> Active
                    </span>
                  ) : (
                    <button
                      type="button"
                      disabled={!p.hasHtml}
                      className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded bg-primary/10 text-primary hover:bg-primary/20 transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-primary/10"
                      onClick={() => onSwitchActivePaper(p)}
                      title={
                        p.hasHtml
                          ? `Load ${p.id} into the graph workspace`
                          : `${p.id} has metadata only — import HTML to open its graph`
                      }
                    >
                      Open graph
                    </button>
                  )}

                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors border border-border/40"
                      title="Rename display label for this session"
                      onClick={() => onEditingPaperIdChange(editingPaperId === p.id ? null : p.id)}
                    >
                      <Pencil size={10} />
                      <span>Rename</span>
                    </button>
                    <button
                      type="button"
                      className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10px] text-muted-foreground hover:text-destructive hover:bg-destructive/10 transition-colors border border-border/40"
                      title="Hide paper from this list"
                      onClick={() => onHidePaper(p.id)}
                    >
                      <Trash2 size={10} />
                      <span>Hide</span>
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
          {!filteredCoverage.length ? (
            <p className="source-disclosure-empty">No paper matches this filter.</p>
          ) : null}
        </div>
        </div>
      </details>

      <details className="source-section-disclosure">
        <summary className="list-label">
          Extracted structure
          <span className="source-disclosure-hint">{paperSections.length}</span>
        </summary>
        <div className="source-section-body">
        {paperSections.map((section) => (
          <button
            className={`section-row ${section.active ? 'section-row-active' : ''}`}
            key={section.id}
            type="button"
            onClick={() => {
              if (!hasPersistedGraph) return;
              const firstEquation = evidenceNodes.find(
                (node) =>
                  node.kind === 'Equation' &&
                  node.payload.section_id === section.id,
              );
              if (firstEquation) onSelectGraphNode(firstEquation.uuid);
              else if (section.graphId) onSelectGraphNode(section.graphId);
            }}
          >
            <span>{section.label}</span>
            <span>{section.count}</span>
          </button>
        ))}
        </div>
      </details>

      <div className="provenance-note" title="Every extracted fact retains its paper version and HTML anchor.">
        <ShieldCheck size={14} className="text-primary shrink-0" />
        <p>Source-bound provenance verified</p>
      </div>
    </>
  );
}
