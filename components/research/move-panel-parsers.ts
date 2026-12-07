import { normalizeArxivHtmlUrl } from '@/lib/paper-url';
import type {
  AdmissionReceipt,
  CandidateCheckReceipt,
  CandidateReceipt,
  NumericalFixtureReceipt,
  ProblemOption,
  ProposalGenerationCapability,
  ReplayReportView,
  ResearchCaseEvidenceView,
  ResearchCaseReceipt,
} from './move-panel-types';

const PENDING_PROPOSAL_KEY = 'fgl.pending-proposal-generation.v1';
const MAX_REPLAY_BUNDLE_BYTES = 4 * 1024 * 1024;

export class PendingProposalIntentMismatch extends Error {}

export function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function clearPendingProposalKey() {
  try {
    sessionStorage.removeItem(PENDING_PROPOSAL_KEY);
  } catch {
    // Storage can be unavailable in privacy-restricted browser contexts.
  }
}

export async function getProposalGenerationKey(body: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(body));
  const fingerprint = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(PENDING_PROPOSAL_KEY) ?? 'null');
    if (
      record(saved) && saved.fingerprint === fingerprint &&
      typeof saved.key === 'string' && /^[A-Za-z0-9-]{1,80}$/.test(saved.key)
    ) return saved.key;
    if (
      record(saved) && typeof saved.fingerprint === 'string' &&
      typeof saved.key === 'string' && /^[A-Za-z0-9-]{1,80}$/.test(saved.key)
    ) {
      throw new PendingProposalIntentMismatch(
        'A previous request may still be active. Re-enter its exact inputs to check it, or review history before starting another paid attempt.',
      );
    }
  } catch (error) {
    if (error instanceof PendingProposalIntentMismatch) throw error;
    // Storage can be unavailable in privacy-restricted browser contexts.
  }
  const key = crypto.randomUUID();
  try {
    sessionStorage.setItem(PENDING_PROPOSAL_KEY, JSON.stringify({ fingerprint, key }));
  } catch {
    // The in-flight ref still prevents duplicate submissions in this mount.
  }
  return key;
}

export function parseProposalGenerationCapability(
  value: unknown,
): ProposalGenerationCapability {
  if (!record(value) || typeof value.state !== 'string') {
    throw new Error('Invalid proposal provider readiness response.');
  }
  if (
    value.state === 'configured' &&
    typeof value.model === 'string' &&
    value.model.length > 0 &&
    value.model.length <= 100 &&
    typeof value.max_generation_cost_usd === 'string' &&
    value.max_generation_cost_usd.length <= 40 &&
    /^\d+(?:\.\d+)?$/.test(value.max_generation_cost_usd) &&
    typeof value.daily_max_cost_usd === 'string' &&
    value.daily_max_cost_usd.length <= 40 &&
    /^\d+(?:\.\d+)?$/.test(value.daily_max_cost_usd)
  ) {
    return {
      state: 'configured',
      model: value.model,
      maxGenerationCostUsd: value.max_generation_cost_usd,
      dailyMaxCostUsd: value.daily_max_cost_usd,
    };
  }
  if (
    value.state === 'disabled' ||
    value.state === 'provider_not_configured' ||
    value.state === 'budget_not_configured' ||
    value.state === 'configuration_incomplete'
  ) {
    return { state: value.state };
  }
  throw new Error('Invalid proposal provider readiness response.');
}

