'use client';

import {
  type Dispatch,
  type SetStateAction,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react';
import { syncWorkspaceContext } from '@/components/workspace-shell';
import type {
  EvidenceGraphSnapshotResponse,
  EvidenceSearchHit,
} from '@/lib/import-types';
import type { CoverageView } from '@/lib/research-view';
import { graphErrorMessage } from './helpers';

export type PaperLoadTarget = { id: string; version?: number };

/**
 * Loads persisted paper graph snapshots, syncs URL context, and handles version switching.
 */
export function usePaperGraphLoader({
  workspaceParams,
  setSelectedId,
  setSelectedSearchHit,
  setNotice,
  setPaperUrl,
}: {
  workspaceParams: URLSearchParams;
  setSelectedId: Dispatch<SetStateAction<string | null>>;
  setSelectedSearchHit: Dispatch<SetStateAction<EvidenceSearchHit | null>>;
  setNotice: Dispatch<SetStateAction<string>>;
  setPaperUrl: Dispatch<SetStateAction<string>>;
}) {
  const [graphSnapshot, setGraphSnapshot] =
    useState<EvidenceGraphSnapshotResponse | null>(null);
  const [isGraphLoading, setIsGraphLoading] = useState(false);
  const [graphNotice, setGraphNotice] = useState('Loading saved evidence…');
  const [graphFailure, setGraphFailure] = useState<string | null>(null);
  const graphLoadTarget = useRef<PaperLoadTarget | undefined>(undefined);
  const loadedPaperRef = useRef<PaperLoadTarget | null>(null);

  const loadPersistedGraph = useCallback(
    async (
      signal?: AbortSignal,
      targetPaper?: PaperLoadTarget,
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
          setGraphFailure(
            response.status === 401
              ? 'Session expired'
              : response.status === 503 || response.status === 502
                ? `Service unavailable (${response.status})`
                : 'Graph cannot be loaded',
          );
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
          ? {
              id: completed.paper.paper_id,
              version: completed.paper.version ?? undefined,
            }
          : null;
        if (completed.nodes.length > 0) {
          setSelectedSearchHit(null);
          const context = new URLSearchParams(window.location.search);
          const requestedEquation = context.get('equation_id');
          const selected =
            completed.nodes.find((node) => node.uuid === requestedEquation) ??
            completed.nodes.find((node) => node.kind === 'Equation') ??
            completed.nodes[0];
          setSelectedId(selected.uuid);
          if (completed.paper) {
            const changedPaper =
              context.has('paper_id') &&
              (context.get('paper_id') !== completed.paper.paper_id ||
                (context.has('paper_version') &&
                  context.get('paper_version') !==
                    String(completed.paper.version)));
            graphLoadTarget.current = {
              id: completed.paper.paper_id,
              version: completed.paper.version ?? undefined,
            };
            syncWorkspaceContext({
              paper_id: completed.paper.paper_id,
              paper_version:
                completed.paper.version != null
                  ? String(completed.paper.version)
                  : null,
              equation_id: selected.kind === 'Equation' ? selected.uuid : null,
              ...(changedPaper
                ? {
                    mapping_id: null,
                    candidate_id: null,
                    source_equation_id: null,
                    target_equation_id: null,
                  }
                : {}),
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
        setGraphFailure(
          typeof navigator !== 'undefined' && !navigator.onLine
            ? 'Offline'
            : error instanceof TypeError
              ? 'Connection unavailable'
              : 'Graph cannot be loaded',
        );
        setGraphNotice('The saved graph is temporarily unavailable');
        return undefined;
      } finally {
        setIsGraphLoading(false);
      }
    },
    [setSelectedId, setSelectedSearchHit],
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
        setNotice(
          `Active paper: ${completed.paper.title} (arXiv:${completed.paper.paper_id})`,
        );
      } else {
        setNotice(
          `Could not switch to arXiv:${rawId}: no imported graph snapshot is available in this workspace.`,
        );
      }
    },
    [loadPersistedGraph, setNotice, setPaperUrl],
  );

  const requestedPaperId = workspaceParams.get('paper_id');
  const requestedPaperVersion = workspaceParams.get('paper_version');
  useEffect(() => {
    const version =
      requestedPaperVersion && /^[1-9]\d{0,5}$/.test(requestedPaperVersion)
        ? Number(requestedPaperVersion)
        : undefined;
    if (
      requestedPaperId &&
      loadedPaperRef.current?.id === requestedPaperId &&
      loadedPaperRef.current?.version === version &&
      graphLoadTarget.current?.id === requestedPaperId &&
      graphLoadTarget.current?.version === version
    ) {
      return;
    }
    const lifecycle = new AbortController();
    const task = window.setTimeout(() => {
      void loadPersistedGraph(
        lifecycle.signal,
        requestedPaperId ? { id: requestedPaperId, version } : undefined,
      );
    }, 0);
    return () => {
      window.clearTimeout(task);
      lifecycle.abort();
    };
  }, [loadPersistedGraph, requestedPaperId, requestedPaperVersion]);

  return {
    graphSnapshot,
    setGraphSnapshot,
    isGraphLoading,
    graphNotice,
    graphFailure,
    graphLoadTarget,
    loadedPaperRef,
    loadPersistedGraph,
    switchActivePaper,
  };
}
