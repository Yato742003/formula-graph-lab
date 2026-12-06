// @vitest-environment jsdom
import './setup';
import { renderToString } from 'react-dom/server';
import { hydrateRoot } from 'react-dom/client';
import { act } from 'react';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import ResearchStagePage from '../app/research-stage-page';
import ResearchMovePanel from '../app/research-move-panel';
import EvolutionPanel from '../app/evolution-panel';
import type { CompatibilityView } from '../lib/research-view';

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const values = new Map<string, string>();
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => {
        values.set(key, value);
      },
      removeItem: (key: string) => {
        values.delete(key);
      },
      clear: () => {
        values.clear();
      },
    },
  });
});

afterEach(() => {
  cleanup();
  document.body.innerHTML = '';
  window.localStorage.clear();
  window.history.replaceState({}, '', '/');
  vi.unstubAllGlobals();
});

it('hydrates /reports?spec_id=... without SSR mismatch before mounting EvolutionPanel', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json({ items: [], total: 0, limit: 50, offset: 0 })),
  );

  const serverHtml = renderToString(
    <ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />,
  );
  expect(serverHtml).toContain('reports-evolution-empty');
  expect(serverHtml).not.toContain('Active Paper');
  expect(serverHtml).not.toContain('2609.30245');
  expect(serverHtml).not.toContain('1. Graph');

  window.history.replaceState({}, '', '/reports?spec_id=spec_123456');
  const container = document.createElement('div');
  container.innerHTML = serverHtml;
  document.body.appendChild(container);

  const onRecoverableError = vi.fn();
  let root: ReturnType<typeof hydrateRoot> | null = null;
  await act(async () => {
    root = hydrateRoot(
      container,
      <ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />,
      { onRecoverableError },
    );
  });

  expect(onRecoverableError).not.toHaveBeenCalled();
  expect(container.textContent).toContain('Evolution search (E1)');
  expect(container.textContent).not.toContain('Active Paper');
  expect(container.textContent).not.toContain('2609.30245');
  expect(container.textContent).not.toContain('1. Graph');
  expect(container.querySelectorAll('nav[aria-label="Research stages"]')).toHaveLength(1);

  await act(async () => {
    root?.unmount();
  });
});

it('renders /proposals with a single navigation rail and no hardcoded active paper banner', () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json({ items: [], total: 0, limit: 50, offset: 0 })),
  );

  const serverHtml = renderToString(
    <ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="proposals" />,
  );

  expect(serverHtml).not.toContain('Active Paper');
  expect(serverHtml).not.toContain('2609.30245');
  expect(serverHtml).not.toContain('1. Graph');
  expect(serverHtml.match(/aria-label="Research stages"/g)).toHaveLength(1);
});

it('lets users pick an existing frozen ProblemSpec directly inside /reports without dead-ending', async () => {
  window.history.replaceState({}, '', '/reports');
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (url.includes('/api/research/problems')) {
        return Response.json({
          items: [
            {
              spec_id: 'spec_saved_1',
              campaign_id: 'cmp_1',
              version: 1,
              content_hash: 'a'.repeat(64),
              parent_spec_id: null,
              definition: { task: 'Compare linear attention feature maps' },
            },
          ],
          total: 1,
        });
      }
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);
  const picker = await screen.findByLabelText(/Or pick a saved spec now/i);
  fireEvent.change(picker, { target: { value: 'spec_saved_1' } });
  expect(await screen.findByText('Evolution search (E1)')).toBeTruthy();
  expect(window.location.search).toContain('spec_id=spec_saved_1');
});

it('shows prerequisite links on /proposals and avoids compiling copy on unavailable /reports', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 503 })));
  render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="proposals" />);
  expect(screen.getByRole('link', { name: /Go to Spec/i }).getAttribute('href')).toBe('/spec');
  expect(screen.getByRole('link', { name: /Go to Compatibility/i }).getAttribute('href')).toBe('/compatibility');
  cleanup();

  render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);
  expect(await screen.findByText(/Saved history is unavailable/i)).toBeTruthy();
  expect(screen.queryByText(/before compiling/i)).toBeNull();
});

it('toggles read-only Sample walkthrough previews on /proposals and /reports without mutating URL context or claiming verification', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json({ items: [], total: 0, limit: 50, offset: 0 })),
  );

  window.history.replaceState({}, '', '/proposals');
  await act(async () => {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="proposals" />);
  });

  expect(screen.queryByRole('region', { name: /Illustrative proposal walkthrough/i })).toBeNull();
  fireEvent.click(screen.getAllByRole('button', { name: /^Sample walkthrough$/i })[0]);

  const proposalPreview = screen.getByRole('region', { name: /Illustrative proposal walkthrough/i });
  expect(proposalPreview.textContent).toContain('Read-only preview · not stored evidence');
  expect(proposalPreview.textContent).not.toMatch(/\bverified\b/i);
  expect(window.location.search).toBe('');

  fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByRole('region', { name: /Illustrative proposal walkthrough/i })).toBeNull();
  cleanup();

  window.history.replaceState({}, '', '/reports');
  await act(async () => {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);
  });

  fireEvent.click(screen.getAllByRole('button', { name: /^Sample walkthrough$/i })[0]);
  const reportPreview = screen.getByRole('region', { name: /Illustrative report walkthrough/i });
  expect(reportPreview.textContent).toContain('synthetic_operator_only_no_product_claim · preview only');
  expect(reportPreview.querySelectorAll('svg')).toHaveLength(3);
  expect(reportPreview.textContent).not.toMatch(/\bverified\b/i);
  expect(window.location.search).toBe('');
});

