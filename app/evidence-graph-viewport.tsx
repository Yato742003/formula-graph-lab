'use client';

import {
  Background,
  BackgroundVariant,
  Controls,
  MarkerType,
  MiniMap,
  Panel,
  ReactFlow,
  useNodesInitialized,
  useReactFlow,
  type Edge,
} from '@xyflow/react';
import {
  Compass,
  Cpu,
  Eye,
  LayoutGrid,
  List,
  Maximize2,
  Minimize2,
  Orbit,
  RotateCcw,
  SlidersHorizontal,
  Waypoints,
} from 'lucide-react';
import dynamic from 'next/dynamic';
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { evidenceNodeTypes } from '@/components/evidence-graph-nodes';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  edgeColors,
  materializeFlowNodes,
  minimapNodeColors,
  prepareUnified2DModel,
  relationLabel,
  type AnyFlowNode,
  type EvidenceFlowNode,
  type EvidenceNodeData,
  type Prepared2DModel,
  type SectionGroupData,
  type SectionGroupFlowNode,
} from '@/lib/evidence-graph-model';
import {
  cleanFormula,
  renderFormulaHtml,
  type GraphViewportEdge,
  type GraphViewportNode,
  type InCardSymbol,
} from '@/lib/graph-formula-render';
import {
  computeLayout2DAsync,
  computeLayout2DFallback,
  type Layout2DResult,
  type LayoutEngineKind,
} from '@/lib/graph-layout-wasm';
import type {
  EvidenceEntityType,
  EvidenceRelationType,
} from '@/lib/import-types';
import './graph/flow-canvas.css';

export {
  cleanFormula,
  renderFormulaHtml,
  type GraphViewportEdge,
  type GraphViewportNode,
  type InCardSymbol,
};
export type {
  AnyFlowNode,
  EvidenceFlowNode,
  SectionGroupData,
  SectionGroupFlowNode,
};
let prefetched3D = false;

const prefetch3DViewport = () => {
  if (prefetched3D || typeof window === 'undefined') return;
  prefetched3D = true;
  void import('@/app/graph-3d-viewport');
};

const Graph3DViewport = dynamic(
  () =>
    typeof window !== 'undefined'
      ? import('@/app/graph-3d-viewport')
      : Promise.resolve({ default: () => null }),
  {
    ssr: false,
    loading: () => (
      <div className="flex items-center justify-center w-full h-full min-h-0 text-slate-300 bg-[#060b16] text-xs font-mono tracking-wide">
        Loading 3D Scientific Observatory…
      </div>
    ),
  },
);


type EvidenceGraphViewportProps = {
  nodes: GraphViewportNode[];
  edges: GraphViewportEdge[];
  selectedId: string | null;
  onSelect: (nodeId: string) => void;
  loading?: boolean;
  hasSnapshot?: boolean;
  isZenMode?: boolean;
  onToggleZen?: () => void;
  onOpenInspector?: () => void;
};


function FitViewWatcher({
  nodeCount,
  filterKey,
}: {
  nodeCount: number;
  filterKey: string;
}) {
  const { fitView } = useReactFlow();
  const nodesInitialized = useNodesInitialized();
  const hasFittedRef = useRef(false);

  useEffect(() => {
    if (nodeCount === 0) return;

    // The stage can be 0-sized or unmeasured on first paint (hidden tab/drawer, async layout);
    // retry briefly instead of giving up so the first view is never a blank canvas.
    let timer: ReturnType<typeof setTimeout>;
    let attempts = 0;
    const tryFit = () => {
      const stage =
        typeof document !== 'undefined'
          ? document.querySelector('.react-flow-stage')
          : null;
      const notReady =
        (stage && (stage.clientWidth === 0 || stage.clientHeight === 0)) ||
        !nodesInitialized;
      if (notReady && attempts < 12) {
        attempts += 1;
        timer = setTimeout(tryFit, 150);
        return;
      }
      if (stage && (stage.clientWidth === 0 || stage.clientHeight === 0)) return;

      void fitView({
        padding: 0.12,
        maxZoom: 1.0,
        minZoom: 0.22,
        duration: hasFittedRef.current ? 240 : 0,
      });
      hasFittedRef.current = true;
    };
    timer = setTimeout(tryFit, 120);

    return () => clearTimeout(timer);
  }, [nodesInitialized, nodeCount, filterKey, fitView]);

  useEffect(() => {
    let resizeTimer: ReturnType<typeof setTimeout>;
    const handleResize = () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        const stage =
          typeof document !== 'undefined'
            ? document.querySelector('.react-flow-stage')
            : null;
        if (stage && (stage.clientWidth === 0 || stage.clientHeight === 0))
          return;

        void fitView({
          padding: 0.14,
          maxZoom: 1.0,
          minZoom: 0.22,
          duration: 240,
        });
      }, 150);
    };
    window.addEventListener('resize', handleResize);
    return () => {
      clearTimeout(resizeTimer);
      window.removeEventListener('resize', handleResize);
    };
  }, [fitView]);

  return null;
}

