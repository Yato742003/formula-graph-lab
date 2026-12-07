'use client';

import { type SyntheticEvent, useCallback, useEffect, useState } from 'react';
import type { EvidenceSearchResponse } from '@/lib/import-types';
import { searchErrorMessage } from './helpers';

/**
 * Manages evidence search modal state, query execution, and cursor pagination.
 */
export function useEvidenceSearch() {
  const [isSearchOpen, setIsSearchOpen] = useState(false);
  const [isSearching, setIsSearching] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResult, setSearchResult] =
    useState<EvidenceSearchResponse | null>(null);
  const [searchNotice, setSearchNotice] = useState(
    'Search exact symbols, concepts, claims, and neighboring evidence',
  );

  useEffect(() => {
    if (!isSearchOpen) return;
    const dialog = document.getElementById(
      'graph-search-panel',
    ) as HTMLDialogElement | null;
    if (!dialog) return;
    const previousFocus = document.activeElement as HTMLElement | null;
    dialog.showModal();
    document.getElementById('search-evidence-query')?.focus();
    return () => {
      dialog.close();
      previousFocus?.focus();
    };
  }, [isSearchOpen]);

  const runSearch = useCallback(
    async (cursor?: string) => {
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
    },
    [searchQuery],
  );

  const handleSearch = useCallback(
    (event: SyntheticEvent<HTMLFormElement>) => {
      event.preventDefault();
      void runSearch();
    },
    [runSearch],
  );

  return {
    isSearchOpen,
    setIsSearchOpen,
    isSearching,
    searchQuery,
    setSearchQuery,
    searchResult,
    searchNotice,
    runSearch,
    handleSearch,
  };
}