it('exports .md and .tex reports from /reports for both EvolutionPanel and ResearchMovePanel replay reports', async () => {
  const candidateId = `cand_${'a'.repeat(32)}`;
  const activityId = `act_${'b'.repeat(32)}`;
  const evolutionId = `evo_${'c'.repeat(32)}`;
  const reportHash = 'd'.repeat(64);
  const bundleHash = 'e'.repeat(64);
  const specHash = 'f'.repeat(64);
  let evolutionReportUnavailable = false;

  window.history.replaceState({}, '', `/reports?spec_id=spec_123456&candidate_id=${candidateId}`);
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (url.includes(`/api/research/evolution/${evolutionId}/report`)) {
        if (evolutionReportUnavailable) {
          return new Response('{}', { status: 503 });
        }
        return Response.json({
          schema_version: 'evolution-report.v1',
          report_hash: reportHash,
          evolution_id: evolutionId,
          problem_spec_id: 'spec_123456',
          problem_spec_hash: specHash,
          status: 'active',
          search_stop_reason: 'none',
          stop_reason: 'none',
          search_compute_cost: 4.5,
          confirmation_compute_cost: 0,
          compute_unit: 'cpu_seconds',
          compared_candidates: [],
          pareto_archive: [],
          finalist_ids: [],
          winner_ids: [],
        });
      }
      if (url.includes('/api/research/evolution')) {
        return Response.json({
          items: [
            {
              evolution_id: evolutionId,
              spec: { spec_id: 'spec_123456' },
              status: 'active',
              search_stop_reason: 'none',
              stop_reason: 'none',
              generation: 0,
              evaluations: [],
              pareto_archive: [],
              finalist_ids: [],
              winner_ids: [],
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
        });
      }
      if (url.includes(`/api/research/candidates/${candidateId}/activities/${activityId}/report`)) {
        return Response.json({
          schema_version: 'compiler-replay-report.v1',
          status: 'partial',
          scope: 'compiler_replay_only',
          candidate_id: candidateId,
          activity_id: activityId,
          report_hash: reportHash,
          bundle_hash: bundleHash,
          operator: 'mix_positive_feature_maps',
          operator_version: '1',
          compatibility_mapping_id: 'map_1',
          semantics_class: 'hypothesis_changing',
          proposal_review_status: 'not_applicable',
          compiler_replay: 'reproduced',
          empirical_experiment: 'not_run',
          source_refs: [
            {
              equation_id: 'eq_1',
              paper_id: '1706.03762',
              paper_version: 7,
              anchor: 'S3.E1',
              source_url: 'https://arxiv.org/html/1706.03762v7#S3.E1',
              anchor_is_source: true,
            },
          ],
          lineage_assertion_ids: [],
          checks: [],
          policy_decisions: [],
          numerical_fixtures: [],
          research_cases: [],
          limitations: ['Limitation 1', 'Limitation 2', 'Limitation 3'],
        });
      }
      if (url.includes('/api/research/candidates')) {
        return Response.json({
          items: [
            {
              candidate: {
                candidate_id: candidateId,
                problem_spec_id: 'spec_123456',
                mapping_id: 'map_1',
                operator: 'mix_positive_feature_maps',
                semantics_class: 'hypothesis_changing',
                parents: [{ entity_id: 'eq_1' }],
                obligations: [
                  { name: 'bounded_kernel', status: 'conditional' },
                ],
              },
              activity: {
                activity_id: activityId,
                created_at: '2026-12-01T12:00:00Z',
                source_proposal_id: null,
              },
              check: null,
              admission: null,
              numerical_fixture: null,
              research_case: null,
            },
          ],
          total: 1,
        });
      }
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  const blobs: Blob[] = [];
  const origCreate = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
  const origRevoke = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');
  Object.defineProperty(URL, 'createObjectURL', {
    configurable: true,
    value: vi.fn((blob: Blob) => {
      blobs.push(blob);
      return `blob:stage-${blobs.length}`;
    }),
  });
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() });
  const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

  try {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);

    expect(await screen.findByRole('link', { name: 'Open campaign report' })).toBeTruthy();
    const evolutionSection = screen.getByRole('region', { name: 'Evolution campaign' });
    fireEvent.click(within(evolutionSection).getByRole('button', { name: 'Export .md' }));
    expect(await screen.findByText(new RegExp(`Exported fgl-evolution-${evolutionId}\\.md`))).toBeTruthy();
    const evoMd = await blobs[0]!.text();
    expect(evoMd).toContain(reportHash);
    expect(evoMd).toContain('synthetic_operator_only_no_product_claim');
    expect(evoMd).toContain('server_evolution_report');

    evolutionReportUnavailable = true;
    fireEvent.click(within(evolutionSection).getByRole('button', { name: 'Export .tex' }));
    expect(await screen.findByText(/Full evolution report endpoint was unavailable/i)).toBeTruthy();
    const evoFallbackTex = await blobs[1]!.text();
    expect(evoFallbackTex).toContain('summary\\_fallback\\_report\\_unavailable');
    expect(evoFallbackTex).toContain('synthetic\\_operator\\_only\\_no\\_product\\_claim');

    const openReplayBtn = await screen.findByRole('button', { name: 'Open replay report' });
    fireEvent.click(openReplayBtn);
    expect(await screen.findByText('Download replay bundle JSON')).toBeTruthy();

    const replaySection = screen.getByRole('region', { name: 'Compiler replay report' });
    fireEvent.click(within(replaySection).getByRole('button', { name: 'Export .md' }));
    fireEvent.click(within(replaySection).getByRole('button', { name: 'Export .tex' }));

    expect(clickSpy).toHaveBeenCalledTimes(4);
    const replayMd = await blobs[2]!.text();
    const replayTex = await blobs[3]!.text();
    expect(replayMd).toContain(reportHash);
    expect(replayMd).toContain(bundleHash);
    expect(replayMd).toContain('| bounded_kernel | `conditional` |');
    expect(replayMd).toContain('synthetic_operator_only_no_product_claim');
    expect(replayTex).toContain(`\\texttt{${reportHash}}`);
    expect(replayTex).toContain('\\texttt{conditional}');
  } finally {
    clickSpy.mockRestore();
    if (origCreate) Object.defineProperty(URL, 'createObjectURL', origCreate);
    if (origRevoke) Object.defineProperty(URL, 'revokeObjectURL', origRevoke);
  }
});

