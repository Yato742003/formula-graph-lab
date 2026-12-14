import type { GraphApiSchemas } from '@/lib/generated/graph-api-types';

export type ProblemOption = {
  specId: string;
  version: number;
  task: string;
  allowsMix: boolean;
  seeds: number[];
};

export type ProposalEquationSource = {
  id: string;
  paperId: string;
  version: number;
  anchor: string;
  sourceSpanId: string;
  latex: string;
  symbols: { id: string; notation: string }[];
};

export type ProposalGenerationCapability =
  | {
      state: 'configured';
      model: string;
      maxGenerationCostUsd: string;
      dailyMaxCostUsd: string;
    }
  | {
      state:
        | 'disabled'
        | 'provider_not_configured'
        | 'budget_not_configured'
        | 'configuration_incomplete';
    };

export type NumericalFixtureReceipt = {
  resultId: string;
  executionImage: string | null;
  outcome: GraphApiSchemas['NumericalFixtureReceipt']['outcome'];
  createdAt: string;
  suiteVersion: string;
  seed: number;
  dtype: string;
  tolerance: number;
  checks: Record<string, boolean>;
  errorCode: string | null;
};

export type ResearchCaseReceipt = {
  evaluationRole?: GraphApiSchemas['ResearchCaseReceipt']['evaluation_role'];
  protocolReviewed?: boolean;
  bindingId: string;
  resultId: string;
  outcome: GraphApiSchemas['ResearchCaseReceipt']['outcome'];
  holdoutMean: number | null;
  holdoutCi95Low: number | null;
  holdoutCi95High: number | null;
  claimScope: NonNullable<GraphApiSchemas['ResearchCaseReceipt']['claim_scope']>;
  performanceClaim: NonNullable<GraphApiSchemas['ResearchCaseReceipt']['performance_claim']>;
};

export type ResearchCaseEvidenceView = ResearchCaseReceipt & {
  replayStatus: 'replayed' | 'stored_only';
};

export type CandidateCheckReceipt = {
  checkId: string;
  checkerVersion: NonNullable<GraphApiSchemas['CandidateCheckResult']['checker_version']>;
  outcome: GraphApiSchemas['CandidateCheckResult']['outcome'];
  scope: GraphApiSchemas['CandidateCheckResult']['scope'];
  parse: 'supported' | 'unsupported' | 'error';
  type: 'well_typed' | 'ill_typed' | 'unknown';
  claim: string;
  assumptions: string[];
  inputHashes: string[];
  domain: string;
};

export type AdmissionReceipt = {
  decisionId: string;
  allowed: boolean;
  outcome: GraphApiSchemas['AdmissionDecision']['outcome'];
  ruleId: string;
  reasons: string[];
  inputResultIds: string[];
};

export type CandidateReceipt = {
  candidateId: string;
  activityId: string;
  sourceProposalId: string | null;
  createdAt: string;
  specId: string;
  mappingId: string | null;
  operator: string;
  semantics: GraphApiSchemas['CompiledCandidate']['semantics_class'];
  obligations: {
    name: string;
    status: 'discharged' | 'conditional' | 'unresolved';
  }[];
  parents: string[];
  check: CandidateCheckReceipt | null;
  admission: AdmissionReceipt | null;
  numericalFixture: NumericalFixtureReceipt | null;
  researchCase: ResearchCaseReceipt | null;
};

export type ReplayReportView = {
  reportHash: string;
  bundleHash: string;
  operator: string;
  operatorVersion: string;
  semantics: CandidateReceipt['semantics'];
  sourceRefs: { equationId: string; paperId: string; version: number; anchor: string; url: string }[];
  lineageAssertionIds: string[];
  compatibilityMappingId: string;
  proposalReviewStatus: 'not_applicable' | 'accepted_for_compilation';
  checks: {
    checkId: string;
    checkerVersion: string;
    claim: string;
    scope: 'candidate_structure' | 'feature_kernel_identity';
    replayStatus: 'replayed' | 'historical';
    outcome: CandidateCheckReceipt['outcome'];
    typeStatus: 'well_typed' | 'ill_typed' | 'unknown';
    domainStatus: 'discharged' | 'conditional' | 'unresolved' | 'contradictory' | 'unsupported';
    numericalStatus: 'passed_suite' | 'counterexample' | 'not_run' | 'timeout' | 'error';
    empiricalStatus: 'supported_on_protocol' | 'failed_on_protocol' | 'inconclusive' | 'not_run';
  }[];
  policyDecisions: {
    decisionId: string;
    action: string;
    outcome: AdmissionReceipt['outcome'];
    reasons: string[];
    replayStatus: 'replayed' | 'stored_only';
  }[];
  numericalFixtures: {
    resultId: string;
    outcome: NumericalFixtureReceipt['outcome'];
    seed: number;
    replayStatus: 'replayed' | 'stored_only';
  }[];
  researchCases: ResearchCaseEvidenceView[];
  empiricalExperiment:
    | 'not_run'
    | 'supported_on_protocol'
    | 'failed_on_protocol'
    | 'inconclusive';
  limitations: string[];
};
