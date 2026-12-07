'use client';

import type { SyntheticEvent } from 'react';
import { Braces, CircleDot, Search, X } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import type { EvidenceSearchHit, EvidenceSearchResponse } from '@/lib/import-types';
import { searchHitExcerpt, searchHitTitle } from './helpers';

export function WorkspaceSearchDialog({
  isOpen,
  onClose,
  searchQuery,
  onSearchQueryChange,
  isSearching,
  searchNotice,
  searchResult,
  onSubmit,
  onSelectHit,
  onLoadMore,
}: {
  isOpen: boolean;
  onClose: () => void;
  searchQuery: string;
  onSearchQueryChange: (value: string) => void;
  isSearching: boolean;
  searchNotice: string;
  searchResult: EvidenceSearchResponse | null;
  onSubmit: (event: SyntheticEvent<HTMLFormElement>) => void;
  onSelectHit: (hit: EvidenceSearchHit) => void;
  onLoadMore: (cursor: string) => void;
}) {
  if (!isOpen) return null;

  return (
    <dialog
      className="search-command"
      id="graph-search-panel"
      aria-label="Search evidence graph"
      aria-modal="true"
      onCancel={onClose}
    >
      <div className="search-command-heading">
        <div className="search-command-icon" aria-hidden="true">
          <Search size={17} />
        </div>
        <div>
          <p className="eyebrow">Hybrid retrieval</p>
          <h2>Find evidence across papers</h2>
        </div>
        <button
          className="search-close"
          type="button"
          aria-label="Close graph search"
          onClick={onClose}
        >
          <X size={17} />
        </button>
      </div>
      <div className="search-command-body">
        <form className="search-form" onSubmit={onSubmit}>
          <Input
            id="search-evidence-query"
            name="query"
            aria-label="Formula or research concept"
            value={searchQuery}
            onChange={(event) => onSearchQueryChange(event.target.value)}
            placeholder="Try d_model, scaled similarity, or convergence…"
            maxLength={500}
          />
          <Button type="submit" disabled={isSearching}>
            <Search size={15} />
            {isSearching ? 'Searching…' : 'Search evidence'}
          </Button>
        </form>
        <p className="search-notice" aria-live="polite">
          <CircleDot size={12} />
          {searchNotice}
        </p>
        {searchResult ? (
          <div
            className="search-results"
            aria-label="Evidence search results"
          >
            {searchResult.hits.map((hit) => (
              <button
                className="search-result"
                key={hit.uuid}
                type="button"
                onClick={() => onSelectHit(hit)}
              >
                <span className="search-result-topline">
                  <b>{hit.kind}</b>
                  <span>
                    {hit.paper_id}
                    {hit.version ? `v${hit.version}` : ''}
                  </span>
                </span>
                <strong>{searchHitTitle(hit)}</strong>
                <code>{searchHitExcerpt(hit)}</code>
                <span className="search-result-signals">
                  {hit.match_sources.map((source) => (
                    <i key={source}>{source}</i>
                  ))}
                  <small>score {hit.score}</small>
                </span>
              </button>
            ))}
            {searchResult.hits.length === 0 ? (
              <div className="search-empty">
                <Braces size={19} />
                <span>No evidence matched this workspace yet.</span>
              </div>
            ) : null}
            {searchResult.next_cursor ? (
              <Button
                variant="outline"
                className="search-more"
                type="button"
                disabled={isSearching}
                onClick={() => {
                  if (searchResult.next_cursor) onLoadMore(searchResult.next_cursor);
                }}
              >
                Load more evidence
              </Button>
            ) : null}
          </div>
        ) : (
          <div
            className="search-suggestions"
            aria-label="Search suggestions"
          >
            {['scaled attention', 'd_model', 'convergence'].map(
              (suggestion) => (
                <button
                  key={suggestion}
                  type="button"
                  onClick={() => onSearchQueryChange(suggestion)}
                >
                  {suggestion}
                </button>
              ),
            )}
          </div>
        )}
      </div>
    </dialog>
  );
}
