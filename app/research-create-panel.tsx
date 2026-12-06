'use client';

import { ChevronDown, Plus } from 'lucide-react';
import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { parseCompatibilityView, parseLineageView } from '@/lib/research-view';
import { syncWorkspaceContext } from '@/components/workspace-shell';
import { renderFormulaHtml } from '@/lib/graph-formula-render';
import Link from 'next/link';

type Source = { id: string; kind: 'equation' | 'paper' | 'section'; paper_id: string; version: number; latex: string;
  text: string;
  anchor: string | null; source_span_id: string | null; source_hash: string; symbols: string[] };
function object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}
function sourceList(value: unknown): { items: Source[]; hasMore: boolean } {
  if (!object(value) || !Array.isArray(value.items) || typeof value.has_more !== 'boolean') throw new Error('Invalid source list');
  const items = value.items.map(item => {
    if (!object(item) || typeof item.id !== 'string' || typeof item.paper_id !== 'string' ||
      typeof item.version !== 'number' || !Number.isInteger(item.version) || item.version < 1 ||
      typeof item.latex !== 'string' || (item.anchor !== null && typeof item.anchor !== 'string') ||
      (item.source_span_id !== undefined && item.source_span_id !== null &&
        (typeof item.source_span_id !== 'string' || !/^span_[A-Za-z0-9_-]{1,600}$/.test(item.source_span_id))) ||
      typeof item.source_hash !== 'string' || !/^[a-f0-9]{64}$/.test(item.source_hash) ||
      !Array.isArray(item.symbols) || !item.symbols.every(s => typeof s === 'string')) throw new Error('Invalid source');
    if (item.kind !== undefined && !['equation', 'paper', 'section'].includes(item.kind as string)) throw new Error('Invalid source kind');
    if (item.text !== undefined && typeof item.text !== 'string') throw new Error('Invalid source text');
    return { ...item, source_span_id: item.source_span_id ?? null, kind: item.kind ?? 'equation', text: item.text ?? '' } as Source;
  });
  return { items, hasMore: value.has_more };
}
const metadataLabels = {
  paper_id: 'Paper identifier', title: 'Paper title', source_reference: 'Metadata source reference',
  version: 'Paper version', first_publication_at: 'First publication date',
  version_published_at: 'Version publication date', venue_published_at: 'Venue publication date',
};

function paperKey(source: Source) { return `${source.paper_id}v${source.version}`; }

function useEquationSources(paper: string, page: number, refresh: number, selectedId: string, ready: boolean) {
  const requestKey = `${paper}|${page}|${refresh}`;
  const [state, setState] = useState<{ key: string; items: Source[]; hasMore: boolean; notice: string }>({
    key: '',
    items: [],
    hasMore: false,
    notice: 'Loading source equations…',
  });
  const selected = useRef(selectedId);
  useEffect(() => { selected.current = selectedId; }, [selectedId]);
  useEffect(() => {
    if (!ready) return;
    const controller = new AbortController();
    void (async () => {
      try {
        const query = new URLSearchParams({ limit: '100', offset: String(page * 100) });
        const match = paper.match(/^(.+)v(\d+)$/);
        if (match) { query.set('paper_id', match[1]); query.set('paper_version', match[2]); }
        const response = await fetch(`/api/research/lineage/sources?${query}`, { signal: controller.signal });
        if (!response.ok) throw new Error('Source list unavailable');
        const result = sourceList(await response.json());
        const restoredId = selected.current;
        if (page === 0 && restoredId && restoredId.length <= 200 && !result.items.some(item => item.id === restoredId)) {
          try {
            const lookup = new URLSearchParams(query);
            lookup.set('source_id', restoredId);
            const restored = await fetch(`/api/research/lineage/sources?${lookup}`, { signal: controller.signal });
            if (restored.ok) {
              result.items.push(...sourceList(await restored.json()).items.filter(item => item.id === restoredId));
            }
          } catch {
            if (controller.signal.aborted) return;
          }
        }
        if (controller.signal.aborted) return;
        setState(previous => ({
          key: requestKey,
          items: [...new Map([...(page ? previous.items : []), ...result.items].map(item => [item.id, item])).values()],
          hasMore: result.hasMore,
          notice: result.items.length ? 'Source equations loaded.' : 'No equations in this scope. Choose another paper or import a source.',
        }));
      } catch {
        if (!controller.signal.aborted) {
          setState({
            key: requestKey,
            items: [],
            hasMore: false,
            notice: 'Source list unavailable. Refresh to retry; saved selections are retained.',
          });
        }
      }
    })();
    return () => controller.abort();
  }, [paper, page, refresh, ready, requestKey]);
  return {
    items: state.items,
    hasMore: state.hasMore,
    notice: state.key === requestKey ? state.notice : 'Loading source equations…',
  };
}