export function parseReplayReport(
  value: unknown,
  candidateId: string,
  activityId: string,
): ReplayReportView {
  if (
    !record(value) ||
    value.schema_version !== 'compiler-replay-report.v1' ||
    value.status !== 'partial' ||
    value.scope !== 'compiler_replay_only' ||
    value.candidate_id !== candidateId ||
    value.activity_id !== activityId ||
    typeof value.report_hash !== 'string' || !/^[a-f0-9]{64}$/.test(value.report_hash) ||
    typeof value.bundle_hash !== 'string' || !/^[a-f0-9]{64}$/.test(value.bundle_hash) ||
    typeof value.operator !== 'string' || value.operator.length > 100 ||
    typeof value.operator_version !== 'string' || value.operator_version.length > 50 ||
    typeof value.compatibility_mapping_id !== 'string' || value.compatibility_mapping_id.length > 200 ||
    !['preserving', 'approximation', 'hypothesis_changing'].includes(String(value.semantics_class)) ||
    !['not_applicable', 'accepted_for_compilation'].includes(String(value.proposal_review_status)) ||
    value.compiler_replay !== 'reproduced' ||
    !['not_run', 'supported_on_protocol', 'failed_on_protocol', 'inconclusive'].includes(String(value.empirical_experiment)) ||
    !Array.isArray(value.source_refs) || value.source_refs.length < 1 || value.source_refs.length > 16 ||
    !Array.isArray(value.lineage_assertion_ids) || value.lineage_assertion_ids.length > 200 ||
    value.lineage_assertion_ids.some((item) => typeof item !== 'string' || item.length > 200) ||
    !Array.isArray(value.checks) || value.checks.length > 32 ||
    !Array.isArray(value.policy_decisions) || value.policy_decisions.length > 32 ||
    !Array.isArray(value.numerical_fixtures) || value.numerical_fixtures.length > 32 ||
    !Array.isArray(value.research_cases) || value.research_cases.length > 32 ||
    !Array.isArray(value.limitations) || value.limitations.length !== 3 ||
    value.limitations.some((item) => typeof item !== 'string' || !item.trim() || item.length > 500)
  ) throw new Error('Replay report did not match the selected candidate and activity.');

  const sourceRefs = value.source_refs.map((item) => {
    if (
      !record(item) || typeof item.equation_id !== 'string' || item.equation_id.length > 200 ||
      typeof item.paper_id !== 'string' || !/^\d{4}\.\d{4,5}$/.test(item.paper_id) ||
      !Number.isSafeInteger(item.paper_version) || (item.paper_version as number) < 1 ||
      typeof item.anchor !== 'string' || !item.anchor.trim() || item.anchor.length > 200 ||
      typeof item.source_url !== 'string' || item.source_url.length > 2048 ||
      item.anchor_is_source !== true
    ) throw new Error('Replay report contains an invalid source reference.');
    return {
      equationId: item.equation_id,
      paperId: item.paper_id,
      version: item.paper_version as number,
      anchor: item.anchor,
      url: item.source_url,
    };
  });
  const checks = value.checks.map((item) => {
    if (
      !record(item) || typeof item.check_id !== 'string' || !/^chk_[a-f0-9]{32}$/.test(item.check_id) ||
      typeof item.checker_version !== 'string' || item.checker_version.length > 100 ||
      typeof item.claim !== 'string' || item.claim.length > 500 ||
      !['candidate_structure', 'feature_kernel_identity'].includes(String(item.scope)) ||
      !['replayed', 'historical'].includes(String(item.replay_status)) ||
      !['supported', 'refuted', 'unknown', 'unsupported', 'timeout', 'error'].includes(String(item.outcome)) ||
      !['well_typed', 'ill_typed', 'unknown'].includes(String(item.type_status)) ||
      !['discharged', 'conditional', 'unresolved', 'contradictory', 'unsupported'].includes(String(item.domain_status)) ||
      !['passed_suite', 'counterexample', 'not_run', 'timeout', 'error'].includes(String(item.numerical_status)) ||
      !['supported_on_protocol', 'failed_on_protocol', 'inconclusive', 'not_run'].includes(String(item.empirical_status))
    ) throw new Error('Replay report contains an invalid checker result.');
    return {
      checkId: item.check_id,
      checkerVersion: item.checker_version,
      claim: item.claim,
      scope: item.scope as ReplayReportView['checks'][number]['scope'],
      replayStatus: item.replay_status as ReplayReportView['checks'][number]['replayStatus'],
      outcome: item.outcome as CandidateCheckReceipt['outcome'],
      typeStatus: item.type_status as ReplayReportView['checks'][number]['typeStatus'],
      domainStatus: item.domain_status as ReplayReportView['checks'][number]['domainStatus'],
      numericalStatus: item.numerical_status as ReplayReportView['checks'][number]['numericalStatus'],
      empiricalStatus: item.empirical_status as ReplayReportView['checks'][number]['empiricalStatus'],
    };
  });
  const policyDecisions = value.policy_decisions.map((item) => {
    if (
      !record(item) || typeof item.decision_id !== 'string' || !/^pol_[a-f0-9]{32}$/.test(item.decision_id) ||
      typeof item.action !== 'string' || item.action.length > 100 ||
      !['allowed', 'conditional', 'denied'].includes(String(item.outcome)) ||
      !['replayed', 'stored_only'].includes(String(item.replay_status)) ||
      !Array.isArray(item.reasons) || item.reasons.length > 32 ||
      item.reasons.some((reason) => typeof reason !== 'string' || reason.length > 200)
    ) throw new Error('Replay report contains an invalid policy decision.');
    return {
      decisionId: item.decision_id,
      action: item.action,
      outcome: item.outcome as AdmissionReceipt['outcome'],
      reasons: item.reasons as string[],
      replayStatus: item.replay_status as ReplayReportView['policyDecisions'][number]['replayStatus'],
    };
  });
  const numericalFixtures = value.numerical_fixtures.map((item) => {
    if (
      !record(item) || typeof item.result_id !== 'string' || !/^num_[a-f0-9]{32}$/.test(item.result_id) ||
      !['passed_suite', 'counterexample', 'unknown', 'unsupported', 'timeout', 'error'].includes(String(item.outcome)) ||
      !Number.isSafeInteger(item.seed) || (item.seed as number) < 0 ||
      !['replayed', 'stored_only'].includes(String(item.replay_status)) ||
      item.scope !== 'synthetic_feature_kernel_fixture' || item.performance_claim !== false
    ) throw new Error('Replay report contains an invalid diagnostic fixture.');
    return {
      resultId: item.result_id,
      outcome: item.outcome as NumericalFixtureReceipt['outcome'],
      seed: item.seed as number,
      replayStatus: item.replay_status as ReplayReportView['numericalFixtures'][number]['replayStatus'],
    };
  });
  const researchCases = value.research_cases.map((item) => {
    if (
      !record(item) || typeof item.result_id !== 'string' || !/^exp_[a-f0-9]{32}$/.test(item.result_id) ||
      typeof item.binding_id !== 'string' || !/^bind_[a-f0-9]{32}$/.test(item.binding_id) ||
      !['supported_on_protocol', 'failed_on_protocol', 'inconclusive'].includes(String(item.outcome)) ||
      (item.evaluation_role !== undefined && (typeof item.evaluation_role !== 'string' || !['legacy_full', 'search', 'holdout'].includes(item.evaluation_role))) ||
      (item.evaluation_role === 'search' && (item.holdout_mean != null || item.holdout_ci95_low != null || item.holdout_ci95_high != null)) ||
      item.claim_scope !== 'synthetic_operator_only_no_product_claim' ||
      item.performance_claim !== false ||
      !['replayed', 'stored_only'].includes(String(item.replay_status)) ||
      (item.holdout_mean !== null && item.holdout_mean !== undefined && !Number.isFinite(item.holdout_mean)) ||
      (item.holdout_ci95_low !== null && item.holdout_ci95_low !== undefined && !Number.isFinite(item.holdout_ci95_low)) ||
      (item.holdout_ci95_high !== null && item.holdout_ci95_high !== undefined && !Number.isFinite(item.holdout_ci95_high))
    ) throw new Error('Replay report contains an invalid registered research case.');
    return {
      bindingId: item.binding_id,
      resultId: item.result_id,
      evaluationRole: (item.evaluation_role ?? 'legacy_full') as ResearchCaseReceipt['evaluationRole'],
      outcome: item.outcome as ResearchCaseReceipt['outcome'],
      holdoutMean: typeof item.holdout_mean === 'number' ? item.holdout_mean : null,
      holdoutCi95Low: typeof item.holdout_ci95_low === 'number' ? item.holdout_ci95_low : null,
      holdoutCi95High: typeof item.holdout_ci95_high === 'number' ? item.holdout_ci95_high : null,
      claimScope: item.claim_scope as ResearchCaseReceipt['claimScope'],
      performanceClaim: false as const,
      replayStatus: item.replay_status as ResearchCaseEvidenceView['replayStatus'],
    };
  });
  return {
    reportHash: value.report_hash,
    bundleHash: value.bundle_hash,
    operator: value.operator,
    operatorVersion: value.operator_version,
    semantics: value.semantics_class as ReplayReportView['semantics'],
    sourceRefs,
    lineageAssertionIds: value.lineage_assertion_ids as string[],
    compatibilityMappingId: value.compatibility_mapping_id,
    proposalReviewStatus: value.proposal_review_status as ReplayReportView['proposalReviewStatus'],
    checks,
    policyDecisions,
    numericalFixtures,
    researchCases,
    empiricalExperiment: value.empirical_experiment as ReplayReportView['empiricalExperiment'],
    limitations: value.limitations as string[],
  };
}

