'use client';

import { admissionReason, replaySourceHref } from './move-panel-parsers';
import type { ReplayReportView } from './move-panel-types';

export function ReplayReportSection({
  candidateId,
  reportAttempt,
  bundleAttempt,
  activeReportExportNotice,
  onLoadReplayReport,
  onDownloadReplayBundle,
  onExportReplayReport,
}: {
  candidateId: string;
  reportAttempt: {
    candidateId: string;
    activityId: string;
    state: 'loading' | 'loaded' | 'unavailable';
    report?: ReplayReportView;
  } | null;
  bundleAttempt: {
    candidateId: string;
    activityId: string;
    state: 'loading' | 'downloaded' | 'unavailable';
  } | null;
  activeReportExportNotice: string | null;
  onLoadReplayReport: () => Promise<void>;
  onDownloadReplayBundle: () => Promise<void>;
  onExportReplayReport: (format: 'md' | 'tex') => void;
}) {
  return (
    <section
      className="research-replay-report"
      aria-label="Compiler replay report"
    >
      <div className="research-replay-report-action">
        <div>
          <strong>Replayable evidence</strong>
          <small>Source lineage, scoped checks, and saved policy decisions</small>
        </div>
        <button
          type="button"
          className="research-move-secondary"
          aria-expanded={Boolean(reportAttempt)}
          aria-controls={`replay-report-${candidateId}`}
          disabled={reportAttempt?.state === 'loading'}
          onClick={() => void onLoadReplayReport()}
        >
          {reportAttempt?.state === 'loading'
            ? 'Replaying…'
            : reportAttempt?.state === 'loaded'
              ? 'Refresh report'
              : reportAttempt?.state === 'unavailable'
                ? 'Retry report'
                : 'Open replay report'}
        </button>
      </div>
      <p>
        Loads this exact saved activity and makes no AI or experiment call.
      </p>
      <div
        className="research-replay-report-content"
        id={`replay-report-${candidateId}`}
      >
        {reportAttempt?.state === 'loading' ? (
          <output aria-live="polite">
            Replaying the saved compiler inputs and collecting recorded evidence…
          </output>
        ) : null}
        {reportAttempt?.state === 'unavailable' ? (
          <output aria-live="polite">
            Report unavailable or did not match this candidate. No new check or run was started.
          </output>
        ) : null}
        {reportAttempt?.state === 'loaded' && reportAttempt.report ? (
          <div className="research-replay-report-body">
          <header>
            <div>
              <small>Compiler replay · {reportAttempt.report.operator} v{reportAttempt.report.operatorVersion}</small>
              <strong>Replay report · {reportAttempt.report.empiricalExperiment.replaceAll('_', ' ')}</strong>
            </div>
            <span data-state={reportAttempt.report.empiricalExperiment}>
              {reportAttempt.report.empiricalExperiment === 'not_run'
                ? 'No research case'
                : 'Protocol evidence'}
            </span>
          </header>
          <p>
            The compiler reproduced this recorded transformation. That does not establish general mathematical correctness, model quality, or performance; each checker result below has its own scope.
          </p>
          <dl>
            <div>
              <dt>Proposal review</dt>
              <dd>{reportAttempt.report.proposalReviewStatus.replaceAll('_', ' ')}</dd>
            </div>
            <div>
              <dt>Compatibility mapping</dt>
              <dd><code>{reportAttempt.report.compatibilityMappingId}</code></dd>
            </div>
            <div>
              <dt>Lineage assertions</dt>
              <dd>{reportAttempt.report.lineageAssertionIds.length || 'None recorded'}</dd>
            </div>
            <div>
              <dt>Experiment</dt>
              <dd>{reportAttempt.report.empiricalExperiment.replaceAll('_', ' ')} · no product-performance claim</dd>
            </div>
          </dl>
          <section aria-label="Report source references">
            <h2>Paper source anchors</h2>
            <ul>
              {reportAttempt.report.sourceRefs.map((source) => {
                const href = replaySourceHref(source);
                return (
                  <li key={`${source.equationId}:${source.anchor}`}>
                    <span>{source.paperId} v{source.version} · {source.anchor} · <code>{source.equationId}</code></span>
                    {href ? <a href={href} target="_blank" rel="noopener noreferrer">Open HTML source ↗</a> : <span>Source link unavailable</span>}
                  </li>
                );
              })}
            </ul>
          </section>
          <section aria-label="Scoped checker outcomes">
            <h2>Checker outcomes</h2>
            {reportAttempt.report.checks.length ? (
              <ul>
                {reportAttempt.report.checks.map((check) => (
                  <li key={check.checkId} data-state={check.outcome}>
                    <strong>{check.outcome}</strong>
                    <span>{check.scope.replaceAll('_', ' ')} · domain {check.domainStatus} · type {check.typeStatus}</span>
                    <p>{check.claim}</p>
                    <small>{check.replayStatus === 'replayed' ? 'Replayed; receipt matched' : 'Historical receipt; checker version not rerun'}</small>
                    <small>{check.checkerVersion} · <code>{check.checkId}</code></small>
                  </li>
                ))}
              </ul>
            ) : <p>No checker result is recorded for this activity.</p>}
          </section>
          <section aria-label="Policy decisions">
            <h2>Policy decisions · not mathematical verdicts</h2>
            {reportAttempt.report.policyDecisions.length ? (
              <ul>
                {reportAttempt.report.policyDecisions.map((decision) => (
                  <li key={decision.decisionId} data-state={decision.outcome}>
                    <strong>{decision.outcome}</strong>
                    <span>
                      {decision.action.replaceAll('_', ' ')} · {decision.replayStatus === 'replayed'
                        ? 'rerun from frozen policy input'
                        : 'stored receipt only'}
                    </span>
                    {decision.reasons.map((reason) => <small key={reason}>{admissionReason(reason)}</small>)}
                  </li>
                ))}
              </ul>
            ) : <p>No policy decision is recorded for this activity.</p>}
          </section>
          {reportAttempt.report.numericalFixtures.length ? (
            <section aria-label="Synthetic diagnostic fixtures">
              <h2>Synthetic diagnostics · not empirical evidence</h2>
              <ul>
                {reportAttempt.report.numericalFixtures.map((fixture) => (
                  <li key={fixture.resultId} data-state="not-run">
                    <strong>{fixture.outcome}</strong>
                    <span>
                      seed {fixture.seed} · {fixture.replayStatus === 'replayed'
                        ? 'rerun from frozen input'
                        : 'stored receipt only'} · <code>{fixture.resultId}</code>
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
          {reportAttempt.report.researchCases.length ? (
            <section aria-label="Registered research cases">
              <h2>Registered CPU research cases</h2>
              <ul>
                {reportAttempt.report.researchCases.map((researchCase) => (
                  <li key={researchCase.resultId} data-state={researchCase.outcome}>
                    <strong>{researchCase.outcome.replaceAll('_', ' ')}</strong>
                    <span>
                      {researchCase.replayStatus === 'replayed' ? 'replayed from frozen protocol' : 'stored receipt only'} · <code>{researchCase.resultId}</code>
                    </span>
                    <small className="font-mono tabular-nums">
                      {researchCase.evaluationRole === 'search' ? 'Search/validation only · holdout locked' : `Holdout ${researchCase.holdoutMean ?? 'n/a'} · CI [${researchCase.holdoutCi95Low ?? 'n/a'}, ${researchCase.holdoutCi95High ?? 'n/a'}]`}
                    </small>
                    <small>No author-code or product-performance claim</small>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
          <section aria-label="Report limitations">
            <h2>Limitations</h2>
            <ul>{reportAttempt.report.limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}</ul>
          </section>
          <p className="research-replay-report-hash">
            Report SHA-256 <code>{reportAttempt.report.reportHash}</code><br />
            Bundle SHA-256 <code>{reportAttempt.report.bundleHash}</code>
          </p>
          <div className="research-replay-export">
          <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="research-move-secondary"
            disabled={bundleAttempt?.state === 'loading'}
            onClick={() => void onDownloadReplayBundle()}
          >
            {bundleAttempt?.state === 'loading'
              ? 'Preparing bundle…'
              : bundleAttempt?.state === 'downloaded'
                ? 'Download bundle again'
                : 'Download replay bundle JSON'}
          </button>
          <button
            type="button"
            className="research-move-secondary"
            onClick={() => onExportReplayReport('md')}
          >
            Export .md
          </button>
          <button
            type="button"
            className="research-move-secondary"
            onClick={() => onExportReplayReport('tex')}
          >
            Export .tex
          </button>
          </div>
          {activeReportExportNotice ? (
            <output aria-live="polite">{activeReportExportNotice}</output>
          ) : null}
          {bundleAttempt?.state === 'downloaded' ? (
            <output aria-live="polite">
              Bundle downloaded. Verify it with{' '}
              <code>python -m app.replay_bundle_cli</code> from{' '}
              <code>services/graph-api</code>.
            </output>
          ) : null}
          {bundleAttempt?.state === 'unavailable' ? (
            <output aria-live="polite">
              Bundle unavailable or changed since this report. Refresh the report and try again; no file was downloaded.
            </output>
          ) : null}
          </div>
          </div>
        ) : null}
      </div>
    </section>
  );
}