export default function ResearchCreatePanel({
  onCreated,
  defaultMode = 'lineage',
  defaultOpen = false,
  id,
  draftScope,
}: {
  onCreated: () => void;
  defaultMode?: 'lineage' | 'compatibility' | 'contract' | 'metadata';
  defaultOpen?: boolean;
  id?: string;
  draftScope?: string;
}) {
  const [mode, setMode] = useState<string>(defaultMode);
  const [papers, setPapers] = useState<Source[]>([]);
  const [sections, setSections] = useState<Source[]>([]);
  const [page, setPage] = useState(0), [refresh, setRefresh] = useState(0);
  const [paperPage, setPaperPage] = useState(0), [paperHasMore, setPaperHasMore] = useState(false);
  const [sectionPage, setSectionPage] = useState(0), [sectionHasMore, setSectionHasMore] = useState(false);
  const [sourcePaper, setSourcePaper] = useState(''), [targetPaper, setTargetPaper] = useState('');
  const [targetPage, setTargetPage] = useState(0);
  const [draftReady, setDraftReady] = useState(false), [isOpen, setIsOpen] = useState(defaultOpen);
  const draftKey = useRef<string | null>(null);
  const [ends, setEnds] = useState({ source: '', target: '', producer: '', consumer: '', evidence: '' });
  const [relation, setRelation] = useState('mathematical_derivation');
  const [rationale, setRationale] = useState('');
  const [contract, setContract] = useState({ decision: 'accepted', category: '', domain: '',
    shape: 'null', normalization: 'unknown', mask: 'missing', causal: 'unknown',
    resourceClass: 'unknown', featureRank: '', outputDomain: '' });
  const [metadata, setMetadata] = useState<Record<string, string>>(
    Object.fromEntries(Object.keys(metadataLabels).map(key => [key, ''])),
  );
  const [notice, setNotice] = useState(''), [busy, setBusy] = useState(false);
  const [listNotice, setListNotice] = useState('');
  const flight = useRef(false), retries = useRef(new Map<string, { body: string; key: string }>());
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const requestedSource = params.get('source_equation_id') ?? params.get('equation_id');
    const requestedTarget = params.get('target_equation_id');
    let restoredSource = '';
    if (draftScope) {
      draftKey.current = `fgl-research-draft-v1:${draftScope}:${defaultMode}`;
      try {
        const raw = sessionStorage.getItem(draftKey.current);
        const draft: unknown = raw && raw.length <= 32_768 ? JSON.parse(raw) : null;
        if (object(draft) && object(draft.ends) && Object.values(draft.ends).every(v => typeof v === 'string' && v.length <= 200)) {
          restoredSource = typeof draft.ends.source === 'string' ? draft.ends.source : '';
          setEnds(current => ({ ...current, ...draft.ends as typeof current }));
          if (['lineage', 'compatibility', 'contract', 'metadata'].includes(String(draft.mode))) setMode(String(draft.mode));
          if (typeof draft.relation === 'string') setRelation(draft.relation);
          if (typeof draft.rationale === 'string' && draft.rationale.length <= 1000) setRationale(draft.rationale);
          if (object(draft.contract) && Object.values(draft.contract).every(v => typeof v === 'string' && v.length <= 4000)) setContract(current => ({ ...current, ...draft.contract as typeof current }));
          if (object(draft.metadata) && Object.values(draft.metadata).every(v => typeof v === 'string' && v.length <= 2048)) setMetadata(draft.metadata as Record<string, string>);
          if (typeof draft.sourcePaper === 'string') setSourcePaper(draft.sourcePaper);
          if (typeof draft.targetPaper === 'string') setTargetPaper(draft.targetPaper);
          setIsOpen(true);
        }
      } catch { setNotice('Local draft recovery unavailable. Keep this page open until the record is saved.'); }
    }
    if (requestedSource && requestedSource !== restoredSource) {
      setEnds({ source: requestedSource, target: requestedTarget ?? '', producer: '', consumer: '', evidence: '' });
      const requestedPaper = params.get('paper_id') && params.get('paper_version')
        ? `${params.get('paper_id')}v${params.get('paper_version')}` : '';
      setSourcePaper(requestedPaper);
      setTargetPaper('');
      setIsOpen(defaultOpen);
    }
    setDraftReady(true);
  }, [draftScope, defaultMode, defaultOpen]);
  useEffect(() => {
    if (!draftReady || !draftKey.current) return;
    try { sessionStorage.setItem(draftKey.current, JSON.stringify({ mode, ends, relation, rationale, contract, metadata, sourcePaper, targetPaper })); }
    catch { queueMicrotask(() => setNotice('Local draft recovery unavailable. Keep this page open until the record is saved.')); }
  }, [draftReady, mode, ends, relation, rationale, contract, metadata, sourcePaper, targetPaper]);
  const producerSources = useEquationSources(sourcePaper, page, refresh, ends.source, draftReady);
  const consumerSources = useEquationSources(targetPaper, targetPage, refresh, ends.target, draftReady);
  const sourceNotice = listNotice || producerSources.notice;
  const hasMore = producerSources.hasMore;
  const paperRelation = mode === 'lineage' && ['citation', 'revision'].includes(relation);
  const source = (paperRelation ? papers : producerSources.items).find(s => s.id === ends.source);
  const target = (paperRelation ? papers : consumerSources.items).find(s => s.id === ends.target);
  const evidenceSource = paperRelation ? sections.find(s => s.id === ends.evidence) : source;
  const invalidPorts = (mode === 'compatibility' && (!source || !target ||
    !source.symbols.includes(ends.producer) || !target.symbols.includes(ends.consumer))) ||
    (mode === 'contract' && (!source || !source.symbols.includes(ends.producer)));
  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch(`/api/research/lineage/sources?kind=paper&limit=100&offset=${paperPage * 100}`, { signal: controller.signal });
        if (!response.ok) throw new Error('Paper list unavailable');
        const result = sourceList(await response.json());
        if (controller.signal.aborted) return;
        setPapers(previous => paperPage === 0 ? result.items : [...new Map([...previous, ...result.items].map(s => [s.id, s])).values()]);
        setPaperHasMore(result.hasMore);
      } catch { if (!controller.signal.aborted) setListNotice('Paper list unavailable. Refresh to retry.'); }
    })();
    return () => controller.abort();
  }, [paperPage, refresh]);
  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch(`/api/research/lineage/sources?kind=section&limit=100&offset=${sectionPage * 100}`, { signal: controller.signal });
        if (!response.ok) throw new Error('Section list unavailable');
        const result = sourceList(await response.json());
        if (controller.signal.aborted) return;
        setSections(previous => sectionPage === 0 ? result.items : [...new Map([...previous, ...result.items].map(s => [s.id, s])).values()]);
        setSectionHasMore(result.hasMore);
      } catch { if (!controller.signal.aborted) setListNotice('Section list unavailable. Refresh to retry.'); }
    })();
    return () => controller.abort();
  }, [sectionPage, refresh]);

  async function submit(event: SyntheticEvent) {
    event.preventDefault();
    if (flight.current) return;
    flight.current = true; setBusy(true);
    try {
      let payload: Record<string, unknown>;
      const url = mode === 'metadata' ? '/api/research/lineage/coverage' :
        mode === 'contract' ? '/api/contract-reviews' : `/api/research/${mode}`;
      if (mode === 'metadata') payload = {
        ...metadata, version: metadata.version ? Number(metadata.version) : null,
        first_publication_at: metadata.first_publication_at || null,
        version_published_at: metadata.version_published_at || null, venue_published_at: metadata.venue_published_at || null,
      };
      else if (mode === 'contract') {
        if (!source || !source.symbols.includes(ends.producer) || !source.anchor || !rationale.trim())
          throw new Error('Select a stored equation, symbol, anchor and review rationale.');
        let shape: unknown;
        try { shape = JSON.parse(contract.shape); } catch { throw new Error('Shape must be JSON: [] for scalar, null for unknown.'); }
        if (shape !== null && (!Array.isArray(shape) || shape.length > 16 ||
          !shape.every(value => (typeof value === 'number' && Number.isInteger(value) && value > 0) ||
            (typeof value === 'string' && value.length > 0 && value.length <= 100))))
          throw new Error('Shape must be null or a bounded array of dimensions.');
        const featureRank = contract.featureRank ? Number(contract.featureRank) : null;
        if (featureRank !== null && (!Number.isInteger(featureRank) || featureRank < 1 || featureRank > 100000))
          throw new Error('Feature rank must be an integer from 1 to 100000.');
        if (featureRank !== null && !['vector', 'function'].includes(contract.category))
          throw new Error('Feature rank is only valid for a reviewed vector or function.');
        if (featureRank !== null && contract.category === 'function' &&
            (contract.domain !== 'real' || contract.outputDomain !== 'strictly_positive_real' ||
              !Array.isArray(shape) || shape.length !== 1 || typeof shape[0] !== 'number'))
          throw new Error('A feature-map function needs real input width and an explicit positive output domain.');
        if (contract.decision === 'accepted' && (!contract.category || !contract.domain))
          throw new Error('Choose the reviewed category and domain.');
        payload = {
          equation_uuid: source.id, symbol_name: ends.producer,
          decision: contract.decision,
          reviewed_contract: contract.decision === 'accepted' ? {
            name: ends.producer, category: contract.category, domain: contract.domain,
            shape, feature_rank: featureRank, constraints: [], normalization: contract.normalization, mask: contract.mask,
            ...(contract.category === 'function' && featureRank !== null ? { feature_output_domain: contract.outputDomain } : {}),
            causal: contract.causal === 'unknown' ? null : contract.causal === 'yes',
            resource_class: contract.resourceClass,
          } : null,
          evidence: [`source-anchor:${source.anchor}`, `review-note:${rationale.trim()}`],
        };
      } else {
        if (!source || !target) throw new Error('Select both saved equations.');
        if (mode === 'lineage') {
          if (!evidenceSource?.anchor || !rationale.trim()) throw new Error('Source anchor and rationale required.');
          if (paperRelation && (evidenceSource.paper_id !== target.paper_id ||
            evidenceSource.version !== target.version)) throw new Error('Select context from the target paper version.');
          payload = { relation_type: relation,
            source: { kind: source.kind, id: source.id, version: source.version },
            target: { kind: target.kind, id: target.id, version: target.version },
            evidence: [{ source_entity_id: evidenceSource.id, anchor: evidenceSource.anchor, source_hash: evidenceSource.source_hash }],
            description: rationale.trim() };
        } else {
          if (!source.symbols.includes(ends.producer) || !target.symbols.includes(ends.consumer)) throw new Error('Select both stored symbols.');
          payload = { mapping: {
            producer_port: { equation_id: source.id, version: source.version, symbol_name: ends.producer },
            consumer_port: { equation_id: target.id, version: target.version, symbol_name: ends.consumer },
          } };
        }
      }
      const body = JSON.stringify(payload), previous = retries.current.get(url);
      const request = previous?.body === body ? previous : { body, key: crypto.randomUUID() };
      retries.current.set(url, request);
      const response = await fetch(url, { method: 'POST', body,
        headers: { 'content-type': 'application/json',
          [mode === 'contract' ? 'idempotency-key' : 'x-idempotency-key']: request.key } });
      if (!response.ok) throw new Error(`Server rejected request (${response.status}).`);
      const result: unknown = await response.json();
      if (mode === 'lineage') parseLineageView({ items: [result] });
      else if (mode === 'compatibility') parseCompatibilityView({ items: [result] });
      else if (mode === 'contract') {
        if (!object(result) || typeof result.review_id !== 'string' ||
          result.equation_uuid !== source?.id || result.symbol_name !== ends.producer ||
          result.decision !== contract.decision || typeof result.reviewer_id !== 'string')
          throw new Error('Invalid contract review receipt');
      }
      else if (!object(result) || result.paper_id !== metadata.paper_id.trim() || result.has_html !== false ||
        result.equation_count !== 0 || typeof result.registered_by !== 'string') throw new Error('Invalid metadata receipt');
      if (draftKey.current) { try { sessionStorage.removeItem(draftKey.current); } catch { /* Local recovery is optional; the receipt is authoritative. */ } }
      setNotice('Record saved. Source attribution and review are not mathematical proof.'); onCreated();
    } catch (error) { setNotice(`Not confirmed; inputs unchanged. ${error instanceof Error ? error.message : 'Retry.'}`); }
    finally { flight.current = false; setBusy(false); }
  }

  return (
    <details
      id={id}
      open={isOpen}
      onToggle={event => setIsOpen(event.currentTarget.open)}
      className="group border border-border/80 rounded-xl bg-card/90 backdrop-blur-xs px-3 py-2 text-xs shadow-2xs transition-colors hover:border-primary/40 open:border-primary/40 open:pb-3"
    >
      <summary className="cursor-pointer list-none [&::-webkit-details-marker]:hidden font-medium text-foreground hover:text-primary transition-colors select-none flex flex-wrap items-center justify-between gap-2">
        <span className="sr-only">Create source-backed research records</span>
        <span className="inline-flex items-center gap-2 min-w-0">
          <span aria-hidden="true" className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-md bg-primary/10 text-primary">
            <Plus size={12} strokeWidth={2.5} />
          </span>
          <span className="font-semibold">Add evidence</span>
          <span className="hidden sm:inline text-[11px] font-normal text-muted-foreground truncate">
            — Link papers, review symbol contracts, or map ports
          </span>
        </span>
        <span className="inline-flex items-center gap-1 shrink-0 rounded-md border border-border/60 bg-background px-2 py-0.5 text-[11px] font-medium text-muted-foreground group-hover:text-foreground">
          <span className="group-open:hidden">Open form</span>
          <span className="hidden group-open:inline">Hide form</span>
          <ChevronDown size={12} aria-hidden="true" className="transition-transform group-open:rotate-180" />
        </span>
      </summary>
      <output className="block text-[11px] text-muted-foreground mt-1" aria-live="polite">
        {sourceNotice}
      </output>
      <div className="flex flex-wrap gap-1.5 my-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => {
            setPage(0);
            setTargetPage(0);
            setListNotice('');
            setPaperPage(0);
            setSectionPage(0);
            setRefresh(value => value + 1);
          }}
          className="text-xs px-2 py-0.5 rounded border border-border/60 hover:bg-muted/50 transition-colors disabled:opacity-50"
        >
          Refresh sources
        </button>
        {hasMore ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => setPage(value => value + 1)}
            className="text-xs px-2 py-0.5 rounded border border-border/60 hover:bg-muted/50 transition-colors disabled:opacity-50"
          >
            Load more sources
          </button>
        ) : null}
        {consumerSources.hasMore && mode !== 'contract' && !paperRelation ? (
          <button type="button" disabled={busy} onClick={() => setTargetPage(value => value + 1)}
            className="text-xs px-2 py-0.5 rounded border border-border/60 hover:bg-muted/50 disabled:opacity-50">
            Load more consumer sources
          </button>
        ) : null}
        {paperHasMore ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => setPaperPage(value => value + 1)}
            className="text-xs px-2 py-0.5 rounded border border-border/60 hover:bg-muted/50 transition-colors disabled:opacity-50"
          >
            Load more papers
          </button>
        ) : null}
        {sectionHasMore ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => setSectionPage(value => value + 1)}
            className="text-xs px-2 py-0.5 rounded border border-border/60 hover:bg-muted/50 transition-colors disabled:opacity-50"
          >
            Load more sections
          </button>
        ) : null}
      </div>
      <form onSubmit={e => { void submit(e); }} className="space-y-3">
        <fieldset disabled={busy} className="space-y-3">
          <label htmlFor="create-record-type" className="block text-xs font-medium text-foreground">
            Record type
            <select
              id="create-record-type"
              name="record_type"
              value={mode}
              onChange={e => setMode(e.target.value)}
              className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
            >
              <option value="lineage">Mathematical lineage assertion</option>
              <option value="compatibility">Typed port mapping</option>
              <option value="contract">Symbol contract review</option>
              <option value="metadata">Metadata-only paper</option>
            </select>
          </label>
          {mode === 'metadata' ? (
            <>
              <p className="text-[11px] text-muted-foreground">
                No HTML/PDF is fetched. No equations are generated from metadata.
              </p>
              {Object.entries(metadataLabels).map(([key, label]) => (
                <label key={key} htmlFor={`metadata-${key}`} className="block text-xs font-medium text-foreground">
                  {label}
                  <input
                    id={`metadata-${key}`}
                    name={key}
                    type={key.endsWith('_at') ? 'date' : key === 'version' ? 'number' : 'text'}
                    min={key === 'version' ? 1 : undefined}
                    required={['paper_id', 'title', 'source_reference'].includes(key)}
                    maxLength={key === 'source_reference' ? 2048 : 500}
                    value={metadata[key]}
                    onChange={e => setMetadata(current => ({ ...current, [key]: e.target.value }))}
                    className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                  />
                </label>
              ))}
            </>
          ) : (
            <>
              {(['source', 'target'] as const)
                .filter(key => mode !== 'contract' || key === 'source')
                .map(key => {
                  const selected = key === 'source' ? source : target;
                  const choices = paperRelation ? papers : (key === 'source' ? producerSources.items : consumerSources.items);
                  const html = selected?.latex ? renderFormulaHtml(selected.latex) : null;
                  return (
                  <div key={key} className="space-y-2 min-w-0">
                    {!paperRelation ? <label htmlFor={`paper-${key}`} className="block text-xs font-medium text-foreground">
                      {key === 'source' ? 'Producer paper' : 'Consumer paper'}
                      <select id={`paper-${key}`} name={`${key}_paper`} value={key === 'source' ? sourcePaper : targetPaper}
                        onChange={event => {
                          if (key === 'source') { setSourcePaper(event.target.value); setPage(0); }
                          else { setTargetPaper(event.target.value); setTargetPage(0); }
                          setEnds(current => ({ ...current, [key]: '', [key === 'source' ? 'producer' : 'consumer']: '' }));
                          if (mode === 'compatibility') syncWorkspaceContext({
                            [key === 'source' ? 'source_equation_id' : 'target_equation_id']: null, mapping_id: null, candidate_id: null,
                          });
                        }}
                        className="block w-full min-w-0 border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs">
                        <option value="">All papers · choose a paper to narrow equations</option>
                        {[...new Map(papers.map(p => [paperKey(p), p])).values()].map(p => (
                          <option key={p.id} value={paperKey(p)}>{p.text || p.paper_id} · {p.paper_id} v{p.version}</option>
                        ))}
                      </select>
                    </label> : null}
                  <label htmlFor={`endpoint-${key}`} className="block text-xs font-medium text-foreground">
                    {paperRelation
                      ? (key === 'source' ? 'Cited predecessor paper' : 'Citing descendant paper')
                      : (key === 'source' ? 'Source / producer equation' : 'Target / consumer equation')}
                    <select
                      id={`endpoint-${key}`}
                      name={key}
                      required
                      value={choices.some(item => item.id === ends[key]) ? ends[key] : ''}
                      onChange={e => { setEnds(current => ({
                        ...current,
                        [key]: e.target.value,
                        [key === 'source' ? 'producer' : 'consumer']: '',
                      }));
                        if (mode === 'compatibility') syncWorkspaceContext({
                          [key === 'source' ? 'source_equation_id' : 'target_equation_id']: e.target.value || null,
                          mapping_id: null, candidate_id: null,
                        });
                      }}
                      className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                    >
                      <option value="">Choose {paperRelation ? 'paper' : 'equation'}</option>
                      {choices.map(s => (
                        <option key={s.id} value={s.id}>
                          {s.paper_id} v{s.version} · {s.anchor ?? s.id} · {s.latex}
                        </option>
                      ))}
                    </select>
                  </label>
                  {!paperRelation && selected ? (
                    <section aria-label={`${key === 'source' ? 'Producer' : 'Consumer'} source preview`} className="min-w-0 rounded-md border border-border/60 p-2">
                      <p className="text-[11px] break-words">{selected.paper_id} v{selected.version} · {selected.anchor ?? 'No source anchor'}</p>
                      {html ? <div className="overflow-x-auto max-w-full py-2" dangerouslySetInnerHTML={{ __html: html }} /> : <code className="block break-all">{selected.latex}</code>}
                      <Link className="inline-flex items-center min-h-11 sm:min-h-0 underline text-primary text-xs" href={`/graph?mode=campaign&${new URLSearchParams({ paper_id: selected.paper_id, paper_version: String(selected.version), equation_id: selected.id })}`}>Inspect exact source and contracts</Link>
                      {!selected.symbols.length && (mode === 'compatibility' || (mode === 'contract' && key === 'source')) ? <p role="alert" className="mt-1 text-xs text-destructive">No stored symbols are available for this {mode === 'contract' ? 'source' : key === 'source' ? 'producer' : 'consumer'} equation. {mode === 'contract' ? 'Symbol contract review' : 'Port mapping'} is unavailable. Inspect the source and request parser support, or choose a supported equation.</p> : null}
                    </section>
                  ) : null}
                  {!paperRelation && key === 'target' && consumerSources.notice !== 'Source equations loaded.' ? <output className="block text-[11px] text-muted-foreground" aria-live="polite">Consumer: {consumerSources.notice}</output> : null}
                  </div>
                ); })}
              {mode === 'contract' ? (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-[11px] text-muted-foreground">
                      Review the exact equation and symbol. Acceptance confirms only the values entered here.
                    </p>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        setContract({
                          decision: 'accepted',
                          category: 'function',
                          domain: 'real',
                          shape: '[64]',
                          normalization: 'none',
                          mask: 'none',
                          causal: 'no',
                          resourceClass: 'not_applicable',
                          featureRank: '16',
                          outputDomain: 'strictly_positive_real',
                        });
                        setNotice('Filled feature-map draft values (φ: real [64] → positive rank 16). Choose the equation/symbol and enter your own rationale before saving.');
                      }}
                      className="text-[11px] px-2 py-1 rounded border border-primary/40 bg-primary/5 text-primary hover:bg-primary/10 font-medium transition-colors"
                    >
                      Fill CPU pilot feature-map template
                    </button>
                  </div>
                  <label htmlFor="contract-reviewed-symbol" className="block text-xs font-medium text-foreground">
                    Reviewed symbol
                    <select
                      id="contract-reviewed-symbol"
                      name="reviewed_symbol"
                      required
                      disabled={!source?.symbols.length}
                      value={ends.producer}
                      onChange={e => setEnds(current => ({ ...current, producer: e.target.value }))}
                      className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                    >
                      <option value="">Choose symbol</option>
                      {source?.symbols.map(symbol => (
                        <option key={symbol}>{symbol}</option>
                      ))}
                    </select>
                  </label>
                  <label htmlFor="contract-decision" className="block text-xs font-medium text-foreground">
                    Decision
                    <select
                      id="contract-decision"
                      name="decision"
                      value={contract.decision}
                      onChange={e => setContract(current => ({ ...current, decision: e.target.value }))}
                      className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                    >
                      <option value="accepted">Accept stated contract</option>
                      <option value="rejected">Reject inferred contract</option>
                    </select>
                  </label>
                  {contract.decision === 'accepted' ? (
                    <>
                      <label htmlFor="contract-category" className="block text-xs font-medium text-foreground">
                        Category
                        <select
                          id="contract-category"
                          name="category"
                          required
                          value={contract.category}
                          onChange={e => setContract(current => ({ ...current, category: e.target.value }))}
                          className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                        >
                          <option value="">Choose category</option>
                          {['scalar', 'vector', 'matrix', 'tensor', 'function', 'distribution', 'index'].map(value => (
                            <option key={value}>{value}</option>
                          ))}
                        </select>
                      </label>
                      <label htmlFor="contract-domain" className="block text-xs font-medium text-foreground">
                        Domain
                        <select
                          id="contract-domain"
                          name="domain"
                          required
                          value={contract.domain}
                          onChange={e => setContract(current => ({ ...current, domain: e.target.value }))}
                          className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                        >
                          <option value="">Choose domain</option>
                          {['real', 'positive', 'non_negative', 'complex', 'integer'].map(value => (
                            <option key={value}>{value}</option>
                          ))}
                        </select>
                      </label>
                      <label htmlFor="contract-shape" className="block text-xs font-medium text-foreground">
                        Shape JSON
                        <textarea
                          id="contract-shape"
                          name="shape"
                          required
                          maxLength={2000}
                          value={contract.shape}
                          onChange={e => setContract(current => ({ ...current, shape: e.target.value }))}
                          className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs font-mono"
                        />
                      </label>
                      <p className="text-[11px] text-muted-foreground">
                        Use [] for a scalar and null when shape is unknown.
                      </p>
                      <label htmlFor="contract-feature-rank" className="block text-xs font-medium text-foreground">
                        Feature-map output rank
                        <input
                          id="contract-feature-rank"
                          name="feature_rank"
                          type="number"
                          min={1}
                          max={100000}
                          step={1}
                          value={contract.featureRank}
                          onChange={e => setContract(current => ({ ...current, featureRank: e.target.value }))}
                          className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                        />
                      </label>
                      <p className="text-[11px] text-muted-foreground">
                        Optional feature map only; rank is not inferred. For functions, shape and domain describe the input.
                      </p>
                      {contract.category === 'function' ? (
                        <label htmlFor="contract-output-domain" className="block text-xs font-medium text-foreground">
                          Feature-map output domain
                          <select
                            id="contract-output-domain"
                            name="output_domain"
                            value={contract.outputDomain}
                            required={!!contract.featureRank}
                            onChange={event => setContract(current => ({ ...current, outputDomain: event.target.value }))}
                            className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                          >
                            <option value="">Unknown · not reviewed</option>
                            <option value="strictly_positive_real">Strictly positive real</option>
                          </select>
                        </label>
                      ) : null}
                      <label htmlFor="contract-normalization" className="block text-xs font-medium text-foreground">
                        Normalization
                        <select
                          id="contract-normalization"
                          name="normalization"
                          value={contract.normalization}
                          onChange={e => setContract(current => ({ ...current, normalization: e.target.value }))}
                          className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                        >
                          {['unknown', 'none', 'l1', 'l2', 'softmax', 'layer_norm', 'rms_norm', 'batch_norm'].map(value => (
                            <option key={value}>{value}</option>
                          ))}
                        </select>
                      </label>
                      <label htmlFor="contract-mask" className="block text-xs font-medium text-foreground">
                        Mask
                        <select
                          id="contract-mask"
                          name="mask"
                          value={contract.mask}
                          onChange={e => setContract(current => ({ ...current, mask: e.target.value }))}
                          className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                        >
                          {['missing', 'none', 'causal', 'padding', 'sliding_window', 'custom'].map(value => (
                            <option key={value}>{value}</option>
                          ))}
                        </select>
                      </label>
                      <label htmlFor="contract-causal" className="block text-xs font-medium text-foreground">
                        Causality
                        <select
                          id="contract-causal"
                          name="causal"
                          value={contract.causal}
                          onChange={e => setContract(current => ({ ...current, causal: e.target.value }))}
                          className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                        >
                          <option value="unknown">Unknown</option>
                          <option value="yes">Causal</option>
                          <option value="no">Not causal</option>
                        </select>
                      </label>
                      <label htmlFor="contract-resource-class" className="block text-xs font-medium text-foreground">
                        Resource applicability
                        <select
                          id="contract-resource-class"
                          name="resource_class"
                          value={contract.resourceClass}
                          onChange={e => setContract(current => ({ ...current, resourceClass: e.target.value }))}
                          className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                        >
                          <option value="unknown">Unknown</option>
                          <option value="not_applicable">No execution resource claim</option>
                          <option value="cpu">CPU</option>
                          <option value="gpu">GPU</option>
                        </select>
                      </label>
                    </>
                  ) : null}
                  <label htmlFor="contract-rationale" className="block text-xs font-medium text-foreground">
                    Review rationale
                    <textarea
                      id="contract-rationale"
                      name="rationale"
                      required
                      maxLength={480}
                      value={rationale}
                      onChange={e => setRationale(e.target.value)}
                      className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                    />
                  </label>
                </>
              ) : mode === 'lineage' ? (
                <>
                  <p className="text-[11px] text-muted-foreground">
                    {paperRelation
                      ? 'Direction: cited predecessor → citing descendant. Select the exact HTML section containing the citation or revision evidence.'
                      : 'This mathematical assertion needs source context; it is not a proof.'}
                  </p>
                  <label htmlFor="lineage-relation" className="block text-xs font-medium text-foreground">
                    Relationship
                    <select
                      id="lineage-relation"
                      name="relation"
                      value={relation}
                      onChange={e => setRelation(e.target.value)}
                      className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                    >
                      {['mathematical_derivation', 'approximation', 'shared_objective', 'implementation', 'citation', 'revision'].map(value => (
                        <option key={value}>{value}</option>
                      ))}
                    </select>
                  </label>
                  {paperRelation ? (
                    <label htmlFor="lineage-evidence-section" className="block text-xs font-medium text-foreground">
                      Source section in the citing or revised paper
                      <select
                        id="lineage-evidence-section"
                        name="evidence_section"
                        required
                        value={
                          sections.some(
                            s => s.id === ends.evidence && s.paper_id === target?.paper_id && s.version === target.version,
                          )
                            ? ends.evidence
                            : ''
                        }
                        onChange={e => setEnds(current => ({ ...current, evidence: e.target.value }))}
                        className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                      >
                        <option value="">Choose source section</option>
                        {sections
                          .filter(s => s.paper_id === target?.paper_id && s.version === target.version)
                          .map(s => (
                            <option key={s.id} value={s.id}>
                              {s.paper_id} v{s.version} · {s.anchor ?? s.id} · {s.text.slice(0, 120)}
                            </option>
                          ))}
                      </select>
                    </label>
                  ) : null}
                  {evidenceSource?.anchor ? (
                    <a
                      className="underline text-xs text-primary hover:text-primary/80 inline-block my-1"
                      target="_blank"
                      rel="noopener noreferrer"
                      href={`https://arxiv.org/html/${evidenceSource.paper_id}v${evidenceSource.version}#${encodeURIComponent(evidenceSource.anchor)}`}
                    >
                      Inspect selected HTML source · {evidenceSource.paper_id} #{evidenceSource.anchor}
                    </a>
                  ) : null}
                  <label htmlFor="lineage-rationale" className="block text-xs font-medium text-foreground">
                    Source rationale
                    <textarea
                      id="lineage-rationale"
                      name="rationale"
                      required
                      maxLength={1000}
                      value={rationale}
                      onChange={e => setRationale(e.target.value)}
                      className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                    />
                  </label>
                </>
              ) : (
                <>
                  {(['producer', 'consumer'] as const).map(key => (
                    <label key={key} htmlFor={`compat-${key}-symbol`} className="block text-xs font-medium text-foreground">
                      {key === 'producer' ? 'Producer symbol' : 'Consumer symbol'}
                      <select
                        id={`compat-${key}-symbol`}
                        name={`${key}_symbol`}
                        required
                        disabled={!(key === 'producer' ? source : target)?.symbols.length}
                        value={ends[key]}
                        onChange={e => setEnds(current => ({ ...current, [key]: e.target.value }))}
                        className="block w-full border border-border/60 rounded-md p-1.5 mt-1 bg-background text-foreground text-xs"
                      >
                        <option value="">Choose symbol</option>
                        {(key === 'producer' ? source : target)?.symbols.map(s => (
                          <option key={s}>{s}</option>
                        ))}
                      </select>
                    </label>
                  ))}
                  <p className="text-[11px] text-muted-foreground">
                    The server resolves contracts. No client-supplied compatibility verdict is accepted.
                  </p>
                  <p className="text-[11px] text-muted-foreground">Match the exact notation against both source previews. Do not substitute a different symbol when the intended identifier is missing; request parser support before mapping.</p>
                </>
              )}
            </>
          )}
          <button
            type="submit"
            disabled={busy || invalidPorts}
            className="px-3.5 py-1.5 text-xs font-medium rounded-md bg-primary text-primary-foreground hover:bg-primary/90 transition-colors shadow-2xs cursor-pointer disabled:opacity-50"
          >
            {busy ? 'Saving record…' : 'Save research record'}
          </button>
        </fieldset>
        <output className="block text-xs text-muted-foreground mt-1" aria-live="polite">
          {notice}
        </output>
      </form>
    </details>
  );
}
