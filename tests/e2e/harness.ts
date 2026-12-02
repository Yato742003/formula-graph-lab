import { vi } from 'vitest';
import { configure } from '@testing-library/react';
import type {
  DeadLetterJob,
  DeadLetterReconcileResult,
  HttpTelemetrySnapshot,
} from '@/components/ops-dashboard';
import type {
  EvidenceGraphSnapshotResponse,
  EvidenceSearchResponse,
  WorkspaceImportResponse,
} from '@/lib/import-types';
import type { QuickVerifyVerdict } from '@/lib/report-export';

export interface CapturedDownload {
  filename: string;
  mimeType: string;
  text: string;
}

export interface RecordedFetchCall {
  url: string;
  pathname: string;
  search: string;
  method: string;
  headers: Record<string, string>;
  bodyText: string | null;
}

export type FetchRouteHandler = (
  call: RecordedFetchCall,
) => Response | Promise<Response>;

interface BrowserEnvState {
  originalLocalStorage: PropertyDescriptor | undefined;
  originalSessionStorage: PropertyDescriptor | undefined;
  originalCreateObjectURL: PropertyDescriptor | undefined;
  originalRevokeObjectURL: PropertyDescriptor | undefined;
  originalMatchMedia: PropertyDescriptor | undefined;
  originalAnchorClickDescriptor: PropertyDescriptor | undefined;
  blobRegistry: Map<string, Blob>;
  downloads: CapturedDownload[];
  downloadPromises: Promise<void>[];
  revokedUrls: string[];
}

let activeEnvState: BrowserEnvState | null = null;
let originalFetchDescriptor: PropertyDescriptor | undefined = undefined;
let fetchPatched = false;

function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear() {
      store.clear();
    },
    getItem(key: string) {
      return store.get(key) ?? null;
    },
    key(index: number) {
      return [...store.keys()][index] ?? null;
    },
    removeItem(key: string) {
      store.delete(key);
    },
    setItem(key: string, value: string) {
      store.set(key, String(value));
    },
  };
}

function readBlobText(blob: Blob): Promise<string> {
  if (typeof blob.text === 'function') {
    return blob.text();
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
    reader.onerror = () => reject(reader.error ?? new Error('Failed to read Blob text'));
    reader.readAsText(blob);
  });
}

export function installBrowserTestEnv(initialPath = '/graph'): void {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    throw new Error('installBrowserTestEnv requires a jsdom environment.');
  }

  // These multi-panel jsdom flows share CPU with the full regression suite.
  // This only bounds fixture waits; it does not change any product deadline.
  configure({ asyncUtilTimeout: 3000 });

  const blobRegistry = new Map<string, Blob>();
  const downloads: CapturedDownload[] = [];
  const downloadPromises: Promise<void>[] = [];
  const revokedUrls: string[] = [];

  const originalLocalStorage = Object.getOwnPropertyDescriptor(window, 'localStorage');
  const originalSessionStorage = Object.getOwnPropertyDescriptor(window, 'sessionStorage');
  const originalCreateObjectURL = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
  const originalRevokeObjectURL = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');
  const originalMatchMedia = Object.getOwnPropertyDescriptor(globalThis, 'matchMedia');
  const originalAnchorClickDescriptor = Object.getOwnPropertyDescriptor(
    HTMLAnchorElement.prototype,
    'click',
  );

  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: createMemoryStorage(),
  });
  Object.defineProperty(window, 'sessionStorage', {
    configurable: true,
    value: createMemoryStorage(),
  });

  let blobSeq = 0;
  Object.defineProperty(URL, 'createObjectURL', {
    configurable: true,
    value: vi.fn((blob: Blob) => {
      blobSeq += 1;
      const objectUrl = `blob:fgl-e2e-${blobSeq}`;
      blobRegistry.set(objectUrl, blob);
      return objectUrl;
    }),
  });
  Object.defineProperty(URL, 'revokeObjectURL', {
    configurable: true,
    value: vi.fn((url: string) => {
      revokedUrls.push(url);
    }),
  });

  HTMLAnchorElement.prototype.click = function clickSpy(this: HTMLAnchorElement) {
    const href = this.getAttribute('href') ?? this.href;
    const blob = blobRegistry.get(href);
    if (blob) {
      const filename = this.download || 'download';
      const mimeType = blob.type || 'application/octet-stream';
      const entryIndex = downloads.length;
      downloads.push({ filename, mimeType, text: '' });
      downloadPromises.push(
        readBlobText(blob).then((text) => {
          downloads[entryIndex] = { filename, mimeType, text };
        }),
      );
    }
  };

  activeEnvState = {
    originalLocalStorage,
    originalSessionStorage,
    originalCreateObjectURL,
    originalRevokeObjectURL,
    originalMatchMedia,
    originalAnchorClickDescriptor,
    blobRegistry,
    downloads,
    downloadPromises,
    revokedUrls,
  };

  resetWorkspaceUrl(initialPath);
}

export function resetWorkspaceUrl(path = '/graph'): void {
  if (typeof window === 'undefined') return;
  window.history.replaceState({}, '', path);
}

