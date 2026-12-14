'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import {
  type CompatibilityView,
  type ProposalReviewView,
  type ProposalView,
  parseProposalHistory,
} from '@/lib/research-view';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog';
import { ArrowRight, CheckCircle2, CircleDashed, Copy } from 'lucide-react';
import {
  buildCampaignSpecReport,
  downloadTextReport,
} from '@/lib/report-export';
import {
  useWorkspaceLocation,
  syncWorkspaceQueryParam,
  withContext,
} from '@/components/workspace-shell';
import { AiProposalsSection } from '@/components/research/ai-proposals-section';
import { CandidateHistorySection } from '@/components/research/candidate-history-section';
import {
  admissionReason,
  checkSummary,
  parseAdmission,
  parseCandidateCheck,
  parseCandidateHistory,
  parseProblemList,
  parseReceipt,
  parseReplayReport,
  parseResearchCase,
  readBoundedResponseText,
  record,
  validateReplayBundleExport,
} from '@/components/research/move-panel-parsers';
import type {
  CandidateCheckReceipt,
  CandidateReceipt,
  ProblemOption,
  ReplayReportView,
} from '@/components/research/move-panel-types';
import { ReplayReportSection } from '@/components/research/replay-report-section';


export default function ResearchMovePanel({
  mappings,
  mappingsState,
  mappingsPartial,
  surface = 'workspace',
  reloadSignal = 0,
}: {
  mappings: CompatibilityView[];
  mappingsState: 'loading' | 'loaded' | 'unavailable';
  mappingsPartial: boolean;
  surface?: 'workspace' | 'proposals' | 'reports';
  reloadSignal?: number;
}) {
  const { params } = useWorkspaceLocation();
  const [problems, setProblems] = useState<ProblemOption[]>([]);
  const [problemState, setProblemState] = useState<
    'loading' | 'loaded' | 'unavailable'
  >(surface === 'reports' ? 'loaded' : 'loading');
  const [partialProblems, setPartialProblems] = useState(false);
  const [specId, setSpecId] = useState('');
  const [mappingOverride, setMappingOverride] = useState<{ from: string; value: string } | null>(null);
  const [weight, setWeight] = useState('0.5');
  const [receipt, setReceipt] = useState<CandidateReceipt | null>(null);
  const [replayReportAttempt, setReplayReportAttempt] = useState<{
    candidateId: string;
    activityId: string;
    state: 'loading' | 'loaded' | 'unavailable';
    report?: ReplayReportView;
  } | null>(null);
  const [bundleExportAttempt, setBundleExportAttempt] = useState<{
    candidateId: string;
    activityId: string;
    state: 'loading' | 'downloaded' | 'unavailable';
  } | null>(null);
  const [reportExportNotice, setReportExportNotice] = useState<{
    candidateId: string;
    activityId: string;
    message: string;
  } | null>(null);
  const [candidateHistory, setCandidateHistory] = useState<CandidateReceipt[]>(
    [],
  );
  const [comparison, setComparison] = useState<CandidateReceipt[]>([]);
  const [candidateHistoryState, setCandidateHistoryState] = useState<
    'loading' | 'loaded' | 'unavailable'
  >('loading');
  const [candidateHistoryTotal, setCandidateHistoryTotal] = useState(0);
  const [candidateHistoryOffset, setCandidateHistoryOffset] = useState(0);
  const [candidateHistoryRevision, setCandidateHistoryRevision] = useState(0);
  const [proposals, setProposals] = useState<ProposalView[]>([]);
  const [proposalTotal, setProposalTotal] = useState(0);
  const [proposalState, setProposalState] = useState<
    'loading' | 'loaded' | 'unavailable'
  >('loading');
  const [proposalRevision, setProposalRevision] = useState(0);
  const [proposalReviewNotes, setProposalReviewNotes] = useState<Record<string, string>>({});
  const [proposalReviewNotices, setProposalReviewNotices] = useState<Record<string, string>>({});
  const [proposalReviewBusy, setProposalReviewBusy] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(surface !== 'workspace');
  const [requestedCandidateId, setRequestedCandidateId] = useState('');
  const pendingCandidateLink = useRef(true);
  const [notice, setNotice] = useState(
    surface === 'reports'
      ? 'Select a saved candidate to inspect or replay.'
      : 'Loading frozen ProblemSpecs…',
  );
  const [busy, setBusy] = useState(false);
  const [researchCaseBusy, setResearchCaseBusy] = useState(false);
  const inFlight = useRef(false);
  const researchCaseInFlight = useRef(false);
  const protocolReviewRetry = useRef<{ intent: string; key: string } | null>(null);
  const [protocolNotes, setProtocolNotes] = useState('');
  const retry = useRef<{ body: string; key: string } | null>(null);
  const verificationRetry = useRef<{ candidateId: string; key: string } | null>(
    null,
  );
  const admissionRetry = useRef<{ candidateId: string; key: string } | null>(
    null,
  );
  const proposalReviewInFlight = useRef(new Set<string>());
  const proposalReviewRetry = useRef(new Map<string, { body: string; key: string }>());
  const replayReportRequest = useRef<{
    candidateId: string;
    activityId: string;
    controller: AbortController;
  } | null>(null);
  const bundleExportRequest = useRef<{
    candidateId: string;
    activityId: string;
    controller: AbortController;
  } | null>(null);

  const eligibleProblems = useMemo(
    () => problems.filter((problem) => problem.allowsMix),
    [problems],
  );
  const eligibleMappings = useMemo(
    () =>
      mappings.filter(
        (mapping) =>
          mapping.status === 'compatible' &&
          mapping.freshness === 'current' &&
          mapping.isReviewed &&
          mapping.producer.symbolId !== null &&
          mapping.consumer.symbolId !== null,
      ),
    [mappings],
  );
  const producerEquation = params.get('source_equation_id') ?? params.get('equation_id');
  const consumerEquation = params.get('target_equation_id');
  const scopedMappings = eligibleMappings.filter(mapping =>
    (!producerEquation || mapping.producer.equationId === producerEquation) &&
    (!consumerEquation || mapping.consumer.equationId === consumerEquation));
  const requestedMapping = params.get('mapping_id') ?? '';
  const mappingId =
    mappingOverride && mappingOverride.from === requestedMapping
      ? mappingOverride.value
      : requestedMapping;
  const selectedSpec = eligibleProblems.find((problem) => problem.specId === specId);
  const selectedMapping = scopedMappings.find((mapping) => mapping.mappingId === mappingId);
  const reportAttempt =
    receipt &&
    replayReportAttempt?.candidateId === receipt.candidateId &&
    replayReportAttempt.activityId === receipt.activityId
      ? replayReportAttempt
      : null;
  const bundleAttempt =
    receipt &&
    bundleExportAttempt?.candidateId === receipt.candidateId &&
    bundleExportAttempt.activityId === receipt.activityId
      ? bundleExportAttempt
      : null;
  const activeReportExportNotice =
    receipt &&
    reportExportNotice?.candidateId === receipt.candidateId &&
    reportExportNotice.activityId === receipt.activityId
      ? reportExportNotice.message
      : null;
  const parsedWeight = weight.trim() === '' ? Number.NaN : Number(weight);
  const canCompile = Boolean(
    problemState === 'loaded' && mappingsState === 'loaded' &&
    selectedSpec &&
    selectedMapping &&
    Number.isFinite(parsedWeight) &&
    parsedWeight >= 0 &&
    parsedWeight <= 1 &&
    !busy &&
    !researchCaseBusy,
  );
  const canLower = Boolean(
    receipt &&
    receipt.operator === 'mix_positive_feature_maps' &&
    eligibleProblems.some((problem) => problem.specId === receipt.specId) &&
    eligibleMappings.some(
      (mapping) => mapping.mappingId === receipt.mappingId,
    ) &&
    !busy &&
    !researchCaseBusy,
  );
  const canRunResearchCase = Boolean(
    receipt &&
    receipt.operator === 'lower_mixture_to_concatenation' &&
    receipt.researchCase?.evaluationRole !== 'search' &&
    receipt.researchCase?.evaluationRole !== 'holdout' &&
    !busy &&
    !researchCaseBusy,
  );

  useEffect(() => {
    if (surface === 'reports') return;
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch(
          '/api/research/problems?limit=100&offset=0',
          { signal: controller.signal },
        );
        if (!response.ok) throw new Error('ProblemSpecs unavailable.');
        const result = parseProblemList(await response.json());
        if (controller.signal.aborted) return;
        setProblems(result.items);
        setPartialProblems(result.partial);
        setProblemState('loaded');
        setSpecId(
          (current) =>
            current ||
            new URLSearchParams(window.location.search).get('spec_id') ||
            '',
        );
        setNotice(
          result.items.length
            ? 'Frozen ProblemSpecs loaded.'
            : 'No frozen ProblemSpecs in this workspace.',
        );
      } catch {
        if (!controller.signal.aborted) {
          setProblemState('unavailable');
          setNotice(
            'Research records could not be loaded. Refresh the page before compiling; no candidate has been created.',
          );
        }
      }
    })();
    return () => controller.abort();
  }, [surface, reloadSignal]);

  useEffect(() => {
    if (!dialogOpen || surface === 'proposals') return;
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch(
          `/api/research/candidates?limit=20&offset=${candidateHistoryOffset}`,
          { signal: controller.signal },
        );
        if (!response.ok) throw new Error('Candidate history unavailable.');
        const page = parseCandidateHistory(await response.json());
        if (controller.signal.aborted) return;
        setCandidateHistory((current) => {
          if (candidateHistoryOffset === 0) return page.items;
          const known = new Map(
            current.map((item) => [item.candidateId, item]),
          );
          for (const item of page.items) known.set(item.candidateId, item);
          return [...known.values()];
        });
        setCandidateHistoryTotal(page.total);
        setCandidateHistoryState('loaded');
        if (pendingCandidateLink.current) {
          const linkedId = new URLSearchParams(window.location.search).get('candidate_id') ?? '';
          const item = page.items.find((candidate) => candidate.candidateId === linkedId);
          setRequestedCandidateId(item ? '' : linkedId);
          if (item) {
            setReceipt(item);
            setSpecId(item.specId);
            if (item.mappingId) {
              setMappingOverride({
                from: new URLSearchParams(window.location.search).get('mapping_id') ?? '',
                value: item.mappingId,
              });
            }
            pendingCandidateLink.current = false;
          }
        }
      } catch {
        if (!controller.signal.aborted) setCandidateHistoryState('unavailable');
      }
    })();
    return () => controller.abort();
  }, [candidateHistoryOffset, candidateHistoryRevision, dialogOpen, surface, reloadSignal]);

  useEffect(() => {
    const activeCandidateId = receipt?.candidateId;
    const activeActivityId = receipt?.activityId;
    return () => {
      if (
        replayReportRequest.current &&
        replayReportRequest.current.candidateId === activeCandidateId &&
        replayReportRequest.current.activityId === activeActivityId
      ) {
        replayReportRequest.current.controller.abort();
        replayReportRequest.current = null;
      }
      if (
        bundleExportRequest.current &&
        bundleExportRequest.current.candidateId === activeCandidateId &&
        bundleExportRequest.current.activityId === activeActivityId
      ) {
        bundleExportRequest.current.controller.abort();
        bundleExportRequest.current = null;
      }
    };
  }, [dialogOpen, receipt?.candidateId, receipt?.activityId]);

  useEffect(() => {
    if (!dialogOpen || surface === 'reports') return;
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch('/api/research/proposals?limit=20&offset=0', {
          signal: controller.signal,
        });
        if (!response.ok) throw new Error('Proposal history unavailable.');
        const page = parseProposalHistory(await response.json());
        if (controller.signal.aborted) return;
        setProposals(page.items);
        setProposalTotal(page.total);
        setProposalState('loaded');
      } catch {
        if (!controller.signal.aborted) setProposalState('unavailable');
      }
    })();
    return () => controller.abort();
  }, [dialogOpen, proposalRevision, surface, reloadSignal]);

  async function reviewProposal(
    proposal: ProposalView,
    decision: 'accept_for_compilation' | 'reject',
  ) {
    const notes = proposalReviewNotes[proposal.proposalId]?.trim() ?? '';
    if (
      !notes ||
      proposal.review ||
      proposalReviewInFlight.current.has(proposal.proposalId)
    ) return;
    const body = JSON.stringify({ decision, notes });
    const previous = proposalReviewRetry.current.get(proposal.proposalId);
    const request = previous?.body === body
      ? previous
      : { body, key: crypto.randomUUID() };
    proposalReviewRetry.current.set(proposal.proposalId, request);
    proposalReviewInFlight.current.add(proposal.proposalId);
    setProposalReviewBusy(proposal.proposalId);
    setProposalReviewNotices((current) => ({
      ...current,
      [proposal.proposalId]: 'Saving human review…',
    }));
    try {
      const response = await fetch(
        `/api/research/proposals/${proposal.proposalId}/reviews`,
        {
          method: 'POST',
          headers: {
            'content-type': 'application/json',
            'x-idempotency-key': request.key,
          },
          body,
        },
      );
      const result: unknown = await response.json().catch(() => null);
      if (!response.ok || !record(result) || !record(result.review)) {
        const detail = record(result) && typeof result.detail === 'string'
          ? result.detail
          : record(result) && typeof result.code === 'string'
            ? result.code
            : `Review request rejected (${response.status}).`;
        throw new Error(detail);
      }
      const raw = result.review;
      if (
        raw.proposal_id !== proposal.proposalId ||
        raw.proposal_hash !== proposal.contentHash ||
        raw.decision !== decision ||
        typeof raw.review_id !== 'string' ||
        typeof raw.reviewer_id !== 'string' ||
        (raw.reviewer_role !== 'researcher' &&
          raw.reviewer_role !== 'reviewer' &&
          raw.reviewer_role !== 'admin') ||
        typeof raw.reviewed_at !== 'string' ||
        typeof raw.notes !== 'string'
      ) throw new Error('The review receipt did not match the selected proposal.');
      const review: ProposalReviewView = {
        reviewId: raw.review_id,
        proposalId: raw.proposal_id,
        proposalHash: raw.proposal_hash,
        reviewerId: raw.reviewer_id,
        reviewerRole: raw.reviewer_role,
        decision,
        notes: raw.notes,
        reviewedAt: raw.reviewed_at,
      };
      proposalReviewRetry.current.delete(proposal.proposalId);
      setProposals((current) => current.map((item) =>
        item.proposalId === proposal.proposalId ? { ...item, review } : item,
      ));
      setProposalReviewNotices((current) => ({
        ...current,
        [proposal.proposalId]: decision === 'accept_for_compilation'
          ? 'Accepted for compilation only; no mathematical claim was verified.'
          : 'Proposal rejected. This decision is final for this proposal.',
      }));
    } catch (error) {
      setProposalReviewNotices((current) => ({
        ...current,
        [proposal.proposalId]: error instanceof Error
          ? `${error.message} Your rationale is preserved; retrying unchanged will reuse its request key.`
          : 'Review was not saved. Your rationale is preserved; retry unchanged.',
      }));
    } finally {
      proposalReviewInFlight.current.delete(proposal.proposalId);
      setProposalReviewBusy(null);
    }
  }

  async function compile(parent?: CandidateReceipt, proposal?: ProposalView) {
    if (inFlight.current || busy) return;
    const activeSpec = proposal
      ? problems.find((problem) => problem.specId === proposal.specId)
      : parent
      ? eligibleProblems.find((problem) => problem.specId === parent.specId)
      : selectedSpec;
    const proposalBindings = proposal && record(proposal.transform.bindings)
      ? proposal.transform.bindings
      : null;
    let proposalMixtureParent =
      proposalBindings && typeof proposalBindings.mixture === 'string'
        ? candidateHistory.find((candidate) =>
            candidate.candidateId === proposalBindings.mixture,
          )
        : undefined;
    if (
      surface === 'proposals' &&
      proposal?.operator === 'lower_mixture_to_concatenation' &&
      proposalBindings &&
      typeof proposalBindings.mixture === 'string' &&
      !proposalMixtureParent &&
      activeSpec &&
      proposal.review?.decision === 'accept_for_compilation'
    ) {
      inFlight.current = true;
      setBusy(true);
      let lookupFailed = false;
      try {
        const fetched: CandidateReceipt[] = [];
        let total = 0;
        // # ponytail: capped at 500 candidates on client lookup; upgrade: add GET /v1/research/candidates/:id endpoint
        for (let offset = 0; offset < 500; offset += 50) {
          const candidatesResponse = await fetch(`/api/research/candidates?limit=50&offset=${offset}`);
          if (!candidatesResponse.ok) throw new Error('Candidate history unavailable.');
          const page = parseCandidateHistory(await candidatesResponse.json());
          fetched.push(...page.items);
          total = page.total;
          proposalMixtureParent = page.items.find(
            (candidate) => candidate.candidateId === proposalBindings.mixture,
          );
          if (proposalMixtureParent || offset + page.items.length >= total || page.items.length === 0) {
            break;
          }
        }
        setCandidateHistory(fetched);
        setCandidateHistoryTotal(total);
        setCandidateHistoryState('loaded');
      } catch {
        lookupFailed = true;
        setCandidateHistoryState('unavailable');
        setProposalReviewNotices((current) => ({
          ...current,
          [proposal.proposalId]:
            'Saved candidate history is unavailable to resolve the mixture parent; retry before compiling.',
        }));
      } finally {
        inFlight.current = false;
        setBusy(false);
      }
      if (lookupFailed) return;
    }
    const activeMapping = proposal
      ? proposal.operator === 'mix_positive_feature_maps' && proposalBindings &&
        typeof proposalBindings.left === 'string' &&
        typeof proposalBindings.right === 'string'
        ? eligibleMappings.find((mapping) =>
            mapping.producer.symbolId === proposalBindings.left &&
            mapping.consumer.symbolId === proposalBindings.right,
          )
        : proposal.operator === 'lower_mixture_to_concatenation'
          ? eligibleMappings.find(
              (mapping) => mapping.mappingId === proposalMixtureParent?.mappingId,
            )
          : undefined
      : parent
      ? eligibleMappings.find(
          (mapping) => mapping.mappingId === parent.mappingId,
        )
      : selectedMapping;
    if (
      inFlight.current ||
      busy ||
      !activeSpec ||
      !activeMapping ||
      (proposal && proposal.review?.decision !== 'accept_for_compilation') ||
      (!parent && !proposal &&
        (!Number.isFinite(parsedWeight) ||
          parsedWeight < 0 ||
          parsedWeight > 1))
    ) {
      if (proposal && (!activeSpec || !activeMapping)) {
        setProposalReviewNotices((current) => ({
          ...current,
          [proposal.proposalId]: 'This exact proposal has no current matching ProblemSpec or reviewed mapping; refresh records before compiling.',
        }));
      }
      return;
    }
    inFlight.current = true;
    setBusy(true);
    let savedCandidate = false;
    const operator = proposal?.operator ?? (parent
      ? 'lower_mixture_to_concatenation'
      : 'mix_positive_feature_maps');
    const transform = proposal
      ? proposal.transform
      : parent
      ? {
          operator,
          operator_version: '1',
          target_node_id: parent.candidateId,
          parameters: {},
          bindings: { mixture: parent.candidateId },
        }
      : {
          operator,
          operator_version: '1',
          target_node_id: activeMapping.producer.equationId,
          parameters: { lambda: parsedWeight },
          bindings: {
            left: activeMapping.producer.symbolId,
            right: activeMapping.consumer.symbolId,
          },
        };
    const body = JSON.stringify({
      spec_id: activeSpec.specId,
      mapping_id: activeMapping.mappingId,
      transform,
      ...(proposal ? { proposal_id: proposal.proposalId } : {}),
      ...((proposal?.operator === 'lower_mixture_to_concatenation' &&
        typeof proposal.transform.target_node_id === 'string')
        ? { parent_candidate_id: proposal.transform.target_node_id }
        : parent ? { parent_candidate_id: parent.candidateId } : {}),
    });
    const request =
      retry.current?.body === body
        ? retry.current
        : { body, key: crypto.randomUUID() };
    retry.current = request;
    try {
      const response = await fetch('/api/research/candidates/compile', {
        method: 'POST',
        headers: {
          'content-type': 'application/json',
          'x-idempotency-key': request.key,
        },
        body,
      });
      if (!response.ok) {
        const error: unknown = await response.json().catch(() => null);
        const reason =
          record(error) && typeof error.detail === 'string'
            ? error.detail
            : `Compiler request rejected (${response.status}).`;
        throw new Error(reason);
      }
      const compiled = parseReceipt(await response.json());
      const savedReceipt: CandidateReceipt = {
        ...compiled,
        specId: activeSpec.specId,
        mappingId: activeMapping.mappingId,
      };
      savedCandidate = true;
      setReceipt(savedReceipt);
      retry.current = null;
      setNotice(
        'Candidate recorded. Running its independent, scoped DSL check…',
      );
      const verificationRequest =
        verificationRetry.current?.candidateId === savedReceipt.candidateId
          ? verificationRetry.current
          : { candidateId: savedReceipt.candidateId, key: crypto.randomUUID() };
      verificationRetry.current = verificationRequest;
      let check: CandidateCheckReceipt;
      try {
        const checkResponse = await fetch(
          `/api/research/candidates/${savedReceipt.candidateId}/verify`,
          {
            method: 'POST',
            headers: {
              'content-type': 'application/json',
              'x-idempotency-key': verificationRequest.key,
            },
            body: JSON.stringify({}),
          },
        );
        if (!checkResponse.ok)
          throw new Error('Independent checker unavailable.');
        check = parseCandidateCheck(
          await checkResponse.json(),
          savedReceipt.candidateId,
        );
        verificationRetry.current = null;
      } catch {
        setNotice(
          'Candidate is saved, but its independent check is unavailable. No admission decision or run was requested.',
        );
        return;
      }
      const checkedReceipt = { ...savedReceipt, check };
      setReceipt(checkedReceipt);
      setNotice(
        'Scoped check recorded. Checking the numerical admission policy…',
      );
      const admissionRequest =
        admissionRetry.current?.candidateId === savedReceipt.candidateId
          ? admissionRetry.current
          : { candidateId: savedReceipt.candidateId, key: crypto.randomUUID() };
      admissionRetry.current = admissionRequest;
      try {
        const admissionResponse = await fetch(
          `/api/research/candidates/${savedReceipt.candidateId}/admission`,
          {
            method: 'POST',
            headers: {
              'content-type': 'application/json',
              'x-idempotency-key': admissionRequest.key,
            },
            body: JSON.stringify({ action: 'can_run_numerical' }),
          },
        );
        if (!admissionResponse.ok)
          throw new Error('Policy decision unavailable.');
        const admission = parseAdmission(await admissionResponse.json());
        setReceipt({ ...checkedReceipt, admission });
        admissionRetry.current = null;
        setNotice(
          admission.allowed
            ? 'Policy allows a numerical run; no numerical suite or experiment has run yet.'
            : 'Policy denied numerical evaluation. No numerical suite or experiment was started.',
        );
      } catch {
        setNotice(
          'Candidate is saved, but its admission decision is unavailable. No numerical or empirical run was started.',
        );
      }
    } catch (error) {
      setNotice(
        `Candidate not confirmed; retry preserves this request. ${error instanceof Error ? error.message : 'Try again.'}`,
      );
    } finally {
      inFlight.current = false;
      setBusy(false);
      if (savedCandidate) {
        setCandidateHistoryOffset(0);
        setCandidateHistoryRevision((revision) => revision + 1);
      }
    }
  }

  async function runResearchCase() {
    const activeReceipt = receipt;
    if (
      !activeReceipt ||
      activeReceipt.operator !== 'lower_mixture_to_concatenation' ||
      activeReceipt.researchCase?.evaluationRole === 'search' ||
      activeReceipt.researchCase?.evaluationRole === 'holdout' ||
      busy ||
      researchCaseBusy ||
      researchCaseInFlight.current
    )
      return;
    researchCaseInFlight.current = true;
    setResearchCaseBusy(true);
    const idempotencyKey = `research-search-v2:${activeReceipt.candidateId}`;
    try {
      const response = await fetch(
        `/api/research/candidates/${activeReceipt.candidateId}/research-case`,
        {
          method: 'POST',
          headers: {
            'content-type': 'application/json',
            'x-idempotency-key': idempotencyKey,
          },
          body: JSON.stringify({}),
        },
      );
      if (!response.ok) {
        const error: unknown = await response.json().catch(() => null);
        const detail =
          record(error) && typeof error.code === 'string'
            ? error.code.replaceAll('_', ' ').toLowerCase()
            : `server returned ${response.status}`;
        throw new Error(detail);
      }
      const result = parseResearchCase(
        await response.json(),
        activeReceipt.candidateId,
        activeReceipt.specId,
      );
      setReceipt((current) =>
        current?.candidateId === activeReceipt.candidateId
          ? { ...current, researchCase: result }
          : current,
      );
      setNotice(
        `Frozen CPU research case recorded (${result.outcome}). It is synthetic protocol evidence only; no product-performance claim was made.`,
      );
      setCandidateHistoryOffset(0);
      setCandidateHistoryRevision((revision) => revision + 1);
    } catch (error) {
      setNotice(
        `Research case unavailable; no result was confirmed. ${error instanceof Error ? error.message : 'Retry is safe.'}`,
      );
    } finally {
      researchCaseInFlight.current = false;
      setResearchCaseBusy(false);
    }
  }

  async function reviewProtocol(decision: 'accept_protocol_scope' | 'reject') {
    const current = receipt;
    if (!current?.researchCase || current.researchCase.evaluationRole !== 'search' ||
        researchCaseInFlight.current || busy || !protocolNotes.trim()) return;
    const body = JSON.stringify({ result_id: current.researchCase.resultId, decision,
      notes: protocolNotes.trim() });
    const intent = JSON.stringify([current.candidateId, body]);
    if (protocolReviewRetry.current?.intent !== intent) {
      protocolReviewRetry.current = { intent, key: crypto.randomUUID() };
    }
    researchCaseInFlight.current = true;
    setResearchCaseBusy(true);
    try {
      const response = await fetch(`/api/research/candidates/${current.candidateId}/research-case/reviews`, {
        method: 'POST', headers: { 'content-type': 'application/json',
          'x-idempotency-key': protocolReviewRetry.current.key }, body,
      });
      const raw: unknown = await response.json().catch(() => null);
      if (!response.ok || !record(raw) || raw.candidate_id !== current.candidateId ||
          raw.result_id !== current.researchCase.resultId || raw.decision !== decision) {
        throw new Error(`Protocol review rejected (${response.status}).`);
      }
      protocolReviewRetry.current = null;
      setReceipt(active => active?.candidateId === current.candidateId && active.researchCase
        ? { ...active, researchCase: { ...active.researchCase,
          protocolReviewed: decision === 'accept_protocol_scope' } } : active);
      setNotice(decision === 'accept_protocol_scope'
        ? 'Frozen-family search authorized by your review. Evolution will re-check admission; no global proof or product claim.'
        : 'Protocol scope rejected. This family cannot enter evolution.');
      setCandidateHistoryRevision(revision => revision + 1);
    } catch (error) {
      setNotice(`${error instanceof Error ? error.message : 'Review failed.'} No acceptance was confirmed.`);
    } finally {
      researchCaseInFlight.current = false;
      setResearchCaseBusy(false);
    }
  }

  async function loadReplayReport() {
    const activeReceipt = receipt;
    if (!activeReceipt) return;
    replayReportRequest.current?.controller.abort();
    const controller = new AbortController();
    replayReportRequest.current = {
      candidateId: activeReceipt.candidateId,
      activityId: activeReceipt.activityId,
      controller,
    };
    setReplayReportAttempt({
      candidateId: activeReceipt.candidateId,
      activityId: activeReceipt.activityId,
      state: 'loading',
    });
    try {
      const response = await fetch(
        `/api/research/candidates/${activeReceipt.candidateId}/activities/${activeReceipt.activityId}/report`,
        { cache: 'no-store', signal: controller.signal },
      );
      if (!response.ok) throw new Error('Replay report unavailable.');
      const report = parseReplayReport(
        await response.json(),
        activeReceipt.candidateId,
        activeReceipt.activityId,
      );
      if (!controller.signal.aborted) {
        setReplayReportAttempt({
          candidateId: activeReceipt.candidateId,
          activityId: activeReceipt.activityId,
          state: 'loaded',
          report,
        });
      }
    } catch {
      if (!controller.signal.aborted) {
        setReplayReportAttempt({
          candidateId: activeReceipt.candidateId,
          activityId: activeReceipt.activityId,
          state: 'unavailable',
        });
      }
    }
  }

  async function downloadReplayBundle() {
    const activeReceipt = receipt;
    const activeReport = reportAttempt?.report;
    if (!activeReceipt || !activeReport) return;

    bundleExportRequest.current?.controller.abort();
    const controller = new AbortController();
    bundleExportRequest.current = {
      candidateId: activeReceipt.candidateId,
      activityId: activeReceipt.activityId,
      controller,
    };
    setBundleExportAttempt({
      candidateId: activeReceipt.candidateId,
      activityId: activeReceipt.activityId,
      state: 'loading',
    });
    try {
      const query = new URLSearchParams({ bundle_hash: activeReport.bundleHash });
      const response = await fetch(
        `/api/research/candidates/${activeReceipt.candidateId}/activities/${activeReceipt.activityId}/bundle?${query}`,
        { cache: 'no-store', signal: controller.signal },
      );
      if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) {
        throw new Error('Replay bundle unavailable.');
      }
      const raw = await readBoundedResponseText(response);
      validateReplayBundleExport(
        JSON.parse(raw),
        activeReceipt.candidateId,
        activeReceipt.activityId,
        activeReport.bundleHash,
      );
      if (controller.signal.aborted) return;

      const objectUrl = URL.createObjectURL(
        new Blob([raw], { type: 'application/json' }),
      );
      const link = document.createElement('a');
      link.href = objectUrl;
      link.download = `fgl-${activeReceipt.candidateId}-${activeReceipt.activityId}-replay-bundle.json`;
      link.hidden = true;
      document.body.appendChild(link);
      link.click();
      link.remove();
      const revoke = URL.revokeObjectURL.bind(URL);
      window.setTimeout(() => revoke(objectUrl), 0);
      setBundleExportAttempt({
        candidateId: activeReceipt.candidateId,
        activityId: activeReceipt.activityId,
        state: 'downloaded',
      });
    } catch {
      if (!controller.signal.aborted) {
        setBundleExportAttempt({
          candidateId: activeReceipt.candidateId,
          activityId: activeReceipt.activityId,
          state: 'unavailable',
        });
      }
    }
  }

  function exportReplayReport(format: 'md' | 'tex') {
    const activeReceipt = receipt;
    const activeReport = reportAttempt?.report;
    if (!activeReceipt || !activeReport) return;
    const matchingSpec = problems.find((problem) => problem.specId === activeReceipt.specId);
    const bundle = buildCampaignSpecReport({
      candidateId: activeReceipt.candidateId,
      activityId: activeReceipt.activityId,
      specId: activeReceipt.specId,
      specTask: matchingSpec?.task,
      specVersion: matchingSpec?.version,
      createdAt: activeReceipt.createdAt,
      operator: activeReport.operator,
      operatorVersion: activeReport.operatorVersion,
      semantics: activeReport.semantics,
      compatibilityMappingId:
        activeReport.compatibilityMappingId || activeReceipt.mappingId,
      parents: activeReceipt.parents,
      sourceProposalId: activeReceipt.sourceProposalId,
      obligations: activeReceipt.obligations,
      reportHash: activeReport.reportHash,
      bundleHash: activeReport.bundleHash,
      proposalReviewStatus: activeReport.proposalReviewStatus,
      sourceRefs: activeReport.sourceRefs,
      lineageAssertionIds: activeReport.lineageAssertionIds,
      checks: activeReport.checks,
      policyDecisions: activeReport.policyDecisions,
      numericalFixtures: activeReport.numericalFixtures,
      researchCases: activeReport.researchCases,
      empiricalExperiment: activeReport.empiricalExperiment,
      limitations: activeReport.limitations,
    });
    if (format === 'md') {
      downloadTextReport(
        `${bundle.filenameBase}.md`,
        bundle.markdown,
        'text/markdown;charset=utf-8',
      );
      setReportExportNotice({
        candidateId: activeReceipt.candidateId,
        activityId: activeReceipt.activityId,
        message: `Exported ${bundle.filenameBase}.md`,
      });
    } else {
      downloadTextReport(
        `${bundle.filenameBase}.tex`,
        bundle.latex,
        'application/x-tex;charset=utf-8',
      );
      setReportExportNotice({
        candidateId: activeReceipt.candidateId,
        activityId: activeReceipt.activityId,
        message: `Exported ${bundle.filenameBase}.tex`,
      });
    }
  }

  const blockedReason =
    problemState === 'loading' || mappingsState === 'loading'
      ? 'Loading frozen objectives and reviewed mappings…'
      : problemState === 'unavailable' || mappingsState === 'unavailable'
        ? 'Research records are unavailable. Reconnect before compiling; no candidate has been created.'
        : !eligibleProblems.length
          ? 'Freeze a ProblemSpec that explicitly allows mix_positive_feature_maps v1.'
          : !eligibleMappings.length
            ? mappingsPartial
              ? 'No eligible mapping in the first 100 records. Review the partial compatibility list before adding another mapping.'
              : 'Create and review a current compatible mapping with both scoped symbols resolved.'
            : !scopedMappings.length
              ? 'No current reviewed mapping matches the selected source equations. Return to Compatibility to map and review those exact ports.'
              : !selectedSpec
                ? 'Select the frozen research question for this task. No spec is selected automatically.'
                : !selectedMapping
                  ? 'Select the reviewed mapping for this task. No mapping is selected automatically.'
                  : null;

  function toggleComparison(candidate: CandidateReceipt) {
    setComparison((current) => {
      const selected = current.some(
        (item) => item.candidateId === candidate.candidateId,
      );
      if (selected)
        return current.filter(
          (item) => item.candidateId !== candidate.candidateId,
        );
      return current.length < 2 ? [...current, candidate] : current;
    });
  }

  // Reuse the same controls on dedicated pages and in the legacy workspace dialog.
  const Content = surface === 'workspace' ? DialogContent : 'div';
  const Header = surface === 'workspace' ? DialogHeader : 'header';
  const Title = surface === 'workspace' ? DialogTitle : 'h2';
  const Description = surface === 'workspace' ? DialogDescription : 'p';

  return (
    <section
      id={surface === 'proposals' ? 'proposal-builder' : surface === 'reports' ? 'report-view' : undefined}
      className={`research-move-panel research-move-panel-${surface}`}
    >
      <Dialog open={surface === 'workspace' && dialogOpen} onOpenChange={setDialogOpen}>
        {surface === 'workspace' ? <DialogTrigger className="research-move-trigger">
          <span>
            <strong>Create research candidate</strong>
            <small>Deterministic DSL · no model judgment</small>
          </span>
          <span className="research-move-summary-state">
            {receipt
              ? receipt.admission?.allowed
                ? 'Policy allows · run not started'
                : receipt.admission
                  ? 'Policy denied · no run'
                  : receipt.check
                    ? `Check: ${receipt.check.outcome}`
                    : 'Not verified'
              : 'No candidate'}
          </span>
        </DialogTrigger> : null}
        <Content className={`research-move-dialog research-move-dialog-${surface}${surface !== 'workspace' ? ' research-move-inline' : ''}`}>
          <Header className="research-move-dialog-header">
          <Title>{surface === 'reports' ? 'Saved evidence' : surface === 'workspace' ? 'Create research candidate' : 'Candidate builder'}</Title>
            <Description>
              {surface === 'reports'
                ? 'Inspect saved candidate checks, evidence replay, and audit bundles.'
                : 'The compiler records a hypothesis from a frozen objective and reviewed ports.'}
            </Description>
          </Header>
          <div className="research-move-content">
            {surface === 'proposals' ? (
              <div
                aria-label="Proposal prerequisites"
                className="grid gap-2.5 sm:grid-cols-2 mb-4"
              >
                <div className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2.5 text-xs ${
                  eligibleProblems.length > 0
                    ? 'border-emerald-500/35 bg-emerald-500/5'
                    : 'border-border/70 bg-muted/25'
                }`}>
                  <div className="flex items-center gap-2 min-w-0">
                    {eligibleProblems.length > 0 ? (
                      <CheckCircle2 size={15} className="text-emerald-600 dark:text-emerald-400 shrink-0" aria-hidden="true" />
                    ) : (
                      <CircleDashed size={15} className="text-amber-600 dark:text-amber-400 shrink-0" aria-hidden="true" />
                    )}
                    <div className="min-w-0">
                      <p className="font-semibold text-foreground m-0">1. Frozen ProblemSpec</p>
                      <p className="text-[11px] text-muted-foreground m-0 truncate">
                        {eligibleProblems.length > 0
                          ? `${eligibleProblems.length} eligible spec${eligibleProblems.length === 1 ? '' : 's'} available · choose one`
                          : problemState === 'loading'
                            ? 'Checking saved specs…'
                            : 'Freeze a spec in Step 2 first'}
                      </p>
                    </div>
                  </div>
                  {eligibleProblems.length === 0 ? (
                    <Link
                      href={withContext('/spec', params)}
                      className="inline-flex items-center gap-1 rounded-md border border-primary/35 bg-primary/8 px-2.5 py-1 text-[11px] font-semibold text-primary hover:bg-primary/15 whitespace-nowrap shrink-0"
                    >
                      <span>Go to Spec</span>
                      <ArrowRight size={11} aria-hidden="true" />
                    </Link>
                  ) : null}
                </div>
                <div className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2.5 text-xs ${
                  scopedMappings.length > 0
                    ? 'border-emerald-500/35 bg-emerald-500/5'
                    : 'border-border/70 bg-muted/25'
                }`}>
                  <div className="flex items-center gap-2 min-w-0">
                    {scopedMappings.length > 0 ? (
                      <CheckCircle2 size={15} className="text-emerald-600 dark:text-emerald-400 shrink-0" aria-hidden="true" />
                    ) : (
                      <CircleDashed size={15} className="text-amber-600 dark:text-amber-400 shrink-0" aria-hidden="true" />
                    )}
                    <div className="min-w-0">
                      <p className="font-semibold text-foreground m-0">2. Reviewed Compatibility</p>
                      <p className="text-[11px] text-muted-foreground m-0 truncate">
                        {scopedMappings.length > 0
                          ? `${scopedMappings.length} current mapping${scopedMappings.length === 1 ? '' : 's'} ready`
                          : mappingsState === 'loading'
                            ? 'Checking mappings…'
                            : 'Review a symbol mapping in Step 3'}
                      </p>
                    </div>
                  </div>
                  {scopedMappings.length === 0 ? (
                    <Link
                      href={withContext('/compatibility', params)}
                      className="inline-flex items-center gap-1 rounded-md border border-primary/35 bg-primary/8 px-2.5 py-1 text-[11px] font-semibold text-primary hover:bg-primary/15 whitespace-nowrap shrink-0"
                    >
                      <span>Go to Compatibility</span>
                      <ArrowRight size={11} aria-hidden="true" />
                    </Link>
                  ) : null}
                </div>
              </div>
            ) : null}
            {surface !== 'reports' ? (
            <form
              onSubmit={(event) => {
                event.preventDefault();
                void compile();
              }}
              className="research-move-form"
            >
              <label htmlFor="research-move-spec-select">
                Frozen research question
                <select
                  id="research-move-spec-select"
                  name="spec_id"
                  aria-label="Frozen research question"
                  value={selectedSpec?.specId ?? ''}
                  onChange={(event) => { setSpecId(event.target.value); syncWorkspaceQueryParam('spec_id', event.target.value); }}
                  disabled={!eligibleProblems.length || busy}
                >
                  <option value="">{eligibleProblems.length ? 'Choose a frozen research question' : 'No eligible frozen ProblemSpec'}</option>
                  {eligibleProblems.map((problem) => (
                    <option key={problem.specId} value={problem.specId}>
                      v{problem.version} · {problem.task.length > 54 ? `${problem.task.slice(0, 54)}…` : problem.task} (#{problem.specId.slice(-6)})
                    </option>
                  ))}
                </select>
              </label>
              <label htmlFor="research-move-mapping-select">
                Reviewed compatible mapping
                <select
                  id="research-move-mapping-select"
                  name="mapping_id"
                  aria-label="Reviewed compatible mapping"
                  value={selectedMapping?.mappingId ?? ''}
                  onChange={(event) => {
                    setMappingOverride(null);
                    syncWorkspaceQueryParam('mapping_id', event.target.value);
                  }}
                  disabled={!scopedMappings.length || busy}
                >
                  <option value="">{scopedMappings.length ? 'Choose a reviewed mapping' : 'No current reviewed mapping for this scope'}</option>
                  {scopedMappings.map((mapping) => (
                    <option key={mapping.mappingId} value={mapping.mappingId}>
                      {mapping.producer.symbol} ({mapping.producer.domain},{' '}
                      {mapping.producer.shape}) → {mapping.consumer.symbol} (
                      {mapping.consumer.domain}, {mapping.consumer.shape})
                    </option>
                  ))}
                </select>
              </label>
              <label htmlFor="research-move-weight" className="research-move-weight">
                Mixture weight λ
                <input
                  id="research-move-weight"
                  name="weight"
                  aria-label="Mixture weight lambda"
                  aria-invalid={
                    !Number.isFinite(parsedWeight) || parsedWeight < 0 || parsedWeight > 1
                      ? true
                      : undefined
                  }
                  aria-describedby="research-move-weight-help"
                  type="number"
                  min="0"
                  max="1"
                  step="0.05"
                  required
                  value={weight}
                  onChange={(event) => setWeight(event.target.value)}
                  disabled={busy}
                />
                <small id="research-move-weight-help">
                  {!Number.isFinite(parsedWeight) || parsedWeight < 0 || parsedWeight > 1
                    ? 'Enter a number between 0 and 1 (for example, 0.50) to enable compilation.'
                    : 'Must remain in [0, 1]. Output rank is the sum of the reviewed feature ranks.'}
                </small>
              </label>
              {selectedMapping &&
              Number.isFinite(parsedWeight) &&
              parsedWeight >= 0 &&
              parsedWeight <= 1 ? (
                <section
                  className="research-move-preview"
                  aria-label="Transformation preview"
                >
                  <div>
                    <p>Hypothesis preview</p>
                    <code>
                      κmix(q,k) = {parsedWeight.toFixed(2)} ·
                      ⟨φleft(q),φleft(k)⟩ + {(1 - parsedWeight).toFixed(2)} ·
                      ⟨φright(q),φright(k)⟩
                    </code>
                  </div>
                  <p>
                    Ports <code>{selectedMapping.producer.symbol}</code> &rarr;{' '}
                    <code>{selectedMapping.consumer.symbol}</code> · does not change
                    source formulas; results may remain conditional.
                  </p>
                  <p>
                    Cost: lightweight deterministic CPU checks only (no AI or training compute).
                  </p>
                </section>
              ) : null}
              {blockedReason ? (
                <output className="research-move-blocked">
                  {blockedReason}
                  {problemState === 'loaded' && !selectedSpec ? <Link href={withContext('/spec', params)}>Open Spec</Link> : null}
                  {selectedSpec && mappingsState === 'loaded' && !selectedMapping ? <Link href={withContext('/compatibility', params)}>Open Compatibility</Link> : null}
                </output>
              ) : null}
              <button type="submit" disabled={!canCompile}>
                {busy ? 'Compiling…' : 'Compile hypothesis'}
              </button>
            </form>
            ) : null}
            {surface !== 'reports' ? (
              <AiProposalsSection
                proposalState={proposalState}
                proposalTotal={proposalTotal}
                proposals={proposals}
                selectedSpec={selectedSpec}
                onRefreshProposals={() => {
                  setProposalState('loading');
                  setProposalRevision((revision) => revision + 1);
                }}
                proposalReviewNotes={proposalReviewNotes}
                onChangeProposalReviewNote={(proposalId, notes) =>
                  setProposalReviewNotes((current) => ({
                    ...current,
                    [proposalId]: notes,
                  }))
                }
                proposalReviewBusy={proposalReviewBusy}
                onReviewProposal={reviewProposal}
                busy={busy}
                onCompileProposal={(proposal) => compile(undefined, proposal)}
                proposalReviewNotices={proposalReviewNotices}
              />
            ) : null}
            {surface !== 'reports' && partialProblems ? (
              <p className="research-move-note">
                Showing the newest 100 ProblemSpecs. Open Problem Spec history
                for earlier versions.
              </p>
            ) : null}
            {surface !== 'proposals' ? (
              <CandidateHistorySection
                candidateHistoryTotal={candidateHistoryTotal}
                comparison={comparison}
                candidateHistoryState={candidateHistoryState}
                onRefreshHistory={() => {
                  setCandidateHistoryOffset(0);
                  setCandidateHistoryRevision((revision) => revision + 1);
                }}
                candidateHistory={candidateHistory}
                params={params}
                receipt={receipt}
                busy={busy}
                onSelectCandidate={(item) => {
                  pendingCandidateLink.current = false;
                  setRequestedCandidateId('');
                  setReceipt(item);
                  setSpecId(item.specId);
                  if (item.mappingId) setMappingOverride({ from: requestedMapping, value: item.mappingId });
                  setNotice(
                    'Loaded saved candidate history. No new check, admission decision, or run was started.',
                  );
                }}
                onToggleComparison={toggleComparison}
                requestedCandidateId={requestedCandidateId}
                onLoadOlder={() => setCandidateHistoryOffset(candidateHistory.length)}
                onClearComparison={() => setComparison([])}
              />
            ) : null}
            {!(surface === 'reports' && candidateHistoryState === 'unavailable') ? (
              <output className="research-move-notice" aria-live="polite">
                {notice}
              </output>
            ) : null}
            {surface === 'proposals' && receipt ? (() => {
              const reportParams = new URLSearchParams(params);
              reportParams.set('spec_id', receipt.specId);
              reportParams.set('candidate_id', receipt.candidateId);
              return (
                <section className="research-proposal-result" aria-label="Candidate result">
                  <strong>{receipt.check ? `Check: ${receipt.check.outcome}` : 'Not verified'}</strong>
                  <code>{receipt.candidateId}</code>
                  <Link href={withContext('/reports', reportParams)}>View in Reports</Link>
                </section>
              );
            })() : null}
            {surface !== 'proposals' && receipt ? (
              <section
                className="research-candidate-receipt"
                aria-label="Compiled candidate receipt"
              >
                <header>
                  <div>
                    <p>Candidate · {receipt.semantics.replaceAll('_', ' ')}</p>
                    <code>{receipt.candidateId}</code>
                  </div>
                  <span
                    className="research-evidence-badge"
                    data-state={checkSummary(receipt.check).state}
                  >
                    {checkSummary(receipt.check).label}
                  </span>
                </header>
                <p>
                  Recorded{' '}
                  <time dateTime={receipt.createdAt}>
                    {receipt.createdAt
                      .replace('T', ' ')
                      .replace(/\.\d{3}Z$/, ' UTC')}
                  </time>
                </p>
                <p>
                  Operator: <code>{receipt.operator}</code> · activity{' '}
                  <code>{receipt.activityId}</code>
                </p>
                {receipt.sourceProposalId ? (
                  <p>Compiled from AI proposal <code>{receipt.sourceProposalId}</code>.</p>
                ) : null}
                <p className="research-parent-chips">
                  Parents:{' '}
                  {receipt.parents.map((parentId) => (
                    <code key={parentId}>{parentId}</code>
                  ))}
                </p>
                {receipt.admission ? (
                  <section aria-label="Numerical admission decision">
                    <p>
                      Stored policy decision: {receipt.admission.outcome} ·{' '}
                      <code>{receipt.admission.ruleId}</code> · decision{' '}
                      <code>{receipt.admission.decisionId}</code>
                    </p>
                    <p>
                      Evidence receipts:{' '}
                      {receipt.admission.inputResultIds.length
                        ? receipt.admission.inputResultIds.map((id) => (
                            <code key={id}>{id} </code>
                          ))
                        : 'none'}
                    </p>
                    <ul>
                      {receipt.admission.reasons.map((reason) => (
                        <li key={reason}>{admissionReason(reason)}</li>
                      ))}
                    </ul>
                  </section>
                ) : (
                  <p>
                    Admission decision is unavailable. No run is authorized.
                  </p>
                )}
                {receipt.check ? (
                  <section aria-label="Independent candidate check">
                    <p>
                      Independent check: {receipt.check.outcome} ·{' '}
                      {receipt.check.scope} · checker {receipt.check.checkerVersion} ·{' '}
                      domain {receipt.check.domain} ·{' '}
                      <code>{receipt.check.checkId}</code>
                    </p>
                    <p className="research-check-scope-note">
                      Verification vector: parse {receipt.check.parse} · type{' '}
                      {receipt.check.type} · domain {receipt.check.domain} ·
                      symbolic {receipt.check.outcome}
                    </p>
                    <p>{receipt.check.claim}</p>
                    <div className="research-proof-actions">
                      <button
                        type="button"
                        className="research-move-secondary research-copy-proof-btn"
                        onClick={() => {
                          if (receipt.check?.claim && typeof navigator !== 'undefined') {
                            void navigator.clipboard?.writeText(receipt.check.claim);
                            setNotice('Copied LaTeX proof claim to clipboard.');
                          }
                        }}
                      >
                        <Copy size={13} aria-hidden="true" />
                        <span>Copy LaTeX Proof Claim</span>
                      </button>
                    </div>
                    <p className="research-check-scope-note">
                      {receipt.check.scope === 'feature_kernel_identity'
                        ? 'This supports only the displayed kernel identity under the listed assumptions. It does not clear the candidate’s remaining obligations or establish benchmark quality or empirical performance.'
                        : 'This checks the declared structure only; it did not establish a symbolic identity.'}
                    </p>
                    {receipt.check.assumptions.length ? (
                      <ul>
                        {receipt.check.assumptions.map((assumption) => (
                          <li key={assumption}>{assumption}</li>
                        ))}
                      </ul>
                    ) : null}
                  </section>
                ) : null}
                <ul>
                  {receipt.obligations.map((obligation) => (
                    <li key={obligation.name}>
                      <span>{obligation.name.replaceAll('_', ' ')}</span>
                      <b className="research-obligation-status" data-state={obligation.status}>{obligation.status}</b>
                    </li>
                  ))}
                </ul>
                {receipt.operator === 'lower_mixture_to_concatenation' ? (
                  <details className="research-case-panel" open>
                    <summary>Frozen CPU search · protocol evidence</summary>
                    <div>
                      <p>
                        Runs the registered synthetic matched-control protocol with
                        frozen seeds, split assignments, rank-matched parents and a
                        locked holdout (Reports → freeze finalists → confirm). This is server reference code only; it is
                        not author code or a product-performance benchmark.
                      </p>
                      {receipt.researchCase ? (
                        <dl>
                          <div>
                            <dt>Outcome</dt>
                            <dd data-state={receipt.researchCase.outcome}>
                              {receipt.researchCase.outcome.replaceAll('_', ' ')}
                            </dd>
                          </div>
                          <div>
                            <dt>Holdout mean</dt>
                            <dd className="font-mono tabular-nums">{receipt.researchCase.evaluationRole === 'search' ? 'Locked until finalist freeze' : receipt.researchCase.holdoutMean ?? 'Not available'}</dd>
                          </div>
                          <div>
                            <dt>95% CI</dt>
                            <dd className="font-mono tabular-nums">
                              {receipt.researchCase.holdoutCi95Low !== null && receipt.researchCase.holdoutCi95High !== null
                                ? `${receipt.researchCase.holdoutCi95Low} … ${receipt.researchCase.holdoutCi95High}`
                                : 'Not available'}
                            </dd>
                          </div>
                          <div>
                            <dt>Result</dt>
                            <dd><code>{receipt.researchCase.resultId}</code></dd>
                          </div>
                        </dl>
                      ) : null}
                      {receipt.researchCase && (!receipt.researchCase.evaluationRole || receipt.researchCase.evaluationRole === 'legacy_full') ? (
                        <p>Historical receipt · replay only. Run scoped search before using this candidate in evolution.</p>
                      ) : null}
                      {canRunResearchCase || !receipt.researchCase ? (
                        <button
                          type="button"
                          className="research-move-secondary"
                          disabled={!canRunResearchCase}
                          onClick={() => void runResearchCase()}
                        >
                          {researchCaseBusy ? 'Running frozen protocol…' : 'Run frozen CPU search'}
                        </button>
                      ) : null}
                      {researchCaseBusy ? (
                        <output aria-live="polite">
                          Running search/validation only; holdout stays locked. No model API is called…
                        </output>
                      ) : null}
                      {receipt.researchCase?.evaluationRole === 'search' ? (
                        <details>
                          <summary>Human scope review{receipt.researchCase.protocolReviewed ? ' · authorized' : ''}</summary>
                          <label htmlFor={`protocol-review-notes-${receipt.candidateId}`} className="block space-y-1">
                            <span>Review notes</span>
                            <textarea
                              id={`protocol-review-notes-${receipt.candidateId}`}
                              name="protocol_review_notes"
                              value={protocolNotes}
                              placeholder="Document why this frozen synthetic family is authorized or rejected for bounded search…"
                              onChange={event => setProtocolNotes(event.target.value)}
                              maxLength={2000}
                              disabled={researchCaseBusy || busy}
                              className="w-full rounded border bg-background p-2"
                            />
                          </label>
                          <p className="text-xs">
                            Authorizes bounded parameter search for this frozen family only, not mathematical correctness.
                            {!protocolNotes.trim() && !receipt.researchCase.protocolReviewed ? ' Enter review notes above to enable authorization.' : ''}
                          </p>
                          <button type="button" className="research-move-secondary"
                            disabled={busy || researchCaseBusy || !protocolNotes.trim() || receipt.researchCase.protocolReviewed}
                            onClick={() => void reviewProtocol('accept_protocol_scope')}>Authorize frozen-family search</button>
                          <button type="button" className="research-move-secondary"
                            disabled={busy || researchCaseBusy || !protocolNotes.trim()}
                            onClick={() => void reviewProtocol('reject')}>Reject scope</button>
                        </details>
                      ) : null}
                    </div>
                  </details>
                ) : null}
                {receipt.numericalFixture ? (
                  <details className="research-synthetic-fixture">
                    <summary>Worker fixture · diagnostic only</summary>
                    <div>
                      <p>
                        Recorded outcome:{' '}
                        <code>{receipt.numericalFixture.outcome}</code>
                      </p>
                      <p>
                        {receipt.numericalFixture.suiteVersion} · seed{' '}
                        {receipt.numericalFixture.seed} ·{' '}
                        {receipt.numericalFixture.dtype} · tolerance{' '}
                        {receipt.numericalFixture.tolerance}
                      </p>
                      <p>
                        Sandbox image:{' '}
                        <code className="break-all">
                          {receipt.numericalFixture.executionImage ?? 'not recorded (legacy receipt)'}
                        </code>
                      </p>
                      <p>
                        This fixed synthetic fixture exercises registered worker
                        plumbing; it does not run a paper implementation,
                        establish model quality, prove equivalence, or support a
                        performance claim. Admission is unchanged.
                      </p>
                      <ul>
                        {Object.entries(receipt.numericalFixture.checks).map(
                          ([name, passed]) => (
                            <li key={name}>
                              <span>{name.replaceAll('_', ' ')}</span>
                              <b>{passed ? 'check passed' : 'check failed'}</b>
                            </li>
                          ),
                        )}
                      </ul>
                      {receipt.numericalFixture.errorCode ? (
                        <p>
                          Diagnostic status:{' '}
                          {receipt.numericalFixture.errorCode}
                        </p>
                      ) : null}
                      <p>
                        <code>{receipt.numericalFixture.resultId}</code>
                      </p>
                    </div>
                  </details>
                ) : null}
                <p className="research-move-note">
                  {receipt.researchCase
                    ? 'The registered CPU research case is synthetic protocol evidence only; no paper implementation or product-performance claim was tested.'
                    : receipt.numericalFixture
                      ? 'No paper implementation or empirical experiment has been tested.'
                      : 'No numerical suite or research case has run.'}
                </p>
                {receipt.operator === 'mix_positive_feature_maps' ? (
                  <>
                  <button
                    type="button"
                    className="research-move-secondary"
                    disabled={!canLower}
                    aria-describedby={!canLower ? 'concatenation-unavailable-hint' : undefined}
                    onClick={() => {
                      void compile(receipt);
                    }}
                  >
                    Add separate concatenation representation
                  </button>
                  {!canLower ? <p id="concatenation-unavailable-hint" className="research-move-note">Select a positive-feature-map mixture whose frozen spec and reviewed mapping are eligible, then wait for the current request to finish before adding a separate representation.</p> : null}
                  </>
                ) : null}
                <ReplayReportSection
                  candidateId={receipt.candidateId}
                  reportAttempt={reportAttempt}
                  bundleAttempt={bundleAttempt}
                  activeReportExportNotice={activeReportExportNotice}
                  onLoadReplayReport={loadReplayReport}
                  onDownloadReplayBundle={downloadReplayBundle}
                  onExportReplayReport={exportReplayReport}
                />
              </section>
            ) : null}
          </div>
        </Content>
      </Dialog>
    </section>
  );
}
