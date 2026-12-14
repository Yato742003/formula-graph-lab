import type { Node } from '@xyflow/react';
import type {
  GraphViewportEdge,
  GraphViewportNode,
  InCardSymbol,
} from '@/lib/graph-formula-render';
import type { Layout2DInput, Layout2DResult } from '@/lib/graph-layout-wasm';
import type {
  EvidenceEntityType,
  EvidenceRelationType,
} from '@/lib/import-types';

export type LaneTone = 'paper' | 'section' | 'equation' | 'concept' | 'hypothesis';

export type EvidenceNodeData = GraphViewportNode & {
  symbols?: InCardSymbol[];
  onSelectSymbol?: (id: string) => void;
  isCompact?: boolean;
  isDimmed?: boolean;
  sectionId?: string;
} & Record<string, unknown>;
export type EvidenceFlowNode = Node<EvidenceNodeData, 'evidence'>;

export type SectionGroupData = {
  title: string;
  pill: string;
  unitLabel: string;
  tone: LaneTone;
  count: number;
  sectionId?: string;
};
export type SectionGroupFlowNode = Node<SectionGroupData, 'sectionGroup'>;
export type AnyFlowNode = EvidenceFlowNode | SectionGroupFlowNode;


export const kindRankOrder: Record<EvidenceEntityType, number> = {
  Paper: 0,
  PaperVersion: 1,
  Section: 2,
  Equation: 3,
  Method: 4,
  Concept: 5,
  Assumption: 6,
  Experiment: 7,
  Symbol: 8,
  Claim: 9,
  Hypothesis: 10,
};

export const kindTone: Record<EvidenceEntityType, string> = {
  Paper: 'graph-node-paper',
  PaperVersion: 'graph-node-version',
  Section: 'graph-node-section',
  Equation: 'graph-node-equation',
  Symbol: 'graph-node-symbol',
  Assumption: 'graph-node-assumption',
  Claim: 'graph-node-claim',
  Concept: 'graph-node-concept',
  Method: 'graph-node-method',
  Experiment: 'graph-node-experiment',
  Hypothesis: 'graph-node-hypothesis',
};

export const edgeColors: Record<EvidenceRelationType, string> = {
  has_version: '#5366d9',
  contains: '#71809a',
  defines: '#0f9d8a',
  uses: '#168aad',
  assumes: '#c17b22',
  cites: '#667085',
  makes_claim: '#8c5bc4',
  about: '#8c5bc4',
  derived_from: '#3764d8',
  approximates: '#d97706',
  generalizes: '#0d9488',
  equivalent_under: '#168aad',
  disagrees_with: '#d14343',
  supersedes: '#b14d76',
};

export const minimapNodeColors: Record<EvidenceEntityType, string> = {
  Paper: '#3b82f6',
  PaperVersion: '#0ea5e9',
  Section: '#0f9d8a',
  Equation: '#4f46e5',
  Symbol: '#9333ea',
  Assumption: '#d97706',
  Claim: '#c026d3',
  Concept: '#10b981',
  Method: '#0284c7',
  Experiment: '#0891b2',
  Hypothesis: '#d97706',
};

export function estimateCardWidth(
  kind: EvidenceEntityType,
  isCompact: boolean,
): number {
  if (isCompact) return 220;
  if (kind === 'Paper' || kind === 'PaperVersion') return 280;
  return 320;
}

export function estimateCardHeight(
  node: GraphViewportNode,
  symbols: InCardSymbol[],
  isCompact: boolean,
): number {
  if (isCompact) return 48;

  // Base vertical budget: padding + kind eyebrow + title + meta row.
  let height = 108;
  const labelLines = Math.max(
    1,
    Math.min(3, Math.ceil(node.label.length / 30)),
  );
  height += (labelLines - 1) * 21;

  if (node.kind === 'Equation') {
    const expr = node.expression ?? '';
    const hasTallMath =
      /\\(frac|dfrac|sum|int|prod|begin|sqrt|lim|binom|matrix)/.test(expr);
    const hasVeryLongMath = expr.length > 85;
    height += hasTallMath ? 68 : hasVeryLongMath ? 50 : 38;
  } else {
    const exprLen = (node.expression ?? '').length;
    const exprLines = Math.max(1, Math.min(4, Math.ceil(exprLen / 36)));
    height += exprLines * 21 + 8;
  }

  if (symbols.length > 0) {
    const shown = symbols.slice(0, 4);
    let rowW = 0;
    let chipRows = 1;
    const maxRowW = 264;
    for (const sym of shown) {
      const defWidth = sym.expression
        ? Math.min(114, sym.expression.length * 6.2)
        : 0;
      const chipW = Math.min(maxRowW, 24 + sym.label.length * 7.2 + defWidth);
      if (rowW > 0 && rowW + 5 + chipW > maxRowW) {
        chipRows++;
        rowW = chipW;
      } else {
        rowW += (rowW > 0 ? 5 : 0) + chipW;
      }
    }
    if (symbols.length > 4 && rowW + 32 > maxRowW) {
      chipRows++;
    }
    height += 36 + chipRows * 29;
  }

  return Math.max(130, height);
}