export function setViewportMatchMedia(widthPx: number, coarsePointer = false): void {
  Object.defineProperty(globalThis, 'matchMedia', {
    configurable: true,
    value: vi.fn((query: string) => {
      let matches = false;
      const maxWidthMatch = query.match(/max-width:\s*(\d+)px/);
      if (maxWidthMatch) {
        matches = widthPx <= Number(maxWidthMatch[1]);
      } else if (query.includes('pointer: coarse')) {
        matches = coarsePointer;
      }
      return {
        matches,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      };
    }),
  });
}

export async function getCapturedDownloads(): Promise<CapturedDownload[]> {
  if (!activeEnvState) return [];
  await Promise.all(activeEnvState.downloadPromises);
  return [...activeEnvState.downloads];
}

export function getRevokedObjectUrls(): string[] {
  return activeEnvState ? [...activeEnvState.revokedUrls] : [];
}

export function resetBrowserTestEnv(): void {
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.clear();
      window.sessionStorage.clear();
    } catch {
      // Ignore storage errors during teardown.
    }
    window.history.replaceState({}, '', '/');
  }

  if (activeEnvState) {
    if (activeEnvState.originalLocalStorage) {
      Object.defineProperty(window, 'localStorage', activeEnvState.originalLocalStorage);
    }
    if (activeEnvState.originalSessionStorage) {
      Object.defineProperty(window, 'sessionStorage', activeEnvState.originalSessionStorage);
    }
    if (activeEnvState.originalCreateObjectURL) {
      Object.defineProperty(URL, 'createObjectURL', activeEnvState.originalCreateObjectURL);
    } else {
      Reflect.deleteProperty(URL, 'createObjectURL');
    }
    if (activeEnvState.originalRevokeObjectURL) {
      Object.defineProperty(URL, 'revokeObjectURL', activeEnvState.originalRevokeObjectURL);
    } else {
      Reflect.deleteProperty(URL, 'revokeObjectURL');
    }
    if (activeEnvState.originalMatchMedia) {
      Object.defineProperty(globalThis, 'matchMedia', activeEnvState.originalMatchMedia);
    }
    if (activeEnvState.originalAnchorClickDescriptor) {
      Object.defineProperty(
        HTMLAnchorElement.prototype,
        'click',
        activeEnvState.originalAnchorClickDescriptor,
      );
    }
    activeEnvState = null;
  }

  if (fetchPatched) {
    if (originalFetchDescriptor) {
      Object.defineProperty(globalThis, 'fetch', originalFetchDescriptor);
    } else {
      Reflect.deleteProperty(globalThis, 'fetch');
    }
    originalFetchDescriptor = undefined;
    fetchPatched = false;
  }

  vi.restoreAllMocks();
}

export function extractRequestUrl(input: RequestInfo | URL): string {
  if (typeof input === 'string') return input;
  if (input instanceof URL) return input.href;
  return input.url;
}

function normalizeHeaders(headersInit?: HeadersInit): Record<string, string> {
  const result: Record<string, string> = {};
  if (!headersInit) return result;
  const h = new Headers(headersInit);
  h.forEach((value, key) => {
    result[key.toLowerCase()] = value;
  });
  return result;
}

export function installFetchRouter(routes: FetchRouteHandler): {
  calls: RecordedFetchCall[];
} {
  const calls: RecordedFetchCall[] = [];
  const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const rawUrl = extractRequestUrl(input);
    const parsed = new URL(rawUrl, 'http://localhost');
    const method = (init?.method ?? (input instanceof Request ? input.method : 'GET')).toUpperCase();
    const headers = normalizeHeaders(init?.headers ?? (input instanceof Request ? input.headers : undefined));
    let bodyText: string | null = null;
    if (typeof init?.body === 'string') {
      bodyText = init.body;
    } else if (init?.body instanceof URLSearchParams) {
      bodyText = init.body.toString();
    } else if (init?.body != null) {
      bodyText = '[non-text-body]';
    }
    const call: RecordedFetchCall = {
      url: rawUrl,
      pathname: parsed.pathname,
      search: parsed.search,
      method,
      headers,
      bodyText,
    };
    calls.push(call);
    return routes(call);
  });

  if (!fetchPatched) {
    originalFetchDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'fetch');
    fetchPatched = true;
  }
  Object.defineProperty(globalThis, 'fetch', {
    configurable: true,
    writable: true,
    value: fetchMock,
  });
  return { calls };
}

// --- Canonical E2E Fixtures ---

export const HEX_A = 'a'.repeat(64);
export const HEX_B = 'b'.repeat(64);
export const HEX_C = 'c'.repeat(64);
export const HEX_D = 'd'.repeat(64);
export const HEX_E = 'e'.repeat(64);
export const HEX_F = 'f'.repeat(64);

export const PAPER_SHA256 = '1a2b3c4d5e6f'.repeat(5) + '1a2b';
export const TEX_SHA256 = '9f8e7d6c5b4a'.repeat(5) + '9f8e';
export const TEX_PAPER_ID = `tex_${TEX_SHA256.slice(0, 12)}`;