export async function readBoundedResponseText(response: Response): Promise<string> {
  const declaredLength = response.headers.get('content-length');
  if (declaredLength && /^\d+$/.test(declaredLength)) {
    const declaredBytes = Number(declaredLength);
    if (Number.isSafeInteger(declaredBytes) && declaredBytes > MAX_REPLAY_BUNDLE_BYTES) {
      try {
        await response.body?.cancel();
      } catch {
        // The server may have already closed the response body.
      }
      throw new Error('Replay bundle is too large.');
    }
  }

  const reader = response.body?.getReader();
  if (!reader) throw new Error('Replay bundle body is unavailable.');
  const bytes = new Uint8Array(MAX_REPLAY_BUNDLE_BYTES);
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value.byteLength > MAX_REPLAY_BUNDLE_BYTES - size) {
        await reader.cancel();
        throw new Error('Replay bundle is too large.');
      }
      bytes.set(value, size);
      size += value.byteLength;
    }
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, size));
  } catch (error) {
    try {
      await reader.cancel();
    } catch {
      // The response may already be closed; preserve the original failure.
    }
    throw error;
  } finally {
    reader.releaseLock();
  }
}

export function validateReplayBundleExport(
  value: unknown,
  candidateId: string,
  activityId: string,
  bundleHash: string,
): void {
  if (
    !record(value) ||
    value.schema_version !== 'compiler-replay-bundle.v1' ||
    value.bundle_hash !== bundleHash ||
    !record(value.candidate) || value.candidate.candidate_id !== candidateId ||
    !record(value.activity) || value.activity.activity_id !== activityId
  ) throw new Error('Bundle did not match the displayed report.');
}

