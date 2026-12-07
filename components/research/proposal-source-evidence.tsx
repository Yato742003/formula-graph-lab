'use client';

import { useState } from 'react';
import { normalizeArxivHtmlUrl } from '@/lib/paper-url';
import {
  type ProposalSourceContext,
  type ProposalSourceRef,
  parseProposalSourceContext,
} from '@/lib/research-view';

export function ProposalSourceEvidence({ source }: { source: ProposalSourceRef }) {
  const [state, setState] = useState<'idle' | 'loading' | 'loaded' | 'unavailable'>('idle');
  const [context, setContext] = useState<ProposalSourceContext | null>(null);

  async function resolveSource() {
    setState('loading');
    try {
      const response = await fetch(
        `/api/research/lineage/sources?source_id=${encodeURIComponent(source.entityId)}`,
        { cache: 'no-store' },
      );
      if (!response.ok) throw new Error('Source unavailable');
      setContext(parseProposalSourceContext(await response.json(), source));
      setState('loaded');
    } catch {
      setContext(null);
      setState('unavailable');
    }
  }

  let sourceHref: string | null = null;
  if (context) {
    try {
      sourceHref = `${normalizeArxivHtmlUrl(`https://arxiv.org/html/${context.paperId}v${context.version}`)}#${encodeURIComponent(context.anchor)}`;
    } catch {
      // Keep the workspace-resolved excerpt available if no supported public URL exists.
    }
  }

  return (
    <li>
      <code>{source.id}</code> · {source.anchor}{' '}
      {state === 'loaded' && context ? (
        <>
          <span>{context.paperId} v{context.version}: </span>
          <span>{context.text || context.latex || 'No extracted source text.'}</span>{' '}
          {sourceHref ? (
            <a href={sourceHref} target="_blank" rel="noopener noreferrer">
              Open paper source ↗
            </a>
          ) : null}
        </>
      ) : (
        <button
          type="button"
          disabled={state === 'loading'}
          onClick={() => void resolveSource()}
        >
          {state === 'loading' ? 'Loading source…' : 'Resolve source'}
        </button>
      )}
      {state === 'unavailable' ? (
        <output aria-live="polite"> Source unavailable; proposal remains unverified.</output>
      ) : null}
    </li>
  );
}