export const CANDIDATE_ID_1 = `cand_${'1'.repeat(32)}`;
export const CANDIDATE_ID_2 = `cand_${'2'.repeat(32)}`;
export const ACTIVITY_ID_1 = `act_${'a'.repeat(32)}`;
export const CHECK_ID_1 = `chk_${'b'.repeat(32)}`;
export const POLICY_ID_1 = `pol_${'c'.repeat(32)}`;
export const EXP_ID_1 = `exp_${'d'.repeat(32)}`;
export const BIND_ID_1 = `bind_${'e'.repeat(32)}`;
export const NUM_ID_1 = `num_${'f'.repeat(32)}`;
export const SPEC_ID_1 = `spec_${'0'.repeat(32)}`;
export const CMP_ID_1 = `cmp_${'1'.repeat(32)}`;
export const EVO_ID_1 = `evo_${'2'.repeat(32)}`;
export const EVAL_ID_1 = `eval_${'3'.repeat(32)}`;

export const ARXIV_IMPORT_RESPONSE_FIXTURE: WorkspaceImportResponse = {
  job_id: 'job_import_1706',
  paper: {
    source_kind: 'arxiv_html',
    paper_id: '1706.03762',
    version: 7,
    title: 'Attention Is All You Need',
    authors: ['Ashish Vaswani', 'Noam Shazeer'],
    version_published_at: '2023-08-02T00:00:00Z',
    metadata_warnings: [],
    source_url: 'https://arxiv.org/html/1706.03762v7',
    source_sha256: PAPER_SHA256,
    sections: [
      {
        section_id: 'sec-3',
        anchor: 'S3',
        anchor_is_source: true,
        title: 'Model Architecture',
        order: 3,
        parent_section_id: null,
        text: 'Scaled Dot-Product Attention computes attention weights over queries, keys, and values.',
        equation_ids: ['eq-att-1'],
      },
    ],
    equations: [
      {
        equation_id: 'eq-att-1',
        anchor: 'S3.E1',
        anchor_is_source: true,
        latex: '\\mathrm{Attention}(Q, K, V) = \\mathrm{softmax}\\left(\\frac{Q K^\\top}{\\sqrt{d_k}}\\right) V',
        source_fragments: ['math-1'],
        warnings: [],
        equation_number: '1',
        section: 'Model Architecture',
        section_id: 'sec-3',
        preceding_text: 'We compute the matrix of outputs as:',
        following_text: 'where d_k is the dimension of queries and keys.',
        extraction_method: 'tex_annotation',
        confidence: 0.96,
      },
    ],
  },
  receipt: {
    import_uuid: 'imp_1706_v7',
    node_count: 3,
    edge_count: 2,
    episode_count: 1,
    replayed: false,
  },
};

export const GRAPH_SNAPSHOT_FIXTURE: EvidenceGraphSnapshotResponse = {
  paper: {
    paper_id: '1706.03762',
    version: 7,
    title: 'Attention Is All You Need',
    source_url: 'https://arxiv.org/html/1706.03762v7',
    source_sha256: PAPER_SHA256,
    updated_at: 1_764_000_000_000,
  },
  nodes: [
    {
      uuid: 'pv-1706',
      kind: 'PaperVersion',
      logical_id: '1706.03762v7',
      paper_id: '1706.03762',
      version: 7,
      valid_at: '2023-08-02T00:00:00Z',
      verification_status: 'reported',
      episode_uuids: ['ep-1'],
      payload: {
        title: 'Attention Is All You Need',
        anchor: 'S3',
        anchor_is_source: true,
      },
    },
    {
      uuid: 'sec-3-node',
      kind: 'Section',
      logical_id: 'sec-3',
      paper_id: '1706.03762',
      version: 7,
      valid_at: '2023-08-02T00:00:00Z',
      verification_status: 'reported',
      episode_uuids: ['ep-1'],
      payload: {
        title: 'Model Architecture',
        anchor: 'S3',
        anchor_is_source: true,
      },
    },
    {
      uuid: 'eq-att-1',
      kind: 'Equation',
      logical_id: 'S3.E1',
      paper_id: '1706.03762',
      version: 7,
      valid_at: '2023-08-02T00:00:00Z',
      verification_status: 'reported',
      episode_uuids: ['ep-1'],
      payload: {
        section_id: 'sec-3-node',
        section: 'Model Architecture',
        label: 'Equation 1',
        equation_number: '1',
        latex: '\\mathrm{Attention}(Q, K, V) = \\mathrm{softmax}\\left(\\frac{Q K^\\top}{\\sqrt{d_k}}\\right) V',
        anchor: 'S3.E1',
        anchor_is_source: true,
        extraction_method: 'tex_annotation',
        confidence: 0.96,
        preceding_text: 'We compute the matrix of outputs as:',
        following_text: 'where d_k is the dimension of queries and keys.',
        formula_analysis: {
          status: 'inferred',
          canonical_hash: HEX_C,
          requires_review: false,
          domain_assessment: {
            status: 'conditional',
            obligations: [{ name: 'd_k > 0', status: 'unresolved' }],
          },
          contracts: [
            {
              name: 'Q',
              category: 'matrix',
              shape: 'n, d',
              inference_confidence: 0.88,
              review_required: true,
            },
            {
              name: 'K',
              category: 'matrix',
              shape: 'n, d',
              inference_confidence: 0.88,
              review_required: true,
            },
            {
              name: 'V',
              category: 'matrix',
              shape: 'n, d',
              inference_confidence: 0.86,
              review_required: true,
            },
            {
              name: 'd_k',
              category: 'scalar',
              shape: '[]',
              inference_confidence: 0.91,
              review_required: false,
            },
          ],
        },
      },
    },
  ],
  edges: [
    {
      uuid: 'edge-1',
      source_uuid: 'pv-1706',
      target_uuid: 'sec-3-node',
      relation: 'contains',
      source_anchor: 'S3',
      episode_uuids: ['ep-1'],
      valid_at: '2023-08-02T00:00:00Z',
    },
    {
      uuid: 'edge-2',
      source_uuid: 'sec-3-node',
      target_uuid: 'eq-att-1',
      relation: 'contains',
      source_anchor: 'S3.E1',
      episode_uuids: ['ep-1'],
      valid_at: '2023-08-02T00:00:00Z',
    },
  ],
  truncated: false,
};