export function replaySourceHref(source: ReplayReportView['sourceRefs'][number]): string | null {
  try {
    return `${normalizeArxivHtmlUrl(source.url)}#${encodeURIComponent(source.anchor)}`;
  } catch {
    return null;
  }
}

export function parseProblemList(value: unknown): {
  items: ProblemOption[];
  partial: boolean;
} {
  if (
    !record(value) ||
    !Array.isArray(value.items) ||
    typeof value.total !== 'number'
  ) {
    throw new Error('Invalid ProblemSpec history response.');
  }
  const items = value.items.flatMap((item): ProblemOption[] => {
    if (
      !record(item) ||
      typeof item.spec_id !== 'string' ||
      !Number.isInteger(item.version) ||
      typeof item.definition !== 'object' ||
      item.definition === null ||
      Array.isArray(item.definition)
    )
      return [];
    const definition = item.definition as Record<string, unknown>;
    const declarations = definition.allowed_transforms;
    const rawSeeds = definition.seeds;
    const allowsMix =
      Array.isArray(declarations) &&
      declarations.some(
        (entry) =>
          record(entry) &&
          entry.name === 'mix_positive_feature_maps' &&
          (entry.version === '1' || entry.version === 'v1'),
      );
    const seeds =
      Array.isArray(rawSeeds) &&
      rawSeeds.every(
        (seed) =>
          Number.isSafeInteger(seed) && seed >= 0 && seed <= 2 ** 31 - 1,
      )
        ? (rawSeeds as number[])
        : [];
    return [
      {
        specId: item.spec_id,
        version: item.version as number,
        task:
          typeof definition.task === 'string'
            ? definition.task
            : 'Untitled research question',
        allowsMix,
        seeds,
      },
    ];
  });
  return { items, partial: value.total > items.length };
}