it('gates proposals surface JSX and skips candidate history fetch on mount while supporting on-demand lowering lookup', async () => {
  const parentCandidateId = `cand_${'1'.repeat(32)}`;
  const childCandidateId = `cand_${'2'.repeat(32)}`;
  const activityId = `act_${'3'.repeat(32)}`;
  const proposalId = `prop_${'4'.repeat(32)}`;
  const specId = 'spec_0123456789abcdef';
  const fetchCalls: string[] = [];

  const compatibleMapping: CompatibilityView = {
    mappingId: 'map_reviewed_1',
    status: 'compatible',
    freshness: 'current',
    policyVersion: 'v1',
    reasons: [],
    unresolved: [],
    isReviewed: true,
    producer: {
      equationId: 'eq-a',
      equation: '1706.03762 · S1.E1',
      symbolId: 'sym-a',
      symbol: '\\phi_a',
      domain: 'positive',
      shape: '[d]',
    },
    consumer: {
      equationId: 'eq-b',
      equation: '1706.03763 · S2.E1',
      symbolId: 'sym-b',
      symbol: '\\phi_b',
      domain: 'positive',
      shape: '[d]',
    },
  };

  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      fetchCalls.push(`${init?.method ?? 'GET'} ${url}`);
      if (url.includes('/api/research/problems')) {
        return Response.json({
          items: [
            {
              spec_id: specId,
              campaign_id: 'cmp_1',
              version: 1,
              content_hash: 'a'.repeat(64),
              parent_spec_id: null,
              definition: {
                task: 'Compare linear attention feature maps',
                seeds: [29],
                allowed_transforms: [
                  { name: 'mix_positive_feature_maps', version: '1' },
                ],
              },
            },
          ],
          total: 1,
        });
      }
      if (url.includes('/api/research/proposals/capabilities')) {
        return Response.json({ state: 'provider_not_configured' });
      }
      if (url.includes('/api/research/proposals?')) {
        return Response.json({
          items: [
            {
              created_at: '2026-12-01T12:00:00Z',
              proposal: {
                proposal_id: proposalId,
                content_hash: 'b'.repeat(64),
                problem_spec_id: specId,
                parent_ids: [parentCandidateId],
                source_span_ids: [],
                operator: 'lower_mixture_to_concatenation',
                operator_version: '1',
                semantics_class: 'preserving',
                transform_json: JSON.stringify({
                  operator: 'lower_mixture_to_concatenation',
                  operator_version: '1',
                  target_node_id: parentCandidateId,
                  parameters: {},
                  bindings: { mixture: parentCandidateId },
                }),
                assumptions: [],
                rationale: 'Lower accepted mixture.',
                expected_effect: 'Concatenation representation.',
                review_state: 'pending',
              },
              review: {
                review_id: `prev_${'5'.repeat(32)}`,
                proposal_id: proposalId,
                proposal_hash: 'b'.repeat(64),
                reviewer_id: 'user-1',
                reviewer_role: 'researcher',
                decision: 'accept_for_compilation',
                notes: 'Looks valid for compilation.',
                reviewed_at: '2026-12-01T12:05:00Z',
              },
            },
          ],
          total: 1,
        });
      }
      if (url.includes('/api/research/candidates?limit=50&offset=0')) {
        return Response.json({
          items: [
            {
              candidate: {
                candidate_id: parentCandidateId,
                problem_spec_id: specId,
                mapping_id: 'map_reviewed_1',
                operator: 'mix_positive_feature_maps',
                semantics_class: 'hypothesis_changing',
                parents: [{ entity_id: 'eq-a' }],
                obligations: [],
              },
              activity: {
                activity_id: `act_${'0'.repeat(32)}`,
                created_at: '2026-12-01T11:00:00Z',
                source_proposal_id: null,
              },
              check: null,
              admission: null,
              numerical_fixture: null,
              research_case: null,
            },
          ],
          total: 1,
        });
      }
      if (url.endsWith('/api/research/candidates/compile') && init?.method === 'POST') {
        return Response.json(
          {
            candidate: {
              candidate_id: childCandidateId,
              problem_spec_id: specId,
              mapping_id: 'map_reviewed_1',
              operator: 'lower_mixture_to_concatenation',
              semantics_class: 'preserving',
              parents: [{ entity_id: parentCandidateId }],
              obligations: [],
            },
            activity: {
              activity_id: activityId,
              created_at: '2026-12-01T12:10:00Z',
              source_proposal_id: proposalId,
            },
          },
          { status: 201 },
        );
      }
      if (url.endsWith('/verify') && init?.method === 'POST') {
        return Response.json({
          check_id: `chk_${'6'.repeat(32)}`,
          candidate_id: childCandidateId,
          checker_version: 'candidate-static.v3',
          claim: 'Structure check.',
          scope: 'candidate_structure',
          assumptions: [],
          input_hashes: ['c'.repeat(64)],
          outcome: 'unknown',
          vector: { parse: 'supported', type: 'unknown', domain: 'unresolved' },
        });
      }
      if (url.endsWith('/admission') && init?.method === 'POST') {
        return Response.json({
          decision: {
            decision_id: `pol_${'7'.repeat(32)}`,
            allowed: false,
            outcome: 'denied',
            rule_id: 'rule_1',
            reasons: ['domain_gate_not_passed'],
            input_result_ids: [],
          },
        });
      }
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  await act(async () => {
    render(
      <ResearchMovePanel
        mappings={[compatibleMapping]}
        mappingsState="loaded"
        mappingsPartial={false}
        surface="proposals"
      />,
    );
  });

  expect(screen.queryByRole('region', { name: 'Saved candidate history' })).toBeNull();
  expect(screen.queryByRole('region', { name: 'Compiled candidate receipt' })).toBeNull();
  expect(screen.queryByRole('region', { name: 'Compiler replay report' })).toBeNull();
  expect(fetchCalls.some((call) => call.includes('/api/research/candidates'))).toBe(false);

  const compileProposalBtn = await screen.findByRole('button', { name: 'Compile this stored proposal' });
  await act(async () => {
    fireEvent.click(compileProposalBtn);
  });

  const resultRegion = await screen.findByRole('region', { name: 'Candidate result' });
  expect(resultRegion.textContent).toContain(childCandidateId);
  expect(fetchCalls.some((call) => call.includes('/api/research/candidates?limit=50&offset=0'))).toBe(true);
  expect(fetchCalls.some((call) => call.includes('POST /api/research/candidates/compile'))).toBe(true);
  expect(screen.queryByRole('region', { name: 'Compiled candidate receipt' })).toBeNull();
  expect(screen.queryByRole('region', { name: 'Saved candidate history' })).toBeNull();
});