export const TEX_IMPORT_RESPONSE_FIXTURE: WorkspaceImportResponse = {
  job_id: 'job_import_tex_1',
  paper: {
    source_kind: 'local_tex',
    paper_id: TEX_PAPER_ID,
    version: 1,
    title: 'Sqrt_Identities 100% $Cost & #1 {Draft}',
    authors: [],
    version_published_at: null,
    metadata_warnings: [],
    source_url: `urn:fgl:local-tex:${TEX_SHA256}`,
    source_sha256: TEX_SHA256,
    sections: [
      {
        section_id: 'sec-tex-1',
        anchor: 'L1-L8',
        anchor_is_source: true,
        title: 'Local Derivation',
        order: 1,
        parent_section_id: null,
        text: 'Local TeX derivation note',
        equation_ids: ['eq-tex-1'],
      },
    ],
    equations: [
      {
        equation_id: 'eq-tex-1',
        anchor: 'L4-L6',
        anchor_is_source: true,
        latex: '\\sqrt{x^2} = x',
        source_fragments: ['L4-L6'],
        warnings: [],
        equation_number: '1',
        section: 'Local Derivation',
        section_id: 'sec-tex-1',
        preceding_text: 'Assume x is positive.',
        following_text: null,
        extraction_method: 'tex_annotation',
        confidence: 0.99,
      },
    ],
  },
  receipt: {
    import_uuid: 'imp_tex_1',
    node_count: 2,
    edge_count: 1,
    episode_count: 1,
    replayed: false,
  },
};

export const TEX_GRAPH_SNAPSHOT_FIXTURE: EvidenceGraphSnapshotResponse = {
  paper: {
    paper_id: TEX_PAPER_ID,
    version: 1,
    title: 'Sqrt_Identities 100% $Cost & #1 {Draft}',
    source_url: `urn:fgl:local-tex:${TEX_SHA256}`,
    source_sha256: TEX_SHA256,
    updated_at: 1_764_000_100_000,
  },
  nodes: [
    {
      uuid: 'sec-tex-1',
      kind: 'Section',
      logical_id: 'sec-tex-1',
      paper_id: TEX_PAPER_ID,
      version: 1,
      valid_at: null,
      verification_status: 'reported',
      episode_uuids: ['ep-tex-1'],
      payload: {
        title: 'Local Derivation',
        anchor: 'L1-L8',
        anchor_is_source: true,
      },
    },
    {
      uuid: 'eq-tex-1',
      kind: 'Equation',
      logical_id: 'L4-L6',
      paper_id: TEX_PAPER_ID,
      version: 1,
      valid_at: null,
      verification_status: 'reported',
      episode_uuids: ['ep-tex-1'],
      payload: {
        section_id: 'sec-tex-1',
        section: 'Local Derivation',
        label: 'Equation 1',
        equation_number: '1',
        latex: '\\sqrt{x^2} = x',
        anchor: 'L4-L6',
        anchor_is_source: true,
        extraction_method: 'tex_annotation',
        confidence: 0.99,
        formula_analysis: {
          status: 'inferred',
          canonical_hash: HEX_D,
          requires_review: true,
          domain_assessment: {
            status: 'unresolved',
            obligations: [{ name: 'x > 0', status: 'unresolved' }],
          },
          contracts: [
            {
              name: 'x',
              category: 'scalar',
              shape: '[]',
              inference_confidence: 0.72,
              review_required: true,
            },
          ],
        },
      },
    },
  ],
  edges: [
    {
      uuid: 'edge-tex-1',
      source_uuid: 'sec-tex-1',
      target_uuid: 'eq-tex-1',
      relation: 'contains',
      source_anchor: 'L4-L6',
      episode_uuids: ['ep-tex-1'],
      valid_at: null,
    },
  ],
  truncated: false,
};

export const CONTRACT_ITEMS_DRAFT_FIXTURE = [
  {
    symbol: 'Q',
    inferred: {
      name: 'Q',
      category: 'matrix',
      domain: 'real',
      shape: ['n', 'd'],
      constraints: [],
      inference_confidence: 0.88,
    },
    latest_review: null,
    context_hint: {
      symbol: 'Q',
      category: 'matrix',
      domain: 'real',
      shape: ['n', 'd'],
      constraints: [],
      evidence_span: 'query matrix Q in Sec 3.2',
      confidence: 0.92,
    },
    w3c_intent: 'query-matrix',
  },
  {
    symbol: 'K',
    inferred: {
      name: 'K',
      category: 'matrix',
      domain: 'real',
      shape: ['n', 'd'],
      constraints: [],
      inference_confidence: 0.88,
    },
    latest_review: null,
    context_hint: null,
    w3c_intent: null,
  },
  {
    symbol: 'V',
    inferred: {
      name: 'V',
      category: 'matrix',
      domain: 'real',
      shape: ['n', 'd'],
      constraints: [],
      inference_confidence: 0.86,
    },
    latest_review: null,
    context_hint: null,
    w3c_intent: null,
  },
  {
    symbol: 'd_k',
    inferred: {
      name: 'd_k',
      category: 'scalar',
      domain: 'positive',
      shape: [],
      constraints: ['d_k > 0'],
      inference_confidence: 0.91,
    },
    latest_review: null,
    context_hint: null,
    w3c_intent: null,
  },
];