export function parseReceipt(
  value: unknown,
): Omit<CandidateReceipt, 'specId' | 'mappingId'> {
  if (!record(value) || !record(value.candidate) || !record(value.activity)) {
    throw new Error('The compiler returned an incomplete receipt.');
  }
  const candidate = value.candidate;
  const activity = value.activity;
  const createdAt = activity.created_at;
  const sourceProposalId = activity.source_proposal_id ?? null;
  if (
    typeof candidate.candidate_id !== 'string' ||
    !/^cand_[a-f0-9]{32}$/.test(candidate.candidate_id) ||
    typeof activity.activity_id !== 'string' ||
    !/^act_[a-f0-9]{32}$/.test(activity.activity_id) ||
    (sourceProposalId !== null &&
      (typeof sourceProposalId !== 'string' ||
        !/^prop_[a-f0-9]{32}$/.test(sourceProposalId))) ||
    typeof createdAt !== 'string' ||
    !Number.isFinite(Date.parse(createdAt)) ||
    typeof candidate.operator !== 'string' ||
    !['preserving', 'approximation', 'hypothesis_changing'].includes(
      String(candidate.semantics_class),
    ) ||
    !Array.isArray(candidate.obligations) ||
    !Array.isArray(candidate.parents)
  ) {
    throw new Error('The compiler returned an invalid candidate receipt.');
  }
  const obligations = candidate.obligations.map((entry) => {
    if (
      !record(entry) ||
      typeof entry.name !== 'string' ||
      !['discharged', 'conditional', 'unresolved'].includes(
        String(entry.status),
      )
    ) {
      throw new Error('The compiler returned an invalid obligation.');
    }
    return {
      name: entry.name,
      status: entry.status as CandidateReceipt['obligations'][number]['status'],
    };
  });
  const parents = candidate.parents.map((entry) => {
    if (!record(entry) || typeof entry.entity_id !== 'string') {
      throw new Error('The compiler returned invalid parentage.');
    }
    return entry.entity_id;
  });
  return {
    candidateId: candidate.candidate_id,
    activityId: activity.activity_id,
    sourceProposalId,
    createdAt: new Date(createdAt).toISOString(),
    operator: candidate.operator,
    semantics: candidate.semantics_class as CandidateReceipt['semantics'],
    obligations,
    parents,
    check: null,
    admission: null,
    numericalFixture: null,
    researchCase: null,
  };
}

export function parseCandidateCheck(
  value: unknown,
  candidateId: string,
): CandidateCheckReceipt {
  if (!record(value) || !record(value.check)) {
    throw new Error('The independent checker returned an incomplete result.');
  }
  const check = value.check;
  if (
    typeof check.check_id !== 'string' ||
    !/^chk_[a-f0-9]{32}$/.test(check.check_id) ||
    check.candidate_id !== candidateId ||
    ![
      'candidate-static.v1',
      'candidate-static.v2',
      'candidate-static.v3',
      'candidate-static.v4',
    ].includes(String(check.checker_version)) ||
    ![
      'supported',
      'refuted',
      'unknown',
      'unsupported',
      'timeout',
      'error',
    ].includes(String(check.outcome)) ||
    !['candidate_structure', 'feature_kernel_identity'].includes(
      String(check.scope),
    ) ||
    typeof check.claim !== 'string' ||
    !record(check.vector) ||
    !['supported', 'unsupported', 'error'].includes(
      String(check.vector.parse),
    ) ||
    !['well_typed', 'ill_typed', 'unknown'].includes(
      String(check.vector.type),
    ) ||
    typeof check.vector.domain !== 'string' ||
    !Array.isArray(check.assumptions) ||
    check.assumptions.some((item) => typeof item !== 'string') ||
    !Array.isArray(check.input_hashes) ||
    check.input_hashes.some((item) => typeof item !== 'string')
  ) {
    throw new Error(
      'The independent checker returned an invalid scoped result.',
    );
  }
  return {
    checkId: check.check_id,
    checkerVersion: check.checker_version as CandidateCheckReceipt['checkerVersion'],
    outcome: check.outcome as CandidateCheckReceipt['outcome'],
    scope: check.scope as CandidateCheckReceipt['scope'],
    parse: check.vector.parse as CandidateCheckReceipt['parse'],
    type: check.vector.type as CandidateCheckReceipt['type'],
    claim: check.claim,
    assumptions: check.assumptions,
    inputHashes: check.input_hashes,
    domain: check.vector.domain,
  };
}

