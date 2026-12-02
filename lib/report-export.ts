export interface PaperProvenanceContext {
  paperId: string;
  version: string;
  title?: string;
  sourceUrl?: string;
  sourceSha256?: string;
  equationLabel?: string;
  equationLatex?: string;
  anchor?: string;
  section?: string;
  canonicalHash?: string;
}

export interface QuickContractSummary {
  symbol: string;
  category: string;
  domain: string;
  shape: string;
  constraints: string[];
  approved: boolean;
  confidence?: number;
  w3cIntent?: string | null;
}

export interface QuickVerifyDomainObligation {
  obligation_id: string;
  predicate: string;
  expression: string;
  location: string;
  status: string;
  discharged_by?: string[];
  conditions?: string[];
}

export interface QuickVerifyChainStep {
  step_index: number;
  from_formula: string;
  to_formula: string;
  outcome: string;
  error_code?: string | null;
  domain_status?: string;
  duration_ms: number;
  witness?: unknown;
  counterexample?: unknown;
}

export interface QuickVerifyBinderRow {
  name: string;
  type_expr: string;
  bin: 'SOURCE' | 'STANDING' | 'TYPING' | 'RULED' | 'EXCESS';
  citation: string;
}

export interface QuickVerifyLeanAudit {
  declaration_fidelity: 'PASS' | 'FAIL';
  draft_allowlist: 'PASS' | 'FAIL';
  proof_status: 'FROZEN_UNPROVED' | 'PROVED' | 'AUDIT_FAILED';
  kernel_checked: boolean;
  sorry_count: number;
  binder_table: QuickVerifyBinderRow[];
  bin_counts: Record<string, number>;
  failure_reasons: string[];
}

export interface QuickVerifyLeanExport {
  status: 'audited_draft' | 'unsupported';
  theorem_name?: string | null;
  lean_code?: string | null;
  audit?: QuickVerifyLeanAudit | null;
  error_code?: string | null;
  error_message?: string | null;
}

export interface QuickVerifyInferredAssumption {
  symbol: string;
  category: string;
  domain: string;
  shape?: (string | number)[] | null;
  constraints?: string[];
  source: string;
  evidence_span?: string | null;
}

export interface QuickVerifyVerdict {
  outcome: string;
  scope?: string;
  epistemic_track?: 'human_certified' | 'auto_inferred_exploratory';
  inferred_assumptions?: QuickVerifyInferredAssumption[];
  persisted?: boolean;
  error_code?: string | null;
  reason_code?: string | null;
  missing_symbols?: string[];
  duration_ms?: number;
  witness?: unknown;
  counterexample?: unknown;
  domain_status?: string;
  domain_obligations?: QuickVerifyDomainObligation[];
  applied_assumptions?: string[];
  failed_step_index?: number | null;
  steps?: QuickVerifyChainStep[];
  lean_export?: QuickVerifyLeanExport;
  source_formula?: string;
  contract_review_hash?: string | null;
  request_hash?: string;
  job_id?: string;
  replayed?: boolean;
}

export interface QuickWorkbenchReportInput {
  equationId: string;
  paperProvenance?: PaperProvenanceContext;
  contracts?: QuickContractSummary[];
  mode: 'single' | 'chain';
  track: 'certified' | 'auto_inferred';
  proposedFormula?: string;
  chainSteps?: string[];
  result?: QuickVerifyVerdict | null;
  exportedAt?: string;
}

export interface CampaignSpecReportInput {
  candidateId: string;
  activityId: string;
  specId: string;
  specTask?: string;
  specVersion?: number;
  createdAt: string;
  operator: string;
  operatorVersion?: string;
  semantics: 'preserving' | 'approximation' | 'hypothesis_changing';
  compatibilityMappingId: string | null;
  parents: string[];
  sourceProposalId: string | null;
  obligations: {
    name: string;
    status: 'discharged' | 'conditional' | 'unresolved';
  }[];
  reportHash?: string | null;
  bundleHash?: string | null;
  proposalReviewStatus?: 'not_applicable' | 'accepted_for_compilation';
  sourceRefs: {
    equationId: string;
    paperId: string;
    version: number;
    anchor: string;
    url: string;
  }[];
  lineageAssertionIds?: string[];
  checks: {
    checkId: string;
    checkerVersion: string;
    claim: string;
    scope: 'candidate_structure' | 'feature_kernel_identity';
    replayStatus: 'replayed' | 'historical';
    outcome: string;
    typeStatus: string;
    domainStatus: string;
    numericalStatus: string;
    empiricalStatus: string;
  }[];
  policyDecisions: {
    decisionId: string;
    action: string;
    outcome: 'allowed' | 'conditional' | 'denied';
    reasons: string[];
    replayStatus: 'replayed' | 'stored_only';
  }[];
  numericalFixtures?: {
    resultId: string;
    outcome: string;
    seed: number;
    replayStatus: 'replayed' | 'stored_only';
  }[];
  researchCases: {
    resultId: string;
    bindingId: string;
    evaluationRole?: 'legacy_full' | 'search' | 'holdout';
    outcome: 'supported_on_protocol' | 'failed_on_protocol' | 'inconclusive';
    holdoutMean: number | null;
    holdoutCi95Low: number | null;
    holdoutCi95High: number | null;
    claimScope: 'synthetic_operator_only_no_product_claim';
    performanceClaim: false;
    replayStatus: 'replayed' | 'stored_only';
  }[];
  empiricalExperiment?:
    | 'not_run'
    | 'supported_on_protocol'
    | 'failed_on_protocol'
    | 'inconclusive';
  limitations: string[];
  exportedAt?: string;
}

export interface EvolutionCandidateEvaluationSummary {
  evaluationId: string;
  candidateId: string;
  candidateHash: string;
  operator: string;
  semanticsClass: string;
  outcome: string;
  failureReason: string | null;
  dataRole: 'search' | 'validation' | 'holdout';
  metrics: {
    name: string;
    value: number;
    unit: string;
    direction: 'minimize' | 'maximize';
  }[];
}

export interface EvolutionCampaignReportInput {
  evolutionId: string;
  specId: string;
  specHash?: string | null;
  reportHash?: string | null;
  status: 'active' | 'search_stopped' | 'finalists_frozen' | 'stopped';
  searchStopReason: string;
  stopReason: string;
  generation: number;
  comparedCount: number;
  paretoIds: string[];
  finalistIds: string[];
  winnerIds: string[];
  finalistCount?: number;
  winnerCount?: number;
  searchComputeCost?: number | null;
  confirmationComputeCost?: number | null;
  computeUnit?: string | null;
  comparedCandidates?: EvolutionCandidateEvaluationSummary[];
  confirmationEvaluations?: EvolutionCandidateEvaluationSummary[];
  reportSource:
    | 'server_evolution_report'
    | 'summary_fallback_report_unavailable';
  claimScope: 'synthetic_operator_only_no_product_claim';
  exportedAt?: string;
}

export interface ReportBundleOutput {
  filenameBase: string;
  markdown: string;
  latex: string;
}

const LATEX_ESCAPE_MAP: Record<string, string> = {
  '\\': '\\textbackslash{}',
  '{': '\\{',
  '}': '\\}',
  $: '\\$',
  '&': '\\&',
  '#': '\\#',
  '%': '\\%',
  _: '\\_',
  '^': '\\textasciicircum{}',
  '~': '\\textasciitilde{}',
  '<': '\\textless{}',
  '>': '\\textgreater{}',
  '|': '\\textbar{}',
};