it('gates reports surface JSX and skips proposals and problems fetches inside ResearchMovePanel', async () => {
  const panelFetchCalls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      panelFetchCalls.push(url);
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  await act(async () => {
    render(
      <ResearchMovePanel
        mappings={[]}
        mappingsState="loaded"
        mappingsPartial={false}
        surface="reports"
      />,
    );
  });

  expect(screen.queryByRole('region', { name: 'Saved AI proposals' })).toBeNull();
  expect(document.querySelector('.research-move-form')).toBeNull();
  expect(panelFetchCalls.some((url) => url.includes('/api/research/proposals'))).toBe(false);
  expect(panelFetchCalls.some((url) => url.includes('/api/research/problems'))).toBe(false);
  expect(panelFetchCalls.some((url) => url.includes('/api/research/candidates'))).toBe(true);
  cleanup();

  const stageFetchCalls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      stageFetchCalls.push(url);
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  await act(async () => {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);
  });

  expect(screen.queryByRole('region', { name: 'Saved AI proposals' })).toBeNull();
  expect(document.querySelector('.research-move-form')).toBeNull();
  expect(stageFetchCalls.some((url) => url.includes('/api/research/proposals'))).toBe(false);
  expect(stageFetchCalls.some((url) => url.includes('/api/research/problems?limit=100'))).toBe(false);
});