export function parseAdmission(value: unknown): AdmissionReceipt {
  if (!record(value) || !record(value.decision)) {
    throw new Error('The admission service returned an incomplete decision.');
  }
  const decision = value.decision;
  if (
    typeof decision.decision_id !== 'string' ||
    !/^pol_[a-f0-9]{32}$/.test(decision.decision_id) ||
    typeof decision.allowed !== 'boolean' ||
    !['allowed', 'conditional', 'denied'].includes(String(decision.outcome)) ||
    typeof decision.rule_id !== 'string' ||
    !Array.isArray(decision.reasons) ||
    decision.reasons.some((reason) => typeof reason !== 'string') ||
    !Array.isArray(decision.input_result_ids) ||
    decision.input_result_ids.some((id) => typeof id !== 'string')
  ) {
    throw new Error('The admission service returned an invalid decision.');
  }
  return {
    decisionId: decision.decision_id,
    allowed: decision.allowed,
    outcome: decision.outcome as AdmissionReceipt['outcome'],
    ruleId: decision.rule_id,
    reasons: decision.reasons,
    inputResultIds: decision.input_result_ids,
  };
}

export function parseNumericalFixture(
  value: unknown,
  candidateId: string,
  expectedSpecId?: string,
  expectedSeed?: number,
): NumericalFixtureReceipt {
  if (!record(value)) throw new Error('Invalid synthetic fixture receipt.');
  const result = record(value.result) ? value.result : value;
  const createdAt = result.created_at;
  const outcome = String(result.outcome);
  const checks = result.checks;
  if (
    typeof result.result_id !== 'string' ||
    !/^num_[a-f0-9]{32}$/.test(result.result_id) ||
    typeof result.result_hash !== 'string' ||
    !/^[a-f0-9]{64}$/.test(result.result_hash) ||
    result.candidate_id !== candidateId ||
    typeof result.problem_spec_id !== 'string' ||
    (expectedSpecId !== undefined &&
      result.problem_spec_id !== expectedSpecId) ||
    !Number.isSafeInteger(result.seed) ||
    (expectedSeed !== undefined && result.seed !== expectedSeed) ||
    !['float32', 'float64', 'bfloat16'].includes(String(result.dtype)) ||
    !Number.isFinite(result.tolerance) ||
    (result.tolerance as number) <= 0 ||
    result.suite_version !== 'feature-kernel-fixture.v1' ||
    (result.execution_image !== undefined &&
      result.execution_image !== null &&
      (typeof result.execution_image !== 'string' ||
        !/^sha256:[a-f0-9]{64}$/.test(result.execution_image))) ||
    typeof createdAt !== 'string' ||
    !Number.isFinite(Date.parse(createdAt)) ||
    ![
      'passed_suite',
      'counterexample',
      'unknown',
      'unsupported',
      'timeout',
      'error',
    ].includes(outcome) ||
    !record(checks) ||
    Object.keys(checks).length > 16 ||
    Object.values(checks).some((passed) => typeof passed !== 'boolean') ||
    result.fixture_scope !== 'synthetic_feature_kernel_fixture' ||
    result.performance_claim !== false ||
    (result.error_code !== null &&
      result.error_code !== undefined &&
      typeof result.error_code !== 'string')
  ) {
    throw new Error('Synthetic fixture receipt has invalid scope or content.');
  }
  return {
    resultId: result.result_id,
    executionImage:
      typeof result.execution_image === 'string' ? result.execution_image : null,
    outcome: outcome as NumericalFixtureReceipt['outcome'],
    createdAt: new Date(createdAt).toISOString(),
    suiteVersion: 'feature-kernel-fixture.v1',
    seed: result.seed as number,
    dtype: result.dtype as string,
    tolerance: result.tolerance as number,
    checks: checks as Record<string, boolean>,
    errorCode: typeof result.error_code === 'string' ? result.error_code : null,
  };
}

