'use client';

import { useEffect, useState } from 'react';
import { normalizeArxivHtmlUrl } from '@/lib/paper-url';
import {
  type LineageView,
  type ResearchSourceContext,
  parseResearchSourceContext,
} from '@/lib/research-view';

export function LineageSourceRefs({
  refs,
}: {
  refs: LineageView['evidence']['refs'];
}) {
  const [selected, setSelected] = useState(0);
  const [context, setContext] = useState<ResearchSourceContext | null>(null);
  const [notice, setNotice] = useState('Loading source context…');
  const source = refs[selected];

  useEffect(() => {
    if (!source) return;
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch(
          `/api/research/lineage/sources?source_id=${encodeURIComponent(source.id)}`,
          { signal: controller.signal },
        );
        if (!response.ok) throw new Error('Source unavailable');
        const resolved = parseResearchSourceContext(
          await response.json(),
          source,
        );
        if (!controller.signal.aborted) {
          setContext(resolved);
          setNotice('Source context resolved from this workspace.');
        }
      } catch {
        if (!controller.signal.aborted) {
          setContext(null);
          setNotice(
            'Source context unavailable; assertion remains unverified.',
          );
        }
      }
    })();
    return () => controller.abort();
  }, [source]);

  let sourceHref: string | null = null;
  if (context && source) {
    try {
      sourceHref = `${normalizeArxivHtmlUrl(`https://arxiv.org/html/${context.paperId}v${context.version}`)}#${encodeURIComponent(source.anchor)}`;
    } catch {
      /* An authorized context may lack a supported public HTML URL. */
    }
  }

  return (
    <div className="space-y-1.5">
      <p className="font-medium">Source evidence</p>
      <div className="flex flex-wrap gap-1">
        {refs.map((ref, index) => (
          <button
            key={ref.id}
            type="button"
            aria-pressed={index === selected}
            className="rounded border border-border/60 px-2 py-1 text-[10px] hover:bg-muted/50"
            onClick={() => {
              setSelected(index);
              setContext(null);
              setNotice('Loading source context…');
            }}
          >
            {ref.anchor} · {ref.id}
          </button>
        ))}
      </div>
      <output className="block text-muted-foreground" aria-live="polite">
        {notice}
      </output>
      {context ? (
        <div className="rounded bg-muted/30 p-2 space-y-1">
          <p>
            {context.paperId} v{context.version} · {context.kind} ·{' '}
            {source?.anchor}
          </p>
          <p className="whitespace-pre-wrap break-words">
            {context.text ||
              context.latex ||
              'No extracted text in this source node.'}
          </p>
          {sourceHref ? (
            <a
              href={sourceHref}
              target="_blank"
              rel="noopener noreferrer"
              className="underline"
            >
              Open HTML anchor ↗
            </a>
          ) : (
            <p>
              Public HTML link unavailable; inspect the stored context above.
            </p>
          )}
        </div>
      ) : null}
    </div>
  );
}
