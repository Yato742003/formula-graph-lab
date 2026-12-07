import type {
  EvidenceGraphEdge,
  EvidenceGraphNode,
  EvidenceSearchHit,
} from '@/lib/import-types';
import type { FormulaNode, InspectorRecord } from './types';

export function authorsLabel(authors: string[]): string {
  if (authors.length === 0) return 'Authors unavailable';
  if (authors.length === 1) return authors[0];
  return `${authors[0]} et al.`;
}

export function shortEntityId(id: string): string {
  const trimmed = id.trim();
  if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(trimmed)) {
    return `${trimmed.slice(0, 8)}…${trimmed.slice(-4)}`;
  }
  if (trimmed.length > 26) {
    return `${trimmed.slice(0, 14)}…${trimmed.slice(-6)}`;
  }
  return trimmed;
}

export function payloadString(
  payload: Record<string, unknown>,
  fields: string[],
  fallback: string,
): string {
  for (const field of fields) {
    const value = payload[field];
    if (typeof value === 'string' && value.trim()) return value;
  }
  return fallback;
}

export function graphNodeLabel(node: EvidenceGraphNode): string {
  if (node.kind === 'Equation') {
    const number = node.payload.equation_number;
    if (typeof number === 'string' && number.trim())
      return `Equation ${number}`;
  }
  return payloadString(
    node.payload,
    ['title', 'section', 'statement', 'semantic_name', 'description'],
    `${node.kind} · ${node.logical_id}`,
  );
}

export function graphNodeExpression(node: EvidenceGraphNode): string {
  return payloadString(
    node.payload,
    ['latex', 'statement', 'notation', 'description', 'arxiv_id'],
    node.logical_id,
  );
}

export function graphNodeMeta(node: EvidenceGraphNode): string {
  const anchor = node.payload.anchor;
  if (typeof anchor === 'string' && anchor.trim()) return `#${anchor}`;
  return node.version ? `${node.paper_id}v${node.version}` : node.paper_id;
}