export type LaneSpec = {
  key: string;
  title: string;
  pill: string;
  unitLabel: string;
  tone: LaneTone;
  sectionId?: string;
  maxCols: number;
  allowBarycenter: boolean;
  members: Array<{
    node: GraphViewportNode;
    symbols: InCardSymbol[];
    forceCompact?: boolean;
  }>;
};

export type Prepared2DModel = {
  lanes: LaneSpec[];
  flatItems: Array<{
    node: GraphViewportNode;
    symbols: InCardSymbol[];
    forceCompact: boolean;
    laneIndex: number;
    sectionId?: string;
  }>;
  input: Layout2DInput;
};

export function prepareUnified2DModel(
  nodes: GraphViewportNode[],
  edges: GraphViewportEdge[],
  isCompact: boolean,
): Prepared2DModel {
  const nodeMap = new Map(nodes.map((n) => [n.id, n]));
  const hasEquations = nodes.some((n) => n.kind === 'Equation');

  // Map equations to parent section via `contains` edges or `#S\d+` anchor metadata.
  const eqParentSection = new Map<string, string>();
  for (const edge of edges) {
    if (edge.relation === 'contains') {
      const src = nodeMap.get(edge.source);
      const tgt = nodeMap.get(edge.target);
      if (src?.kind === 'Section' && tgt?.kind === 'Equation') {
        eqParentSection.set(tgt.id, src.id);
      }
    }
  }

  // Map symbols defined by equations so they embed as clean in-card chips.
  const eqDefinedSymbols = new Map<string, GraphViewportNode[]>();
  for (const edge of edges) {
    if (edge.relation === 'defines') {
      const src = nodeMap.get(edge.source);
      const tgt = nodeMap.get(edge.target);
      if (src?.kind === 'Equation' && tgt?.kind === 'Symbol') {
        const list = eqDefinedSymbols.get(src.id) ?? [];
        if (!list.some((existing) => existing.id === tgt.id)) {
          list.push(tgt);
        }
        eqDefinedSymbols.set(src.id, list);
      }
    }
  }

  const lanes: LaneSpec[] = [];
  const assignedIds = new Set<string>();

  // Lane 0 (always index 0): Source Paper anchor lane.
  const rootNodes = nodes.filter(
    (n) => n.kind === 'Paper' || n.kind === 'PaperVersion',
  );
  rootNodes.forEach((n) => assignedIds.add(n.id));
  lanes.push({
    key: 'paper-root',
    title: rootNodes.length === 1 ? rootNodes[0].label : 'Source Paper',
    pill: 'SOURCE',
    unitLabel: rootNodes.length === 1 ? 'paper' : 'papers',
    tone: 'paper',
    sectionId: rootNodes[0]?.id ?? 'paper-root',
    maxCols: 1,
    allowBarycenter: false,
    members: rootNodes.map((node) => ({
      node,
      symbols: [],
      forceCompact: rootNodes.length > 2,
    })),
  });

  if (hasEquations) {
    // Group equations into their parent sections (or Core Derivations if unattached).
    const sectionEquations = new Map<string, GraphViewportNode[]>();
    for (const node of nodes) {
      if (node.kind !== 'Equation') continue;
      let secId = eqParentSection.get(node.id);
      if (!secId && node.meta) {
        const secMatch = node.meta.match(/#?(S\d+)/i);
        if (secMatch) {
          const matchedSec = nodes.find(
            (n) =>
              n.kind === 'Section' &&
              (n.id.includes(secMatch[1]) || n.label.includes(secMatch[1])),
          );
          if (matchedSec) secId = matchedSec.id;
        }
      }
      secId = secId ?? 'core-derivations';
      const list = sectionEquations.get(secId) ?? [];
      list.push(node);
      sectionEquations.set(secId, list);
    }

    const orderedSectionIds = [...sectionEquations.keys()].sort((a, b) => {
      if (a === 'core-derivations') return 1;
      if (b === 'core-derivations') return -1;
      return (
        nodes.findIndex((n) => n.id === a) - nodes.findIndex((n) => n.id === b)
      );
    });

    for (const secId of orderedSectionIds) {
      const eqs = sectionEquations.get(secId) ?? [];
      if (eqs.length === 0) continue;
      const secNode = nodeMap.get(secId);
      if (secNode) assignedIds.add(secNode.id);

      const members = eqs.map((eq) => {
        assignedIds.add(eq.id);
        const syms = (eqDefinedSymbols.get(eq.id) ?? []).filter((s) =>
          nodeMap.has(s.id),
        );
        syms.forEach((s) => assignedIds.add(s.id));
        return {
          node: eq,
          symbols: syms.map((s) => ({
            id: s.id,
            label: s.label,
            expression: s.expression,
          })),
        };
      });

      const title = secNode
        ? secNode.label || secNode.expression || 'Section'
        : 'Core Derivations';
      const maxCols = eqs.length > 12 ? 3 : eqs.length > 6 ? 2 : 1;

      lanes.push({
        key: secId,
        title,
        pill: secNode ? 'SECTION' : 'DERIVATIONS',
        unitLabel: eqs.length === 1 ? 'formula' : 'formulas',
        tone: secNode ? 'section' : 'equation',
        sectionId: secId,
        maxCols,
        allowBarycenter: false,
        members,
      });
    }

    // Empty section nodes stay accessible in the left structure outline, not as empty canvas boxes.
    for (const node of nodes) {
      if (node.kind === 'Section') assignedIds.add(node.id);
    }
  } else {
    // No equations present: keep Section nodes visible in a unified Document Sections lane
    // folded cleanly across up to 3 sub-columns so large section outlines stay compact.
    const sectionNodes = nodes.filter(
      (n) => n.kind === 'Section' && !assignedIds.has(n.id),
    );
    if (sectionNodes.length > 0) {
      sectionNodes.forEach((n) => assignedIds.add(n.id));
      lanes.push({
        key: 'document-sections',
        title: 'Document Sections',
        pill: 'OUTLINE',
        unitLabel: sectionNodes.length === 1 ? 'section' : 'sections',
        tone: 'section',
        sectionId: 'document-sections',
        maxCols: sectionNodes.length > 6 ? 3 : sectionNodes.length > 3 ? 2 : 1,
        allowBarycenter: false,
        members: sectionNodes.map((node) => ({
          node,
          symbols: [],
          forceCompact: sectionNodes.length > 10,
        })),
      });
    }
  }

  // Group remaining non-equation entities into two clean epistemic lanes:
  // 1) Concepts, Methods, Assumptions, Experiments & standalone Symbols
  // 2) Claims & AI Hypotheses (explicitly separated from immutable evidence!)
  const remaining = nodes.filter((n) => !assignedIds.has(n.id));
  const contextEntities = remaining.filter(
    (n) => n.kind !== 'Claim' && n.kind !== 'Hypothesis',
  );
  const epistemicEntities = remaining.filter(
    (n) => n.kind === 'Claim' || n.kind === 'Hypothesis',
  );

  if (contextEntities.length > 0) {
    lanes.push({
      key: 'context-entities',
      title: 'Concepts & Assumptions',
      pill: 'CONTEXT',
      unitLabel: contextEntities.length === 1 ? 'entity' : 'entities',
      tone: 'concept',
      sectionId: 'context-entities',
      maxCols: contextEntities.length > 8 ? 2 : 1,
      allowBarycenter: true,
      members: contextEntities.map((node) => ({ node, symbols: [] })),
    });
  }

  if (epistemicEntities.length > 0) {
    lanes.push({
      key: 'epistemic-hypotheses',
      title: 'Claims & Hypotheses',
      pill: 'HYPOTHESIS',
      unitLabel: epistemicEntities.length === 1 ? 'item' : 'items',
      tone: 'hypothesis',
      sectionId: 'epistemic-hypotheses',
      maxCols: epistemicEntities.length > 8 ? 2 : 1,
      allowBarycenter: true,
      members: epistemicEntities.map((node) => ({ node, symbols: [] })),
    });
  }

  // Flatten items and pack typed arrays for Rust WASM layout engine.
  const flatItems: Prepared2DModel['flatItems'] = [];
  const nodeIndexById = new Map<string, number>();

  lanes.forEach((lane, laneIndex) => {
    lane.members.forEach((member) => {
      const idx = flatItems.length;
      nodeIndexById.set(member.node.id, idx);
      flatItems.push({
        node: member.node,
        symbols: member.symbols,
        forceCompact: Boolean(member.forceCompact),
        laneIndex,
        sectionId: lane.sectionId,
      });
    });
  });

  const n = flatItems.length;
  const g = lanes.length;
  const nodeGroupIds = new Uint32Array(n);
  const nodeKindRanks = new Uint32Array(n);
  const nodeWidths = new Float32Array(n);
  const nodeHeights = new Float32Array(n);

  for (let i = 0; i < n; i++) {
    const item = flatItems[i];
    const effectiveCompact = isCompact || item.forceCompact;
    nodeGroupIds[i] = item.laneIndex;
    nodeKindRanks[i] = kindRankOrder[item.node.kind] ?? 5;
    nodeWidths[i] = estimateCardWidth(item.node.kind, effectiveCompact);
    nodeHeights[i] = estimateCardHeight(
      item.node,
      item.symbols,
      effectiveCompact,
    );
  }

  const edgeSrcList: number[] = [];
  const edgeDstList: number[] = [];
  const edgeWeightList: number[] = [];
  for (const edge of edges) {
    const u = nodeIndexById.get(edge.source);
    const v = nodeIndexById.get(edge.target);
    if (u !== undefined && v !== undefined && u !== v) {
      edgeSrcList.push(u);
      edgeDstList.push(v);
      edgeWeightList.push(
        edge.relation === 'derived_from' || edge.relation === 'uses'
          ? 2.5
          : 1.0,
      );
    }
  }

  const groupMaxCols = new Uint32Array(g);
  const groupBaryFlags = new Uint32Array(g);
  for (let laneIdx = 0; laneIdx < g; laneIdx++) {
    groupMaxCols[laneIdx] = lanes[laneIdx].maxCols;
    groupBaryFlags[laneIdx] = lanes[laneIdx].allowBarycenter ? 1 : 0;
  }

  const nonEmptyContentLanes = lanes
    .slice(1)
    .filter((lane) => lane.members.length > 0).length;

  const input: Layout2DInput = {
    nodeGroupIds,
    nodeKindRanks,
    nodeWidths,
    nodeHeights,
    edgeSrcs: new Uint32Array(edgeSrcList),
    edgeDsts: new Uint32Array(edgeDstList),
    edgeWeights: new Float32Array(edgeWeightList),
    groupCount: g,
    groupMaxCols,
    groupBaryFlags,
    params: {
      lanePadX: isCompact ? 18 : 22,
      lanePadTop: 74,
      lanePadBottom: 22,
      cardGapX: isCompact ? 16 : 22,
      cardGapY: isCompact ? 14 : 24,
      laneGapX: isCompact ? 38 : 48,
      laneGapY: isCompact ? 34 : 40,
      maxLanesPerRow:
        nonEmptyContentLanes <= 4 ? 2 : nonEmptyContentLanes <= 9 ? 3 : 4,
    },
  };

  return { lanes, flatItems, input };
}

export function materializeFlowNodes(
  model: Prepared2DModel,
  layout: Layout2DResult,
  isCompact: boolean,
): AnyFlowNode[] {
  const originX = 36;
  const originY = 36;
  const groupNodes: AnyFlowNode[] = [];
  const cardNodes: AnyFlowNode[] = [];

  model.lanes.forEach((lane, g) => {
    if (lane.members.length === 0) return;
    const gx = layout.groupRects[g * 4] + originX;
    const gy = layout.groupRects[g * 4 + 1] + originY;
    const gw = layout.groupRects[g * 4 + 2];
    const gh = layout.groupRects[g * 4 + 3];

    groupNodes.push({
      id: `swimlane-${lane.key}`,
      type: 'sectionGroup',
      position: { x: gx, y: gy },
      style: { width: gw, height: gh },
      data: {
        title: lane.title,
        pill: lane.pill,
        unitLabel: lane.unitLabel,
        tone: lane.tone,
        count: lane.members.length,
        sectionId: lane.sectionId,
      },
      draggable: false,
      selectable: false,
      focusable: false,
      zIndex: -1,
    } as AnyFlowNode);
  });

  model.flatItems.forEach((item, idx) => {
    const x = layout.nodeXY[idx * 2] + originX;
    const y = layout.nodeXY[idx * 2 + 1] + originY;
    const effectiveCompact = isCompact || item.forceCompact;

    cardNodes.push({
      id: item.node.id,
      type: 'evidence',
      position: { x, y },
      data: {
        ...item.node,
        isCompact: effectiveCompact,
        symbols: item.symbols,
        sectionId: item.sectionId,
      },
      draggable: false,
      selectable: true,
      focusable: true,
      ariaRole: 'button',
      ariaLabel: `${item.node.kind}: ${item.node.label}. ${item.node.expression}`,
    });
  });

  return [...groupNodes, ...cardNodes];
}

export function relationLabel(relation: EvidenceRelationType): string {
  return relation.replaceAll('_', ' ');
}