export const CONTRACT_ITEMS_REVIEWED_FIXTURE = CONTRACT_ITEMS_DRAFT_FIXTURE.map((item) => ({
  ...item,
  latest_review: {
    decision: 'accepted',
    reviewed_contract: {
      name: item.symbol,
      category: item.symbol === 'd_k' ? 'scalar' : 'matrix',
      domain: item.symbol === 'd_k' ? 'positive' : 'real',
      shape: item.symbol === 'd_k' ? [] : ['n', 'd'],
      constraints: item.inferred.constraints,
    },
  },
}));

export const SYMBOLIC_CHAIN_VERDICT_FIXTURE: QuickVerifyVerdict = {
  outcome: 'supported',
  scope: 'ad_hoc_check_not_frozen_campaign',
  epistemic_track: 'human_certified',
  persisted: true,
  duration_ms: 42,
  contract_review_hash: HEX_E,
  request_hash: HEX_F,
  job_id: 'job_sym_1',
  replayed: false,
  source_formula: 'x + (a + b) - b',
  domain_status: 'discharged',
  applied_assumptions: ['d_k > 0 (positive scalar)'],
  domain_obligations: [
    {
      obligation_id: 'ob-1',
      predicate: 'positive',
      expression: 'd_k',
      location: 'denom.sqrt',
      status: 'discharged',
      discharged_by: ['human_review_d_k'],
    },
  ],
  steps: [
    {
      step_index: 1,
      from_formula: 'x + (a + b) - b',
      to_formula: 'x + a + (b - b)',
      outcome: 'supported',
      domain_status: 'discharged',
      duration_ms: 18,
    },
    {
      step_index: 2,
      from_formula: 'x + a + (b - b)',
      to_formula: 'x + a',
      outcome: 'supported',
      domain_status: 'discharged',
      duration_ms: 24,
    },
  ],
  lean_export: {
    status: 'audited_draft',
    theorem_name: 'fgl_draft_chain_1',
    lean_code: 'theorem fgl_draft_chain_1 (x a b : Real) : x + (a + b) - b = x + a := by sorry',
    audit: {
      declaration_fidelity: 'PASS',
      draft_allowlist: 'PASS',
      proof_status: 'FROZEN_UNPROVED',
      kernel_checked: false,
      sorry_count: 1,
      binder_table: [
        { name: 'x', type_expr: 'Real', bin: 'SOURCE', citation: 'S3.E1' },
        { name: 'a', type_expr: 'Real', bin: 'SOURCE', citation: 'S3.E1' },
        { name: 'b', type_expr: 'Real', bin: 'TYPING', citation: 'S3.E1' },
        { name: 'd_k', type_expr: 'PosReal', bin: 'RULED', citation: 'BatchReview' },
        { name: 'h_dk', type_expr: 'd_k > 0', bin: 'STANDING', citation: 'BatchReview' },
        { name: 'eps', type_expr: 'Real', bin: 'EXCESS', citation: 'unused' },
      ],
      bin_counts: { SOURCE: 2, TYPING: 1, RULED: 1, STANDING: 1, EXCESS: 1 },
      failure_reasons: [],
    },
  },
};

export const AUTO_INFERRED_VERDICT_FIXTURE: QuickVerifyVerdict = {
  outcome: 'supported',
  scope: 'ad_hoc_check_not_frozen_campaign',
  epistemic_track: 'auto_inferred_exploratory',
  persisted: false,
  duration_ms: 19,
  domain_status: 'conditional',
  inferred_assumptions: [
    {
      symbol: 'x',
      category: 'scalar',
      domain: 'positive',
      shape: [],
      constraints: ['x > 0'],
      source: 'lacast_context',
      evidence_span: 'Assume x is positive.',
    },
  ],
  domain_obligations: [
    {
      obligation_id: 'ob-auto-1',
      predicate: 'positive',
      expression: 'x',
      location: 'sqrt.arg',
      status: 'conditional',
      conditions: ['x > 0 (unreviewed context inference)'],
    },
  ],
};