it('preserves paper_id, spec_id, candidate_id, and mode across cross-stage links and keeps clean /spec when empty', async () => {
  const compiledCandidateId = `cand_${'9'.repeat(32)}`;
  const specId = 'spec_ctx_123456';
  const paperId = '1706.03762v7';
  const compatibleMapping: CompatibilityView = {
    mappingId: 'map_ctx_1',
    status: 'compatible',
    freshness: 'current',
    policyVersion: 'v1',
    reasons: [],
    unresolved: [],
    isReviewed: true,
    producer: {
      equationId: 'eq-a',
      equation: '1706.03762 · S1.E1',
      symbolId: 'sym-a',
      symbol: '\\phi_a',
      domain: 'positive',
      shape: '[d]',
    },
    consumer: {
      equationId: 'eq-b',
      equation: '1706.03763 · S2.E1',
      symbolId: 'sym-b',
      symbol: '\\phi_b',
      domain: 'positive',
      shape: '[d]',
    },
  };

  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json({ items: [], total: 0, limit: 50, offset: 0 })),
  );

  // Empty params -> clean /spec
  window.history.replaceState({}, '', '/reports');
  await act(async () => {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);
  });
  expect(screen.getByRole('link', { name: 'Open Spec' }).getAttribute('href')).toBe('/spec');
  cleanup();

  // Context params on /reports -> Open Spec & Create a candidate preserve paper_id, spec_id, candidate_id, mode
  window.history.replaceState(
    {},
    '',
    `/reports?paper_id=${paperId}&candidate_id=cand_old&mode=campaign`,
  );
  await act(async () => {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);
  });
  expect(screen.getByRole('link', { name: 'Open Spec' }).getAttribute('href')).toBe(
    `/spec?paper_id=${paperId}&candidate_id=cand_old&mode=campaign`,
  );
  expect(screen.getByRole('link', { name: 'Create a candidate' }).getAttribute('href')).toBe(
    `/proposals?paper_id=${paperId}&candidate_id=cand_old&mode=campaign`,
  );
  cleanup();

  // Context params on /proposals -> Go to Spec, Go to Compatibility, Open Spec, Open Compatibility
  window.history.replaceState(
    {},
    '',
    `/proposals?paper_id=${paperId}&spec_id=${specId}&mode=campaign`,
  );
  await act(async () => {
    render(
      <ResearchMovePanel
        mappings={[]}
        mappingsState="loaded"
        mappingsPartial={false}
        surface="proposals"
      />,
    );
  });
  expect(screen.getByRole('link', { name: 'Go to Spec' }).getAttribute('href')).toBe(
    `/spec?paper_id=${paperId}&spec_id=${specId}&mode=campaign`,
  );
  expect(screen.getByRole('link', { name: 'Go to Compatibility' }).getAttribute('href')).toBe(
    `/compatibility?paper_id=${paperId}&spec_id=${specId}&mode=campaign`,
  );
  expect(screen.getByRole('link', { name: 'Open Spec' }).getAttribute('href')).toBe(
    `/spec?paper_id=${paperId}&spec_id=${specId}&mode=campaign`,
  );
  cleanup();

  // Context params on /proposals with spec ready & no mapping -> Open Compatibility
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (url.includes('/api/research/problems')) {
        return Response.json({
          items: [
            {
              spec_id: specId,
              campaign_id: 'cmp_1',
              version: 1,
              content_hash: 'a'.repeat(64),
              parent_spec_id: null,
              definition: {
                task: 'Compare linear attention feature maps',
                seeds: [29],
                allowed_transforms: [{ name: 'mix_positive_feature_maps', version: '1' }],
              },
            },
          ],
          total: 1,
        });
      }
      if (url.endsWith('/api/research/candidates/compile') && init?.method === 'POST') {
        return Response.json(
          {
            candidate: {
              candidate_id: compiledCandidateId,
              problem_spec_id: specId,
              mapping_id: 'map_ctx_1',
              operator: 'mix_positive_feature_maps',
              semantics_class: 'hypothesis_changing',
              parents: [{ entity_id: 'eq-a' }],
              obligations: [],
            },
            activity: {
              activity_id: `act_${'8'.repeat(32)}`,
              created_at: '2026-12-01T12:10:00Z',
              source_proposal_id: null,
            },
          },
          { status: 201 },
        );
      }
      if (url.endsWith('/verify') && init?.method === 'POST') {
        return Response.json({
          check_id: `chk_${'7'.repeat(32)}`,
          candidate_id: compiledCandidateId,
          checker_version: 'candidate-static.v3',
          claim: 'Structure check.',
          scope: 'candidate_structure',
          assumptions: [],
          input_hashes: ['c'.repeat(64)],
          outcome: 'unknown',
          vector: { parse: 'supported', type: 'unknown', domain: 'unresolved' },
        });
      }
      if (url.endsWith('/admission') && init?.method === 'POST') {
        return Response.json({
          decision: {
            decision_id: `pol_${'6'.repeat(32)}`,
            allowed: false,
            outcome: 'denied',
            rule_id: 'rule_1',
            reasons: ['domain_gate_not_passed'],
            input_result_ids: [],
          },
        });
      }
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  await act(async () => {
    render(
      <ResearchMovePanel
        mappings={[]}
        mappingsState="loaded"
        mappingsPartial={false}
        surface="proposals"
      />,
    );
  });
  expect(screen.getByRole('link', { name: 'Open Compatibility' }).getAttribute('href')).toBe(
    `/compatibility?paper_id=${paperId}&spec_id=${specId}&mode=campaign`,
  );
  cleanup();

  // Compiling a candidate -> View in Reports preserves paper_id & mode while setting spec_id & candidate_id
  await act(async () => {
    render(
      <ResearchMovePanel
        mappings={[compatibleMapping]}
        mappingsState="loaded"
        mappingsPartial={false}
        surface="proposals"
      />,
    );
  });
  fireEvent.change(screen.getByLabelText('Reviewed compatible mapping'), {
    target: { value: compatibleMapping.mappingId },
  });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Compile hypothesis' }));
  });
  const reportsLink = await screen.findByRole('link', { name: 'View in Reports' });
  expect(reportsLink.getAttribute('href')).toBe(
    `/reports?paper_id=${paperId}&mapping_id=${compatibleMapping.mappingId}&spec_id=${specId}&candidate_id=${compiledCandidateId}&mode=campaign`,
  );
});