export function parseResearchCase(
  value: unknown,
  candidateId: string,
  expectedSpecId?: string,
): ResearchCaseReceipt {
  if (!record(value)) throw new Error('Invalid registered research-case receipt.');
  const result = record(value.result) ? value.result : value;
  const role = result.evaluation_role ?? 'legacy_full';
  const splits = role === 'search' ? ['search', 'search', 'validation']
    : role === 'holdout' ? ['holdout', 'holdout'] : ['search', 'search', 'validation', 'holdout', 'holdout'];
  if (
    typeof role !== 'string' || !['legacy_full', 'search', 'holdout'].includes(role) ||
    (role !== 'legacy_full' &&
      result.schema_version !== 'research-case-result.v2' &&
      result.schema_version !== 'research-case-result.v3') ||
    typeof result.result_id !== 'string' || !/^exp_[a-f0-9]{32}$/.test(result.result_id) ||
    typeof result.result_hash !== 'string' || !/^[a-f0-9]{64}$/.test(result.result_hash) ||
    result.candidate_id !== candidateId ||
    typeof result.problem_spec_id !== 'string' ||
    (expectedSpecId !== undefined && result.problem_spec_id !== expectedSpecId) ||
    typeof result.binding_id !== 'string' || !/^bind_[a-f0-9]{32}$/.test(result.binding_id) ||
    typeof result.binding_hash !== 'string' || !/^[a-f0-9]{64}$/.test(result.binding_hash) ||
    !['supported_on_protocol', 'failed_on_protocol', 'inconclusive'].includes(String(result.outcome)) ||
    result.claim_scope !== 'synthetic_operator_only_no_product_claim' ||
    result.performance_claim !== false ||
    !Array.isArray(result.trials) || result.trials.length !== splits.length ||
    (role !== 'legacy_full' && result.trials.some((trial, index) => !record(trial) || trial.split !== splits[index])) ||
    (role === 'search' && [result.holdout_mean, result.holdout_ci95_low, result.holdout_ci95_high].some(val => val != null)) ||
    (result.holdout_mean !== null && result.holdout_mean !== undefined && !Number.isFinite(result.holdout_mean)) ||
    (result.holdout_ci95_low !== null && result.holdout_ci95_low !== undefined && !Number.isFinite(result.holdout_ci95_low)) ||
    (result.holdout_ci95_high !== null && result.holdout_ci95_high !== undefined && !Number.isFinite(result.holdout_ci95_high))
  ) throw new Error('Registered research-case receipt has invalid scope or content.');
  const binding = record(value.binding) ? value.binding : null;
  if (
    !binding || binding.candidate_id !== candidateId ||
    binding.binding_id !== result.binding_id ||
    binding.binding_hash !== result.binding_hash
  ) throw new Error('Registered research-case binding does not match its result.');
  return {
    evaluationRole: role as ResearchCaseReceipt['evaluationRole'],
    bindingId: result.binding_id,
    resultId: result.result_id,
    outcome: result.outcome as ResearchCaseReceipt['outcome'],
    holdoutMean: typeof result.holdout_mean === 'number' ? result.holdout_mean : null,
    holdoutCi95Low: typeof result.holdout_ci95_low === 'number' ? result.holdout_ci95_low : null,
    holdoutCi95High: typeof result.holdout_ci95_high === 'number' ? result.holdout_ci95_high : null,
    claimScope: result.claim_scope,
    performanceClaim: false,
  };
}

