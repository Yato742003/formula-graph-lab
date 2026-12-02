// @vitest-environment jsdom

import './setup';

import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ResearchWorkspace from '../app/research-workspace';
import { WORKBENCH_MODE_STORAGE_KEY } from '../components/workspace-shell';

const emptyGraph = {
  paper: null,
  nodes: [],
  edges: [],
  truncated: false,
};

const persistedEquationGraph = {
  paper: {
    paper_id: '2401.00001',
    version: 1,
    title: 'Quick Mode Equation Paper',
    source_url: 'https://arxiv.org/html/2401.00001v1',
    source_sha256: 'b'.repeat(64),
    updated_at: 1_708_000_000_000,
  },
  nodes: [
    {
      uuid: 'eq-1',
      kind: 'Equation',
      label: 'Softmax Attention',
      logical_id: 'S1.E1',
      version: 1,
      paper_id: '2401.00001',
      verification_status: 'exact_evidence',
      episode_uuids: ['ep-1'],
      payload: {
        section_id: 'sec-1',
        latex: 'y = \\frac{Q K^T}{\\sqrt{d_k}}',
        anchor: 'S1.E1',
        formula_analysis: {
          status: 'inferred',
          canonical_hash: 'c'.repeat(64),
          requires_review: false,
          domain_assessment: {
            status: 'conditional',
            obligations: [{ name: 'd_k > 0', status: 'unresolved' }],
          },
          contracts: [
            {
              name: 'd_k',
              category: 'scalar',
              shape: '[]',
              inference_confidence: 0.9,
              review_required: false,
            },
          ],
        },
      },
    },
  ],
  edges: [],
  truncated: false,
};

function requestUrl(input: RequestInfo | URL): string {
  if (typeof input === 'string') return input;
  if (input instanceof URL) return input.href;
  return input.url;
}

function stubWorkspaceFetch(graphPayload: unknown = emptyGraph, lineageItems: unknown[] = []) {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: RequestInfo | URL) => {
    const url = requestUrl(input);
    if (url.startsWith('/api/graph')) return Response.json(graphPayload);
    if (url.startsWith('/api/research/lineage/coverage')) {
      return Response.json({ indexed_papers: [] });
    }
    if (url.startsWith('/api/research/lineage')) {
      return Response.json({ items: lineageItems, total: lineageItems.length });
    }
    if (url.startsWith('/api/research/compatibility')) {
      return Response.json({ items: [], total: 0 });
    }
    if (url.includes('/contracts')) {
      return Response.json({
        equation_id: 'eq-1',
        contracts: [
          {
            symbol_name: 'd_k',
            category: 'scalar',
            domain: 'positive_real',
            shape: [],
            review_status: 'pending',
          },
        ],
      });
    }
    return Response.json({ items: [], total: 0 });
  });
}

beforeEach(() => {
  const store = new Map<string, string>();
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => {
        store.set(key, value);
      },
      removeItem: (key: string) => {
        store.delete(key);
      },
      clear: () => {
        store.clear();
      },
    },
  });
  window.localStorage.clear();
  window.history.replaceState({}, '', '/graph');
});

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  window.history.replaceState({}, '', '/');
  vi.restoreAllMocks();
});