it('renders actionable 503, 401, and offline inline banners with Retry recovery and epistemic disclaimer', async () => {
  let mode: '503' | '401' | 'offline' | 'ok' = '503';
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => {
      if (mode === '503') {
        return new Response(JSON.stringify({ code: 'DATABASE_UNAVAILABLE' }), {
          status: 503,
          headers: { 'content-type': 'application/json' },
        });
      }
      if (mode === '401') {
        return new Response(JSON.stringify({ code: 'AUTH_REQUIRED' }), {
          status: 401,
          headers: { 'content-type': 'application/json' },
        });
      }
      if (mode === 'offline') {
        throw new TypeError('Failed to fetch');
      }
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  // 1. 503 DATABASE_UNAVAILABLE on /reports + Retry recovery
  await act(async () => {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);
  });
  const alert503 = await screen.findByRole('alert');
  expect(alert503.textContent).toContain('Service unavailable (503)');
  expect(alert503.textContent).toContain('DATABASE_UNAVAILABLE');
  expect(alert503.textContent).toContain(
    'Existing evidence hashes and verification receipts are unchanged; unavailable records are not treated as empty or verified.',
  );
  expect(screen.queryByText(/before compiling/i)).toBeNull();

  mode = 'ok';
  await act(async () => {
    fireEvent.click(within(alert503).getByRole('button', { name: 'Retry' }));
  });
  expect(screen.queryByRole('alert')).toBeNull();
  expect(await screen.findByText(/No saved candidates yet/i)).toBeTruthy();
  cleanup();

  // 2. 401 AUTH_REQUIRED on /proposals
  mode = '401';
  await act(async () => {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="proposals" />);
  });
  const status401 = await screen.findByRole('status', { name: 'Authentication required (401)' });
  expect(status401.textContent).toContain('Authentication required (401)');
  expect(status401.textContent).toContain('AUTH_REQUIRED');
  expect(status401.textContent).toContain(
    'Existing evidence hashes and verification receipts are unchanged; unavailable records are not treated as empty or verified.',
  );
  expect(within(status401).getByRole('button', { name: 'Retry' })).toBeTruthy();
  expect(within(status401).getByRole('button', { name: 'Reload page' })).toBeTruthy();
  cleanup();

  // 3. Offline (TypeError) on /reports + Retry recovery
  mode = 'offline';
  await act(async () => {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);
  });
  const alertOffline = await screen.findByRole('alert');
  expect(alertOffline.textContent).toContain('Offline');
  expect(alertOffline.textContent).toContain('Browser is offline or the server is unreachable.');
  expect(alertOffline.textContent).toContain(
    'Existing evidence hashes and verification receipts are unchanged; unavailable records are not treated as empty or verified.',
  );
  expect(screen.queryByText(/before compiling/i)).toBeNull();

  mode = 'ok';
  await act(async () => {
    fireEvent.click(within(alertOffline).getByRole('button', { name: 'Retry' }));
  });
  expect(screen.queryByRole('alert')).toBeNull();
});

it('records problems failure on /reports without wiping loaded compatibility mappings', async () => {
  let problemsFail = true;
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (url.includes('/api/research/compatibility')) {
        return Response.json({
          items: [
            {
              mapping: {
                mapping_id: 'map_keep_1',
                explicit_binding_reviewed: true,
                producer_port: {
                  equation_id: 'eq-a',
                  scoped_symbol_id: 'sym-a',
                  symbol_name: '\\phi_a',
                  domain: 'positive',
                  shape: ['d'],
                },
                consumer_port: {
                  equation_id: 'eq-b',
                  scoped_symbol_id: 'sym-b',
                  symbol_name: '\\phi_b',
                  domain: 'positive',
                  shape: ['d'],
                },
              },
              assessment: {
                mapping_id: 'map_keep_1',
                status: 'compatible',
                freshness: 'current',
                policy_version: 'v1',
                reasons: [],
                unresolved_requirements: [],
              },
            },
          ],
          total: 1,
        });
      }
      if (url.includes('/api/research/problems') && problemsFail) {
        return new Response(JSON.stringify({ code: 'GRAPH_API_NOT_CONFIGURED' }), {
          status: 503,
          headers: { 'content-type': 'application/json' },
        });
      }
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  await act(async () => {
    render(<ResearchStagePage user={{ displayName: 'Seedy', email: 'seedy@sites.test' }} surface="reports" />);
  });

  const banner = await screen.findByRole('alert');
  expect(banner.textContent).toContain('Service unavailable (503)');
  expect(banner.textContent).toContain('GRAPH_API_NOT_CONFIGURED');
  expect(banner.textContent).toContain('problems');
  expect(screen.queryByText(/before compiling/i)).toBeNull();

  // Compatibility state remained loaded (Reviewed mappings = 1, not '—')
  const dt = screen.getByText('Reviewed mappings');
  expect(dt.parentElement?.textContent).toContain('1');

  problemsFail = false;
  await act(async () => {
    fireEvent.click(within(banner).getByRole('button', { name: 'Retry' }));
  });
  expect(screen.queryByRole('alert')).toBeNull();
});

