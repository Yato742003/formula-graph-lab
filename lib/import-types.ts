import type { GraphApiSchemas } from './generated/graph-api-types';

type StripNull<T> = {
  [K in keyof T]: Exclude<T[K], null>;
};

export type ImportedEquation = Required<
  Omit<GraphApiSchemas['ExtractedEquation'], 'presentation_mathml' | 'content_mathml'>
>;

export type ImportedSection = Required<GraphApiSchemas['ExtractedSection']>;

export type ImportedPaper = Omit<
  Required<GraphApiSchemas['ExtractedPaper']>,
  'source_kind' | 'sections' | 'equations'
> & {
  source_kind?: GraphApiSchemas['ExtractedPaper']['source_kind'];
  sections: ImportedSection[];
  equations: ImportedEquation[];
};

export type EvidenceImportReceipt = GraphApiSchemas['EvidenceImportReceipt'];

export type WorkspaceImportResponse = {
  job_id: string;
  paper: ImportedPaper;
  receipt: EvidenceImportReceipt;
};

export type EvidenceEntityType = GraphApiSchemas['EvidenceGraphNode']['kind'];

export type VerificationStatus = GraphApiSchemas['EvidenceGraphNode']['verification_status'];

export type EvidenceRelationType = GraphApiSchemas['EvidenceGraphEdge']['relation'];

export type EvidenceSearchInput = StripNull<
  Omit<GraphApiSchemas['EvidenceSearchRequest'], 'workspace_id'>
>;

export type EvidenceSearchHit = Omit<
  GraphApiSchemas['EvidenceSearchHit'],
  'score_components'
> & {
  score_components: Required<GraphApiSchemas['SearchScoreComponents']>;
};

export type EvidenceSearchResponse = Omit<
  GraphApiSchemas['EvidenceSearchResponse'],
  'hits'
> & {
  hits: EvidenceSearchHit[];
};

export type PersistedPaperSummary = {
  paper_id: string;
  version: number;
  title: string;
  source_url: string;
  source_sha256: string;
  updated_at: number;
};

export type EvidenceGraphNode = GraphApiSchemas['EvidenceGraphNode'];

export type EvidenceGraphEdge = GraphApiSchemas['EvidenceGraphEdge'];

export type EvidenceGraphSnapshotResponse = GraphApiSchemas['EvidenceGraphSnapshotResponse'] & {
  paper: PersistedPaperSummary | null;
};