describe('Workbench mode separation (R1 & UI-01)', () => {
  it('keeps the server-read ?mode=campaign deep link when the router strips the query', async () => {
    stubWorkspaceFetch(emptyGraph);
    window.history.replaceState({}, '', '/graph');
    const { container } = render(
      <ResearchWorkspace
        user={{ displayName: 'Ada Lovelace', email: 'ada@sites.test' }}
        stage="graph"
        initialMode="campaign"
      />,
    );
    expect(container.querySelector('.wb-shell')?.getAttribute('data-workbench-mode')).toBe('campaign');
  });

  it('defaults /graph to Quick Workbench mode and excludes advanced Campaign/Spec concepts from the DOM', async () => {
    stubWorkspaceFetch(emptyGraph);
    const { container } = render(
      <ResearchWorkspace
        user={{ displayName: 'Ada Lovelace', email: 'ada@sites.test' }}
        stage="graph"
      />,
    );

    const shell = container.querySelector('.wb-shell');
    expect(shell?.getAttribute('data-workbench-mode')).toBe('quick');

    const quickNav = screen.getByRole('navigation', { name: 'Quick workbench flow' });
    expect(within(quickNav).getByText('1. Import Paper')).toBeTruthy();
    expect(within(quickNav).getByText('2. Review Variables')).toBeTruthy();
    expect(within(quickNav).getByText('3. Verify Derivation')).toBeTruthy();
    expect(within(quickNav).getByText('4. Export Report')).toBeTruthy();

    expect(container.querySelector('.wb-breadcrumb-current')?.textContent).toBe('Quick Workbench');
    expect(screen.getByText('Paper formulas & derivation check')).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Quick workbench guide' })).toBeTruthy();

    const switcher = screen.getByRole('group', { name: 'Workbench mode' });
    expect(within(switcher).getByRole('button', { name: 'Quick Workbench' }).getAttribute('aria-pressed')).toBe('true');
    expect(within(switcher).getByRole('button', { name: 'Campaign / Spec' }).getAttribute('aria-pressed')).toBe('false');

    expect(screen.queryByRole('navigation', { name: 'Research stages' })).toBeNull();
    expect(container.querySelector('#graph-add-evidence')).toBeNull();

    const fullText = container.textContent ?? '';
    for (const banned of [
      'ProblemSpec',
      'Frozen manifest',
      '13 JSON',
      'Compatibility binding',
      'Domain obligations',
      'ExecutionProfile',
      'Holdout',
      'Dead-letter',
      'Sample walkthrough',
      'Next: Step 2 · Spec',
      'Port Check',
      'Lineage & Derivations',
    ]) {
      expect(fullText).not.toContain(banned);
    }
  });

  it('toggles bidirectionally between Quick Workbench and Campaign / Spec while syncing URL and localStorage', async () => {
    stubWorkspaceFetch(emptyGraph);
    const { container } = render(
      <ResearchWorkspace
        user={{ displayName: 'Ada Lovelace', email: 'ada@sites.test' }}
        stage="graph"
      />,
    );

    const shell = container.querySelector('.wb-shell');
    expect(shell?.getAttribute('data-workbench-mode')).toBe('quick');

    fireEvent.click(screen.getByRole('button', { name: 'Campaign / Spec' }));

    expect(shell?.getAttribute('data-workbench-mode')).toBe('campaign');
    expect(window.location.search).toContain('mode=campaign');
    expect(window.localStorage.getItem(WORKBENCH_MODE_STORAGE_KEY)).toBe('campaign');

    expect(screen.getByRole('navigation', { name: 'Research stages' })).toBeTruthy();
    expect(screen.getByRole('link', { name: /Next: Step 2 · Spec/i })).toBeTruthy();
    const inspector = screen.getByRole('complementary', { name: 'Formula inspector' });
    expect(within(inspector).getByRole('link', { name: 'Port Check' })).toBeTruthy();
    expect(within(inspector).getByRole('link', { name: 'Spec' })).toBeTruthy();
    expect(container.querySelector('#graph-add-evidence')).toBeTruthy();
    expect(screen.getByText('01 Graph · Extract formulas')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Quick Workbench' }));

    expect(shell?.getAttribute('data-workbench-mode')).toBe('quick');
    expect(window.location.search).toContain('mode=quick');
    expect(window.localStorage.getItem(WORKBENCH_MODE_STORAGE_KEY)).toBe('quick');

    expect(screen.queryByRole('navigation', { name: 'Research stages' })).toBeNull();
    expect(screen.queryByRole('link', { name: /Next: Step 2 · Spec/i })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Port Check' })).toBeNull();
    expect(container.querySelector('#graph-add-evidence')).toBeNull();
  });

  it('frames Step 2 & Step 3 and uses domain condition wording for persisted equations in Quick Workbench', async () => {
    const lineageItems = [
      {
        assertion_id: 'lin-1',
        relation_type: 'mathematical_derivation',
        status: 'asserted',
        source: { id: 'eq-0', version: 1 },
        target: { id: 'eq-1', version: 1 },
        evidence: [{ source_entity_id: 'src-1', anchor: 'S1.E1', source_hash: 'd'.repeat(64) }],
        description: 'Derived in section 1',
      },
    ];
    stubWorkspaceFetch(persistedEquationGraph, lineageItems);

    const { container } = render(
      <ResearchWorkspace
        user={{ displayName: 'Ada Lovelace', email: 'ada@sites.test' }}
        stage="graph"
      />,
    );

    expect(await screen.findByText(/1 unresolved type or domain condition\(s\)\./i)).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Quick workbench steps' })).toBeTruthy();
    expect(screen.getByText(/Step 2 & Step 3 · Variables & Derivation/i)).toBeTruthy();
    expect(container.querySelector('#batch-contract-review')).toBeTruthy();
    expect(screen.queryByText('Lineage & Derivations')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Campaign / Spec' }));
    expect(await screen.findByText('Lineage & Derivations')).toBeTruthy();
    expect(screen.getByText(/1 unresolved type or domain obligation\(s\)\./i)).toBeTruthy();
  });

  it('keeps /spec in Campaign mode even if localStorage has quick and offers a 1-click link back to /graph?mode=quick', () => {
    window.localStorage.setItem(WORKBENCH_MODE_STORAGE_KEY, 'quick');
    window.history.replaceState({}, '', '/spec?paper_id=p-42');
    stubWorkspaceFetch(emptyGraph);

    const { container } = render(
      <ResearchWorkspace
        user={{ displayName: 'Ada Lovelace', email: 'ada@sites.test' }}
        stage="spec"
      />,
    );

    const shell = container.querySelector('.wb-shell');
    expect(shell?.getAttribute('data-workbench-mode')).toBe('campaign');
    expect(screen.getByRole('navigation', { name: 'Research stages' })).toBeTruthy();

    const quickLink = screen.getByRole('link', { name: 'Quick Workbench' });
    expect(quickLink.getAttribute('href')).toBe('/graph?mode=quick&paper_id=p-42');
  });
});
