import { GRAPH_API_ENUMS, type GraphApiSchemas } from '../generated/graph-api-types';
import type { GraphApiConfiguration } from './paper-import';
import { signedGraphHeaders } from './graph-service-auth';
import {
  assertDeclaredLengthWithinLimit,
  PayloadTooLargeError,
  readTextLimited,
} from './limited-stream';

const MAX_RESPONSE_BYTES = 64 * 1024;
const UUID =
  /^[a-f0-9]{8}-[a-f0-9]{4}-[1-5][a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/i;
const SYMBOL_CATEGORIES = new Set<ReviewedContractInput['category']>(
  GRAPH_API_ENUMS.ReviewedFormulaContract.category,
);
const SYMBOL_DOMAINS = new Set<ReviewedContractInput['domain']>(
  GRAPH_API_ENUMS.ReviewedFormulaContract.domain,
);
const NORMALIZATIONS = new Set<NonNullable<ReviewedContractInput['normalization']>>(
  GRAPH_API_ENUMS.ReviewedFormulaContract.normalization,
);
const MASKS = new Set<NonNullable<ReviewedContractInput['mask']>>(
  GRAPH_API_ENUMS.ReviewedFormulaContract.mask,
);
const RESOURCE_CLASSES = new Set<NonNullable<ReviewedContractInput['resource_class']>>(
  GRAPH_API_ENUMS.ReviewedFormulaContract.resource_class,
);
const OUTPUT_DOMAINS = new Set<NonNullable<ReviewedContractInput['feature_output_domain']>>(
  GRAPH_API_ENUMS.ReviewedFormulaContract.feature_output_domain,
);
const REVIEWER_ROLES = new Set<ContractReviewResult['reviewer_role']>(
  GRAPH_API_ENUMS.ContractReviewResponse.reviewer_role,
);
const REVIEW_DECISIONS = new Set<ContractReviewInput['decision']>(
  GRAPH_API_ENUMS.ContractReviewCreateRequest.decision,
);
const INPUT_FIELDS = new Set([
  'equation_uuid',
  'symbol_name',
  'decision',
  'reviewed_contract',
  'evidence',
]);
const CONTRACT_FIELDS = new Set([
  'name',
  'category',
  'shape',
  'feature_rank',
  'feature_output_domain',
  'domain',
  'constraints',
  'scope',
  'normalization',
  'mask',
  'causal',
  'resource_class',
]);

type GeneratedContract = GraphApiSchemas['ReviewedFormulaContract'];

export type ReviewedContractInput = Omit<
  GeneratedContract,
  'shape' | 'domain' | 'constraints' | 'scope'
> & {
  shape: Exclude<GeneratedContract['shape'], undefined>;
  domain: NonNullable<GeneratedContract['domain']>;
  constraints: NonNullable<GeneratedContract['constraints']>;
  scope?: string;
};

export type ContractReviewInput = Omit<
  GraphApiSchemas['ContractReviewCreateRequest'],
  'workspace_id' | 'reviewed_contract' | 'evidence'
> & {
  reviewed_contract: ReviewedContractInput | null;
  evidence: NonNullable<GraphApiSchemas['ContractReviewCreateRequest']['evidence']>;
};

export type ContractReviewResult = ContractReviewInput &
  Omit<
    GraphApiSchemas['ContractReviewResponse'],
    keyof ContractReviewInput | 'reviewed_contract' | 'evidence'
  >;

export type ContractReviewErrorCode =
  | 'GRAPH_API_INVALID_RESPONSE'
  | 'GRAPH_API_RESPONSE_TOO_LARGE'
  | 'GRAPH_API_UNAVAILABLE'
  | 'REVIEW_REJECTED';

export class ContractReviewWorkflowError extends Error {
  constructor(
    readonly code: ContractReviewErrorCode,
    readonly status: number,
  ) {
    super(code);
    this.name = 'ContractReviewWorkflowError';
  }
}

export function parseContractReviewInput(value: unknown): ContractReviewInput {
  const input = record(value);
  rejectUnknownFields(input, INPUT_FIELDS);
  const equationUuid = boundedString(input.equation_uuid, 200);
  if (!UUID.test(equationUuid)) throw new TypeError('Invalid equation UUID.');
  const symbolName = boundedString(input.symbol_name, 200);
  const rawDecision = input.decision;
  if (
    typeof rawDecision !== 'string' ||
    !REVIEW_DECISIONS.has(rawDecision as ContractReviewInput['decision'])
  ) {
    throw new TypeError('Invalid review decision.');
  }
  const decision = rawDecision as ContractReviewInput['decision'];
  const reviewedContract =
    input.reviewed_contract == null
      ? null
      : parseReviewedContract(input.reviewed_contract, symbolName);
  if (decision === 'accepted' && reviewedContract === null) {
    throw new TypeError('An accepted review requires contract values.');
  }
  return {
    equation_uuid: equationUuid,
    symbol_name: symbolName,
    decision,
    reviewed_contract: reviewedContract,
    evidence: boundedStringArray(input.evidence, 50, 500),
  };
}

export class HttpContractReviewClient {
  constructor(
    private readonly configuration: GraphApiConfiguration,
    private readonly fetchImplementation: typeof fetch = fetch,
  ) {}

  async append(
    input: ContractReviewInput,
    workspaceId: string,
    actorId: string,
    idempotencyKey: string,
  ): Promise<ContractReviewResult> {
    if (!actorId || actorId.length > 200 || !/^[\x20-\x7e]+$/.test(actorId)) {
      throw new TypeError('Invalid authenticated actor.');
    }
    if (
      idempotencyKey.length < 16 ||
      idempotencyKey.length > 200 ||
      !/^[\x20-\x7e]+$/.test(idempotencyKey)
    ) {
      throw new TypeError('Invalid idempotency key.');
    }
    let response: Response;
    try {
      const url = new URL('/v1/contract-reviews', this.configuration.baseUrl);
      const body = JSON.stringify({ ...input, workspace_id: workspaceId });
      response = await this.fetchImplementation(
        url,
        {
          method: 'POST',
          headers: await signedGraphHeaders(
            this.configuration,
            url,
            'POST',
            body,
            actorId,
            workspaceId,
            { 'idempotency-key': idempotencyKey },
          ),
          body,
          redirect: 'manual',
          signal: AbortSignal.timeout(20_000),
        },
      );
    } catch {
      throw new ContractReviewWorkflowError('GRAPH_API_UNAVAILABLE', 502);
    }
    if (!response.ok) {
      void response.body?.cancel();
      throw new ContractReviewWorkflowError(
        response.status >= 400 && response.status < 500
          ? 'REVIEW_REJECTED'
          : 'GRAPH_API_UNAVAILABLE',
        response.status >= 400 && response.status < 500 ? 422 : 502,
      );
    }
    try {
      assertDeclaredLengthWithinLimit(response.headers, MAX_RESPONSE_BYTES);
      const responseText = await readTextLimited(
        response.body,
        MAX_RESPONSE_BYTES,
      );
      return parseContractReviewResult(JSON.parse(responseText));
    } catch (error) {
      if (error instanceof PayloadTooLargeError) {
        throw new ContractReviewWorkflowError(
          'GRAPH_API_RESPONSE_TOO_LARGE',
          502,
        );
      }
      throw new ContractReviewWorkflowError('GRAPH_API_INVALID_RESPONSE', 502);
    }
  }
}

function parseReviewedContract(
  value: unknown,
  symbolName: string,
): ReviewedContractInput {
  const contract = record(value);
  rejectUnknownFields(contract, CONTRACT_FIELDS);
  const name = boundedString(contract.name, 200);
  if (name !== symbolName)
    throw new TypeError('Reviewed symbol does not match.');
  const rawCategory = boundedString(contract.category, 32);
  if (!SYMBOL_CATEGORIES.has(rawCategory as ReviewedContractInput['category']))
    throw new TypeError('Invalid category.');
  const category = rawCategory as ReviewedContractInput['category'];
  const rawDomain = boundedString(contract.domain, 32);
  if (!SYMBOL_DOMAINS.has(rawDomain as ReviewedContractInput['domain']))
    throw new TypeError('Invalid domain.');
  const domain = rawDomain as ReviewedContractInput['domain'];
  const rawShape = contract.shape;
  if (rawShape !== null && !Array.isArray(rawShape)) {
    throw new TypeError('Invalid shape.');
  }
  const shape =
    rawShape === null
      ? null
      : rawShape.map((dimension) => {
          if (
            (typeof dimension === 'number' &&
              Number.isInteger(dimension) &&
              dimension > 0) ||
            (typeof dimension === 'string' &&
              dimension.length > 0 &&
              dimension.length <= 100)
          ) {
            return dimension;
          }
          throw new TypeError('Invalid shape dimension.');
        });
  if (shape !== null && shape.length > 16)
    throw new TypeError('Shape is too large.');
  const featureRank = contract.feature_rank;
  if (
    featureRank !== undefined &&
    featureRank !== null &&
    (typeof featureRank !== 'number' ||
      !Number.isInteger(featureRank) ||
      featureRank < 1 ||
      featureRank > 100000 ||
      !['vector', 'function'].includes(category))
  ) {
    throw new TypeError('Feature rank must be a bounded positive integer on a feature-map contract.');
  }
  const rawOutputDomain = contract.feature_output_domain;
  if (category === 'function' && featureRank != null) {
    if (
      typeof rawOutputDomain !== 'string' ||
      !OUTPUT_DOMAINS.has(
        rawOutputDomain as NonNullable<ReviewedContractInput['feature_output_domain']>,
      ) ||
      domain !== 'real' ||
      shape?.length !== 1 ||
      typeof shape[0] !== 'number'
    ) {
      throw new TypeError('A feature-map function needs real input shape and positive output domain.');
    }
  } else if (rawOutputDomain != null) {
    throw new TypeError('Output domain requires a ranked function.');
  }
  const scope =
    contract.scope == null
      ? undefined
      : boundedString(contract.scope, 500);
  const normalization = parseOptionalEnum(
    contract.normalization,
    NORMALIZATIONS,
    'Invalid normalization.',
  );
  const mask = parseOptionalEnum(contract.mask, MASKS, 'Invalid mask.');
  const causal = contract.causal;
  if (causal !== undefined && causal !== null && typeof causal !== 'boolean') {
    throw new TypeError('Invalid causality.');
  }
  const resourceClass = parseOptionalEnum(
    contract.resource_class,
    RESOURCE_CLASSES,
    'Invalid resource class.',
  );
  return {
    name,
    category,
    shape,
    ...(featureRank !== undefined ? { feature_rank: featureRank as number | null } : {}),
    ...(rawOutputDomain != null
      ? {
          feature_output_domain: rawOutputDomain as NonNullable<
            ReviewedContractInput['feature_output_domain']
          >,
        }
      : {}),
    domain,
    constraints: boundedStringArray(contract.constraints, 50, 500),
    ...(scope ? { scope } : {}),
    ...(normalization !== undefined ? { normalization } : {}),
    ...(mask !== undefined ? { mask } : {}),
    ...(causal !== undefined ? { causal } : {}),
    ...(resourceClass !== undefined ? { resource_class: resourceClass } : {}),
  };
}

function parseContractReviewResult(value: unknown): ContractReviewResult {
  const result = record(value);
  const input = parseContractReviewInput({
    equation_uuid: result.equation_uuid,
    symbol_name: result.symbol_name,
    decision: result.decision,
    reviewed_contract: result.reviewed_contract,
    evidence: result.evidence,
  });
  const reviewId = boundedString(result.review_id, 200);
  if (!UUID.test(reviewId)) throw new TypeError('Invalid review UUID.');
  const reviewerRole = result.reviewer_role;
  if (
    typeof reviewerRole !== 'string' ||
    !REVIEWER_ROLES.has(reviewerRole as ContractReviewResult['reviewer_role'])
  ) {
    throw new TypeError('Invalid reviewer role.');
  }
  if (result.schema_version !== 'contract-review.v1') {
    throw new TypeError('Invalid review schema version.');
  }
  if (typeof result.replayed !== 'boolean')
    throw new TypeError('Invalid replay state.');
  const reviewedAt = boundedString(result.reviewed_at, 100);
  if (!Number.isFinite(Date.parse(reviewedAt)))
    throw new TypeError('Invalid review time.');
  return {
    ...input,
    review_id: reviewId,
    workspace_id: boundedString(result.workspace_id, 200),
    reviewer_id: boundedString(result.reviewer_id, 200),
    reviewer_role: reviewerRole as ContractReviewResult['reviewer_role'],
    schema_version: 'contract-review.v1',
    reviewed_at: reviewedAt,
    replayed: result.replayed,
  };
}

function parseOptionalEnum<T extends string>(
  value: unknown,
  allowed: ReadonlySet<T>,
  message: string,
): T | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== 'string' || !allowed.has(value as T)) {
    throw new TypeError(message);
  }
  return value as T;
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new TypeError('Expected an object.');
  }
  return value as Record<string, unknown>;
}

function rejectUnknownFields(
  value: Record<string, unknown>,
  allowed: ReadonlySet<string>,
) {
  if (Object.keys(value).some((field) => !allowed.has(field))) {
    throw new TypeError('Unknown field.');
  }
}

function boundedString(value: unknown, maximum: number): string {
  if (typeof value !== 'string') throw new TypeError('Expected string.');
  const normalized = value.trim();
  if (!normalized || normalized.length > maximum) {
    throw new TypeError('String is empty or too long.');
  }
  return normalized;
}

function boundedStringArray(
  value: unknown,
  maximumItems: number,
  maximumLength: number,
): string[] {
  if (!Array.isArray(value) || value.length > maximumItems) {
    throw new TypeError('Invalid string list.');
  }
  const values = value.map((item) => boundedString(item, maximumLength));
  if (new Set(values).size !== values.length)
    throw new TypeError('Duplicate value.');
  return values;
}