export function escapeLatexText(value: string): string {
  return value.replace(/[\\{}$&#%_^~<>|]/g, (char) => LATEX_ESCAPE_MAP[char] ?? char);
}

function latexCode(value: string): string {
  return `\\texttt{${escapeLatexText(value)}}`;
}

type MathDelimiter = '$' | '$$' | '\\(' | '\\[';

type MathSegment =
  | { type: 'text'; content: string }
  | { type: 'math'; delim: MathDelimiter; content: string };

interface ParsedMathExpression {
  balanced: boolean;
  hasDelimiters: boolean;
  segments: MathSegment[];
}

function scanMathSegments(input: string): ParsedMathExpression {
  const segments: MathSegment[] = [];
  let hasDelimiters = false;
  let i = 0;
  let textStart = 0;

  const pushText = (end: number) => {
    if (end > textStart) {
      segments.push({ type: 'text', content: input.slice(textStart, end) });
    }
  };

  while (i < input.length) {
    const ch = input[i]!;
    if (ch === '\\') {
      if (input.startsWith('\\(', i) || input.startsWith('\\[', i)) {
        hasDelimiters = true;
        pushText(i);
        const openDelim: '\\(' | '\\[' = input.startsWith('\\(', i) ? '\\(' : '\\[';
        const closeDelim = openDelim === '\\(' ? '\\)' : '\\]';
        i += 2;
        const mathStart = i;
        let closed = false;
        while (i < input.length) {
          if (input[i] === '\\') {
            if (input.startsWith(closeDelim, i)) {
              segments.push({
                type: 'math',
                delim: openDelim,
                content: input.slice(mathStart, i),
              });
              i += 2;
              textStart = i;
              closed = true;
              break;
            }
            if (
              input.startsWith('\\(', i) ||
              input.startsWith('\\[', i) ||
              input.startsWith('\\)', i) ||
              input.startsWith('\\]', i)
            ) {
              return { balanced: false, hasDelimiters: true, segments: [] };
            }
            i += i + 1 < input.length ? 2 : 1;
            continue;
          }
          if (input[i] === '$') {
            return { balanced: false, hasDelimiters: true, segments: [] };
          }
          i += 1;
        }
        if (!closed) {
          return { balanced: false, hasDelimiters: true, segments: [] };
        }
        continue;
      }

      if (input.startsWith('\\)', i) || input.startsWith('\\]', i)) {
        return { balanced: false, hasDelimiters: true, segments: [] };
      }

      i += i + 1 < input.length ? 2 : 1;
      continue;
    }

    if (ch === '$') {
      hasDelimiters = true;
      pushText(i);
      const openDelim: '$' | '$$' = input.startsWith('$$', i) ? '$$' : '$';
      i += openDelim.length;
      const mathStart = i;
      let closed = false;
      while (i < input.length) {
        if (input[i] === '\\') {
          if (
            input.startsWith('\\(', i) ||
            input.startsWith('\\[', i) ||
            input.startsWith('\\)', i) ||
            input.startsWith('\\]', i)
          ) {
            return { balanced: false, hasDelimiters: true, segments: [] };
          }
          i += i + 1 < input.length ? 2 : 1;
          continue;
        }
        if (input[i] === '$') {
          const isDouble = input.startsWith('$$', i);
          if (openDelim === '$$' && isDouble) {
            segments.push({
              type: 'math',
              delim: '$$',
              content: input.slice(mathStart, i),
            });
            i += 2;
            textStart = i;
            closed = true;
            break;
          }
          if (openDelim === '$' && !isDouble) {
            segments.push({
              type: 'math',
              delim: '$',
              content: input.slice(mathStart, i),
            });
            i += 1;
            textStart = i;
            closed = true;
            break;
          }
          return { balanced: false, hasDelimiters: true, segments: [] };
        }
        i += 1;
      }
      if (!closed) {
        return { balanced: false, hasDelimiters: true, segments: [] };
      }
      continue;
    }

    i += 1;
  }

  pushText(input.length);
  return { balanced: true, hasDelimiters, segments };
}

function sanitizeMathContent(expr: string): string {
  let out = '';
  for (let i = 0; i < expr.length; i += 1) {
    const ch = expr[i]!;
    if (ch === '\\' && i + 1 < expr.length) {
      const next = expr[i + 1]!;
      if (next === '\r' || next === '\n') {
        if (!out.endsWith(' ')) out += ' ';
        if (next === '\r' && expr[i + 2] === '\n') i += 1;
      } else {
        out += ch + next;
      }
      i += 1;
      continue;
    }
    if (ch === '\r' || ch === '\n') {
      if (!out.endsWith(' ')) out += ' ';
      continue;
    }
    if (ch === '%') {
      out += '\\%';
      continue;
    }
    out += ch;
  }
  return out.trim();
}

function stripOuterMathDelimiters(raw: string): string {
  const trimmed = raw.trim();
  const parsed = scanMathSegments(trimmed);
  if (parsed.balanced && parsed.segments.length === 1 && parsed.segments[0]!.type === 'math') {
    return parsed.segments[0]!.content.trim();
  }
  return trimmed;
}

function classifyMathExpression(raw: string):
  | { kind: 'pure'; math: string }
  | { kind: 'mixed'; textWithInlineMath: string } {
  const trimmed = raw.trim();
  const parsed = scanMathSegments(trimmed);
  if (
    parsed.balanced &&
    (!parsed.hasDelimiters || (parsed.segments.length === 1 && parsed.segments[0]!.type === 'math'))
  ) {
    return {
      kind: 'pure',
      math: sanitizeMathContent(stripOuterMathDelimiters(trimmed)),
    };
  }
  if (!parsed.balanced) {
    return {
      kind: 'mixed',
      textWithInlineMath: escapeLatexText(trimmed.replace(/\r?\n+/g, ' ')),
    };
  }
  const rendered = parsed.segments
    .map((seg) => {
      if (seg.type === 'text') {
        return escapeLatexText(seg.content.replace(/\r?\n+/g, ' '));
      }
      const inner = sanitizeMathContent(seg.content);
      return inner ? `$${inner}$` : '';
    })
    .join('');
  return { kind: 'mixed', textWithInlineMath: rendered };
}

function renderLatexAlignExpr(raw: string): string {
  const classified = classifyMathExpression(raw);
  return classified.kind === 'pure'
    ? classified.math
    : `\\text{${classified.textWithInlineMath}}`;
}

function formatMarkdownCodeBlock(code: string, lang: string): string {
  const matches = code.match(/`+/g);
  const longestRun = matches ? Math.max(...matches.map((m) => m.length)) : 0;
  const fence = '`'.repeat(Math.max(3, longestRun + 1));
  return `${fence}${lang}\n${code}\n${fence}`;
}

function resolveLeanProofStatus(audit: QuickVerifyLeanAudit): string {
  if (
    audit.proof_status === 'PROVED' &&
    (audit.kernel_checked !== true ||
      audit.sorry_count > 0 ||
      (audit.declaration_fidelity && audit.declaration_fidelity !== 'PASS'))
  ) {
    return 'UNVERIFIED_AUDIT_MISMATCH (reported PROVED without kernel_checked & 0 sorry)';
  }
  return audit.proof_status;
}

function sanitizeVerbatim(value: string): string {
  return value.replace(/\\end\{verbatim\}/gi, '\\end {verbatim}');
}

function sanitizeFilenamePart(value: string, fallback = 'report'): string {
  const cleaned = value
    .trim()
    .replace(/[^a-zA-Z0-9._-]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^[._-]+|[._-]+$/g, '');
  return cleaned || fallback;
}

function escapeMdCell(value: string): string {
  return value.replace(/\|/g, '\\|').replace(/\r?\n/g, ' ');
}

function formatJsonCode(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function buildQuickWorkbenchReport(
  input: QuickWorkbenchReportInput,
): ReportBundleOutput {
  const exportedAt = input.exportedAt ?? new Date().toISOString();
  const prov = input.paperProvenance;
  const result = input.result ?? null;
  const isExploratory =
    result?.epistemic_track === 'auto_inferred_exploratory' ||
    (!result && input.track === 'auto_inferred');
  const sourceLatex = (
    prov?.equationLatex ??
    result?.source_formula ??
    ''
  ).trim();
  const contracts = input.contracts ?? [];
  const proposedFormula = input.proposedFormula?.trim() ?? '';
  const chainSteps = (input.chainSteps ?? []).map((s) => s.trim()).filter(Boolean);

  const paperPart = prov?.paperId
    ? `${sanitizeFilenamePart(prov.paperId)}-v${sanitizeFilenamePart(prov.version || '1')}`
    : 'standalone';
  const eqPart = sanitizeFilenamePart(input.equationId.slice(0, 24), 'equation');
  const filenameBase = `fgl-quick-${paperPart}-${eqPart}`;

  const epistemicBadges = ['ad-hoc check · not frozen campaign (ad_hoc_check_not_frozen_campaign)'];
  if (!result) {
    epistemicBadges.push('PRE-CHECK DRAFT · NOT VERIFIED');
  }
  if (isExploratory) {
    epistemicBadges.push('AUTO-INFERRED CONTEXT · UNREVIEWED · EXPLORATORY ONLY (persisted: false)');
  } else if (result?.epistemic_track === 'human_certified') {
    epistemicBadges.push('Human-reviewed ad-hoc track (not a frozen campaign)');
  }

  // --- Markdown ---
  const md: string[] = [
    '# FormulaGraph Lab — Quick Workbench Report',
    '',
    `- **Exported at**: \`${exportedAt}\``,
    `- **Epistemic boundary**: ${epistemicBadges.join(' | ')}`,
    `- **Check mode**: \`${input.mode}\` | **Track**: \`${input.track}\``,
    `- **epistemic_track**: ${result?.epistemic_track ?? 'not reported (no completed receipt)'}`,
    '',
    '## Provenance',
    '',
    `- **Paper ID**: ${prov?.paperId ? `\`${prov.paperId}\` (v${prov.version || '1'})` : 'Not provided (standalone inspector)'}`,
  ];
  if (prov?.title) md.push(`- **Title**: ${prov.title}`);
  if (prov?.sourceUrl) md.push(`- **Source URL**: ${prov.sourceUrl}`);
  if (prov?.sourceSha256) md.push(`- **source_sha256**: \`${prov.sourceSha256}\``);
  md.push(`- **Equation ID**: \`${input.equationId}\``);
  if (prov?.equationLabel) md.push(`- **Equation label**: ${prov.equationLabel}`);
  if (prov?.section) md.push(`- **Section**: ${prov.section}`);
  if (prov?.anchor) md.push(`- **Source anchor**: \`${prov.anchor}\``);
  if (prov?.canonicalHash) md.push(`- **canonicalHash**: \`${prov.canonicalHash}\``);

  if (sourceLatex) {
    const classifiedSource = classifyMathExpression(sourceLatex);
    if (classifiedSource.kind === 'pure') {
      md.push('', '### Source Equation', '', '$$', classifiedSource.math, '$$');
    } else {
      md.push('', '### Source Equation', '', sourceLatex);
    }
  }

  md.push('', '## Symbol Contracts', '');
  if (contracts.length > 0) {
    md.push(
      '| Symbol | Category | Domain | Shape | Constraints | Review State |',
      '| --- | --- | --- | --- | --- | --- |',
    );
    for (const c of contracts) {
      const reviewState = c.approved
        ? 'Reviewed'
        : `Draft${typeof c.confidence === 'number' ? ` (${c.confidence.toFixed(2)})` : ''}`;
      md.push(
        `| \`${escapeMdCell(c.symbol)}\` | ${escapeMdCell(c.category)} | ${escapeMdCell(c.domain)} | ${escapeMdCell(c.shape || '—')} | ${escapeMdCell(c.constraints.join('; ') || '—')} | ${escapeMdCell(reviewState)} |`,
      );
    }
  } else {
    md.push('_No symbol contracts loaded in Batch Review._');
  }

  if (result?.applied_assumptions?.length) {
    md.push('', '### Applied Assumptions', '');
    for (const item of result.applied_assumptions) {
      md.push(`- \`${item}\``);
    }
  }

  if (result?.inferred_assumptions?.length) {
    md.push(
      '',
      '### Inferred Assumptions (AUTO-INFERRED CONTEXT · UNREVIEWED · EXPLORATORY ONLY)',
      '',
    );
    for (const item of result.inferred_assumptions) {
      md.push(
        `- \`${item.symbol}\`: ${item.category}/${item.domain} (source: \`${item.source}\`${item.evidence_span ? ` — "${item.evidence_span}"` : ''})`,
      );
    }
  }

  md.push('', '## Derivation / Rewrite Check', '');
  if (!result) {
    md.push('- **Status**: `PRE-CHECK DRAFT · NOT VERIFIED` (draft input; not checked in sandbox)');
    if (input.mode === 'single') {
      if (proposedFormula) {
        const classifiedProposed = classifyMathExpression(proposedFormula);
        md.push(
          classifiedProposed.kind === 'pure'
            ? `- **Draft proposed rewrite**:\n\n$$\n${classifiedProposed.math}\n$$`
            : `- **Draft proposed rewrite**: ${proposedFormula}`,
        );
      } else {
        md.push('- **Draft proposed rewrite**: _None entered yet._');
      }
    } else if (chainSteps.length > 0) {
      md.push('- **Draft derivation steps**:');
      chainSteps.forEach((step, idx) => {
        md.push(`  ${idx + 1}. \`${step}\``);
      });
    } else {
      md.push('- **Draft derivation steps**: _None entered yet._');
    }
  } else {
    md.push(`- **Outcome**: \`${result.outcome}\``);
    if (result.duration_ms !== undefined) md.push(`- **Duration**: ${result.duration_ms} ms`);
    if (result.reason_code) md.push(`- **Reason code**: \`${result.reason_code}\``);
    if (result.error_code) md.push(`- **Error code**: \`${result.error_code}\``);
    if (result.missing_symbols?.length) {
      md.push(`- **Missing symbols**: ${result.missing_symbols.map((s) => `\`${s}\``).join(', ')}`);
    }
    if (result.failed_step_index != null) {
      md.push(`- **Failed step index**: ${result.failed_step_index}`);
    }
    if (result.contract_review_hash) {
      md.push(`- **contract_review_hash**: \`${result.contract_review_hash}\``);
    }
    if (result.request_hash) md.push(`- **request_hash**: \`${result.request_hash}\``);
    if (result.job_id) md.push(`- **job_id**: \`${result.job_id}\``);
    if (result.replayed !== undefined) md.push(`- **replayed**: \`${String(result.replayed)}\``);

    if (result.steps?.length) {
      md.push('', '### Checked Derivation Steps', '');
      for (const step of result.steps) {
        md.push(
          `- **Step ${step.step_index}** (\`${step.outcome}\`${step.domain_status ? `, domain: \`${step.domain_status}\`` : ''}, ${step.duration_ms} ms): \`${step.from_formula}\` -> \`${step.to_formula}\``,
        );
        if (step.error_code) md.push(`  - Error code: \`${step.error_code}\``);
        if (step.witness != null) {
          md.push('  - Witness:', '', formatMarkdownCodeBlock(formatJsonCode(step.witness), 'json'));
        }
        if (step.counterexample != null) {
          md.push('  - Counterexample:', '', formatMarkdownCodeBlock(formatJsonCode(step.counterexample), 'json'));
        }
      }
    } else if (input.mode === 'single' && proposedFormula) {
      md.push(
        '',
        '### Checked Rewrite',
        '',
        sourceLatex
          ? `\`${stripOuterMathDelimiters(sourceLatex)}\` -> \`${stripOuterMathDelimiters(proposedFormula)}\``
          : `Proposed rewrite: \`${stripOuterMathDelimiters(proposedFormula)}\``,
      );
    }

    if (result.witness != null) {
      md.push('', '### Witness', '', formatMarkdownCodeBlock(formatJsonCode(result.witness), 'json'));
    }
    if (result.counterexample != null) {
      md.push('', '### Counterexample', '', formatMarkdownCodeBlock(formatJsonCode(result.counterexample), 'json'));
    }
  }

  if (result?.domain_status || result?.domain_obligations?.length) {
    md.push('', '## Domain Status & Obligations', '');
    if (result.domain_status) {
      md.push(`- **Domain status**: \`${result.domain_status}\``);
    }
    if (result.domain_obligations?.length) {
      md.push(
        '',
        '| Obligation ID | Predicate | Expression | Location | Status | Details |',
        '| --- | --- | --- | --- | --- | --- |',
      );
      for (const ob of result.domain_obligations) {
        const details = [
          ob.discharged_by?.length ? `discharged_by: ${ob.discharged_by.join(', ')}` : '',
          ob.conditions?.length ? `conditions: ${ob.conditions.join('; ')}` : '',
        ]
          .filter(Boolean)
          .join(' | ');
        md.push(
          `| \`${escapeMdCell(ob.obligation_id)}\` | ${escapeMdCell(ob.predicate)} | \`${escapeMdCell(ob.expression)}\` | ${escapeMdCell(ob.location)} | \`${escapeMdCell(ob.status)}\` | ${escapeMdCell(details || '—')} |`,
        );
      }
    }
  }

  if (result?.lean_export) {
    const lean = result.lean_export;
    md.push('', '## Lean 4 Statement Audit Draft', '');
    md.push(`- **Export status**: \`${lean.status}\``);
    if (lean.theorem_name) md.push(`- **Theorem name**: \`${lean.theorem_name}\``);
    if (lean.error_code) md.push(`- **Error**: \`${lean.error_code}\` — ${lean.error_message ?? ''}`);
    if (lean.audit) {
      const safeProofStatus = resolveLeanProofStatus(lean.audit);
      md.push(
        `- **proof_status**: \`${safeProofStatus}\``,
        `- **declaration_fidelity**: \`${lean.audit.declaration_fidelity}\``,
        `- **draft_allowlist**: \`${lean.audit.draft_allowlist}\``,
        `- **kernel_checked**: \`${String(lean.audit.kernel_checked)}\``,
        `- **sorry_count**: ${lean.audit.sorry_count}`,
      );
      if (lean.audit.failure_reasons.length) {
        md.push(`- **failure_reasons**: ${lean.audit.failure_reasons.join('; ')}`);
      }
      if (lean.audit.binder_table.length) {
        md.push('', '| Binder | Type | Bin | Citation |', '| --- | --- | --- | --- |');
        for (const row of lean.audit.binder_table) {
          md.push(
            `| \`${escapeMdCell(row.name)}\` | \`${escapeMdCell(row.type_expr)}\` | \`${escapeMdCell(row.bin)}\` | \`${escapeMdCell(row.citation)}\` |`,
          );
        }
      }
    }
    if (lean.lean_code) {
      md.push('', formatMarkdownCodeBlock(lean.lean_code.trimEnd(), 'lean'));
    }
  }

  // --- LaTeX ---
  const tex: string[] = [
    '% Requires: \\usepackage{amsmath,amssymb,booktabs}',
    '\\section*{FormulaGraph Lab --- Quick Workbench Report}',
    '\\begin{itemize}',
    `  \\item \\textbf{Exported at:} ${latexCode(exportedAt)}`,
    `  \\item \\textbf{Epistemic boundary:} ${epistemicBadges.map((b) => escapeLatexText(b)).join('; ')}`,
    `  \\item \\textbf{Epistemic track:} ${escapeLatexText(result?.epistemic_track ?? 'not reported (no completed receipt)')}`,
    `  \\item \\textbf{Mode / Track:} ${latexCode(input.mode)} / ${latexCode(input.track)}`,
    '\\end{itemize}',
    '',
    '\\subsection*{Provenance}',
    '\\begin{itemize}',
    `  \\item \\textbf{Paper ID:} ${prov?.paperId ? `${latexCode(prov.paperId)} (v${escapeLatexText(prov.version || '1')})` : 'Not provided (standalone inspector)'}`,
  ];
  if (prov?.title) tex.push(`  \\item \\textbf{Title:} ${escapeLatexText(prov.title)}`);
  if (prov?.sourceUrl) tex.push(`  \\item \\textbf{Source URL:} ${latexCode(prov.sourceUrl)}`);
  if (prov?.sourceSha256) tex.push(`  \\item \\textbf{source\\_sha256:} ${latexCode(prov.sourceSha256)}`);
  tex.push(`  \\item \\textbf{Equation ID:} ${latexCode(input.equationId)}`);
  if (prov?.equationLabel) tex.push(`  \\item \\textbf{Equation label:} ${escapeLatexText(prov.equationLabel)}`);
  if (prov?.section) tex.push(`  \\item \\textbf{Section:} ${escapeLatexText(prov.section)}`);
  if (prov?.anchor) tex.push(`  \\item \\textbf{Source anchor:} ${latexCode(prov.anchor)}`);
  if (prov?.canonicalHash) tex.push(`  \\item \\textbf{canonicalHash:} ${latexCode(prov.canonicalHash)}`);
  tex.push('\\end{itemize}');

  if (sourceLatex) {
    const classifiedSource = classifyMathExpression(sourceLatex);
    if (classifiedSource.kind === 'pure') {
      tex.push('', '\\begin{equation}', classifiedSource.math, '\\end{equation}');
    } else {
      tex.push('', classifiedSource.textWithInlineMath);
    }
  }

  tex.push('', '\\subsection*{Symbol Contracts}');
  if (contracts.length > 0) {
    tex.push(
      '\\begin{tabular}{llllll}',
      '\\toprule',
      'Symbol & Category & Domain & Shape & Constraints & Review State \\\\',
      '\\midrule',
    );
    for (const c of contracts) {
      const reviewState = c.approved
        ? 'Reviewed'
        : `Draft${typeof c.confidence === 'number' ? ` (${c.confidence.toFixed(2)})` : ''}`;
      tex.push(
        `${latexCode(c.symbol)} & ${escapeLatexText(c.category)} & ${escapeLatexText(c.domain)} & ${escapeLatexText(c.shape || '---')} & ${escapeLatexText(c.constraints.join('; ') || '---')} & ${escapeLatexText(reviewState)} \\\\`,
      );
    }
    tex.push('\\bottomrule', '\\end{tabular}');
  } else {
    tex.push('No symbol contracts loaded in Batch Review.');
  }

  if (result?.applied_assumptions?.length) {
    tex.push('', '\\paragraph*{Applied Assumptions}', '\\begin{itemize}');
    for (const item of result.applied_assumptions) {
      tex.push(`  \\item ${latexCode(item)}`);
    }
    tex.push('\\end{itemize}');
  }

  if (result?.inferred_assumptions?.length) {
    tex.push(
      '',
      '\\paragraph*{Inferred Assumptions (AUTO-INFERRED CONTEXT \\textperiodcentered{} UNREVIEWED \\textperiodcentered{} EXPLORATORY ONLY)}',
      '\\begin{itemize}',
    );
    for (const item of result.inferred_assumptions) {
      tex.push(
        `  \\item ${latexCode(item.symbol)}: ${escapeLatexText(item.category)}/${escapeLatexText(item.domain)} (source: ${latexCode(item.source)}${item.evidence_span ? ` --- "${escapeLatexText(item.evidence_span)}"` : ''})`,
      );
    }
    tex.push('\\end{itemize}');
  }

  tex.push('', '\\subsection*{Derivation / Rewrite Check}');
  if (!result) {
    tex.push(
      `\\textbf{Status:} ${latexCode('PRE-CHECK DRAFT · NOT VERIFIED')} (draft input; not checked in sandbox).`,
    );
    if (input.mode === 'single' && proposedFormula) {
      const classifiedProposed = classifyMathExpression(proposedFormula);
      if (classifiedProposed.kind === 'pure') {
        tex.push('', '\\[', classifiedProposed.math, '\\]');
      } else {
        tex.push('', `\\textbf{Proposed rewrite:} ${classifiedProposed.textWithInlineMath}`);
      }
    } else if (input.mode === 'chain' && chainSteps.length > 0) {
      tex.push('', '\\begin{align*}');
      chainSteps.forEach((step, idx) => {
        const suffix = idx < chainSteps.length - 1 ? ' \\\\' : '';
        tex.push(`  \\text{Step ${idx + 1}: } & ${renderLatexAlignExpr(step)}${suffix}`);
      });
      tex.push('\\end{align*}');
    }
  } else {
    tex.push('\\begin{itemize}');
    tex.push(`  \\item \\textbf{Outcome:} ${latexCode(result.outcome)}`);
    if (result.duration_ms !== undefined) tex.push(`  \\item \\textbf{Duration:} ${result.duration_ms} ms`);
    if (result.reason_code) tex.push(`  \\item \\textbf{Reason code:} ${latexCode(result.reason_code)}`);
    if (result.error_code) tex.push(`  \\item \\textbf{Error code:} ${latexCode(result.error_code)}`);
    if (result.missing_symbols?.length) {
      tex.push(`  \\item \\textbf{Missing symbols:} ${result.missing_symbols.map((s) => latexCode(s)).join(', ')}`);
    }
    if (result.failed_step_index != null) {
      tex.push(`  \\item \\textbf{Failed step index:} ${result.failed_step_index}`);
    }
    if (result.contract_review_hash) {
      tex.push(`  \\item \\textbf{contract\\_review\\_hash:} ${latexCode(result.contract_review_hash)}`);
    }
    if (result.request_hash) tex.push(`  \\item \\textbf{request\\_hash:} ${latexCode(result.request_hash)}`);
    if (result.job_id) tex.push(`  \\item \\textbf{job\\_id:} ${latexCode(result.job_id)}`);
    if (result.replayed !== undefined) tex.push(`  \\item \\textbf{replayed:} ${latexCode(String(result.replayed))}`);
    tex.push('\\end{itemize}');

    if (result.steps?.length) {
      tex.push('', '\\begin{align*}');
      result.steps.forEach((step, idx) => {
        const suffix = idx < result.steps!.length - 1 ? ' \\\\' : '';
        tex.push(
          `  \\text{Step ${step.step_index} (${escapeLatexText(step.outcome)}): } & ${renderLatexAlignExpr(step.from_formula)} \\implies ${renderLatexAlignExpr(step.to_formula)}${suffix}`,
        );
      });
      tex.push('\\end{align*}');
      for (const step of result.steps) {
        if (step.witness != null || step.counterexample != null || step.error_code || step.domain_status) {
          tex.push(
            `\\paragraph*{Step ${step.step_index} Details} outcome=${latexCode(step.outcome)}${step.domain_status ? `, domain=${latexCode(step.domain_status)}` : ''}${step.error_code ? `, error=${latexCode(step.error_code)}` : ''}.`,
          );
          if (step.witness != null) {
            tex.push('\\begin{verbatim}', sanitizeVerbatim(formatJsonCode(step.witness)), '\\end{verbatim}');
          }
          if (step.counterexample != null) {
            tex.push('\\begin{verbatim}', sanitizeVerbatim(formatJsonCode(step.counterexample)), '\\end{verbatim}');
          }
        }
      }
    } else if (input.mode === 'single' && proposedFormula) {
      const classifiedProposed = classifyMathExpression(proposedFormula);
      if (sourceLatex) {
        const classifiedSource = classifyMathExpression(sourceLatex);
        if (classifiedSource.kind === 'pure' && classifiedProposed.kind === 'pure') {
          tex.push('', '\\[', `${classifiedSource.math} \\implies ${classifiedProposed.math}`, '\\]');
        } else {
          const srcPart =
            classifiedSource.kind === 'pure'
              ? `$${classifiedSource.math}$`
              : classifiedSource.textWithInlineMath;
          const propPart =
            classifiedProposed.kind === 'pure'
              ? `$${classifiedProposed.math}$`
              : classifiedProposed.textWithInlineMath;
          tex.push('', `${srcPart} $\\implies$ ${propPart}`);
        }
      } else if (classifiedProposed.kind === 'pure') {
        tex.push('', '\\[', classifiedProposed.math, '\\]');
      } else {
        tex.push('', classifiedProposed.textWithInlineMath);
      }
    }

    if (result.witness != null) {
      tex.push('', '\\paragraph*{Witness}', '\\begin{verbatim}', sanitizeVerbatim(formatJsonCode(result.witness)), '\\end{verbatim}');
    }
    if (result.counterexample != null) {
      tex.push('', '\\paragraph*{Counterexample}', '\\begin{verbatim}', sanitizeVerbatim(formatJsonCode(result.counterexample)), '\\end{verbatim}');
    }
  }

  if (result?.domain_status || result?.domain_obligations?.length) {
    tex.push('', '\\subsection*{Domain Status \\& Obligations}');
    if (result.domain_status) {
      tex.push(`\\textbf{Domain status:} ${latexCode(result.domain_status)}.`);
    }
    if (result.domain_obligations?.length) {
      tex.push(
        '',
        '\\begin{tabular}{llllll}',
        '\\toprule',
        'ID & Predicate & Expression & Location & Status & Details \\\\',
        '\\midrule',
      );
      for (const ob of result.domain_obligations) {
        const details = [
          ob.discharged_by?.length ? `discharged_by: ${ob.discharged_by.join(', ')}` : '',
          ob.conditions?.length ? `conditions: ${ob.conditions.join('; ')}` : '',
        ]
          .filter(Boolean)
          .join(' | ');
        tex.push(
          `${latexCode(ob.obligation_id)} & ${escapeLatexText(ob.predicate)} & ${latexCode(ob.expression)} & ${escapeLatexText(ob.location)} & ${latexCode(ob.status)} & ${escapeLatexText(details || '---')} \\\\`,
        );
      }
      tex.push('\\bottomrule', '\\end{tabular}');
    }
  }

  if (result?.lean_export) {
    const lean = result.lean_export;
    tex.push('', '\\subsection*{Lean 4 Statement Audit Draft}', '\\begin{itemize}');
    tex.push(`  \\item \\textbf{Export status:} ${latexCode(lean.status)}`);
    if (lean.theorem_name) tex.push(`  \\item \\textbf{Theorem name:} ${latexCode(lean.theorem_name)}`);
    if (lean.error_code) {
      tex.push(`  \\item \\textbf{Error:} ${latexCode(lean.error_code)} --- ${escapeLatexText(lean.error_message ?? '')}`);
    }
    if (lean.audit) {
      const safeProofStatus = resolveLeanProofStatus(lean.audit);
      tex.push(
        `  \\item \\textbf{proof\\_status:} ${latexCode(safeProofStatus)}`,
        `  \\item \\textbf{declaration\\_fidelity:} ${latexCode(lean.audit.declaration_fidelity)}`,
        `  \\item \\textbf{draft\\_allowlist:} ${latexCode(lean.audit.draft_allowlist)}`,
        `  \\item \\textbf{kernel\\_checked:} ${latexCode(String(lean.audit.kernel_checked))}`,
        `  \\item \\textbf{sorry\\_count:} ${lean.audit.sorry_count}`,
      );
      if (lean.audit.failure_reasons.length) {
        tex.push(`  \\item \\textbf{failure\\_reasons:} ${escapeLatexText(lean.audit.failure_reasons.join('; '))}`);
      }
    }
    tex.push('\\end{itemize}');
    if (lean.audit?.binder_table.length) {
      tex.push(
        '',
        '\\begin{tabular}{llll}',
        '\\toprule',
        'Binder & Type & Bin & Citation \\\\',
        '\\midrule',
      );
      for (const row of lean.audit.binder_table) {
        tex.push(
          `${latexCode(row.name)} & ${latexCode(row.type_expr)} & ${latexCode(row.bin)} & ${latexCode(row.citation)} \\\\`,
        );
      }
      tex.push('\\bottomrule', '\\end{tabular}');
    }
    if (lean.lean_code) {
      tex.push('', '\\begin{verbatim}', sanitizeVerbatim(lean.lean_code.trimEnd()), '\\end{verbatim}');
    }
  }

  return {
    filenameBase,
    markdown: `${md.join('\n')}\n`,
    latex: `${tex.join('\n')}\n`,
  };
}