export default function EvidenceGraphViewport({
  nodes,
  edges,
  selectedId,
  onSelect,
  loading = false,
  hasSnapshot = false,
  isZenMode = false,
  onToggleZen,
  onOpenInspector,
}: EvidenceGraphViewportProps) {
  const [viewMode, setViewMode] = useState<'list' | '2d' | '3d'>('2d');
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [isCompactMode, setIsCompactMode] = useState(false);

  useEffect(() => {
    if (!isFullscreen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setIsFullscreen(false);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isFullscreen]);

  useEffect(() => {
    const rafId = requestAnimationFrame(() => {
      window.dispatchEvent(new Event('resize'));
    });
    return () => cancelAnimationFrame(rafId);
  }, [isFullscreen]);

  const relations = useMemo(
    () => [...new Set(edges.map((edge) => edge.relation))].sort(),
    [edges],
  );
  const kinds = useMemo(
    () => [...new Set(nodes.map((node) => node.kind))].sort(),
    [nodes],
  );
  const [disabledRelations, setDisabledRelations] = useState<
    Set<EvidenceRelationType>
  >(() => new Set());
  const [disabledKinds, setDisabledKinds] = useState<Set<EvidenceEntityType>>(
    () => new Set<EvidenceEntityType>(),
  );
  const [showIntraSectionDerivations, setShowIntraSectionDerivations] =
    useState(true);
  const [showCrossSectionDerivations, setShowCrossSectionDerivations] =
    useState(true);
  const activeFilterCount =
    disabledKinds.size +
    disabledRelations.size +
    (!showIntraSectionDerivations ? 1 : 0) +
    (!showCrossSectionDerivations ? 1 : 0);

  const toggleKind = useCallback(
    (kind: EvidenceEntityType, checked: boolean) => {
      setDisabledKinds((current) => {
        const next = new Set(current);
        if (checked) next.delete(kind);
        else next.add(kind);
        return next;
      });
    },
    [],
  );

  const visibleNodes = useMemo(
    () => nodes.filter((node) => !disabledKinds.has(node.kind)),
    [nodes, disabledKinds],
  );

  const visibleNodeIds = useMemo(
    () => new Set(visibleNodes.map((n) => n.id)),
    [visibleNodes],
  );

  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null);
  const [isMinimapOpen, setIsMinimapOpen] = useState(false);

  const activeFocusId = hoveredNodeId ?? selectedId;
  const activeNeighborNodeIds = useMemo(() => {
    if (!activeFocusId) return null;
    const set = new Set<string>([activeFocusId]);
    for (const edge of edges) {
      if (edge.source === activeFocusId) set.add(edge.target);
      if (edge.target === activeFocusId) set.add(edge.source);
    }
    return set;
  }, [activeFocusId, edges]);

  const activeEdgeIds = useMemo(() => {
    if (!activeFocusId) return null;
    const set = new Set<string>();
    for (const edge of edges) {
      if (edge.source === activeFocusId || edge.target === activeFocusId) {
        set.add(edge.id);
      }
    }
    return set;
  }, [activeFocusId, edges]);

  const visibleEdges = useMemo(
    () =>
      edges.filter(
        (edge) =>
          !disabledRelations.has(edge.relation) &&
          visibleNodeIds.has(edge.source) &&
          visibleNodeIds.has(edge.target),
      ),
    [edges, disabledRelations, visibleNodeIds],
  );

  // Unified 2D model + instant synchronous first-paint layout + async Rust/WASM Worker execution.
  const preparedModel = useMemo(
    () => prepareUnified2DModel(visibleNodes, edges, isCompactMode),
    [visibleNodes, edges, isCompactMode],
  );

  const syncLayout = useMemo(
    () => computeLayout2DFallback(preparedModel.input),
    [preparedModel],
  );

  const [wasmLayoutState, setWasmLayoutState] = useState<{
    model: Prepared2DModel;
    result: Layout2DResult;
  } | null>(null);

  useEffect(() => {
    let cancelled = false;
    void computeLayout2DAsync(preparedModel.input).then((result) => {
      if (!cancelled) {
        setWasmLayoutState({ model: preparedModel, result });
      }
    });
    return () => {
      cancelled = true;
    };
  }, [preparedModel]);

  const activeLayout =
    wasmLayoutState?.model === preparedModel
      ? wasmLayoutState.result
      : syncLayout;
  const layoutEngine: LayoutEngineKind = activeLayout.engine;

  const baseLayoutNodes = useMemo(
    () => materializeFlowNodes(preparedModel, activeLayout, isCompactMode),
    [preparedModel, activeLayout, isCompactMode],
  );

  const flowNodes = useMemo(
    () =>
      baseLayoutNodes.map((node) => {
        if (node.type === 'sectionGroup') {
          return node;
        }
        const isSelected = node.id === selectedId;
        const isDimmed =
          activeNeighborNodeIds !== null && !activeNeighborNodeIds.has(node.id);
        if (
          node.selected === isSelected &&
          Boolean(node.data.isDimmed) === isDimmed &&
          node.data.onSelectSymbol === onSelect
        ) {
          return node;
        }
        return {
          ...node,
          selected: isSelected,
          data: {
            ...node.data,
            isDimmed,
            onSelectSymbol: onSelect,
          },
        };
      }),
    [baseLayoutNodes, selectedId, activeNeighborNodeIds, onSelect],
  );

  const flowEdges = useMemo<Edge[]>(() => {
    const nodePosMap = new Map<string, { x: number; y: number }>();
    const nodeKindMap = new Map<string, EvidenceEntityType>();

    for (const fn of baseLayoutNodes) {
      if (fn.type !== 'sectionGroup') {
        nodePosMap.set(fn.id, fn.position);
        nodeKindMap.set(fn.id, (fn.data as EvidenceNodeData).kind);
      }
    }

    const resultEdges: Edge[] = [];
    const connectedPairs = new Set<string>();

    // 1. Authoritative real graph edges (semantic relations from Neo4j / snapshot).
    for (const edge of visibleEdges) {
      const srcPos = nodePosMap.get(edge.source);
      const tgtPos = nodePosMap.get(edge.target);
      if (!srcPos || !tgtPos) continue;

      const isContainment =
        edge.relation === 'contains' || edge.relation === 'has_version';
      // Structural containment is visually encoded by the frosted lane containers.
      if (isContainment) continue;

      const isHighlighted =
        activeEdgeIds !== null && activeEdgeIds.has(edge.id);
      const isDimmed = activeEdgeIds !== null && !isHighlighted;
      connectedPairs.add(`${edge.source}->${edge.target}`);

      const stroke = edgeColors[edge.relation] ?? '#64748b';
      const dx = tgtPos.x - srcPos.x;
      let sourceHandle: string;
      let targetHandle: string;
      let edgeType: string;

      if (
        edge.relation === 'defines' ||
        nodeKindMap.get(edge.target) === 'Symbol'
      ) {
        sourceHandle = 'right';
        targetHandle = 'left';
        edgeType = 'smoothstep';
      } else if (Math.abs(dx) < 80) {
        sourceHandle = 'bottom';
        targetHandle = 'top';
        edgeType = 'smoothstep';
      } else if (dx > 0) {
        sourceHandle = 'right';
        targetHandle = 'left';
        edgeType = 'default';
      } else {
        sourceHandle = 'right';
        targetHandle = 'left';
        edgeType = 'default';
      }

      resultEdges.push({
        id: edge.id,
        source: edge.source,
        target: edge.target,
        sourceHandle,
        targetHandle,
        type: edgeType,
        label: isHighlighted ? relationLabel(edge.relation) : undefined,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: stroke,
          width: 14,
          height: 14,
        },
        selectable: true,
        focusable: true,
        animated: edge.relation === 'supersedes' || isHighlighted,
        zIndex: isHighlighted ? 20 : isDimmed ? 1 : 12,
        style: {
          stroke,
          strokeWidth: isHighlighted ? 2.5 : isDimmed ? 1.15 : 1.9,
          opacity: isDimmed ? 0.25 : 0.94,
          transition: 'opacity 0.18s ease, stroke-width 0.18s ease',
        },
        labelStyle: {
          fill: '#0f172a',
          fontSize: 10,
          fontWeight: 700,
        },
        labelBgStyle: {
          fill: '#ffffff',
          fillOpacity: 1.0,
          stroke,
          strokeWidth: 1.4,
        },
        labelBgPadding: [3, 7] as [number, number],
        labelBgBorderRadius: 6,
        ariaLabel: `${relationLabel(edge.relation)} relation`,
      });
    }

    // 2. Subtle dashed reading-order guides (visually distinct from real mathematical derivations!).
    const secEqMap = new Map<string, string[]>();
    for (const fn of baseLayoutNodes) {
      if (fn.type === 'sectionGroup') {
        const secId = (fn.data as SectionGroupData).sectionId;
        if (secId) secEqMap.set(secId, []);
      }
    }
    for (const fn of baseLayoutNodes) {
      if (
        fn.type === 'evidence' &&
        (fn.data as EvidenceNodeData).kind === 'Equation'
      ) {
        const secId = (fn.data as EvidenceNodeData).sectionId;
        if (secId && secEqMap.has(secId)) {
          secEqMap.get(secId)!.push(fn.id);
        }
      }
    }

    const activeSectionIds = [...secEqMap.keys()].filter(
      (sid) => (secEqMap.get(sid)?.length ?? 0) > 0,
    );
    const guideStroke = '#94a3b8';

    if (showIntraSectionDerivations) {
      activeSectionIds.forEach((secId) => {
        const eqIds = secEqMap.get(secId) ?? [];
        for (let i = 0; i < eqIds.length - 1; i++) {
          const srcId = eqIds[i];
          const tgtId = eqIds[i + 1];
          const pairKey = `${srcId}->${tgtId}`;
          const revKey = `${tgtId}->${srcId}`;
          if (connectedPairs.has(pairKey) || connectedPairs.has(revKey))
            continue;

          const srcPos = nodePosMap.get(srcId);
          const tgtPos = nodePosMap.get(tgtId);
          // Skip vertical connector across folded sub-columns inside the same lane.
          if (srcPos && tgtPos && Math.abs(tgtPos.x - srcPos.x) > 80) continue;

          connectedPairs.add(pairKey);
          const isHighlighted =
            activeFocusId !== null &&
            (activeFocusId === srcId || activeFocusId === tgtId);
          const isDimmed = activeFocusId !== null && !isHighlighted;

          resultEdges.push({
            id: `reading-seq-${srcId}-${tgtId}`,
            source: srcId,
            target: tgtId,
            sourceHandle: 'bottom',
            targetHandle: 'top',
            type: 'smoothstep',
            markerEnd: {
              type: MarkerType.Arrow,
              color: isHighlighted ? '#475569' : guideStroke,
              width: 13,
              height: 13,
            },
            selectable: false,
            focusable: false,
            zIndex: isHighlighted ? 14 : 2,
            style: {
              stroke: isHighlighted ? '#475569' : guideStroke,
              strokeWidth: isHighlighted ? 1.8 : 1.35,
              strokeDasharray: '4 4',
              opacity: isDimmed ? 0.12 : isHighlighted ? 0.85 : 0.45,
              transition: 'opacity 0.18s ease',
            },
            ariaLabel: 'document reading sequence',
          });
        }
      });
    }

    if (showCrossSectionDerivations) {
      for (let s = 0; s < activeSectionIds.length - 1; s++) {
        const currEqs = secEqMap.get(activeSectionIds[s]) ?? [];
        const nextEqs = secEqMap.get(activeSectionIds[s + 1]) ?? [];
        if (currEqs.length === 0 || nextEqs.length === 0) continue;

        const lastEqId = currEqs[currEqs.length - 1];
        const firstNextEqId = nextEqs[0];
        const bridgeKey = `${lastEqId}->${firstNextEqId}`;
        if (connectedPairs.has(bridgeKey)) continue;

        const lastPos = nodePosMap.get(lastEqId);
        const nextPos = nodePosMap.get(firstNextEqId);
        // Never slash diagonally backward across row bands.
        if (!lastPos || !nextPos || nextPos.x <= lastPos.x) continue;

        connectedPairs.add(bridgeKey);
        const isHighlighted =
          activeFocusId !== null &&
          (activeFocusId === lastEqId || activeFocusId === firstNextEqId);
        const isDimmed = activeFocusId !== null && !isHighlighted;

        resultEdges.push({
          id: `reading-bridge-${lastEqId}-${firstNextEqId}`,
          source: lastEqId,
          target: firstNextEqId,
          sourceHandle: 'right',
          targetHandle: 'left',
          type: 'default',
          markerEnd: {
            type: MarkerType.Arrow,
            color: isHighlighted ? '#0f766e' : '#64748b',
            width: 13,
            height: 13,
          },
          selectable: false,
          focusable: false,
          zIndex: isHighlighted ? 14 : 2,
          style: {
            stroke: isHighlighted ? '#0f766e' : '#64748b',
            strokeWidth: isHighlighted ? 1.8 : 1.3,
            strokeDasharray: '6 5',
            opacity: isDimmed ? 0.1 : isHighlighted ? 0.85 : 0.36,
            transition: 'opacity 0.18s ease',
          },
          ariaLabel: 'section reading transition',
        });
      }
    }

    return resultEdges;
  }, [
    baseLayoutNodes,
    visibleEdges,
    activeEdgeIds,
    activeFocusId,
    showIntraSectionDerivations,
    showCrossSectionDerivations,
  ]);

  const handleNodeClick = useCallback(
    (_event: React.MouseEvent, node: AnyFlowNode) => {
      if (node.type === 'sectionGroup') {
        const secId = (node as SectionGroupFlowNode).data?.sectionId;
        if (secId) onSelect(secId);
        return;
      }
      onSelect(node.id);
    },
    [onSelect],
  );

  const hoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const handleNodeMouseEnter = useCallback(
    (_event: React.MouseEvent, node: AnyFlowNode) => {
      if (node.type === 'sectionGroup') return;
      if (hoverTimerRef.current) clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = setTimeout(() => {
        setHoveredNodeId(node.id);
      }, 45);
    },
    [],
  );
  const handleNodeMouseLeave = useCallback(() => {
    if (hoverTimerRef.current) clearTimeout(hoverTimerRef.current);
    hoverTimerRef.current = setTimeout(() => {
      setHoveredNodeId(null);
    }, 45);
  }, []);

  useEffect(() => {
    return () => {
      if (hoverTimerRef.current) clearTimeout(hoverTimerRef.current);
    };
  }, []);

  const toggleRelation = useCallback(
    (relation: EvidenceRelationType, checked: boolean) => {
      setDisabledRelations((current) => {
        const next = new Set(current);
        if (checked) next.delete(relation);
        else next.add(relation);
        return next;
      });
    },
    [],
  );

  const handleGraphKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLDivElement>) => {
      if (
        !['ArrowRight', 'ArrowDown', 'ArrowLeft', 'ArrowUp'].includes(event.key)
      ) {
        return;
      }
      if (event.target instanceof HTMLButtonElement) return;
      event.preventDefault();
      const currentIndex = nodes.findIndex((node) => node.id === selectedId);
      const direction =
        event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1 : -1;
      const start = currentIndex >= 0 ? currentIndex : direction > 0 ? -1 : 0;
      const nextIndex = (start + direction + nodes.length) % nodes.length;
      onSelect(nodes[nextIndex].id);
    },
    [nodes, onSelect, selectedId],
  );

  if (loading) {
    return (
      <output className="persisted-graph-loading">
        <span />
        <strong>Loading persisted evidence graph…</strong>
      </output>
    );
  }

  if (nodes.length === 0) {
    return (
      <div className="persisted-graph-empty">
        <strong>
          {hasSnapshot
            ? 'No equation evidence in this snapshot'
            : 'No persisted graph yet'}
        </strong>
        <span>
          {hasSnapshot
            ? 'This paper has no extracted equations. Its source and lineage records remain available.'
            : 'Import an arXiv HTML paper to create the first evidence snapshot.'}
        </span>
      </div>
    );
  }

  return (
    <div
      className={`persisted-graph-shell ${isFullscreen ? 'is-fullscreen' : ''} ${viewMode === '3d' ? 'is-3d' : ''}`}
    >
      <div className="relation-toolbar" aria-label="Graph controls">
        <fieldset className="view-mode-toggle">
          <legend className="sr-only">Viewport view</legend>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className={`view-mode-btn ${viewMode === 'list' ? 'is-active' : ''}`}
            onClick={() => setViewMode('list')}
            aria-pressed={viewMode === 'list'}
          >
            <List size={14} aria-hidden="true" />
            List
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className={`view-mode-btn ${viewMode === '2d' ? 'is-active' : ''}`}
            onClick={() => setViewMode('2d')}
            aria-pressed={viewMode === '2d'}
          >
            <Waypoints size={14} aria-hidden="true" />
            2D Map
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className={`view-mode-btn ${viewMode === '3d' ? 'is-active-3d' : ''}`}
            onClick={() => setViewMode('3d')}
            onMouseEnter={prefetch3DViewport}
            onFocus={prefetch3DViewport}
            aria-pressed={viewMode === '3d'}
          >
            <Orbit size={14} aria-hidden="true" />
            3D Space
          </Button>
        </fieldset>
        <output className="graph-scope" aria-live="polite">
          <strong>{visibleNodes.length}</strong> nodes
          <i aria-hidden="true" />
          <strong>{visibleEdges.length}</strong> relations
        </output>
        <div className="graph-toolbar-spacer" />
        {/* ponytail: native disclosure avoids a popover dependency, ceiling: one non-nested filter panel, upgrade: anchored popover when filters gain commands */}
        <details className="graph-filter-menu">
          <summary>
            <SlidersHorizontal size={14} aria-hidden="true" />
            <span>Filters</span>
            {activeFilterCount > 0 ? (
              <b aria-label={`${activeFilterCount} active filters`}>
                {activeFilterCount}
              </b>
            ) : null}
          </summary>
          <div className="graph-filter-popover">
            {kinds.length > 1 ? (
              <fieldset>
                <legend>Entities</legend>
                <div className="graph-filter-options">
                  {kinds.map((kind) => (
                    <label key={kind} htmlFor={`filter-kind-${kind}`}>
                      <Checkbox
                        id={`filter-kind-${kind}`}
                        name={`filter_kind_${kind}`}
                        checked={!disabledKinds.has(kind)}
                        onCheckedChange={(checked) =>
                          toggleKind(kind, checked === true)
                        }
                      />
                      {kind}
                    </label>
                  ))}
                </div>
              </fieldset>
            ) : null}
            <fieldset>
              <legend>Relations</legend>
              <div className="graph-filter-options">
                {relations.map((relation) => (
                  <label key={relation} htmlFor={`filter-rel-${relation}`}>
                    <Checkbox
                      id={`filter-rel-${relation}`}
                      name={`filter_rel_${relation}`}
                      checked={!disabledRelations.has(relation)}
                      onCheckedChange={(checked) =>
                        toggleRelation(relation, checked === true)
                      }
                    />
                    <i className={`graph-rel-dot is-rel-${relation}`} />
                    {relationLabel(relation)}
                  </label>
                ))}
              </div>
            </fieldset>
            <fieldset>
              <legend>Reading Guides</legend>
              <div className="graph-filter-options">
                <label htmlFor="filter-flow-intra">
                  <Checkbox
                    id="filter-flow-intra"
                    name="filter_flow_intra"
                    checked={showIntraSectionDerivations}
                    onCheckedChange={(checked) =>
                      setShowIntraSectionDerivations(checked === true)
                    }
                  />
                  Intra-section sequence
                </label>
                <label htmlFor="filter-flow-cross">
                  <Checkbox
                    id="filter-flow-cross"
                    name="filter_flow_cross"
                    checked={showCrossSectionDerivations}
                    onCheckedChange={(checked) =>
                      setShowCrossSectionDerivations(checked === true)
                    }
                  />
                  Cross-section reading guides
                </label>
              </div>
            </fieldset>
            <div className="graph-filter-footer">
              <span>
                {visibleNodes.length}/{nodes.length} nodes ·{' '}
                {visibleEdges.length}/{edges.length} relations
              </span>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => {
                  setDisabledRelations(new Set());
                  setDisabledKinds(new Set());
                  setShowIntraSectionDerivations(true);
                  setShowCrossSectionDerivations(true);
                }}
                disabled={activeFilterCount === 0}
              >
                <RotateCcw size={13} aria-hidden="true" />
                Reset
              </Button>
            </div>
          </div>
        </details>
        {viewMode === '2d' ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className={`density-toggle-btn ${isCompactMode ? 'is-active' : ''}`}
            onClick={() => setIsCompactMode((prev) => !prev)}
            title={
              isCompactMode
                ? 'Switch to Detailed Formula Cards'
                : 'Switch to Compact Nodes (Fits large graphs in view)'
            }
            aria-label={isCompactMode ? 'Detailed Cards' : 'Compact Nodes'}
          >
            <LayoutGrid size={13} className="mr-1 text-indigo-500" />
            <span>{isCompactMode ? 'Compact' : 'Detailed'}</span>
          </Button>
        ) : null}
        {onToggleZen ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className={`zen-toggle-btn ${isZenMode ? 'is-active' : ''}`}
            onClick={onToggleZen}
            title={
              isZenMode
                ? 'Exit Zen Mode (Press Z)'
                : 'Zen Focus Mode: Hide Sidebars (Press Z)'
            }
            aria-label={isZenMode ? 'Exit Zen Mode' : 'Zen Focus Mode'}
          >
            <Eye size={13} className="mr-1 text-sky-500" />
            <span>{isZenMode ? 'Exit Zen' : 'Zen'}</span>
          </Button>
        ) : null}
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className={`fullscreen-toggle-btn ${isFullscreen ? 'is-active' : ''}`}
          onClick={() => setIsFullscreen((prev) => !prev)}
          title={isFullscreen ? 'Exit Fullscreen (Esc)' : 'Maximize Fullscreen'}
          aria-label={isFullscreen ? 'Exit Fullscreen' : 'Maximize Fullscreen'}
        >
          {isFullscreen ? (
            <Minimize2 size={13} className="mr-1" />
          ) : (
            <Maximize2 size={13} className="mr-1" />
          )}
          <span>{isFullscreen ? 'Exit' : 'Expand'}</span>
        </Button>
      </div>

      <section
        className={`react-flow-stage ${viewMode === '3d' ? 'is-spatial' : ''} ${viewMode === 'list' ? 'is-hidden' : ''}`}
        hidden={viewMode === 'list'}
        aria-label="Interactive evidence graph"
      >
        {viewMode === '3d' ? (
          <Graph3DViewport
            nodes={visibleNodes}
            edges={visibleEdges}
            selectedId={selectedId}
            onSelect={onSelect}
            isFullscreen={isFullscreen}
          />
        ) : (
          <>
            <span className="sr-only" id="graph-keyboard-help">
              Use arrow keys to move selection between evidence nodes. Press
              Enter or Space on a focused node to select it.
            </span>
            <ReactFlow<AnyFlowNode, Edge>
              nodes={flowNodes}
              edges={flowEdges}
              nodeTypes={evidenceNodeTypes}
              onNodeClick={handleNodeClick}
              onPaneClick={() => onSelect('')}
              onNodeMouseEnter={handleNodeMouseEnter}
              onNodeMouseLeave={handleNodeMouseLeave}
              nodesDraggable={false}
              nodesConnectable={false}
              nodesFocusable
              edgesFocusable
              elementsSelectable
              deleteKeyCode={null}
              minZoom={0.22}
              maxZoom={2}
              fitView
              fitViewOptions={{ padding: 0.12, maxZoom: 1.0 }}
              autoPanOnNodeFocus
              aria-describedby="graph-keyboard-help"
              onKeyDown={handleGraphKeyDown}
              tabIndex={0}
              ariaLabelConfig={{
                'node.a11yDescription.default':
                  'Press Enter or Space to select this evidence node.',
                'controls.ariaLabel': 'Graph zoom controls',
                'controls.zoomIn.ariaLabel': 'Zoom graph in',
                'controls.zoomOut.ariaLabel': 'Zoom graph out',
                'controls.fitView.ariaLabel': 'Fit all evidence in view',
                'minimap.ariaLabel': 'Evidence graph overview',
              }}
            >
              <FitViewWatcher
                nodeCount={flowNodes.length}
                filterKey={`${disabledKinds.size}-${disabledRelations.size}-${flowNodes.length}-${isCompactMode ? 'c' : 'd'}-${isZenMode ? 'z' : 'n'}-${layoutEngine}-${wasmLayoutState?.model === preparedModel ? 'w' : 's'}`}
              />
              <Background
                variant={BackgroundVariant.Dots}
                gap={22}
                size={1.2}
              />
              <Panel position="bottom-right" className="minimap-panel">
                <div className="minimap-panel-actions">
                  {layoutEngine === 'rust-wasm' ? (
                    <span
                      className="layout-engine-badge"
                      title={`Rust WebAssembly Worker layout (${activeLayout.durationMs.toFixed(1)} ms)`}
                    >
                      <Cpu size={11} aria-hidden="true" />
                      WASM
                    </span>
                  ) : null}
                  <button
                    type="button"
                    className="minimap-toggle-btn"
                    onClick={() => setIsMinimapOpen((prev) => !prev)}
                    aria-expanded={isMinimapOpen}
                    title={
                      isMinimapOpen
                        ? 'Collapse Overview MiniMap'
                        : 'Expand Overview MiniMap'
                    }
                  >
                    <Compass size={13} className="shrink-0 text-cyan-500" />
                    <span>Overview</span>
                    <span className="minimap-toggle-arrow">
                      {isMinimapOpen ? '▼' : '▲'}
                    </span>
                  </button>
                </div>
                {isMinimapOpen ? (
                  <div className="minimap-container">
                    <MiniMap
                      className="evidence-minimap"
                      pannable
                      zoomable
                      ariaLabel="Evidence graph overview"
                      maskColor="rgba(15, 23, 42, 0.45)"
                      maskStrokeColor="#38bdf8"
                      maskStrokeWidth={2}
                      nodeBorderRadius={3}
                      nodeColor={(node) => {
                        if (node.type === 'sectionGroup')
                          return 'rgba(148, 163, 184, 0.25)';
                        const kind = (node.data as EvidenceNodeData).kind;
                        return minimapNodeColors[kind] ?? '#64748b';
                      }}
                    />
                  </div>
                ) : null}
              </Panel>
              <Controls position="top-left" showInteractive={false} />
            </ReactFlow>
          </>
        )}
      </section>

      {selectedId ? (
        <button
          type="button"
          className="mobile-inspector-link"
          onClick={() => {
            if (onOpenInspector) onOpenInspector();
            else {
              const inspector = document.getElementById('formula-inspector');
              inspector?.scrollIntoView?.({ block: 'nearest' });
              inspector?.focus({ preventScroll: true });
            }
          }}
        >
          View selected evidence
        </button>
      ) : null}
      <ol
        className={`mobile-graph-list ${viewMode === '3d' ? 'is-hidden' : viewMode === 'list' ? 'is-active' : ''}`}
        hidden={viewMode === '3d'}
        aria-label="Evidence nodes"
      >
        {visibleNodes.map((node) => (
          <li key={node.id}>
            <button
              type="button"
              aria-pressed={selectedId === node.id}
              onClick={() => onSelect(node.id)}
            >
              <span>{node.kind}</span>
              <strong>{node.label}</strong>
              <code>{node.expression}</code>
            </button>
          </li>
        ))}
      </ol>
    </div>
  );
}