export const SEARCH_RESPONSE_FIXTURE: EvidenceSearchResponse = {
  hits: [
    {
      uuid: 'eq-att-1',
      kind: 'Equation',
      logical_id: 'S3.E1',
      paper_id: '1706.03762',
      version: 7,
      valid_at: '2023-08-02T00:00:00Z',
      verification_status: 'reported',
      payload: {
        section_id: 'sec-3-node',
        section: 'Model Architecture',
        title: 'Scaled Dot-Product Attention',
        label: 'Scaled Dot-Product Attention',
        latex: '\\mathrm{Attention}(Q, K, V) = \\mathrm{softmax}\\left(\\frac{Q K^\\top}{\\sqrt{d_k}}\\right) V',
        anchor: 'S3.E1',
        anchor_is_source: true,
        formula_analysis: {
          status: 'inferred',
          canonical_hash: HEX_C,
          requires_review: false,
          domain_assessment: { status: 'conditional', obligations: [] },
          contracts: [],
        },
      },
      episode_uuids: ['ep-1'],
      score: 0.94,
      match_sources: ['lexical', 'graph'],
      score_components: {
        lexical_rank: 1,
        semantic_rank: null,
        graph_rank: 1,
        graph_distance: 0,
      },
    },
  ],
  next_cursor: null,
  semantic_available: false,
};

export const COMPAT_MAPPINGS_RAW_FIXTURE = {
  items: [
    {
      mapping: {
        mapping_id: 'map_compat_1',
        producer_port: {
          equation_id: 'eq-att-1',
          scoped_symbol_id: 'sym_phi_exp',
          symbol_name: 'phi_exp',
          domain: 'positive_real',
          shape: ['B', 'H', 'N', 16],
        },
        consumer_port: {
          equation_id: 'eq-att-2',
          scoped_symbol_id: 'sym_phi_elu',
          symbol_name: 'phi_elu',
          domain: 'positive_real',
          shape: ['B', 'H', 'N', 16],
        },
        explicit_binding_reviewed: true,
      },
      assessment: {
        mapping_id: 'map_compat_1',
        status: 'compatible',
        freshness: 'current',
        policy_version: 'compat-policy.v1',
        reasons: ['shape_match', 'positive_kernel_domain'],
        unresolved_requirements: [],
      },
    },
  ],
  total: 1,
};

export const PROBLEM_SPEC_FIXTURE = {
  spec_id: SPEC_ID_1,
  campaign_id: CMP_ID_1,
  version: 1,
  content_hash: HEX_A,
  parent_spec_id: null,
  definition: {
    task: 'Compare linear attention positive feature map mixtures on CPU synthetic protocol',
    method_family: 'linear_attention',
    dtype: 'float32',
    metrics: [{ name: 'regret', unit: 'nats', direction: 'minimize' }],
    quality_constraints: [{ metric: 'regret', relation: '<=', threshold: 0.05 }],
    baselines: [{ name: 'softmax_exact', version: '1.0', sha256: HEX_B, readiness: 'verified' }],
    dataset: {
      artifact_hash: HEX_B,
      version: '1.0',
      splits: [
        { role: 'search', split_hash: HEX_B },
        { role: 'validation', split_hash: HEX_C },
        { role: 'holdout', split_hash: HEX_D },
      ],
    },
    model: { status: 'not_applicable', reason: 'Synthetic operator benchmark' },
    tokenizer: { status: 'not_applicable', reason: 'Dense continuous features' },
    hardware: { target: 'CPU-x86_64' },
    backend: { name: 'numpy', version: '1.26.0' },
    evaluator: {
      name: 'fgl-linear-attention-eval',
      protocol_version: 'v1',
      implementation_hash: HEX_D,
      config_hash: HEX_E,
    },
    seeds: [42, 1337],
    budget: {
      max_candidates: 8,
      max_generations: 3,
      wall_time_ms: 30000,
      compute_budget: 5.0,
      compute_unit: 'CPU-seconds',
    },
    allowed_transforms: [
      { name: 'mix_positive_feature_maps', version: '1' },
      { name: 'lower_mixture_to_concatenation', version: '1' },
    ],
    stop_conditions: [{ metric: 'regret', relation: '<=', target_value: 0.002 }],
  },
};

export const CANDIDATE_HISTORY_RAW_FIXTURE = {
  items: [
    {
      candidate: {
        candidate_id: CANDIDATE_ID_1,
        problem_spec_id: SPEC_ID_1,
        mapping_id: 'map_compat_1',
        operator: 'lower_mixture_to_concatenation',
        semantics_class: 'preserving',
        obligations: [
          { name: 'positive_feature_map', status: 'discharged' },
          { name: 'nonzero_normalization_denominator', status: 'conditional' },
        ],
        parents: [{ entity_id: 'eq-att-1' }, { entity_id: 'eq-att-2' }],
      },
      activity: {
        activity_id: ACTIVITY_ID_1,
        created_at: '2026-12-01T12:00:00.000Z',
        source_proposal_id: null,
      },
      check: {
        check_id: CHECK_ID_1,
        candidate_id: CANDIDATE_ID_1,
        checker_version: 'candidate-static.v4',
        outcome: 'supported',
        scope: 'feature_kernel_identity',
        claim: 'Bilinear concatenation reproduces weighted positive kernel mixture.',
        vector: { parse: 'supported', type: 'well_typed', domain: 'conditional' },
        assumptions: ['phi_exp(x) >= 0', 'denominator != 0'],
        input_hashes: [HEX_A, HEX_B],
      },
      admission: {
        decision_id: POLICY_ID_1,
        allowed: true,
        outcome: 'conditional',
        rule_id: 'policy-num-v1',
        reasons: ['unresolved_obligation'],
        input_result_ids: [CHECK_ID_1],
      },
      numerical_fixture: {
        result_id: NUM_ID_1,
        result_hash: HEX_C,
        candidate_id: CANDIDATE_ID_1,
        problem_spec_id: SPEC_ID_1,
        seed: 42,
        dtype: 'float32',
        tolerance: 1e-5,
        suite_version: 'feature-kernel-fixture.v1',
        execution_image: `sha256:${HEX_D}`,
        created_at: '2026-12-01T12:01:00.000Z',
        outcome: 'passed_suite',
        checks: { positivity: true, linearity: true },
        fixture_scope: 'synthetic_feature_kernel_fixture',
        performance_claim: false,
        error_code: null,
      },
      research_case: {
        result: {
          schema_version: 'research-case-result.v3',
          result_id: EXP_ID_1,
          result_hash: HEX_E,
          candidate_id: CANDIDATE_ID_1,
          problem_spec_id: SPEC_ID_1,
          binding_id: BIND_ID_1,
          binding_hash: HEX_F,
          evaluation_role: 'search',
          protocol_reviewed: true,
          outcome: 'supported_on_protocol',
          claim_scope: 'synthetic_operator_only_no_product_claim',
          performance_claim: false,
          trials: [{ split: 'search' }, { split: 'search' }, { split: 'validation' }],
          holdout_mean: null,
          holdout_ci95_low: null,
          holdout_ci95_high: null,
        },
        binding: {
          candidate_id: CANDIDATE_ID_1,
          binding_id: BIND_ID_1,
          binding_hash: HEX_F,
        },
      },
    },
  ],
  total: 1,
};