export function buildCampaignSpecReport(
  input: CampaignSpecReportInput,
): ReportBundleOutput {
  const exportedAt = input.exportedAt ?? new Date().toISOString();
  const reportHash = input.reportHash?.trim() || 'not_loaded';
  const bundleHash = input.bundleHash?.trim() || 'not_loaded';
  const mappingId = input.compatibilityMappingId?.trim() || 'none';
  const filenameBase = `fgl-campaign-${sanitizeFilenamePart(input.candidateId, 'candidate')}-${sanitizeFilenamePart(input.activityId, 'activity')}`;

  const md: string[] = [
    '# FormulaGraph Lab — Campaign / Spec Replay Report',
    '',
    `- **Exported at**: \`${exportedAt}\``,
    '- **Scope**: `compiler_replay_only` | **Claim boundary**: `synthetic_operator_only_no_product_claim`',
    '- **Candidate status**: Recorded compiler transformation; does not establish general mathematical correctness or product performance.',
    '',
    '## Identifiers & Integrity Hashes',
    '',
    `- **candidateId**: \`${input.candidateId}\``,
    `- **activityId**: \`${input.activityId}\``,
    `- **specId**: \`${input.specId}\`${input.specVersion !== undefined ? ` (v${input.specVersion})` : ''}`,
    ...(input.specTask ? [`- **ProblemSpec task**: ${input.specTask}`] : []),
    `- **createdAt**: \`${input.createdAt}\``,
    `- **operator**: \`${input.operator}\`${input.operatorVersion ? ` v${input.operatorVersion}` : ''} (${input.semantics})`,
    `- **compatibilityMappingId**: \`${mappingId}\``,
    `- **sourceProposalId**: \`${input.sourceProposalId ?? 'none'}\``,
    `- **parents**: ${input.parents.length ? input.parents.map((p) => `\`${p}\``).join(', ') : 'none'}`,
    ...(input.proposalReviewStatus ? [`- **proposalReviewStatus**: \`${input.proposalReviewStatus}\``] : []),
    `- **reportHash**: \`${reportHash}\``,
    `- **bundleHash**: \`${bundleHash}\``,
    ...(input.lineageAssertionIds?.length
      ? [`- **lineageAssertionIds**: ${input.lineageAssertionIds.map((id) => `\`${id}\``).join(', ')}`]
      : []),
    ...(input.empiricalExperiment ? [`- **empiricalExperiment**: \`${input.empiricalExperiment}\``] : []),
  ];

  md.push('', '## Source References', '');
  if (input.sourceRefs.length) {
    md.push('| Paper | Version | Anchor | Equation ID | URL |', '| --- | --- | --- | --- | --- |');
    for (const ref of input.sourceRefs) {
      md.push(
        `| \`${escapeMdCell(ref.paperId)}\` | ${ref.version} | \`${escapeMdCell(ref.anchor)}\` | \`${escapeMdCell(ref.equationId)}\` | ${escapeMdCell(ref.url)} |`,
      );
    }
  } else {
    md.push('_No source references recorded._');
  }

  md.push('', '## Domain Obligations', '');
  if (input.obligations.length) {
    md.push('| Obligation | Status |', '| --- | --- |');
    for (const ob of input.obligations) {
      md.push(`| ${escapeMdCell(ob.name)} | \`${escapeMdCell(ob.status)}\` |`);
    }
  } else {
    md.push('_No obligations recorded._');
  }

  md.push('', '## Scoped Checks', '');
  if (input.checks.length) {
    for (const check of input.checks) {
      md.push(
        `- \`${check.checkId}\` (${check.checkerVersion}, \`${check.replayStatus}\`): outcome=\`${check.outcome}\`, scope=\`${check.scope}\`, type=\`${check.typeStatus}\`, domain=\`${check.domainStatus}\`, numerical=\`${check.numericalStatus}\`, empirical=\`${check.empiricalStatus}\` — ${check.claim}`,
      );
    }
  } else {
    md.push('_No checker result recorded._');
  }

  md.push('', '## Policy Decisions (Not Mathematical Judgments)', '');
  if (input.policyDecisions.length) {
    for (const dec of input.policyDecisions) {
      md.push(
        `- \`${dec.decisionId}\` (\`${dec.action}\`, \`${dec.replayStatus}\`): outcome=\`${dec.outcome}\` — reasons: ${dec.reasons.join('; ') || 'none'}`,
      );
    }
  } else {
    md.push('_No policy decision recorded._');
  }

  if (input.numericalFixtures?.length) {
    md.push('', '## Synthetic Diagnostic Fixtures (Not Empirical Evidence)', '');
    for (const fix of input.numericalFixtures) {
      md.push(`- \`${fix.resultId}\`: outcome=\`${fix.outcome}\`, seed=${fix.seed}, replay=\`${fix.replayStatus}\``);
    }
  }

  md.push('', '## Registered CPU Research Cases', '');
  if (input.researchCases.length) {
    for (const rc of input.researchCases) {
      const holdoutText =
        rc.evaluationRole === 'search'
          ? 'Search/validation only · holdout locked'
          : `Holdout mean=${rc.holdoutMean ?? 'n/a'}, CI95=[${rc.holdoutCi95Low ?? 'n/a'}, ${rc.holdoutCi95High ?? 'n/a'}]`;
      md.push(
        `- \`${rc.resultId}\` (binding \`${rc.bindingId}\`, role=\`${rc.evaluationRole ?? 'legacy_full'}\`, replay=\`${rc.replayStatus}\`): outcome=\`${rc.outcome}\`, ${holdoutText}, claimScope=\`${rc.claimScope}\``,
      );
    }
  } else {
    md.push('_No registered CPU research cases recorded._');
  }

  md.push('', '## Limitations', '');
  for (const lim of input.limitations) {
    md.push(`- ${lim}`);
  }

  // --- LaTeX ---
  const tex: string[] = [
    '% Requires: \\usepackage{amsmath,amssymb,booktabs}',
    '\\section*{FormulaGraph Lab --- Campaign / Spec Replay Report}',
    '\\begin{itemize}',
    `  \\item \\textbf{Exported at:} ${latexCode(exportedAt)}`,
    `  \\item \\textbf{Scope:} ${latexCode('compiler_replay_only')} \\textperiodcentered{} \\textbf{Claim boundary:} ${latexCode('synthetic_operator_only_no_product_claim')}`,
    '  \\item Compiler replay reproduces recorded transformation inputs; it does not establish general mathematical correctness or product performance.',
    '\\end{itemize}',
    '',
    '\\subsection*{Identifiers \\& Integrity Hashes}',
    '\\begin{itemize}',
    `  \\item \\textbf{candidateId:} ${latexCode(input.candidateId)}`,
    `  \\item \\textbf{activityId:} ${latexCode(input.activityId)}`,
    `  \\item \\textbf{specId:} ${latexCode(input.specId)}${input.specVersion !== undefined ? ` (v${input.specVersion})` : ''}`,
    ...(input.specTask ? [`  \\item \\textbf{ProblemSpec task:} ${escapeLatexText(input.specTask)}`] : []),
    `  \\item \\textbf{createdAt:} ${latexCode(input.createdAt)}`,
    `  \\item \\textbf{operator:} ${latexCode(input.operator)}${input.operatorVersion ? ` v${escapeLatexText(input.operatorVersion)}` : ''} (${escapeLatexText(input.semantics)})`,
    `  \\item \\textbf{compatibilityMappingId:} ${latexCode(mappingId)}`,
    `  \\item \\textbf{sourceProposalId:} ${latexCode(input.sourceProposalId ?? 'none')}`,
    `  \\item \\textbf{parents:} ${input.parents.length ? input.parents.map((p) => latexCode(p)).join(', ') : 'none'}`,
    ...(input.proposalReviewStatus ? [`  \\item \\textbf{proposalReviewStatus:} ${latexCode(input.proposalReviewStatus)}`] : []),
    `  \\item \\textbf{reportHash:} ${latexCode(reportHash)}`,
    `  \\item \\textbf{bundleHash:} ${latexCode(bundleHash)}`,
    ...(input.lineageAssertionIds?.length
      ? [`  \\item \\textbf{lineageAssertionIds:} ${input.lineageAssertionIds.map((id) => latexCode(id)).join(', ')}`]
      : []),
    ...(input.empiricalExperiment ? [`  \\item \\textbf{empiricalExperiment:} ${latexCode(input.empiricalExperiment)}`] : []),
    '\\end{itemize}',
  ];

  tex.push('', '\\subsection*{Source References}');
  if (input.sourceRefs.length) {
    tex.push(
      '\\begin{tabular}{lllll}',
      '\\toprule',
      'Paper & Version & Anchor & Equation ID & URL \\\\',
      '\\midrule',
    );
    for (const ref of input.sourceRefs) {
      tex.push(
        `${latexCode(ref.paperId)} & ${ref.version} & ${latexCode(ref.anchor)} & ${latexCode(ref.equationId)} & ${latexCode(ref.url)} \\\\`,
      );
    }
    tex.push('\\bottomrule', '\\end{tabular}');
  } else {
    tex.push('No source references recorded.');
  }

  tex.push('', '\\subsection*{Domain Obligations}');
  if (input.obligations.length) {
    tex.push(
      '\\begin{tabular}{ll}',
      '\\toprule',
      'Obligation & Status \\\\',
      '\\midrule',
    );
    for (const ob of input.obligations) {
      tex.push(`${escapeLatexText(ob.name)} & ${latexCode(ob.status)} \\\\`);
    }
    tex.push('\\bottomrule', '\\end{tabular}');
  } else {
    tex.push('No obligations recorded.');
  }

  tex.push('', '\\subsection*{Scoped Checks}');
  if (input.checks.length) {
    tex.push('\\begin{itemize}');
    for (const check of input.checks) {
      tex.push(
        `  \\item ${latexCode(check.checkId)} (${escapeLatexText(check.checkerVersion)}, ${latexCode(check.replayStatus)}): outcome=${latexCode(check.outcome)}, scope=${latexCode(check.scope)}, type=${latexCode(check.typeStatus)}, domain=${latexCode(check.domainStatus)}, numerical=${latexCode(check.numericalStatus)}, empirical=${latexCode(check.empiricalStatus)} --- ${escapeLatexText(check.claim)}`,
      );
    }
    tex.push('\\end{itemize}');
  } else {
    tex.push('No checker result recorded.');
  }

  tex.push('', '\\subsection*{Policy Decisions}');
  if (input.policyDecisions.length) {
    tex.push('\\begin{itemize}');
    for (const dec of input.policyDecisions) {
      tex.push(
        `  \\item ${latexCode(dec.decisionId)} (${latexCode(dec.action)}, ${latexCode(dec.replayStatus)}): outcome=${latexCode(dec.outcome)} --- ${escapeLatexText(dec.reasons.join('; ') || 'none')}`,
      );
    }
    tex.push('\\end{itemize}');
  } else {
    tex.push('No policy decision recorded.');
  }

  if (input.numericalFixtures?.length) {
    tex.push('', '\\subsection*{Synthetic Diagnostic Fixtures}', '\\begin{itemize}');
    for (const fix of input.numericalFixtures) {
      tex.push(`  \\item ${latexCode(fix.resultId)}: outcome=${latexCode(fix.outcome)}, seed=${fix.seed}, replay=${latexCode(fix.replayStatus)}`);
    }
    tex.push('\\end{itemize}');
  }

  tex.push('', '\\subsection*{Registered CPU Research Cases}');
  if (input.researchCases.length) {
    tex.push('\\begin{itemize}');
    for (const rc of input.researchCases) {
      const holdoutText =
        rc.evaluationRole === 'search'
          ? 'Search/validation only; holdout locked'
          : `Holdout mean=${rc.holdoutMean ?? 'n/a'}, CI95=[${rc.holdoutCi95Low ?? 'n/a'}, ${rc.holdoutCi95High ?? 'n/a'}]`;
      tex.push(
        `  \\item ${latexCode(rc.resultId)} (binding ${latexCode(rc.bindingId)}, role=${latexCode(rc.evaluationRole ?? 'legacy_full')}, replay=${latexCode(rc.replayStatus)}): outcome=${latexCode(rc.outcome)}, ${escapeLatexText(holdoutText)}, claimScope=${latexCode(rc.claimScope)}`,
      );
    }
    tex.push('\\end{itemize}');
  } else {
    tex.push('No registered CPU research cases recorded.');
  }

  tex.push('', '\\subsection*{Limitations}', '\\begin{itemize}');
  for (const lim of input.limitations) {
    tex.push(`  \\item ${escapeLatexText(lim)}`);
  }
  tex.push('\\end{itemize}');

  return {
    filenameBase,
    markdown: `${md.join('\n')}\n`,
    latex: `${tex.join('\n')}\n`,
  };
}

