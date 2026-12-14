'use client';

import { Handle, Position, type NodeProps } from '@xyflow/react';
import { memo } from 'react';
import {
  kindTone,
  type EvidenceFlowNode,
  type SectionGroupFlowNode,
} from '@/lib/evidence-graph-model';
import { cleanFormula, renderFormulaHtml } from '@/lib/graph-formula-render';

export function EvidenceNodeCard({ data, selected }: NodeProps<EvidenceFlowNode>) {
  const isEquation = data.kind === 'Equation';
  const isCompact = Boolean(data.isCompact);
  const latexHtml =
    isEquation && !isCompact ? renderFormulaHtml(data.expression) : null;
  const displayExpression = isEquation
    ? cleanFormula(data.expression)
    : data.expression;

  const isDimmed = Boolean(data.isDimmed);

  if (isCompact) {
    return (
      <article
        className={`flow-evidence-node is-compact ${kindTone[data.kind]} ${selected ? 'is-selected' : ''} ${isDimmed ? 'is-dimmed' : ''}`}
        title={`${data.kind}: ${data.label}\n${displayExpression}`}
      >
        <Handle
          id="top"
          type="target"
          position={Position.Top}
          isConnectable={false}
        />
        <Handle
          id="left"
          type="target"
          position={Position.Left}
          isConnectable={false}
        />
        <div className="compact-node-content">
          <span className="compact-node-badge">{data.kind.slice(0, 3)}</span>
          <strong className="compact-node-label truncate">{data.label}</strong>
          {data.symbols && data.symbols.length > 0 ? (
            <span
              className="compact-node-sym-count"
              title={`${data.symbols.length} defined symbols: ${data.symbols.map((s) => s.label).join(', ')}`}
            >
              {data.symbols.length}s
            </span>
          ) : null}
        </div>
        <Handle
          id="bottom"
          type="source"
          position={Position.Bottom}
          isConnectable={false}
        />
        <Handle
          id="right"
          type="source"
          position={Position.Right}
          isConnectable={false}
        />
      </article>
    );
  }

  return (
    <article
      className={`flow-evidence-node ${kindTone[data.kind]} ${selected ? 'is-selected' : ''} ${isDimmed ? 'is-dimmed' : ''}`}
    >
      <Handle
        id="top"
        type="target"
        position={Position.Top}
        isConnectable={false}
      />
      <Handle
        id="left"
        type="target"
        position={Position.Left}
        isConnectable={false}
      />
      <span>{data.kind}</span>
      <strong>{data.label}</strong>
      {latexHtml ? (
        <div
          className="node-latex-math"
          dangerouslySetInnerHTML={{ __html: latexHtml }}
        />
      ) : (
        <code>{displayExpression}</code>
      )}
      <small>{data.meta}</small>
      {data.symbols && data.symbols.length > 0 ? (
        <div className="node-symbol-chips" aria-label="Defined symbols">
          <span className="symbol-chips-title">SYMBOLS</span>
          <div className="symbol-chips-list">
            {data.symbols.slice(0, 4).map((sym) => (
              <button
                key={sym.id}
                type="button"
                className="node-symbol-chip"
                onClick={(e) => {
                  e.stopPropagation();
                  data.onSelectSymbol?.(sym.id);
                }}
                title={`${sym.label}: ${sym.expression}`}
              >
                <span className="symbol-chip-sym">{sym.label}</span>
                {sym.expression ? (
                  <span className="symbol-chip-def">{sym.expression}</span>
                ) : null}
              </button>
            ))}
            {data.symbols.length > 4 ? (
              <span
                className="node-symbol-more"
                title={data.symbols
                  .slice(4)
                  .map((s) => s.label)
                  .join(', ')}
              >
                +{data.symbols.length - 4}
              </span>
            ) : null}
          </div>
        </div>
      ) : null}
      <Handle
        id="bottom"
        type="source"
        position={Position.Bottom}
        isConnectable={false}
      />
      <Handle
        id="right"
        type="source"
        position={Position.Right}
        isConnectable={false}
      />
    </article>
  );
}

export function SectionGroupCard({ data }: NodeProps<SectionGroupFlowNode>) {
  return (
    <div
      className={`section-swimlane-card is-tone-${data.tone}`}
      aria-hidden="true"
    >
      <div className="section-swimlane-header">
        <div className="section-swimlane-meta-row">
          <span className={`section-swimlane-pill is-tone-${data.tone}`}>
            {data.pill}
          </span>
          {data.count > 0 ? (
            <span className="section-swimlane-badge">
              {data.count} {data.unitLabel}
            </span>
          ) : null}
        </div>
        <strong className="section-swimlane-title" title={data.title}>
          {data.title}
        </strong>
      </div>
    </div>
  );
}

const MemoEvidenceNodeCard = memo(EvidenceNodeCard);
const MemoSectionGroupCard = memo(SectionGroupCard);

export const evidenceNodeTypes = {
  evidence: MemoEvidenceNodeCard,
  sectionGroup: MemoSectionGroupCard,
};