export const REPLAY_REPORT_RAW_FIXTURE = {
  schema_version: 'compiler-replay-report.v1',
  status: 'partial',
  scope: 'compiler_replay_only',
  candidate_id: CANDIDATE_ID_1,
  activity_id: ACTIVITY_ID_1,
  report_hash: HEX_A,
  bundle_hash: HEX_B,
  operator: 'lower_mixture_to_concatenation',
  operator_version: '1',
  compatibility_mapping_id: 'map_compat_1',
  semantics_class: 'preserving',
  proposal_review_status: 'not_applicable',
  compiler_replay: 'reproduced',
  empirical_experiment: 'supported_on_protocol',
  source_refs: [
    {
      equation_id: 'eq-att-1',
      paper_id: '1706.03762',
      paper_version: 7,
      anchor: 'S3.E1',
      source_url: 'https://arxiv.org/html/1706.03762v7',
      anchor_is_source: true,
    },
  ],
  lineage_assertion_ids: ['lin-1'],
  checks: [
    {
      check_id: CHECK_ID_1,
      checker_version: 'candidate-static.v4',
      claim: 'Bilinear concatenation reproduces weighted positive kernel mixture.',
      scope: 'feature_kernel_identity',
      replay_status: 'replayed',
      outcome: 'supported',
      type_status: 'well_typed',
      domain_status: 'conditional',
      numerical_status: 'passed_suite',
      empirical_status: 'supported_on_protocol',
    },
  ],
  policy_decisions: [
    {
      decision_id: POLICY_ID_1,
      action: 'can_run_numerical',
      outcome: 'conditional',
      reasons: ['unresolved_obligation'],
      replay_status: 'replayed',
    },
  ],
  numerical_fixtures: [
    {
      result_id: NUM_ID_1,
      outcome: 'passed_suite',
      seed: 42,
      replay_status: 'replayed',
      scope: 'synthetic_feature_kernel_fixture',
      performance_claim: false,
    },
  ],
  research_cases: [
    {
      result_id: EXP_ID_1,
      binding_id: BIND_ID_1,
      outcome: 'supported_on_protocol',
      evaluation_role: 'search',
      holdout_mean: null,
      holdout_ci95_low: null,
      holdout_ci95_high: null,
      claim_scope: 'synthetic_operator_only_no_product_claim',
      performance_claim: false,
      replay_status: 'replayed',
    },
  ],
  limitations: [
    'Compiler replay reproduces recorded transformation inputs only.',
    'Synthetic CPU protocol is not an author-code or product-performance benchmark.',
    'Holdout split remains locked during search.',
  ],
};

export const REPLAY_BUNDLE_RAW_FIXTURE = {
  schema_version: 'compiler-replay-bundle.v1',
  bundle_hash: HEX_B,
  candidate: { candidate_id: CANDIDATE_ID_1 },
  activity: { activity_id: ACTIVITY_ID_1 },
  report: REPLAY_REPORT_RAW_FIXTURE,
};

export const EVOLUTION_CAMPAIGN_RAW_FIXTURE = {
  evolution_id: EVO_ID_1,
  spec: { spec_id: SPEC_ID_1 },
  status: 'finalists_frozen',
  search_stop_reason: 'generation_budget_exhausted',
  stop_reason: 'none',
  generation: 2,
  evaluations: [{ evaluation_id: EVAL_ID_1, candidate_id: CANDIDATE_ID_1 }],
  pareto_archive: [CANDIDATE_ID_1],
  finalist_ids: [CANDIDATE_ID_1],
  winner_ids: [],
};

