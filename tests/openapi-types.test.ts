import { describe, expect, it } from 'vitest';
import {
  GRAPH_API_ENUMS,
  type GraphApiSchemas,
} from '../lib/generated/graph-api-types';
import { parseContractReviewInput } from '../lib/server/contract-review';

describe('OpenAPI generated schema & enum parity', () => {
  it('exports closed backend enum lists matching FastAPI schema definitions', () => {
    expect(GRAPH_API_ENUMS.ExtractedEquation.extraction_method).toEqual([
      'tex_annotation',
      'alttext',
      'mathml_text',
      'assembled_tex',
    ]);
    expect(GRAPH_API_ENUMS.EvidenceGraphNode.kind).toEqual([
      'Paper',
      'PaperVersion',
      'Section',
      'Equation',
      'Symbol',
      'Assumption',
      'Claim',
      'Concept',
      'Method',
      'Experiment',
      'Hypothesis',
    ]);
    expect(GRAPH_API_ENUMS.EvidenceGraphNode.verification_status).toEqual([
      'reported',
      'draft',
      'invalid',
      'well_typed',
      'numerically_plausible',
      'symbolically_verified',
      'human_reviewed',
    ]);
    expect(GRAPH_API_ENUMS.EvidenceGraphEdge.relation).toEqual([
      'has_version',
      'contains',
      'defines',
      'uses',
      'assumes',
      'cites',
      'makes_claim',
      'about',
      'derived_from',
      'approximates',
      'generalizes',
      'equivalent_under',
      'disagrees_with',
      'supersedes',
    ]);
    expect(GRAPH_API_ENUMS.EvidenceSearchHit.match_sources).toEqual([
      'lexical',
      'semantic',
      'graph',
    ]);
    expect(GRAPH_API_ENUMS.ReviewedFormulaContract.category).toEqual([
      'scalar',
      'vector',
      'matrix',
      'tensor',
      'function',
      'distribution',
      'index',
    ]);
    expect(GRAPH_API_ENUMS.ReviewedFormulaContract.feature_output_domain).toEqual([
      'strictly_positive_real',
    ]);
    expect(GRAPH_API_ENUMS.ReviewedFormulaContract.domain).toEqual([
      'real',
      'positive',
      'non_negative',
      'complex',
      'integer',
    ]);
    expect(GRAPH_API_ENUMS.ReviewedFormulaContract.normalization).toEqual([
      'none',
      'l1',
      'l2',
      'softmax',
      'layer_norm',
      'rms_norm',
      'batch_norm',
      'unknown',
    ]);
    expect(GRAPH_API_ENUMS.ReviewedFormulaContract.mask).toEqual([
      'none',
      'causal',
      'padding',
      'sliding_window',
      'custom',
      'missing',
    ]);
    expect(GRAPH_API_ENUMS.ReviewedFormulaContract.resource_class).toEqual([
      'unknown',
      'not_applicable',
      'cpu',
      'gpu',
    ]);
    expect(GRAPH_API_ENUMS.ContractReviewResponse.reviewer_role).toEqual([
      'researcher',
      'reviewer',
      'admin',
    ]);
    expect(GRAPH_API_ENUMS.ContractReviewResponse.decision).toEqual([
      'accepted',
      'rejected',
    ]);
  });

  it('validates ranked feature-map function contracts with feature_output_domain', () => {
    const fnContract: GraphApiSchemas['ReviewedFormulaContract'] = {
      name: 'phi',
      category: 'function',
      shape: [64],
      feature_rank: 16,
      feature_output_domain: 'strictly_positive_real',
      domain: 'real',
      constraints: [],
    };
    const parsed = parseContractReviewInput({
      equation_uuid: '22222222-2222-4222-8222-222222222222',
      symbol_name: 'phi',
      decision: 'accepted',
      reviewed_contract: fnContract,
      evidence: ['source-anchor:S2.E1'],
    });
    expect(parsed.reviewed_contract?.feature_output_domain).toBe(
      'strictly_positive_real',
    );
  });
});