export function parseCandidateHistory(value: unknown): {
  items: CandidateReceipt[];
  total: number;
} {
  if (
    !record(value) ||
    !Array.isArray(value.items) ||
    !Number.isSafeInteger(value.total) ||
    (value.total as number) < value.items.length
  ) {
    throw new Error('Invalid saved-candidate history response.');
  }
  const items = value.items.map((entry): CandidateReceipt => {
    if (
      !record(entry) ||
      !record(entry.candidate) ||
      !record(entry.activity) ||
      typeof entry.candidate.problem_spec_id !== 'string' ||
      (entry.candidate.mapping_id !== undefined &&
        entry.candidate.mapping_id !== null &&
        typeof entry.candidate.mapping_id !== 'string')
    ) {
      throw new Error('Saved candidate has incomplete provenance.');
    }
    const base = parseReceipt({
      candidate: entry.candidate,
      activity: entry.activity,
    });
    return {
      ...base,
      specId: entry.candidate.problem_spec_id,
      mappingId:
        typeof entry.candidate.mapping_id === 'string'
          ? entry.candidate.mapping_id
          : null,
      check:
        entry.check === null
          ? null
          : parseCandidateCheck({ check: entry.check }, base.candidateId),
      admission:
        entry.admission === null
          ? null
          : parseAdmission({ decision: entry.admission }),
      numericalFixture:
        entry.numerical_fixture === undefined ||
        entry.numerical_fixture === null
          ? null
          : parseNumericalFixture(
              entry.numerical_fixture,
              base.candidateId,
              entry.candidate.problem_spec_id,
            ),
      researchCase:
        entry.research_case === undefined || entry.research_case === null
          ? null
          : parseResearchCase(
              entry.research_case,
              base.candidateId,
              entry.candidate.problem_spec_id,
            ),
    };
  });
  return { items, total: value.total as number };
}

export function admissionReason(reason: string): string {
  const labels: Record<string, string> = {
    mapping_unknown:
      'The compiled record has no mapping handle for a freshness re-check.',
    mapping_stale:
      'The compatibility mapping or one of its source snapshots has changed.',
    mapping_not_usable:
      'The current mapping is not compatible and human-reviewed.',
    budget_or_quota_unavailable: 'No authorized compute budget is available.',
    verification_vector_missing:
      'No independent verification results are attached.',
    symbolic_result_ref_missing:
      'The decision has no persisted symbolic-check receipt.',
    runtime_artifacts_not_verified:
      'Runtime artifacts are not verified and pinned.',
    domain_gate_not_passed: 'The mathematical domain remains unresolved.',
    static_parse_or_type_gate_not_passed:
      'Static parsing or type checks have not passed.',
    unresolved_obligation: 'A proof obligation remains unresolved.',
    experiment_artifacts_or_protocol_unverified:
      'The experiment protocol or runtime artifacts are not pinned.',
    numerical_suite_not_passed: 'A numerical suite has not passed.',
    numerical_result_ref_missing:
      'No persisted numerical-suite receipt is attached.',
    empirical_protocol_not_supported:
      'No supported empirical result exists for this protocol.',
    human_scope_review_not_accepted:
      'A human has not accepted the scope of this claim.',
    frozen_quality_constraints_not_met:
      'The frozen quality constraints are not met.',
    scientific_refutation_is_not_retryable:
      'A scientific refutation cannot be retried as infrastructure failure.',
    retry_limit_reached: 'The bounded retry allowance is exhausted.',
  };
  return labels[reason] ?? reason.replaceAll('_', ' ');
}

export function checkSummary(check: CandidateCheckReceipt | null) {
  if (!check) return { label: 'Not run', state: 'not-run' };
  if (check.outcome === 'supported') {
    return check.scope === 'feature_kernel_identity'
      ? { label: 'Scoped identity support', state: 'supported' }
      : { label: 'Structure only · no identity proof', state: 'unknown' };
  }
  return {
    label: check.outcome
      .replaceAll('_', ' ')
      .replace(/^./, (first) => first.toUpperCase()),
    state: check.outcome,
  };
}

export function policySummary(admission: AdmissionReceipt | null) {
  if (!admission) return { label: 'Not recorded', state: 'not-run' };
  return {
    label: admission.outcome
      .replaceAll('_', ' ')
      .replace(/^./, (first) => first.toUpperCase()),
    state: admission.outcome,
  };
}

export function comparisonEvidence(candidate: CandidateReceipt) {
  const check = checkSummary(candidate.check);
  const policy = policySummary(candidate.admission);
  const numerical = candidate.numericalFixture;
  return [
    { label: 'Independent check', state: check.state, value: check.label },
    { label: 'Policy', state: policy.state, value: policy.label },
    {
      label: 'Numerical',
      state: numerical?.outcome ?? 'not-run',
      value: numerical
        ? `Diagnostic only · ${numerical.outcome.replaceAll('_', ' ')}`
        : 'Not run',
    },
    { label: 'Empirical', state: 'not-run', value: 'Not run' },
  ];
}
