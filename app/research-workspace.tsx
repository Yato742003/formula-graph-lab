'use client';

import Link from 'next/link';
import type { PaperProvenanceContext } from '@/lib/report-export';
import StageNav, {
  WorkbenchLeftSpine,
  WorkbenchModeSwitcher,
  useIsMobileViewport,
  useSampleWalkthrough,
  useWorkbenchMode,
  useWorkbenchStageShortcuts,
  useWorkspaceLocation,
  syncWorkspaceContext,
  withContext,
} from '@/components/workspace-shell';
import {
  type CompatibilityView,
  type LineageView,
  type CoverageView,
  parseCompatibilityView,
  parseLineageView,
  parseCoverageView,
} from '@/lib/research-view';
import {
  Activity,
  ArrowRight,
  BookOpenText,
  ChevronRight,
  Network,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Search,
} from 'lucide-react';
import {
  SyntheticEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { GraphViewportEdge, GraphViewportNode } from '@/app/evidence-graph-viewport';
import { Button } from '@/components/ui/button';
import type {
  EvidenceGraphSnapshotResponse,
  EvidenceSearchHit,
  EvidenceSearchResponse,
  WorkspaceImportResponse,
} from '@/lib/import-types';
import { normalizeArxivHtmlUrl, PaperUrlError } from '@/lib/paper-url';
import { FormulaInspectorPanel } from './workspace/formula-inspector-panel';
import { GraphWorkspacePanel } from './workspace/graph-workspace-panel';
import { demoConnections, demoNodes, demoPaperSections } from './workspace/demo-data';
import {
  buildEvidenceInspector,
  demoInspector,
  formulaAnalysisFromPayload,
  graphErrorMessage,
  graphNodeExpression,
  graphNodeLabel,
  graphNodeMeta,
  importErrorMessage,
  isRecord,
  payloadString,
  searchErrorMessage,
} from './workspace/helpers';
import { PaperSourcesSidebar } from './workspace/paper-sources-sidebar';
import {
  buildQuickFlowSteps,
  CompatibilityPolicyNote,
  CompatibilityWalkthroughCard,
  SpecReadinessInspector,
  SpecWalkthroughCard,
} from './workspace/stage-walkthroughs';
import type { ResearchWorkspaceProps } from './workspace/types';
import { WorkspaceImportStrip } from './workspace/workspace-import-strip';
import { WorkspaceSearchDialog } from './workspace/workspace-search-dialog';

export { buildEvidenceInspector };


export default function ResearchWorkspace({ user, stage, initialMode }: ResearchWorkspaceProps) {
  const { params: workspaceParams } = useWorkspaceLocation();
  const { walkthroughEnabled, setWalkthrough } = useSampleWalkthrough();
  const { mode: workbenchMode, setWorkbenchMode } = useWorkbenchMode(stage, initialMode);
  const isQuickGraph = stage === 'graph' && workbenchMode === 'quick';
  useWorkbenchStageShortcuts(workspaceParams);
  const helpHref = withContext('/help', workspaceParams);
  const opsHref = withContext('/ops', workspaceParams);
  const [selectedId, setSelectedId] = useState<string | null>('scaled');
  const [isImporting, setIsImporting] = useState(false);
  const [importPhaseIdx, setImportPhaseIdx] = useState(0);
  const [imported, setImported] = useState<WorkspaceImportResponse | null>(
    null,
  );
  const [graphSnapshot, setGraphSnapshot] =
    useState<EvidenceGraphSnapshotResponse | null>(null);
  const [isGraphLoading, setIsGraphLoading] = useState(false);
  const [graphNotice, setGraphNotice] = useState('Loading saved evidence…');
  const [graphFailure, setGraphFailure] = useState<string | null>(null);
  const graphLoadTarget = useRef<{ id: string; version?: number } | undefined>(undefined);
  const loadedPaperRef = useRef<{ id: string; version?: number } | null>(null);
  const [selectedSearchHit, setSelectedSearchHit] =
    useState<EvidenceSearchHit | null>(null);
  const [localTex, setLocalTex] = useState(false);
  const [texSource, setTexSource] = useState('');
  const [texFilename, setTexFilename] = useState('');
  const [texTitle, setTexTitle] = useState('');
  const [paperUrl, setPaperUrl] = useState('https://arxiv.org/html/1706.03762');
  const [notice, setNotice] = useState(
    'Curated demo · import an arXiv HTML paper to replace it',
  );
  const [isSearchOpen, setIsSearchOpen] = useState(false);
  const [isSearching, setIsSearching] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResult, setSearchResult] =
    useState<EvidenceSearchResponse | null>(null);
  const [searchNotice, setSearchNotice] = useState(
    'Search exact symbols, concepts, claims, and neighboring evidence',
  );
  const isMobileViewport = useIsMobileViewport();
  const [leftCollapsedOverride, setLeftCollapsedOverride] = useState<boolean | null>(null);
  const isLeftCollapsed = leftCollapsedOverride ?? isMobileViewport;
  const setIsLeftCollapsed = useCallback(
    (next: boolean | ((prev: boolean) => boolean)) => {
      setLeftCollapsedOverride((prev) => {
        const current = prev ?? isMobileViewport;
        return typeof next === 'function' ? next(current) : next;
      });
    },
    [isMobileViewport],
  );
  const [rightCollapsedOverride, setRightCollapsedOverride] = useState<boolean | null>(null);
  const isRightCollapsed = rightCollapsedOverride ?? isMobileViewport;
  const setIsRightCollapsed = useCallback((next: boolean | ((previous: boolean) => boolean)) => {
    setRightCollapsedOverride(previous => typeof next === 'function' ? next(previous ?? isMobileViewport) : next);
  }, [isMobileViewport]);
  const inspectorFocusRequested = useRef(false);
  useEffect(() => {
    if (!isRightCollapsed && inspectorFocusRequested.current) {
      inspectorFocusRequested.current = false;
      const inspector = document.getElementById('formula-inspector');
      inspector?.scrollIntoView?.({ block: 'start' });
      inspector?.focus({ preventScroll: true });
    }
  }, [isRightCollapsed]);
  const openInspector = useCallback(() => {
    if (!isRightCollapsed) {
      const inspector = document.getElementById('formula-inspector');
      inspector?.scrollIntoView?.({ block: 'start' });
      inspector?.focus({ preventScroll: true });
    } else {
      inspectorFocusRequested.current = true;
      setIsRightCollapsed(false);
    }
  }, [isRightCollapsed, setIsRightCollapsed]);
  const [isZenMode, setIsZenMode] = useState(false);
  const [isImportExpanded, setIsImportExpanded] = useState(false);
  const [acceptedContractsByEq, setAcceptedContractsByEq] = useState<
    Record<string, Record<string, { category: string; shape: string }>>
  >({});
  const [contractSyncTick, setContractSyncTick] = useState(0);
  const researchMoveRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!isSearchOpen) return;
    const previousFocus = document.activeElement as HTMLElement | null;
    const dialog = document.getElementById('graph-search-panel') as HTMLDialogElement;
    dialog.showModal();
    document.getElementById('search-evidence-query')?.focus();
    return () => {
      dialog.close();
      previousFocus?.focus();
    };
  }, [isSearchOpen]);

  const toggleZenMode = useCallback(() => {
    setIsZenMode((prev) => {
      const next = !prev;
      setIsLeftCollapsed(next);
      setIsRightCollapsed(next);
      return next;
    });
  }, [setIsLeftCollapsed, setIsRightCollapsed]);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const isInput =
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.isContentEditable);

      if (e.key === 'Escape') {
        if (isSearchOpen) {
          setIsSearchOpen(false);
        } else if (selectedId) {
          setSelectedId(null);
        }
        return;
      }

      if (isInput) return;

      if (
        (e.key.toLowerCase() === 'k' && (e.ctrlKey || e.metaKey)) ||
        e.key === '/'
      ) {
        e.preventDefault();
        setIsSearchOpen((open) => !open);
        return;
      }

      if (
        e.key.toLowerCase() === 'z' &&
        !e.metaKey &&
        !e.ctrlKey &&
        !e.altKey
      ) {
        e.preventDefault();
        toggleZenMode();
      } else if (e.key === '[' && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        setIsLeftCollapsed((prev) => !prev);
      } else if (e.key === ']' && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        if (isRightCollapsed) openInspector();
        else setIsRightCollapsed(true);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [toggleZenMode, isSearchOpen, selectedId, setIsLeftCollapsed, setIsRightCollapsed, isRightCollapsed, openInspector]);

  useEffect(() => {
    if (!isImporting) return;
    const timer = window.setInterval(() => {
      setImportPhaseIdx((idx) => (idx < 3 ? idx + 1 : idx));
    }, 900);
    return () => window.clearInterval(timer);
  }, [isImporting]);

  useEffect(() => {
    const rafId = requestAnimationFrame(() => {
      window.dispatchEvent(new Event('resize'));
    });
    return () => cancelAnimationFrame(rafId);
  }, [isLeftCollapsed, isRightCollapsed, isZenMode]);

  // Suppress benign ResizeObserver loop notifications in dev overlays
  useEffect(() => {
    const handleResizeObserverError = (e: ErrorEvent) => {
      if (
        e.message?.includes(
          'ResizeObserver loop completed with undelivered notifications',
        ) ||
        e.message?.includes('ResizeObserver loop limit exceeded')
      ) {
        e.stopImmediatePropagation();
        e.preventDefault();
      }
    };
    window.addEventListener('error', handleResizeObserverError, true);
    return () =>
      window.removeEventListener('error', handleResizeObserverError, true);
  }, []);

  // --- Sprint 5A State & Handlers ---
  const [activeViewTab, setActiveViewTab] = useState<
    'lineage' | 'spec' | 'compat'
  >(
    stage === 'graph' ? 'lineage' : stage === 'compatibility' ? 'compat' : 'spec',
  );

  function selectPrimaryView(view: 'papers' | 'research') {
    if (view === 'research') {
      setActiveViewTab('spec');
      setIsImportExpanded(false);
      return;
    }

    setActiveViewTab('lineage');
    setIsImportExpanded(false);
  }

  function selectCompatibilityView() {
    setActiveViewTab('compat');
    setIsLeftCollapsed(false);
    setIsImportExpanded(false);
  }

  const focusResearchMove = useCallback(() => {
    setActiveViewTab('lineage');
    setIsLeftCollapsed(false);
    setIsImportExpanded(false);
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        researchMoveRef.current?.scrollIntoView?.({
          behavior: 'smooth',
          block: 'nearest',
        });
      });
    });
  }, [setIsLeftCollapsed]);

  const [copiedLatex, setCopiedLatex] = useState(false);

  const [compatMappings, setCompatMappings] = useState<CompatibilityView[]>([]);
  const [lineageRelations, setLineageRelations] = useState<LineageView[]>([]);
  const [multiPaperCoverage, setMultiPaperCoverage] = useState<CoverageView[]>(
    [],
  );
  const [lineageFilter, setLineageFilter] = useState('');
  const [hiddenPaperIds, setHiddenPaperIds] = useState<Set<string>>(new Set());
  const [paperTitleOverrides, setPaperTitleOverrides] = useState<Map<string, string>>(new Map());
  const [editingPaperId, setEditingPaperId] = useState<string | null>(null);
  const [selectedLineageId, setSelectedLineageId] = useState<string | null>(
    null,
  );
  const [isReviewingCompatId, setIsReviewingCompatId] = useState<string | null>(
    null,
  );
  const [isReviewingLineageId, setIsReviewingLineageId] = useState<
    string | null
  >(null);
  const [reviewNotes, setReviewNotes] = useState<Record<string, string>>({});
  const [researchLoadNotice, setResearchLoadNotice] = useState(
    'Loading research records…',
  );
  const [researchRecordsState, setResearchRecordsState] = useState<
    'loading' | 'loaded' | 'unavailable'
  >('loading');
  const [researchRecordsPartial, setResearchRecordsPartial] = useState(false);
  const [researchRevision, setResearchRevision] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    async function loadResearch() {
      try {
        const responses = await Promise.all([
          fetch('/api/research/compatibility?limit=100', {
            signal: controller.signal,
          }),
          fetch('/api/research/lineage?limit=100', {
            signal: controller.signal,
          }),
          fetch('/api/research/lineage/coverage', {
            signal: controller.signal,
          }),
        ]);
        if (responses.some((response) => !response.ok))
          throw new Error('Research unavailable');
        const [compatibility, lineage, coverage] = await Promise.all(
          responses.map((r) => r.json()),
        );
        const mappings = parseCompatibilityView(compatibility);
        const relations = parseLineageView(lineage);
        const papers = parseCoverageView(coverage);
        if (controller.signal.aborted) return;
        setCompatMappings(mappings);
        setLineageRelations(relations);
        setMultiPaperCoverage(papers);
        setResearchRecordsState('loaded');
        const partial =
          (isRecord(compatibility) &&
            Number(compatibility.total) > mappings.length) ||
          (isRecord(lineage) && Number(lineage.total) > relations.length);
        setResearchRecordsPartial(partial);
        setResearchLoadNotice(
          partial
            ? 'Partial research view: showing the first 100 records per list.'
            : mappings.length || relations.length || papers.length
              ? 'Research records loaded from the workspace.'
              : 'No saved research records in this workspace.',
        );
      } catch {
        if (!controller.signal.aborted) {
          setResearchRecordsState('unavailable');
          setResearchLoadNotice(
            'Saved research records could not be loaded. The curated demo remains illustrative only.',
          );
        }
      }
    }
    void loadResearch();
    return () => controller.abort();
  }, [researchRevision]);

  const [researchNotice, setResearchNotice] = useState<string | null>(null);
  const reviewRequests = useRef(
    new Map<string, { body: string; key: string }>(),
  );
  const reviewInFlight = useRef(new Set<string>());

  function reviewRequest(
    url: string,
    payload: { decision: string; notes: string },
  ) {
    const body = JSON.stringify(payload);
    const previous = reviewRequests.current.get(url);
    const request =
      previous?.body === body ? previous : { body, key: crypto.randomUUID() };
    reviewRequests.current.set(url, request);
    return fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'x-idempotency-key': request.key,
      },
      body: request.body,
    });
  }

  const handleReviewBinding = async (mappingId: string) => {
    const notes = reviewNotes[mappingId]?.trim();
    if (!notes) {
      setResearchNotice('Enter the binding and evidence scope before review.');
      return;
    }
    if (reviewInFlight.current.has('compatibility')) return;
    reviewInFlight.current.add('compatibility');
    setIsReviewingCompatId(mappingId);
    setResearchNotice(null);
    try {
      const url =
        '/api/research/compatibility/' + encodeURIComponent(mappingId);
      const response = await reviewRequest(url + '/reviews', {
        decision: 'reviewed',
        notes,
      });
      if (!response.ok) throw new Error('Review rejected');
      const receipt = await response.json();
      if (
        !isRecord(receipt) ||
        receipt.mapping_id !== mappingId ||
        receipt.decision !== 'reviewed' ||
        typeof receipt.review_id !== 'string'
      )
        throw new Error('Invalid review receipt');
      const refreshed = await fetch(url);
      if (!refreshed.ok) throw new Error('Could not reload assessment');
      const [updated] = parseCompatibilityView({
        items: [await refreshed.json()],
      });
      if (updated.mappingId !== mappingId)
        throw new Error('Invalid assessment');
      setCompatMappings((prev) =>
        prev.map((item) =>
          item.mappingId === mappingId
            ? {
                ...updated,
              }
            : item,
        ),
      );
      setResearchNotice('Review saved and assessment reloaded.');
    } catch {
      setResearchNotice(
        'Could not confirm the review. Displayed assessment is unchanged; retry.',
      );
    } finally {
      reviewInFlight.current.delete('compatibility');
      setIsReviewingCompatId(null);
    }
  };

  const handleReviewLineage = async (
    lineageId: string,
    decision: 'reviewed' | 'rejected',
  ) => {
    const notes = reviewNotes[lineageId]?.trim();
    if (!notes) {
      setResearchNotice('Enter the source evidence and review rationale.');
      return;
    }
    if (reviewInFlight.current.has('lineage')) return;
    reviewInFlight.current.add('lineage');
    setIsReviewingLineageId(lineageId);
    setResearchNotice(null);
    try {
      const response = await reviewRequest(
        '/api/research/lineage/' + encodeURIComponent(lineageId) + '/reviews',
        {
          decision,
          notes,
        },
      );
      if (!response.ok) throw new Error('Review rejected');
      const receipt = await response.json();
      if (
        !isRecord(receipt) ||
        receipt.assertion_id !== lineageId ||
        receipt.status !== decision ||
        !isRecord(receipt.review) ||
        typeof receipt.review.review_id !== 'string'
      ) {
        throw new Error('Invalid review receipt');
      }
      setLineageRelations((prev) =>
        prev.map((item) =>
          item.id === lineageId
            ? {
                ...item,
                status: decision,
              }
            : item,
        ),
      );
      setResearchNotice('Source review saved.');
    } catch {
      setResearchNotice(
        'Could not confirm the source review. Displayed status is unchanged; retry.',
      );
    } finally {
      reviewInFlight.current.delete('lineage');
      setIsReviewingLineageId(null);
    }
  };

  const hasPersistedGraph = Boolean(graphSnapshot?.paper);
  const importNotice =
    hasPersistedGraph && notice.startsWith('Curated demo')
      ? 'Saved paper evidence loaded.'
      : notice;
  const evidenceNodes = useMemo(
    () => graphSnapshot?.nodes ?? [],
    [graphSnapshot],
  );
  const evidenceEdges = useMemo(
    () => graphSnapshot?.edges ?? [],
    [graphSnapshot],
  );
  const graphNodes = useMemo<GraphViewportNode[]>(
    () =>
      hasPersistedGraph
        ? evidenceNodes.map((node) => ({
            id: node.uuid,
            kind: node.kind,
            label: graphNodeLabel(node),
            expression: graphNodeExpression(node),
            meta: graphNodeMeta(node),
          }))
        : demoNodes.map((node) => ({
            id: node.id,
            kind:
              node.type === 'hypothesis'
                ? 'Hypothesis'
                : node.type === 'concept'
                  ? 'Concept'
                  : 'Equation',
            label: node.label,
            expression: node.formula,
            meta: node.source,
          })),
    [evidenceNodes, hasPersistedGraph],
  );
  const graphConnections = useMemo<GraphViewportEdge[]>(
    () =>
      hasPersistedGraph
        ? evidenceEdges.map((edge) => ({
            id: edge.uuid,
            source: edge.source_uuid,
            target: edge.target_uuid,
            relation: edge.relation,
          }))
        : demoConnections,
    [evidenceEdges, hasPersistedGraph],
  );
  const selectedEvidence = useMemo(
    () => evidenceNodes.find((node) => node.uuid === selectedId) ?? null,
    [evidenceNodes, selectedId],
  );
  const selectedDemo = useMemo(
    () => demoNodes.find((node) => node.id === selectedId) ?? demoNodes[0],
    [selectedId],
  );
  const persistedVersionNode = useMemo(
    () =>
      evidenceNodes.find(
        (node) =>
          node.kind === 'PaperVersion' &&
          node.version === graphSnapshot?.paper?.version,
      ) ?? null,
    [evidenceNodes, graphSnapshot],
  );
  const inspector = useMemo(() => {
    const sourceUrl =
      graphSnapshot?.paper?.source_url ??
      imported?.paper.source_url ??
      'https://arxiv.org/html/1706.03762v7';
    if (selectedSearchHit?.uuid === selectedId) {
      return buildEvidenceInspector(
        selectedSearchHit,
        sourceUrl,
        evidenceNodes,
        evidenceEdges,
      );
    }
    if (selectedEvidence) {
      return buildEvidenceInspector(
        selectedEvidence,
        sourceUrl,
        evidenceNodes,
        evidenceEdges,
      );
    }
    return hasPersistedGraph ? null : demoInspector(selectedDemo);
  }, [
    evidenceEdges,
    evidenceNodes,
    graphSnapshot,
    hasPersistedGraph,
    imported,
    selectedDemo,
    selectedEvidence,
    selectedId,
    selectedSearchHit,
  ]);
  const paperSections = useMemo(() => {
    if (hasPersistedGraph) {
      const selectedSectionId = selectedEvidence?.payload.section_id;
      return evidenceNodes
        .filter((node) => node.kind === 'Section')
        .map((node) => ({
          id: node.logical_id,
          graphId: node.uuid,
          label: graphNodeLabel(node),
          count: Array.isArray(node.payload.equation_ids)
            ? node.payload.equation_ids.length
            : 0,
          active: selectedSectionId === node.logical_id,
        }));
    }
    return demoPaperSections.map((section, index) => ({
      ...section,
      id: `demo-${index}`,
      graphId: null,
    }));
  }, [evidenceNodes, hasPersistedGraph, selectedEvidence]);
  const filteredCoverage = useMemo(() => {
    const query = lineageFilter.trim().toLowerCase();
    const visible = multiPaperCoverage
      .filter((paper) => !hiddenPaperIds.has(paper.id))
      .map((paper) => {
        const override = paperTitleOverrides.get(paper.id);
        return override ? { ...paper, title: override } : paper;
      });
    if (!query) return visible;
    return visible.filter((paper) =>
      `${paper.id} ${paper.title} ${paper.authors}`.toLowerCase().includes(query),
    );
  }, [lineageFilter, multiPaperCoverage, hiddenPaperIds, paperTitleOverrides]);
  const persistedAuthors = Array.isArray(persistedVersionNode?.payload.authors)
    ? persistedVersionNode.payload.authors.filter(
        (author): author is string => typeof author === 'string',
      )
    : [];
  const paperTitle =
    graphSnapshot?.paper?.title ??
    imported?.paper.title ??
    'Attention Is All You Need';
  const paperId =
    graphSnapshot?.paper?.paper_id ?? imported?.paper.paper_id ?? '1706.03762';
  const paperVersion =
    graphSnapshot?.paper?.version ?? imported?.paper.version ?? 7;
  const equationPaper = selectedEvidence && graphSnapshot?.paper?.paper_id === selectedEvidence.paper_id &&
    graphSnapshot.paper.version === selectedEvidence.version ? graphSnapshot.paper : undefined;
  const equationImport = selectedEvidence && imported?.paper.paper_id === selectedEvidence.paper_id &&
    imported.paper.version === selectedEvidence.version ? imported.paper : undefined;
  const equationVersionNode = selectedEvidence ? evidenceNodes.find(node => node.kind === 'PaperVersion' &&
    node.paper_id === selectedEvidence.paper_id && node.version === selectedEvidence.version) : undefined;
  const equationSource = equationPaper ?? equationImport;
  const paperProvenance: PaperProvenanceContext | undefined = selectedEvidence?.kind === 'Equation' ? {
    paperId: selectedEvidence.paper_id,
    version: String(selectedEvidence.version ?? 'unknown'),
    title: equationSource?.title ?? payloadString(equationVersionNode?.payload ?? {}, ['title'], ''),
    sourceUrl: equationSource?.source_url ?? payloadString(equationVersionNode?.payload ?? {}, ['source_url'], ''),
    sourceSha256: equationSource?.source_sha256 ?? payloadString(equationVersionNode?.payload ?? {}, ['source_sha256'], ''),
    equationLabel: graphNodeLabel(selectedEvidence),
    equationLatex: graphNodeExpression(selectedEvidence),
    anchor: payloadString(selectedEvidence.payload, ['anchor', 'source_anchor'], ''),
    section: payloadString(selectedEvidence.payload, ['section'], ''),
    canonicalHash: formulaAnalysisFromPayload(selectedEvidence.payload)?.canonicalHash,
  } : undefined;
  const paperAuthors =
    persistedAuthors.length > 0
      ? persistedAuthors
      : (imported?.paper.authors ?? (hasPersistedGraph ? [] : ['Vaswani et al.']));
  const equationCount = hasPersistedGraph
    ? evidenceNodes.filter((node) => node.kind === 'Equation').length
    : (imported?.paper.equations.length ?? 7);

  const selectedEquationUuid =
    hasPersistedGraph && selectedEvidence?.kind === 'Equation'
      ? selectedEvidence.uuid
      : null;

  useEffect(() => {
    if (!selectedEquationUuid) return;
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch(
          `/api/contract-reviews/batch?equation_uuid=${encodeURIComponent(selectedEquationUuid)}`,
          { signal: controller.signal },
        );
        if (!response.ok || controller.signal.aborted) return;
        const data = (await response.json()) as {
          items?: Array<{
            symbol?: string;
            latest_review?: {
              decision?: string;
              reviewed_contract?: {
                category?: string;
                shape?: Array<string | number> | null;
              } | null;
            } | null;
          }>;
        };
        if (!Array.isArray(data.items) || controller.signal.aborted) return;
        const accepted: Record<string, { category: string; shape: string }> = {};
        for (const item of data.items) {
          if (
            item.symbol &&
            item.latest_review?.decision === 'accepted' &&
            item.latest_review.reviewed_contract
          ) {
            const rc = item.latest_review.reviewed_contract;
            const category = rc.category || 'scalar';
            accepted[item.symbol] = {
              category,
              shape:
                Array.isArray(rc.shape) && rc.shape.length > 0
                  ? `[${rc.shape.join(', ')}]`
                  : category === 'scalar'
                    ? 'scalar'
                    : 'n/a',
            };
          }
        }
        setAcceptedContractsByEq((prev) => ({
          ...prev,
          [selectedEquationUuid]: accepted,
        }));
      } catch {
        // Keep immutable extraction snapshot displayed if review lookup is unavailable.
      }
    })();
    return () => controller.abort();
  }, [selectedEquationUuid, contractSyncTick]);

  const loadPersistedGraph = useCallback(
    async (
      signal?: AbortSignal,
      targetPaper?: { id: string; version?: number },
    ): Promise<EvidenceGraphSnapshotResponse | undefined> => {
      await Promise.resolve();
      graphLoadTarget.current = targetPaper;
      setIsGraphLoading(true);
      setGraphFailure(null);
      setGraphNotice('Loading saved evidence…');
      try {
        const searchParams = new URLSearchParams();
        if (targetPaper) {
          searchParams.set('paper_id', targetPaper.id);
          if (targetPaper.version !== undefined) {
            searchParams.set('version', String(targetPaper.version));
          }
        }
        const query = targetPaper ? `?${searchParams.toString()}` : '';
        const response = await fetch(`/api/graph${query}`, {
          method: 'GET',
          headers: { accept: 'application/json' },
          signal,
        });
        const result =
          (await response.json()) as Partial<EvidenceGraphSnapshotResponse> & {
            code?: string;
          };
        if (!response.ok) {
          setGraphFailure(response.status === 401 ? 'Session expired' : response.status === 503 || response.status === 502 ? `Service unavailable (${response.status})` : 'Graph cannot be loaded');
          setGraphNotice(graphErrorMessage(result.code));
          return undefined;
        }
        if (
          !Array.isArray(result.nodes) ||
          !Array.isArray(result.edges) ||
          typeof result.truncated !== 'boolean' ||
          !('paper' in result)
        ) {
          setGraphFailure('Invalid graph response');
          setGraphNotice('The graph service returned an invalid snapshot');
          return undefined;
        }
        const completed = result as EvidenceGraphSnapshotResponse;
        setGraphSnapshot(completed);
        loadedPaperRef.current = completed.paper
          ? { id: completed.paper.paper_id, version: completed.paper.version ?? undefined }
          : null;
        if (completed.nodes.length > 0) {
          setSelectedSearchHit(null);
          const context = new URLSearchParams(window.location.search);
          const requestedEquation = context.get('equation_id');
          const selected = completed.nodes.find(node => node.uuid === requestedEquation) ??
            completed.nodes.find(node => node.kind === 'Equation') ?? completed.nodes[0];
          setSelectedId(selected.uuid);
          if (completed.paper) {
            const changedPaper = context.has('paper_id') && (
              context.get('paper_id') !== completed.paper.paper_id ||
              (context.has('paper_version') && context.get('paper_version') !== String(completed.paper.version))
            );
            graphLoadTarget.current = { id: completed.paper.paper_id, version: completed.paper.version ?? undefined };
            syncWorkspaceContext({
              paper_id: completed.paper.paper_id,
              paper_version: completed.paper.version != null ? String(completed.paper.version) : null,
              equation_id: selected.kind === 'Equation' ? selected.uuid : null,
              ...(changedPaper ? { mapping_id: null, candidate_id: null, source_equation_id: null, target_equation_id: null } : {}),
            });
          }
        }
        setGraphNotice(
          completed.paper
            ? `${completed.nodes.length} saved nodes · ${completed.edges.length} relations${completed.truncated ? ' · display limited' : ''}`
            : 'No saved graph yet · showing the curated demo',
        );
        return completed;
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') {
          return undefined;
        }
        setGraphFailure(typeof navigator !== 'undefined' && !navigator.onLine ? 'Offline' : error instanceof TypeError ? 'Connection unavailable' : 'Graph cannot be loaded');
        setGraphNotice('The saved graph is temporarily unavailable');
        return undefined;
      } finally {
        setIsGraphLoading(false);
      }
    },
    [],
  );

  const switchActivePaper = useCallback(
    async (paperItem: CoverageView) => {
      if (!paperItem.hasHtml) {
        setNotice(
          `arXiv:${paperItem.id} has metadata only — import its arXiv HTML source to inspect its graph.`,
        );
        return;
      }
      const match = paperItem.id.match(/^(.+?)v(\d+)$/);
      const rawId = match ? match[1] : paperItem.id;
      const rawVer = match ? parseInt(match[2], 10) : undefined;
      setNotice(`Switching to paper ${rawId}…`);
      const completed = await loadPersistedGraph(undefined, {
        id: rawId,
        version: rawVer,
      });
      if (completed?.paper) {
        setPaperUrl(completed.paper.source_url);
        setNotice(`Active paper: ${completed.paper.title} (arXiv:${completed.paper.paper_id})`);
      } else {
        setNotice(
          `Could not switch to arXiv:${rawId}: no imported graph snapshot is available in this workspace.`,
        );
      }
    },
    [loadPersistedGraph],
  );

  const requestedPaperId = workspaceParams.get('paper_id');
  const requestedPaperVersion = workspaceParams.get('paper_version');
  useEffect(() => {
    const version = requestedPaperVersion && /^[1-9]\d{0,5}$/.test(requestedPaperVersion)
      ? Number(requestedPaperVersion) : undefined;
    if (requestedPaperId && loadedPaperRef.current?.id === requestedPaperId &&
      loadedPaperRef.current?.version === version &&
      graphLoadTarget.current?.id === requestedPaperId &&
      graphLoadTarget.current?.version === version) return;
    const lifecycle = new AbortController();
    const task = window.setTimeout(() => {
      void loadPersistedGraph(lifecycle.signal, requestedPaperId ? { id: requestedPaperId, version } : undefined);
    }, 0);
    return () => {
      window.clearTimeout(task);
      lifecycle.abort();
    };
  }, [loadPersistedGraph, requestedPaperId, requestedPaperVersion]);

  useEffect(() => {
    const context = document.modelContext;
    if (!context?.registerTool) return;

    const lifecycle = new AbortController();
    const registration = context.registerTool(
      {
        name: 'stage_paper_import',
        title: 'Stage paper import',
        description:
          'Validate an arXiv HTML or abstract URL and place its canonical HTML URL in the visible import field. This stages the import but does not submit it.',
        inputSchema: {
          type: 'object',
          properties: {
            url: {
              type: 'string',
              description: 'An HTTPS arxiv.org /html/ or /abs/ paper URL.',
            },
          },
          required: ['url'],
          additionalProperties: false,
        },
        annotations: {
          readOnlyHint: false,
          untrustedContentHint: false,
        },
        execute(input) {
          if (
            !input ||
            typeof input !== 'object' ||
            !('url' in input) ||
            typeof input.url !== 'string'
          ) {
            throw new PaperUrlError('A paper URL string is required.');
          }
          const canonicalUrl = normalizeArxivHtmlUrl(input.url);
          setPaperUrl(canonicalUrl);
          setNotice(
            'URL staged by your AI assistant · review and import when ready',
          );
          return { status: 'staged', canonicalUrl };
        },
      },
      { signal: lifecycle.signal },
    );

    void Promise.resolve(registration).catch(() => {
      // WebMCP is progressive enhancement; the visible form remains available.
    });
    return () => lifecycle.abort();
  }, []);

  async function handleImport(event: SyntheticEvent<HTMLFormElement>) {
    event.preventDefault();
    try {
      if (localTex && new TextEncoder().encode(texSource).length > 512 * 1024) {
        setNotice('LaTeX source exceeds 512 KiB.');
        return;
      }
      const payload = localTex
        ? { tex_source: texSource, filename: texFilename || undefined, title: texTitle || undefined }
        : { url: normalizeArxivHtmlUrl(paperUrl) };
      setIsImporting(true);
      setNotice('Extracting and persisting source-bound evidence…');
      const response = await fetch(localTex ? '/api/imports/tex' : '/api/imports', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const result =
        (await response.json()) as Partial<WorkspaceImportResponse> & {
          code?: string;
        };
      if (!response.ok) {
        setNotice(importErrorMessage(result.code));
        return;
      }
      if (!result.paper || !result.receipt || !result.job_id) {
        setNotice('Import stopped · invalid server response');
        return;
      }
      const completed = result as WorkspaceImportResponse;
      setImported(completed);
      if (localTex) setIsImportExpanded(false);
      const refreshedGraph = await loadPersistedGraph(undefined, localTex ? {
        id: completed.paper.paper_id, version: completed.paper.version ?? undefined,
      } : undefined);
      setNotice(
        `${completed.paper.equations.length} equations ${
          completed.receipt.replayed ? 'already synchronized' : 'persisted'
        } · ${completed.paper.title}${refreshedGraph ? '' : ' · graph refresh pending'}`,
      );
    } catch (error) {
      setNotice(
        error instanceof PaperUrlError
          ? error.message
          : 'Could not complete the import.',
      );
    } finally {
      setIsImporting(false);
      setImportPhaseIdx(0);
    }
  }

  async function runSearch(cursor?: string) {
    const query = searchQuery.replaceAll(/\s+/g, ' ').trim();
    if (!query) {
      setSearchNotice('Enter a formula symbol or a research concept');
      return;
    }
    setIsSearching(true);
    setSearchNotice(
      cursor ? 'Loading the next evidence page…' : 'Ranking evidence…',
    );
    try {
      const response = await fetch('/api/search', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          query,
          limit: 8,
          ...(cursor ? { cursor } : {}),
        }),
      });
      const result =
        (await response.json()) as Partial<EvidenceSearchResponse> & {
          code?: string;
        };
      if (!response.ok) {
        setSearchNotice(searchErrorMessage(result.code));
        return;
      }
      if (
        !Array.isArray(result.hits) ||
        typeof result.semantic_available !== 'boolean'
      ) {
        setSearchNotice('Search stopped · invalid server response');
        return;
      }
      const completed = result as EvidenceSearchResponse;
      setSearchResult((current) =>
        cursor && current
          ? { ...completed, hits: [...current.hits, ...completed.hits] }
          : completed,
      );
      setSearchNotice(
        `${completed.hits.length} evidence matches · ${
          completed.semantic_available
            ? 'semantic + lexical + graph ranking'
            : 'lexical + graph ranking'
        }`,
      );
    } catch {
      setSearchNotice('Workspace search is temporarily unavailable');
    } finally {
      setIsSearching(false);
    }
  }

  function handleSearch(event: SyntheticEvent<HTMLFormElement>) {
    event.preventDefault();
    void runSearch();
  }

  function selectSearchHit(hit: EvidenceSearchHit) {
    setSelectedSearchHit(hit);
    setSelectedId(hit.uuid);
    syncWorkspaceContext({
      paper_id: hit.paper_id,
      paper_version: hit.version != null ? String(hit.version) : null,
      equation_id: hit.kind === 'Equation' ? hit.uuid : null,
      source_equation_id: null,
      target_equation_id: null,
      mapping_id: null,
      candidate_id: null,
    });
    setNotice(
      `Search evidence · ${hit.paper_id}${hit.version ? `v${hit.version}` : ''} · ${hit.kind}`,
    );
  }

  function selectGraphNode(nodeId: string) {
    setSelectedSearchHit(null);
    setSelectedId(nodeId);
    const node = evidenceNodes.find(item => item.uuid === nodeId);
    if (node) {
      syncWorkspaceContext({
        paper_id: node.paper_id,
        paper_version: node.version != null ? String(node.version) : null,
        equation_id: node.kind === 'Equation' ? nodeId : null,
        source_equation_id: null,
        target_equation_id: null,
        mapping_id: null,
        candidate_id: null,
      });
    }
  }

  const importPhases = [
    localTex ? '1. Reading LaTeX source' : '1. Fetching arXiv HTML',
    '2. Extracting MathML & LaTeX',
    '3. Checking AST & dimensions',
    '4. Saving SHA-256 snapshot',
  ] as const;

  const searchDialogNode = (
    <WorkspaceSearchDialog
      isOpen={isSearchOpen}
      onClose={() => setIsSearchOpen(false)}
      searchQuery={searchQuery}
      onSearchQueryChange={setSearchQuery}
      isSearching={isSearching}
      searchNotice={searchNotice}
      searchResult={searchResult}
      onSubmit={handleSearch}
      onSelectHit={selectSearchHit}
      onLoadMore={(cursor) => {
        void runSearch(cursor);
      }}
    />
  );

  const importStripNode =
    activeViewTab === 'lineage' ? (
      <WorkspaceImportStrip
        hasPersistedGraph={hasPersistedGraph}
        isImportExpanded={isImportExpanded}
        onExpandImport={setIsImportExpanded}
        paperId={paperId}
        paperTitle={paperTitle}
        paperVersion={paperVersion}
        evidenceNodeCount={evidenceNodes.length}
        importNotice={importNotice}
        localTex={localTex}
        onToggleLocalTex={setLocalTex}
        texSource={texSource}
        onTexSourceChange={setTexSource}
        onTexFilenameChange={setTexFilename}
        texTitle={texTitle}
        onTexTitleChange={setTexTitle}
        onNotice={setNotice}
        paperUrl={paperUrl}
        onPaperUrlChange={setPaperUrl}
        isImporting={isImporting}
        importPhaseIdx={importPhaseIdx}
        importPhases={importPhases}
        onSubmit={handleImport}
      />
    ) : null;

  const paperSourcesBody = (
    <PaperSourcesSidebar
      hasPersistedGraph={hasPersistedGraph}
      paperVersion={paperVersion}
      paperTitle={paperTitle}
      imported={imported}
      paperAuthors={paperAuthors}
      paperId={paperId}
      equationCount={equationCount}
      evidenceNodes={evidenceNodes}
      multiPaperCoverage={multiPaperCoverage}
      isQuickGraph={isQuickGraph}
      lineageFilter={lineageFilter}
      onLineageFilterChange={setLineageFilter}
      filteredCoverage={filteredCoverage}
      graphSnapshot={graphSnapshot}
      paperTitleOverrides={paperTitleOverrides}
      onPaperTitleOverride={(id, val) =>
        setPaperTitleOverrides((prev) => new Map(prev).set(id, val))
      }
      editingPaperId={editingPaperId}
      onEditingPaperIdChange={setEditingPaperId}
      onSwitchActivePaper={(p) => {
        void switchActivePaper(p);
      }}
      onHidePaper={(id) => setHiddenPaperIds((prev) => new Set(prev).add(id))}
      paperSections={paperSections}
      onSelectGraphNode={selectGraphNode}
    />
  );

  const graphPanelNode = (
    <GraphWorkspacePanel
      stage={stage}
      userEmail={user.email}
      workspaceParams={workspaceParams}
      isLeftCollapsed={isLeftCollapsed}
      onExpandLeft={() => setIsLeftCollapsed(false)}
      isRightCollapsed={isRightCollapsed}
      onExpandRight={() => setIsRightCollapsed(false)}
      activeViewTab={activeViewTab}
      isQuickGraph={isQuickGraph}
      hasPersistedGraph={hasPersistedGraph}
      equationCount={equationCount}
      evidenceNodeCount={evidenceNodes.length}
      compatMappings={compatMappings}
      selectPrimaryView={selectPrimaryView}
      selectCompatibilityView={selectCompatibilityView}
      focusResearchMove={focusResearchMove}
      onResearchCreated={() => setResearchRevision((value) => value + 1)}
      graphFailure={graphFailure}
      isGraphLoading={isGraphLoading}
      onRetryGraph={() => {
        void loadPersistedGraph(undefined, graphLoadTarget.current);
      }}
      graphNodes={graphNodes}
      graphConnections={graphConnections}
      selectedId={selectedId}
      onSelectGraphNode={selectGraphNode}
      isZenMode={isZenMode}
      onToggleZen={toggleZenMode}
      onOpenInspector={openInspector}
      graphNotice={graphNotice}
      researchMoveRef={researchMoveRef}
      researchRecordsState={researchRecordsState}
      researchRecordsPartial={researchRecordsPartial}
      researchLoadNotice={researchLoadNotice}
      isReviewingCompatId={isReviewingCompatId}
      onReviewBinding={handleReviewBinding}
      reviewNotes={reviewNotes}
      onChangeReviewNote={(id, note) =>
        setReviewNotes((previous) => ({ ...previous, [id]: note }))
      }
    />
  );

  const formulaInspectorInner = (
    <FormulaInspectorPanel
      stage={stage}
      inspector={inspector}
      hasPersistedGraph={hasPersistedGraph}
      isQuickGraph={isQuickGraph}
      activeViewTab={activeViewTab}
      paperId={paperId}
      copiedLatex={copiedLatex}
      onCopyLatex={setCopiedLatex}
      onCollapseRight={() => setIsRightCollapsed(true)}
      workspaceParams={workspaceParams}
      selectCompatibilityView={selectCompatibilityView}
      selectPrimaryView={selectPrimaryView}
      selectedEquationUuid={selectedEquationUuid}
      selectedEvidence={selectedEvidence}
      selectedSearchHit={selectedSearchHit}
      acceptedContractsByEq={acceptedContractsByEq}
      onUpdateAcceptedContracts={setAcceptedContractsByEq}
      onRefreshPersistedGraph={() => {
        void loadPersistedGraph(undefined, graphLoadTarget.current);
      }}
      onBumpContractSyncTick={() => setContractSyncTick((n) => n + 1)}
      paperProvenance={paperProvenance}
      lineageRelations={lineageRelations}
      selectedLineageId={selectedLineageId}
      onSelectLineageId={setSelectedLineageId}
      reviewNotes={reviewNotes}
      onChangeReviewNote={(id, note) =>
        setReviewNotes((previous) => ({ ...previous, [id]: note }))
      }
      isReviewingLineageId={isReviewingLineageId}
      onReviewLineage={handleReviewLineage}
    />
  );

  if (stage) {
    const resolvedMode = stage === 'graph' ? workbenchMode : 'campaign';
    const quickFlowSteps = buildQuickFlowSteps({
      hasPersistedGraph,
      selectedEquationKind: selectedEvidence?.kind,
      onOpenImport: () => setIsImportExpanded(true),
      onOpenInspector: () => setIsRightCollapsed(false),
    });

    const stageBreadcrumb = isQuickGraph
      ? 'Quick Workbench'
      : stage === 'spec'
        ? '02 Spec · Freeze rules'
        : stage === 'compatibility'
          ? '03 Compatibility · Match symbols'
          : '01 Graph · Extract formulas';

    const nextStageLink = isQuickGraph ? null : stage === 'graph' ? (
        <Link
          href={withContext('/spec', workspaceParams)}
          className="wb-primary-cta"
        >
          <span>Next: Step 2 · Spec</span>
          <ArrowRight size={13} aria-hidden="true" />
        </Link>
      ) : stage === 'spec' ? (
        <Link
          href={withContext('/compatibility', workspaceParams)}
          className="wb-primary-cta"
        >
          <span>Next: Step 3 · Compatibility</span>
          <ArrowRight size={13} aria-hidden="true" />
        </Link>
      ) : (
        <Link
          href={withContext('/proposals', workspaceParams)}
          className="wb-primary-cta"
        >
          <span>Next: Step 4 · Proposals</span>
          <ArrowRight size={13} aria-hidden="true" />
        </Link>
      );

    return (
      <div
        data-workbench-mode={resolvedMode}
        data-inspector-override={
          rightCollapsedOverride === null
            ? 'auto'
            : rightCollapsedOverride
              ? 'closed'
              : 'open'
        }
        className={`app-shell app-shell-${stage} wb-shell${
          isLeftCollapsed ? ' is-left-collapsed' : ''
        }${isRightCollapsed ? ' is-right-collapsed' : ''}${
          isZenMode ? ' is-zen-mode' : ''
        }`}
        suppressHydrationWarning
      >
        <output className="sr-only" aria-live="polite">
          {researchLoadNotice}
        </output>

        {searchDialogNode}

        <WorkbenchLeftSpine
          user={user}
          collapsed={isLeftCollapsed}
          onCollapse={() => setIsLeftCollapsed(true)}
          activePaperLabel={
            hasPersistedGraph
              ? `${paperId} · v${paperVersion}`
              : stage === 'spec'
                ? undefined
                : '1706.03762 · demo'
          }
          completedSteps={{
            '/graph': hasPersistedGraph,
            '/compatibility': compatMappings.some((m) => m.status === 'compatible'),
          }}
          onOpenSearch={() => setIsSearchOpen((open) => !open)}
          isSearchOpen={isSearchOpen}
          showWalkthroughToggle={stage === 'spec' || stage === 'compatibility'}
          mode={resolvedMode}
          quickFlowSteps={isQuickGraph ? quickFlowSteps : undefined}
        >
          {stage !== 'spec' ? (
            <section aria-label="Paper sources" className="wb-sources-drawer">
              {paperSourcesBody}
            </section>
          ) : null}
        </WorkbenchLeftSpine>

        <div className="wb-center-column">
          <header className="wb-subbar">
            <div className="wb-subbar-left">
              {isLeftCollapsed ? (
                <button
                  type="button"
                  className="wb-icon-btn"
                  onClick={() => setIsLeftCollapsed(false)}
                  title="Expand sidebar ([)"
                  aria-label="Expand paper sources"
                >
                  <PanelLeftOpen size={14} aria-hidden="true" />
                </button>
              ) : null}
              <span className="wb-breadcrumb-root">Workspace</span>
              <ChevronRight size={13} className="text-muted-foreground shrink-0" aria-hidden="true" />
              <span className="wb-breadcrumb-current">{stageBreadcrumb}</span>
            </div>
            <div className="wb-subbar-right">
              <WorkbenchModeSwitcher
                mode={resolvedMode}
                onSelectMode={stage === 'graph' ? setWorkbenchMode : undefined}
                quickHref={stage === 'graph' ? undefined : withContext('/graph?mode=quick', workspaceParams)}
              />
              {nextStageLink}
              <button
                type="button"
                className="wb-inspector-toggle"
                onClick={() => { if (isRightCollapsed) openInspector(); else setIsRightCollapsed(true); }}
                title={isRightCollapsed ? 'Expand inspector (])' : 'Collapse inspector (])'}
                aria-label={isRightCollapsed ? 'Expand inspector' : 'Collapse inspector'}
                aria-expanded={!isRightCollapsed}
                aria-controls="formula-inspector"
              >
                {isRightCollapsed ? (
                  <PanelRightOpen size={14} aria-hidden="true" />
                ) : (
                  <PanelRightClose size={14} aria-hidden="true" />
                )}
                <span>Inspector</span>
                <kbd aria-hidden="true">]</kbd>
              </button>
            </div>
          </header>

          <main className={`wb-main-scroll${stage === 'graph' ? ' is-graph-canvas' : ''}`}>
            {importStripNode}
            {researchNotice ? (
              <output
                aria-live="polite"
                className="mx-4 mt-2 block rounded-lg border border-border/60 bg-card px-3 py-2 text-xs text-foreground"
              >
                {researchNotice}
              </output>
            ) : null}

            {walkthroughEnabled && stage === 'spec' ? (
              <SpecWalkthroughCard onDismiss={() => setWalkthrough(false)} />
            ) : null}

            {walkthroughEnabled && stage === 'compatibility' ? (
              <CompatibilityWalkthroughCard onDismiss={() => setWalkthrough(false)} />
            ) : null}

            {graphPanelNode}
          </main>
        </div>

        <aside
          id="formula-inspector"
          tabIndex={-1}
          className={`wb-inspector inspector-panel${isRightCollapsed ? ' is-collapsed' : ''}`}
          aria-label="Formula inspector"
        >
          {stage === 'spec' ? (
            <SpecReadinessInspector
              walkthroughEnabled={walkthroughEnabled}
              onToggleWalkthrough={() => setWalkthrough(!walkthroughEnabled)}
              onCollapseRight={() => setIsRightCollapsed(true)}
            />
          ) : (
            <>
              <div className="wb-inspector-header">
                <div className="flex items-center gap-2 min-w-0">
                  <span className="wb-inspector-title">
                    {inspector ? inspector.label : 'Formula inspector'}
                  </span>
                  {inspector ? (
                    <span className={`type-token type-${inspector.tone} shrink-0`}>
                      {inspector.kind}
                    </span>
                  ) : null}
                </div>
                <button
                  type="button"
                  className="wb-icon-btn"
                  onClick={() => setIsRightCollapsed(true)}
                  title="Collapse inspector (])"
                  aria-label="Collapse inspector"
                >
                  <PanelRightClose size={14} aria-hidden="true" />
                </button>
              </div>
              <div className="wb-inspector-body">
                {stage === 'compatibility' ? (
                  <CompatibilityPolicyNote
                    walkthroughEnabled={walkthroughEnabled}
                    onToggleWalkthrough={() => setWalkthrough(!walkthroughEnabled)}
                  />
                ) : null}
                {formulaInspectorInner}
              </div>
            </>
          )}
        </aside>
      </div>
    );
  }

  return (
    <main
      className={`app-shell${isZenMode ? ' is-zen-mode' : ''}`}
      suppressHydrationWarning
    >
      <header className="topbar">
        <div className="brand-lockup">
          <div className="brand-mark" aria-hidden="true">
            <Network size={18} strokeWidth={2.2} />
          </div>
          <div>
            <div className="flex items-center gap-1.5">
              <p className="brand-name">FormulaGraph</p>
              <span className="pro-tier-badge">LAB</span>
            </div>
            <p className="brand-suffix">Exact Evidence &amp; Research</p>
          </div>
        </div>
        <StageNav orientation="horizontal" />
        <div className="topbar-actions">
          <output className="sr-only" aria-live="polite">
            {researchLoadNotice}
          </output>
          <button
            className={`search-trigger ${isSearchOpen ? 'search-trigger-active' : ''}`}
            type="button"
            aria-label={isSearchOpen ? 'Close graph search' : 'Search graph'}
            title="Search graph (Ctrl+K or /)"
            aria-expanded={isSearchOpen}
            aria-controls="graph-search-panel"
            onClick={() => setIsSearchOpen((open) => !open)}
          >
            <Search size={15} />
            <span>Search</span>
          </button>
          <Link
            className="workspace-help-link"
            href={opsHref}
            aria-label="Open Operations dashboard"
          >
            <Activity size={14} aria-hidden="true" />
            <span>Ops</span>
          </Link>
          <Link
            className="workspace-help-link"
            href={helpHref}
            aria-label="Open FormulaGraph help"
          >
            <BookOpenText size={14} aria-hidden="true" />
            <span>Help</span>
          </Link>
          <div className="workspace-pill" title={user.email ?? user.displayName}>
            <span className="workspace-dot" />
            <span>{user.displayName}</span>
          </div>
        </div>
      </header>

      {searchDialogNode}
      {importStripNode}
      {researchNotice ? (
        <output
          aria-live="polite"
          className="mx-4 my-2 block rounded-lg border border-border/60 bg-card px-3 py-2 text-xs text-foreground"
        >
          {researchNotice}
        </output>
      ) : null}

      <div
        className={`research-grid ${
          activeViewTab === 'spec'
            ? 'is-spec-view'
            : activeViewTab === 'compat'
              ? 'is-compat-view'
              : ''
        } ${
          isLeftCollapsed || activeViewTab === 'spec' ? 'is-left-collapsed' : ''
        } ${
          isRightCollapsed ||
          activeViewTab === 'spec' ||
          activeViewTab === 'compat'
            ? 'is-right-collapsed'
            : ''
        }`}
      >
        <aside
          className={`source-panel ${
            isLeftCollapsed || activeViewTab === 'spec' ? 'is-collapsed' : ''
          }`}
          aria-label="Paper sources"
        >
          <div className="panel-heading">
            <div>
              <p className="eyebrow">Sources</p>
              <h2>Paper corpus</h2>
            </div>
            <div className="panel-heading-actions">
              <span className="count-badge">{multiPaperCoverage.length || 1}</span>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="panel-collapse-btn"
                onClick={() => setIsLeftCollapsed(true)}
                title="Collapse paper sources"
                aria-label="Collapse paper sources"
              >
                <PanelLeftClose size={15} />
              </Button>
            </div>
          </div>
          {paperSourcesBody}
        </aside>

        {graphPanelNode}

        <aside
          id="formula-inspector"
          tabIndex={-1}
          className={`inspector-panel ${isRightCollapsed ? 'is-collapsed' : ''}`}
          aria-label="Formula inspector"
        >
          {formulaInspectorInner}
        </aside>
      </div>
    </main>
  );
}