export function buildEvolutionCampaignReport(
  input: EvolutionCampaignReportInput,
): ReportBundleOutput {
  const exportedAt = input.exportedAt ?? new Date().toISOString();
  const isFallback = input.reportSource === 'summary_fallback_report_unavailable';
  const specHash = input.specHash?.trim() || 'unavailable';
  const reportHash = input.reportHash?.trim() || 'unavailable';
  const filenameBase = `fgl-evolution-${sanitizeFilenamePart(input.evolutionId, 'campaign')}`;

  const holdoutStatus =
    input.status === 'active' || input.status === 'search_stopped'
      ? 'Holdout locked until finalists are frozen.'
      : input.status === 'finalists_frozen'
        ? 'Finalists frozen; ready for locked holdout confirmation.'
        : 'Campaign stopped.';

  const md: string[] = [
    '# FormulaGraph Lab — Evolution Campaign Report',
    '',
    `- **Exported at**: \`${exportedAt}\``,
    `- **Claim scope**: \`${input.claimScope}\``,
    `- **Report source**: \`${input.reportSource}\``,
    '- **Diagnostic baseline**: Unbound diagnostics remain `empirical=not_run`. No product-performance claim.',
    `- **Holdout lock**: ${holdoutStatus}`,
  ];
  if (isFallback) {
    md.push(
      '- **Fallback notice**: Full server evolution report was unavailable (`summary_fallback_report_unavailable`); candidate evaluation breakdown, `specHash`, and `reportHash` are unavailable in this summary export.',
    );
  }

  const finalistIdsMd = input.finalistIds.length
    ? input.finalistIds.map((id) => `\`${id}\``).join(', ')
    : isFallback && (input.finalistCount ?? 0) > 0
      ? `unavailable in summary fallback (${input.finalistCount} finalists recorded in campaign summary)`
      : 'none';
  const winnerIdsMd = input.winnerIds.length
    ? input.winnerIds.map((id) => `\`${id}\``).join(', ')
    : isFallback && (input.winnerCount ?? 0) > 0
      ? `unavailable in summary fallback (${input.winnerCount} winners recorded in campaign summary)`
      : 'none';
  const finalistIdsTex = input.finalistIds.length
    ? input.finalistIds.map((id) => latexCode(id)).join(', ')
    : isFallback && (input.finalistCount ?? 0) > 0
      ? escapeLatexText(
          `unavailable in summary fallback (${input.finalistCount} finalists recorded in campaign summary)`,
        )
      : 'none';
  const winnerIdsTex = input.winnerIds.length
    ? input.winnerIds.map((id) => latexCode(id)).join(', ')
    : isFallback && (input.winnerCount ?? 0) > 0
      ? escapeLatexText(
          `unavailable in summary fallback (${input.winnerCount} winners recorded in campaign summary)`,
        )
      : 'none';

  md.push(
    '',
    '## Campaign Ledger & Hashes',
    '',
    `- **evolutionId**: \`${input.evolutionId}\``,
    `- **specId**: \`${input.specId}\``,
    `- **specHash**: \`${specHash}\``,
    `- **reportHash**: \`${reportHash}\``,
    `- **status**: \`${input.status}\``,
    `- **searchStopReason**: \`${input.searchStopReason}\``,
    `- **stopReason**: \`${input.stopReason}\``,
    `- **generation**: ${input.generation}`,
    `- **comparedCount**: ${input.comparedCount}`,
    `- **paretoIds**: ${input.paretoIds.length ? input.paretoIds.map((id) => `\`${id}\``).join(', ') : 'none'}`,
    `- **finalistIds**: ${finalistIdsMd}`,
    `- **winnerIds**: ${winnerIdsMd}`,
    `- **searchComputeCost**: ${input.searchComputeCost ?? 'unavailable'}${input.computeUnit ? ` ${input.computeUnit}` : ''}`,
    `- **confirmationComputeCost**: ${input.confirmationComputeCost ?? 'unavailable'}${input.computeUnit ? ` ${input.computeUnit}` : ''}`,
  );

  const compared = input.comparedCandidates ?? [];
  md.push('', '## Compared Candidates', '');
  if (compared.length) {
    for (const c of compared) {
      const metricStr = c.metrics.length
        ? c.metrics.map((m) => `${m.name}=${m.value} ${m.unit} (${m.direction})`).join('; ')
        : 'no metrics';
      md.push(
        `- \`${c.evaluationId}\` candidate=\`${c.candidateId}\` (hash \`${c.candidateHash}\`, role=\`${c.dataRole}\`): operator=\`${c.operator}\`, semantics=\`${c.semanticsClass}\`, outcome=\`${c.outcome}\`${c.failureReason ? `, failure=\`${c.failureReason}\`` : ''} — ${metricStr}`,
      );
    }
  } else {
    md.push(
      isFallback
        ? '_Unavailable in summary fallback export._'
        : '_No compared candidate evaluations recorded._',
    );
  }

  const confirmations = input.confirmationEvaluations ?? [];
  md.push('', '## Holdout Confirmation Evaluations', '');
  if (confirmations.length) {
    for (const c of confirmations) {
      const metricStr = c.metrics.length
        ? c.metrics.map((m) => `${m.name}=${m.value} ${m.unit} (${m.direction})`).join('; ')
        : 'no metrics';
      md.push(
        `- \`${c.evaluationId}\` candidate=\`${c.candidateId}\` (hash \`${c.candidateHash}\`, role=\`${c.dataRole}\`): outcome=\`${c.outcome}\` — ${metricStr}`,
      );
    }
  } else {
    md.push(
      isFallback
        ? '_Unavailable in summary fallback export._'
        : '_No holdout confirmation evaluations recorded._',
    );
  }

  // --- LaTeX ---
  const tex: string[] = [
    '% Requires: \\usepackage{amsmath,amssymb,booktabs}',
    '\\section*{FormulaGraph Lab --- Evolution Campaign Report}',
    '\\begin{itemize}',
    `  \\item \\textbf{Exported at:} ${latexCode(exportedAt)}`,
    `  \\item \\textbf{Claim scope:} ${latexCode(input.claimScope)}`,
    `  \\item \\textbf{Report source:} ${latexCode(input.reportSource)}`,
    `  \\item \\textbf{Diagnostic baseline:} Unbound diagnostics remain ${latexCode('empirical=not_run')}. No product-performance claim.`,
    `  \\item \\textbf{Holdout lock:} ${escapeLatexText(holdoutStatus)}`,
  ];
  if (isFallback) {
    tex.push(
      `  \\item \\textbf{Fallback notice:} Full server evolution report was unavailable (${latexCode('summary_fallback_report_unavailable')}); candidate evaluation breakdown, ${latexCode('specHash')}, and ${latexCode('reportHash')} are unavailable.`,
    );
  }
  tex.push(
    '\\end{itemize}',
    '',
    '\\subsection*{Campaign Ledger \\& Hashes}',
    '\\begin{itemize}',
    `  \\item \\textbf{evolutionId:} ${latexCode(input.evolutionId)}`,
    `  \\item \\textbf{specId:} ${latexCode(input.specId)}`,
    `  \\item \\textbf{specHash:} ${latexCode(specHash)}`,
    `  \\item \\textbf{reportHash:} ${latexCode(reportHash)}`,
    `  \\item \\textbf{status:} ${latexCode(input.status)}`,
    `  \\item \\textbf{searchStopReason:} ${latexCode(input.searchStopReason)}`,
    `  \\item \\textbf{stopReason:} ${latexCode(input.stopReason)}`,
    `  \\item \\textbf{generation:} ${input.generation}`,
    `  \\item \\textbf{comparedCount:} ${input.comparedCount}`,
    `  \\item \\textbf{paretoIds:} ${input.paretoIds.length ? input.paretoIds.map((id) => latexCode(id)).join(', ') : 'none'}`,
    `  \\item \\textbf{finalistIds:} ${finalistIdsTex}`,
    `  \\item \\textbf{winnerIds:} ${winnerIdsTex}`,
    `  \\item \\textbf{searchComputeCost:} ${input.searchComputeCost != null ? `${input.searchComputeCost}${input.computeUnit ? ` ${escapeLatexText(input.computeUnit)}` : ''}` : 'unavailable'}`,
    `  \\item \\textbf{confirmationComputeCost:} ${input.confirmationComputeCost != null ? `${input.confirmationComputeCost}${input.computeUnit ? ` ${escapeLatexText(input.computeUnit)}` : ''}` : 'unavailable'}`,
    '\\end{itemize}',
  );

  tex.push('', '\\subsection*{Compared Candidates}');
  if (compared.length) {
    tex.push('\\begin{itemize}');
    for (const c of compared) {
      const metricStr = c.metrics.length
        ? c.metrics.map((m) => `${m.name}=${m.value} ${m.unit} (${m.direction})`).join('; ')
        : 'no metrics';
      tex.push(
        `  \\item ${latexCode(c.evaluationId)} candidate=${latexCode(c.candidateId)} (hash ${latexCode(c.candidateHash)}, role=${latexCode(c.dataRole)}): operator=${latexCode(c.operator)}, semantics=${latexCode(c.semanticsClass)}, outcome=${latexCode(c.outcome)}${c.failureReason ? `, failure=${latexCode(c.failureReason)}` : ''} --- ${escapeLatexText(metricStr)}`,
      );
    }
    tex.push('\\end{itemize}');
  } else {
    tex.push(
      isFallback
        ? 'Unavailable in summary fallback export.'
        : 'No compared candidate evaluations recorded.',
    );
  }

  tex.push('', '\\subsection*{Holdout Confirmation Evaluations}');
  if (confirmations.length) {
    tex.push('\\begin{itemize}');
    for (const c of confirmations) {
      const metricStr = c.metrics.length
        ? c.metrics.map((m) => `${m.name}=${m.value} ${m.unit} (${m.direction})`).join('; ')
        : 'no metrics';
      tex.push(
        `  \\item ${latexCode(c.evaluationId)} candidate=${latexCode(c.candidateId)} (hash ${latexCode(c.candidateHash)}, role=${latexCode(c.dataRole)}): outcome=${latexCode(c.outcome)} --- ${escapeLatexText(metricStr)}`,
      );
    }
    tex.push('\\end{itemize}');
  } else {
    tex.push(
      isFallback
        ? 'Unavailable in summary fallback export.'
        : 'No holdout confirmation evaluations recorded.',
    );
  }

  return {
    filenameBase,
    markdown: `${md.join('\n')}\n`,
    latex: `${tex.join('\n')}\n`,
  };
}

export function downloadTextReport(
  filename: string,
  content: string,
  mimeType: string,
): void {
  if (
    typeof document === 'undefined' ||
    typeof URL === 'undefined' ||
    typeof URL.createObjectURL !== 'function'
  ) {
    return;
  }
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.hidden = true;
  document.body?.appendChild(link);
  link.click();
  link.remove();
  const revoke =
    typeof URL.revokeObjectURL === 'function'
      ? URL.revokeObjectURL.bind(URL)
      : null;
  if (revoke) {
    setTimeout(() => revoke(url), 1000);
  }
}
