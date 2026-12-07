export type FormulaNode = {
  id: string;
  label: string;
  formula: string;
  type: 'evidence' | 'concept' | 'hypothesis';
  x: number;
  y: number;
  source: string;
  relation: string;
};

export type ResearchWorkspaceProps = {
  user: {
    displayName: string;
    email: string;
  };
  stage?: 'graph' | 'spec' | 'compatibility';
  initialMode?: 'quick' | 'campaign';
};

export type InspectorRecord = {
  id: string;
  label: string;
  expression: string;
  tone: FormulaNode['type'];
  kind: string;
  confidence: number | null;
  source: string;
  relation: string;
  paperLabel: string;
  verificationStatus: string;
  episodeCount: number;
  anchor: string;
  anchorIsSource: boolean;
  section: string;
  extractionMethod: string;
  sourceHref: string;
  sourceText: string;
  validAt: string;
  episodeIds: string[];
  relations: Array<{
    id: string;
    direction: 'incoming' | 'outgoing';
    relation: string;
    neighbor: string;
    episodeCount: number;
    validAt: string;
  }>;
  superseded: boolean;
  formulaAnalysis: {
    status: string;
    canonicalHash: string;
    requiresReview: boolean;
    domainStatus: string;
    issueCount: number;
    contracts: Array<{
      name: string;
      category: string;
      shape: string;
      inferenceConfidence: number;
      reviewRequired: boolean;
    }>;
  } | null;
};