export function graphTone(kind: EvidenceGraphNode['kind']): FormulaNode['type'] {
  if (kind === 'Hypothesis') return 'hypothesis';
  if (kind === 'Concept') return 'concept';
  return 'evidence';
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function formulaAnalysisFromPayload(
  payload: Record<string, unknown>,
): InspectorRecord['formulaAnalysis'] {
  const analysis = payload.formula_analysis;
  if (!isRecord(analysis)) return null;
  const canonicalHash = analysis.canonical_hash;
  const status = analysis.status;
  if (typeof canonicalHash !== 'string' || typeof status !== 'string')
    return null;
  const contracts = Array.isArray(analysis.contracts)
    ? analysis.contracts.flatMap((value) => {
        if (!isRecord(value)) return [];
        const inferenceConfidence =
          typeof value.inference_confidence === 'number'
            ? value.inference_confidence
            : value.confidence;
        const reviewRequired =
          typeof value.review_required === 'boolean'
            ? value.review_required
            : value.confirmed === false;
        if (
          typeof value.name !== 'string' ||
          typeof value.category !== 'string' ||
          typeof inferenceConfidence !== 'number' ||
          typeof reviewRequired !== 'boolean'
        ) {
          return [];
        }
        const shape = Array.isArray(value.shape)
          ? value.shape.map(String).join(' × ') || 'scalar'
          : 'n/a';
        return [
          {
            name: value.name,
            category: value.category,
            shape,
            inferenceConfidence,
            reviewRequired,
          },
        ];
      })
    : [];
  const shapeErrors = Array.isArray(analysis.shape_errors)
    ? analysis.shape_errors.length
    : 0;
  const domainAssessment = isRecord(analysis.domain_assessment)
    ? analysis.domain_assessment
    : null;
  const domainObligations = Array.isArray(domainAssessment?.obligations)
    ? domainAssessment.obligations.filter(
        (value) =>
          isRecord(value) &&
          ['unresolved', 'contradictory', 'unsupported'].includes(
            String(value.status),
          ),
      ).length
    : Array.isArray(analysis.domain_errors)
      ? analysis.domain_errors.length
      : 0;
  return {
    status: status.replaceAll('_', ' '),
    canonicalHash,
    requiresReview:
      analysis.requires_review === true ||
      analysis.requires_confirmation === true,
    domainStatus:
      typeof domainAssessment?.status === 'string'
        ? domainAssessment.status.replaceAll('_', ' ')
        : domainObligations > 0
          ? 'unresolved'
          : 'not assessed',
    issueCount: shapeErrors + domainObligations,
    contracts,
  };
}

export function buildEvidenceInspector(
  node: EvidenceGraphNode | EvidenceSearchHit,
  sourceUrl: string,
  nodes: EvidenceGraphNode[],
  edges: EvidenceGraphEdge[],
): InspectorRecord {
  const anchor = payloadString(node.payload, ['anchor', 'source_anchor'], '');
  const section = payloadString(node.payload, ['section', 'title'], '—');
  const confidenceValue = node.payload.confidence;
  const confidence =
    typeof confidenceValue === 'number' && Number.isFinite(confidenceValue)
      ? Math.min(1, Math.max(0, confidenceValue))
      : null;
  const matchingEdges = edges.filter(
    (edge) => edge.source_uuid === node.uuid || edge.target_uuid === node.uuid,
  );
  const relation =
    'match_sources' in node
      ? node.match_sources.join(' + ')
      : (matchingEdges[0]?.relation.replaceAll('_', ' ') ?? 'source-bound');
  const pinnedSource =
    sourceUrl ||
    `https://arxiv.org/html/${node.paper_id}${node.version ? `v${node.version}` : ''}`;
  const anchorIsSource = node.payload.anchor_is_source === true;
  return {
    id: node.uuid,
    label: graphNodeLabel(node),
    expression: graphNodeExpression(node),
    tone: graphTone(node.kind),
    kind: node.kind,
    confidence,
    source: `${section}${anchor ? ` · #${anchor}` : ''}`,
    relation,
    paperLabel: `${node.paper_id}${node.version ? `v${node.version}` : ''}`,
    verificationStatus: node.verification_status.replaceAll('_', ' '),
    episodeCount: node.episode_uuids.length,
    anchor: anchor || '—',
    anchorIsSource,
    section,
    extractionMethod: payloadString(
      node.payload,
      ['extraction_method'],
      'exact evidence',
    ).replaceAll('_', ' '),
    sourceHref: `${pinnedSource}${anchorIsSource && anchor ? `#${encodeURIComponent(anchor)}` : ''}`,
    sourceText:
      [node.payload.preceding_text, node.payload.following_text]
        .filter(
          (value): value is string =>
            typeof value === 'string' && Boolean(value.trim()),
        )
        .join(' ') ||
      payloadString(
        node.payload,
        ['text', 'statement'],
        'Source text unavailable',
      ),
    validAt: node.valid_at ?? 'Unknown source time',
    episodeIds: node.episode_uuids,
    relations: matchingEdges.map((edge) => {
      const direction =
        edge.source_uuid === node.uuid ? 'outgoing' : 'incoming';
      const neighborId =
        direction === 'outgoing' ? edge.target_uuid : edge.source_uuid;
      const neighbor = nodes.find((candidate) => candidate.uuid === neighborId);
      return {
        id: edge.uuid,
        direction,
        relation: edge.relation.replaceAll('_', ' '),
        neighbor: neighbor ? graphNodeLabel(neighbor) : neighborId,
        episodeCount: edge.episode_uuids.length,
        validAt: edge.valid_at ?? 'Unknown relation time',
      };
    }),
    superseded: matchingEdges.some(
      (edge) =>
        edge.relation === 'supersedes' && edge.target_uuid === node.uuid,
    ),
    formulaAnalysis: formulaAnalysisFromPayload(node.payload),
  };
}

export function demoInspector(node: FormulaNode): InspectorRecord {
  return {
    id: node.id,
    label: node.label,
    expression: node.formula,
    tone: node.type,
    kind: node.type,
    confidence: null,
    source: node.source,
    relation: node.relation,
    paperLabel: '1706.03762v7',
    verificationStatus: 'curated demo',
    episodeCount: 1,
    anchor: 'S3.SS2',
    anchorIsSource: true,
    section: '3.2 Scaled Dot-Product Attention',
    extractionMethod: 'curated demo',
    sourceHref: 'https://arxiv.org/html/1706.03762v7',
    sourceText:
      'The attention output is a weighted sum of values, with weights derived from query–key compatibility.',
    validAt: 'Curated demonstration',
    episodeIds: ['demo-attention-episode'],
    relations: [],
    superseded: false,
    formulaAnalysis: null,
  };
}

export function importErrorMessage(code?: string): string {
  switch (code) {
    case 'AUTH_REQUIRED':
      return 'Your sign-in expired · reload to continue';
    case 'DATABASE_UNAVAILABLE':
      return 'Workspace storage is temporarily unavailable';
    case 'EXTRACTION_FAILED':
      return 'This paper could not be extracted safely';
    case 'GRAPH_API_NOT_CONFIGURED':
      return 'The graph service is not connected in this environment';
    case 'GRAPH_API_RESPONSE_TOO_LARGE':
      return 'The extracted paper exceeds the current import limit';
    case 'GRAPH_API_UNAVAILABLE':
      return 'The graph service is temporarily unavailable';
    default:
      return `Import stopped · ${code ?? 'unknown error'}`;
  }
}

export function searchErrorMessage(code?: string): string {
  switch (code) {
    case 'AUTH_REQUIRED':
      return 'Your sign-in expired · reload to continue';
    case 'DATABASE_UNAVAILABLE':
      return 'Workspace search is temporarily unavailable';
    case 'GRAPH_API_NOT_CONFIGURED':
      return 'The graph service is not connected in this environment';
    case 'GRAPH_API_RESPONSE_TOO_LARGE':
      return 'Search returned more evidence than this view can safely display';
    case 'GRAPH_API_UNAVAILABLE':
      return 'The graph service is temporarily unavailable';
    case 'SEARCH_REJECTED':
      return 'The search request was rejected by the evidence service';
    default:
      return `Search stopped · ${code ?? 'unknown error'}`;
  }
}

export function graphErrorMessage(code?: string): string {
  switch (code) {
    case 'AUTH_REQUIRED':
      return 'Your sign-in expired · reload to continue';
    case 'INVALID_PAPER_ID':
    case 'INVALID_PAPER_VERSION':
      return 'Invalid arXiv paper identifier or version';
    case 'PAPER_NOT_FOUND':
      return 'This paper has not been imported into your workspace yet';
    case 'DATABASE_UNAVAILABLE':
      return 'Saved graph metadata is temporarily unavailable';
    case 'GRAPH_API_NOT_CONFIGURED':
      return 'The graph service is not connected in this environment';
    case 'GRAPH_API_RESPONSE_TOO_LARGE':
      return 'The saved graph exceeds the current display limit';
    case 'GRAPH_API_INVALID_RESPONSE':
      return 'The graph service returned an invalid snapshot';
    case 'GRAPH_API_UNAVAILABLE':
    case 'GRAPH_LOAD_FAILED':
      return 'The saved graph is temporarily unavailable';
    default:
      return `Graph restore stopped · ${code ?? 'unknown error'}`;
  }
}

export function searchHitTitle(hit: EvidenceSearchHit): string {
  const title = hit.payload.title;
  if (typeof title === 'string' && title.trim()) return title;
  const section = hit.payload.section;
  if (typeof section === 'string' && section.trim()) return section;
  return `${hit.kind} · ${hit.logical_id}`;
}

export function searchHitExcerpt(hit: EvidenceSearchHit): string {
  for (const field of ['latex', 'statement', 'text', 'arxiv_id']) {
    const value = hit.payload[field];
    if (typeof value === 'string' && value.trim()) return value;
  }
  return `${hit.paper_id}${hit.version ? `v${hit.version}` : ''}`;
}