it('preserves recorded finalist/winner counts on 503 fallback export and aborts stale /report fetch when specId changes', async () => {
  const evolutionId1 = `evo_${'1'.repeat(32)}`;
  const evolutionId2 = `evo_${'2'.repeat(32)}`;
  const specId1 = 'spec_one_123456';
  const specId2 = 'spec_two_654321';

  let reportMode: '503' | 'hang' = '503';
  let capturedSignal: AbortSignal | undefined;
  let resolveHangingReport: ((res: Response) => void) | null = null;

  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      if (url.includes(`/api/research/evolution/${evolutionId1}/report`)) {
        if (reportMode === '503') {
          return new Response('{}', { status: 503 });
        }
        capturedSignal = init?.signal ?? undefined;
        return await new Promise<Response>((resolve) => {
          resolveHangingReport = resolve;
        });
      }
      if (url.includes('/api/research/evolution')) {
        return Response.json({
          items: [
            {
              evolution_id: evolutionId1,
              spec: { spec_id: specId1 },
              status: 'finalists_frozen',
              search_stop_reason: 'candidate_budget_exhausted',
              stop_reason: 'confirmation_completed',
              generation: 2,
              evaluations: [],
              pareto_archive: ['cand_a', 'cand_b'],
              finalist_ids: ['cand_a', 'cand_b'],
              winner_ids: ['cand_a'],
            },
            {
              evolution_id: evolutionId2,
              spec: { spec_id: specId2 },
              status: 'active',
              search_stop_reason: 'none',
              stop_reason: 'none',
              generation: 0,
              evaluations: [],
              pareto_archive: [],
              finalist_ids: [],
              winner_ids: [],
            },
          ],
          total: 2,
          limit: 50,
          offset: 0,
        });
      }
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  const blobs: Blob[] = [];
  const origCreate = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
  const origRevoke = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');
  Object.defineProperty(URL, 'createObjectURL', {
    configurable: true,
    value: vi.fn((blob: Blob) => {
      blobs.push(blob);
      return `blob:evo-repro-${blobs.length}`;
    }),
  });
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() });
  const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

  try {
    const { rerender } = render(<EvolutionPanel specId={specId1} />);
    await screen.findByText('finalists: 2', { exact: false });

    // 1. 503 fallback export preserves finalistCount=2 and winnerCount=1 in .md and .tex
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    });
    await screen.findByText(/Full evolution report endpoint was unavailable/i);

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Export .tex' }));
    });
    expect(clickSpy).toHaveBeenCalledTimes(2);

    const fallbackMd = await blobs[0]!.text();
    const fallbackTex = await blobs[1]!.text();
    expect(fallbackMd).toContain('unavailable in summary fallback (2 finalists recorded in campaign summary)');
    expect(fallbackMd).toContain('unavailable in summary fallback (1 winners recorded in campaign summary)');
    expect(fallbackMd).not.toContain('**finalistIds**: none');
    expect(fallbackMd).not.toContain('**winnerIds**: none');
    expect(fallbackTex).toContain('unavailable in summary fallback (2 finalists recorded in campaign summary)');
    expect(fallbackTex).toContain('unavailable in summary fallback (1 winners recorded in campaign summary)');

    // 2. Switching specId while /report is in-flight aborts stale request and triggers 0 new downloads
    clickSpy.mockClear();
    reportMode = 'hang';
    fireEvent.click(screen.getByRole('button', { name: 'Export .md' }));
    expect(capturedSignal).toBeDefined();
    expect(capturedSignal?.aborted).toBe(false);

    rerender(<EvolutionPanel specId={specId2} />);
    expect(capturedSignal?.aborted).toBe(true);

    // Even if the stale promise resolves later, 0 downloads must occur
    await act(async () => {
      resolveHangingReport?.(new Response('{}', { status: 503 }));
    });
    expect(clickSpy).toHaveBeenCalledTimes(0);
    const mdBtn = await screen.findByRole('button', { name: 'Export .md' });
    expect((mdBtn as HTMLButtonElement).disabled).toBe(false);
  } finally {
    clickSpy.mockRestore();
    if (origCreate) Object.defineProperty(URL, 'createObjectURL', origCreate);
    if (origRevoke) Object.defineProperty(URL, 'revokeObjectURL', origRevoke);
  }
});