export const EVOLUTION_REPORT_RAW_FIXTURE = {
  schema_version: 'evolution-report.v1',
  evolution_id: EVO_ID_1,
  problem_spec_id: SPEC_ID_1,
  problem_spec_hash: HEX_A,
  report_hash: HEX_C,
  status: 'finalists_frozen',
  search_stop_reason: 'generation_budget_exhausted',
  stop_reason: 'none',
  search_compute_cost: 2.4,
  confirmation_compute_cost: 0,
  compute_unit: 'CPU-seconds',
  pareto_archive: [CANDIDATE_ID_1],
  finalist_ids: [CANDIDATE_ID_1],
  winner_ids: [],
  compared_candidates: [
    {
      evaluation_id: EVAL_ID_1,
      candidate_id: CANDIDATE_ID_1,
      candidate_hash: HEX_D,
      operator: 'lower_mixture_to_concatenation',
      semantics_class: 'preserving',
      outcome: 'supported_on_protocol',
      failure_reason: null,
      data_role: 'search',
      metrics: [{ name: 'regret', value: 0.0042, unit: 'nats', direction: 'minimize' }],
    },
  ],
  confirmation_evaluations: [],
};

export const OPS_HTTP_TELEMETRY_FIXTURE: HttpTelemetrySnapshot = {
  scope: 'process_memory_window',
  window_seconds: 900,
  max_samples_per_workspace: 500,
  sample_count: 14,
  request_count: 14,
  success_count: 14,
  error_4xx_count: 0,
  error_5xx_count: 0,
  error_rate_pct: 0,
  error_free_rate_pct: 100,
  p50_ms: 18.2,
  p95_ms: 49.5,
  p99_ms: 72.0,
  max_ms: 81.4,
  routes: [
    {
      method: 'GET',
      route: '/api/graph',
      request_count: 8,
      error_count: 0,
      error_rate_pct: 0,
      p50_ms: 14.0,
      p95_ms: 35.0,
      p99_ms: 48.0,
      max_ms: 52.0,
    },
  ],
};

export const OPS_DEAD_LETTERS_FIXTURE: DeadLetterJob[] = [
  {
    job_id: 'job_dl_queued_1',
    operation: 'symbolic_quick_check',
    target_uuid: 'eq-att-1',
    prior_state: 'queued',
    failure_reason: 'worker_lease_expired_before_start',
    reconciliation_status: 'pending',
    reserved_ms: 2500,
    reservation_retained: true,
    retry_eligible: true,
    authorized_retry_key: null,
    reconciled_receipt_id: null,
    recovered_at: 1_764_000_000,
    reconciled_at: null,
    reconciled_by: null,
  },
  {
    job_id: 'job_dl_running_1',
    operation: 'import_arxiv_html',
    target_uuid: '1706.03762',
    prior_state: 'running',
    failure_reason: 'heartbeat_lost_mid_execution',
    reconciliation_status: 'pending',
    reserved_ms: 8000,
    reservation_retained: true,
    retry_eligible: false,
    authorized_retry_key: null,
    reconciled_receipt_id: null,
    recovered_at: 1_764_000_050,
    reconciled_at: null,
    reconciled_by: null,
  },
];

export const OPS_DASHBOARD_FIXTURE = {
  status: 'ok' as const,
  workspace_id: 'ws_e2e_tenant_1',
  actor_id: 'ada@sites.test',
  checked_at: '2026-12-01T14:00:00.000Z',
  subsystems: {
    import: {
      status: 'ok',
      allowed_hosts: ['arxiv.org', 'export.arxiv.org'],
      max_html_bytes: 5 * 1024 * 1024,
    },
    checker: {
      status: 'ok',
      ram_limit_mb: 256,
      timeout_ms: 10000,
      cpu_cores: 1,
      sandbox_available: true,
    },
    worker: {
      status: 'ok',
      active_queued: 1,
      active_running: 0,
      finished_jobs: 12,
      stuck_jobs: 0,
      metrics: {
        total: 15,
        active_queued: 1,
        active_running: 0,
        finished: 12,
        failed: 2,
        stuck: 0,
        dead_letter_pending: 2,
        dead_letter_quarantined: 0,
      },
    },
    quotas: {
      status: 'ok',
      max_request_bytes: 2 * 1024 * 1024,
      rate_limit_per_minute: 120,
    },
  },
  http_telemetry: OPS_HTTP_TELEMETRY_FIXTURE,
  dead_letters: OPS_DEAD_LETTERS_FIXTURE,
};

export function makeReconcileReceipt(
  job: DeadLetterJob,
  decision: 'quarantine' | 'authorize_retry' | 'reconcile_receipt',
): DeadLetterReconcileResult {
  const status =
    decision === 'quarantine'
      ? 'quarantined'
      : decision === 'authorize_retry'
        ? 'retry_authorized'
        : 'reconciled_receipt';
  return {
    reconciliation_id: `rec_${job.job_id}`,
    job_id: job.job_id,
    workspace_id: 'ws_e2e_tenant_1',
    operation: job.operation,
    target_uuid: job.target_uuid,
    prior_state: job.prior_state,
    decision,
    reconciliation_status: status,
    reserved_ms: job.reserved_ms,
    reservation_retained: true,
    receipt_found: decision === 'reconcile_receipt',
    reconciled_receipt_id: decision === 'reconcile_receipt' ? 'chk_reconciled_1' : null,
    authorized_retry_key: decision === 'authorize_retry' ? 'retry_key_queued_1' : null,
    reconciled_by: 'ada@sites.test',
    reconciled_at: '2026-12-01T14:05:00.000Z',
    replayed: false,
  };
}