it('surfaces candidate-history unavailable on 503 and paginates to find lowering parent on proposals surface', async () => {
  const parentCandidateId = `cand_${'a'.repeat(32)}`;
  const otherCandidateId = `cand_${'b'.repeat(32)}`;
  const childCandidateId = `cand_${'c'.repeat(32)}`;
  const proposalId = `prop_${'d'.repeat(32)}`;
  const specId = 'spec_0123456789abcdef';
  const fetchCalls: string[] = [];
  let candidateStatus: 503 | 200 = 503;

  const compatibleMapping: CompatibilityView = {
    mappingId: 'map_reviewed_1',
    status: 'compatible',
    freshness: 'current',
    policyVersion: 'v1',
    reasons: [],
    unresolved: [],
    isReviewed: true,
    producer: {
      equationId: 'eq-a',
      equation: '1706.03762 · S1.E1',
      symbolId: 'sym-a',
      symbol: '\\phi_a',
      domain: 'positive',
      shape: '[d]',
    },
    consumer: {
      equationId: 'eq-b',
      equation: '1706.03763 · S2.E1',
      symbolId: 'sym-b',
      symbol: '\\phi_b',
      domain: 'positive',
      shape: '[d]',
    },
  };

  const makeCandidateItem = (candidateId: string, index: number) => ({
    candidate: {
      candidate_id: candidateId,
      problem_spec_id: specId,
      mapping_id: 'map_reviewed_1',
      operator: 'mix_positive_feature_maps',
      semantics_class: 'hypothesis_changing',
      parents: [{ entity_id: 'eq-a' }],
      obligations: [],
    },
    activity: {
      activity_id: `act_${index.toString(16).padStart(32, '0')}`,
      created_at: '2026-12-01T11:00:00Z',
      source_proposal_id: null,
    },
    check: null,
    admission: null,
    numerical_fixture: null,
    research_case: null,
  });

  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      fetchCalls.push(`${init?.method ?? 'GET'} ${url}`);
      if (url.includes('/api/research/problems')) {
        return Response.json({
          items: [
            {
              spec_id: specId,
              campaign_id: 'cmp_1',
              version: 1,
              content_hash: 'a'.repeat(64),
              parent_spec_id: null,
              definition: {
                task: 'Compare linear attention feature maps',
                seeds: [29],
                allowed_transforms: [{ name: 'mix_positive_feature_maps', version: '1' }],
              },
            },
          ],
          total: 1,
        });
      }
      if (url.includes('/api/research/proposals/capabilities')) {
        return Response.json({ state: 'provider_not_configured' });
      }
      if (url.includes('/api/research/proposals?')) {
        return Response.json({
          items: [
            {
              created_at: '2026-12-01T12:00:00Z',
              proposal: {
                proposal_id: proposalId,
                content_hash: 'b'.repeat(64),
                problem_spec_id: specId,
                parent_ids: [parentCandidateId],
                source_span_ids: [],
                operator: 'lower_mixture_to_concatenation',
                operator_version: '1',
                semantics_class: 'preserving',
                transform_json: JSON.stringify({
                  operator: 'lower_mixture_to_concatenation',
                  operator_version: '1',
                  target_node_id: parentCandidateId,
                  parameters: {},
                  bindings: { mixture: parentCandidateId },
                }),
                assumptions: [],
                rationale: 'Lower accepted mixture.',
                expected_effect: 'Concatenation representation.',
                review_state: 'pending',
              },
              review: {
                review_id: `prev_${'5'.repeat(32)}`,
                proposal_id: proposalId,
                proposal_hash: 'b'.repeat(64),
                reviewer_id: 'user-1',
                reviewer_role: 'researcher',
                decision: 'accept_for_compilation',
                notes: 'Looks valid for compilation.',
                reviewed_at: '2026-12-01T12:05:00Z',
              },
            },
          ],
          total: 1,
        });
      }
      if (url.includes('/api/research/candidates?limit=50&offset=0')) {
        if (candidateStatus === 503) {
          return new Response('{}', { status: 503 });
        }
        return Response.json({
          items: Array.from({ length: 50 }, (_, idx) => makeCandidateItem(otherCandidateId, idx)),
          total: 51,
        });
      }
      if (url.includes('/api/research/candidates?limit=50&offset=50')) {
        return Response.json({
          items: [makeCandidateItem(parentCandidateId, 50)],
          total: 51,
        });
      }
      if (url.endsWith('/api/research/candidates/compile') && init?.method === 'POST') {
        return Response.json(
          {
            candidate: {
              candidate_id: childCandidateId,
              problem_spec_id: specId,
              mapping_id: 'map_reviewed_1',
              operator: 'lower_mixture_to_concatenation',
              semantics_class: 'preserving',
              parents: [{ entity_id: parentCandidateId }],
              obligations: [],
            },
            activity: {
              activity_id: `act_${'e'.repeat(32)}`,
              created_at: '2026-12-01T12:10:00Z',
              source_proposal_id: proposalId,
            },
          },
          { status: 201 },
        );
      }
      if (url.endsWith('/verify') && init?.method === 'POST') {
        return Response.json({
          check_id: `chk_${'6'.repeat(32)}`,
          candidate_id: childCandidateId,
          checker_version: 'candidate-static.v3',
          claim: 'Structure check.',
          scope: 'candidate_structure',
          assumptions: [],
          input_hashes: ['c'.repeat(64)],
          outcome: 'unknown',
          vector: { parse: 'supported', type: 'unknown', domain: 'unresolved' },
        });
      }
      if (url.endsWith('/admission') && init?.method === 'POST') {
        return Response.json({
          decision: {
            decision_id: `pol_${'7'.repeat(32)}`,
            allowed: false,
            outcome: 'denied',
            rule_id: 'rule_1',
            reasons: ['domain_gate_not_passed'],
            input_result_ids: [],
          },
        });
      }
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }),
  );

  await act(async () => {
    render(
      <ResearchMovePanel
        mappings={[compatibleMapping]}
        mappingsState="loaded"
        mappingsPartial={false}
        surface="proposals"
      />,
    );
  });

  const compileProposalBtn = await screen.findByRole('button', { name: 'Compile this stored proposal' });
  await act(async () => {
    fireEvent.click(compileProposalBtn);
  });

  expect(
    await screen.findByText('Saved candidate history is unavailable to resolve the mixture parent; retry before compiling.'),
  ).toBeTruthy();
  expect(screen.queryByText(/no current matching ProblemSpec or reviewed mapping/i)).toBeNull();
  expect(fetchCalls.some((call) => call.includes('POST /api/research/candidates/compile'))).toBe(false);

  // Recovery: paginate past page 0 (offset=0 -> offset=50) to find mixture parent and compile
  candidateStatus = 200;
  await act(async () => {
    fireEvent.click(compileProposalBtn);
  });

  const resultRegion = await screen.findByRole('region', { name: 'Candidate result' });
  expect(resultRegion.textContent).toContain(childCandidateId);
  expect(fetchCalls.some((call) => call.includes('/api/research/candidates?limit=50&offset=50'))).toBe(true);
  expect(fetchCalls.some((call) => call.includes('POST /api/research/candidates/compile'))).toBe(true);
});
