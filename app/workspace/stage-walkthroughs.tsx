'use client';

import { PanelRightClose, WandSparkles } from 'lucide-react';
import type { QuickFlowStep } from '@/components/workspace-shell';

export function buildQuickFlowSteps({
  hasPersistedGraph,
  selectedEquationKind,
  onOpenImport,
  onOpenInspector,
}: {
  hasPersistedGraph: boolean;
  selectedEquationKind?: string;
  onOpenImport: () => void;
  onOpenInspector: () => void;
}): QuickFlowStep[] {
  const isEquationSelected = hasPersistedGraph && selectedEquationKind === 'Equation';
  return [
    {
      step: '01',
      label: '1. Import Paper',
      hint: 'Import an arXiv HTML paper or local .tex source',
      done: hasPersistedGraph,
      active: !hasPersistedGraph,
      onSelect: () => {
        onOpenImport();
        document.getElementById('paper-import')?.scrollIntoView?.({ block: 'nearest' });
      },
    },
    {
      step: '02',
      label: '2. Review Variables',
      hint: 'Click an Equation node and review symbol contracts',
      done: isEquationSelected,
      active: isEquationSelected,
      onSelect: () => {
        onOpenInspector();
        document.getElementById('batch-contract-review')?.scrollIntoView?.({ block: 'nearest' });
      },
    },
    {
      step: '03',
      label: '3. Verify Derivation',
      hint: 'Check a rewrite or derivation chain in the sandbox',
      onSelect: () => {
        onOpenInspector();
        document.getElementById('formula-inspector')?.scrollIntoView?.({ block: 'nearest' });
      },
    },
    {
      step: '04',
      label: '4. Export Report',
      hint: 'Download a Markdown (.md) or LaTeX (.tex) report',
      onSelect: () => {
        onOpenInspector();
        document.getElementById('formula-inspector')?.scrollIntoView?.({ block: 'nearest' });
      },
    },
  ];
}

export function SpecWalkthroughCard({ onDismiss }: { onDismiss: () => void }) {
  return (
    <section
      aria-label="Illustrative spec walkthrough"
      className="wb-walkthrough-card mx-4 mt-3"
    >
      <div className="wb-walkthrough-header">
        <div className="flex items-center gap-2">
          <span className="wb-status-dot is-ready" aria-hidden="true" />
          <strong className="text-xs font-semibold text-foreground">
            Illustrative sample walkthrough · Step 02 frozen spec example
          </strong>
        </div>
        <div className="flex items-center gap-2">
          <span className="wb-inline-note">Read-only preview · not stored evidence</span>
          <button
            type="button"
            onClick={onDismiss}
            className="wb-text-link"
          >
            Dismiss
          </button>
        </div>
      </div>
      <div className="grid gap-3 md:grid-cols-3 text-xs mt-2.5">
        <div className="wb-mini-tile">
          <span className="wb-mini-label">Question & objective</span>
          <p className="mt-1 text-[11px] text-foreground m-0">
            Minimize <code>perplexity</code> on WikiText-103 while keeping{' '}
            <code>latency_ms ≤ 12.5</code>.
          </p>
        </div>
        <div className="wb-mini-tile">
          <span className="wb-mini-label">Allowed transforms</span>
          <p className="mt-1 font-mono text-[11px] text-foreground m-0">
            kernel_swap · mixture · rank_projection
          </p>
        </div>
        <div className="wb-mini-tile">
          <span className="wb-mini-label">Sealed evaluation</span>
          <p className="mt-1 text-[11px] text-muted-foreground m-0">
            Holdout locked from search · deterministic seed <code>42</code>
          </p>
        </div>
      </div>
    </section>
  );
}

export function CompatibilityWalkthroughCard({ onDismiss }: { onDismiss: () => void }) {
  return (
    <section
      aria-label="Illustrative compatibility walkthrough"
      className="wb-walkthrough-card mx-4 mt-3"
    >
      <div className="wb-walkthrough-header">
        <div className="flex items-center gap-2">
          <span className="wb-status-dot is-evidence" aria-hidden="true" />
          <strong className="text-xs font-semibold text-foreground">
            Illustrative sample walkthrough · Step 03 6-gate symbol alignment
          </strong>
        </div>
        <div className="flex items-center gap-2">
          <span className="wb-inline-note">Read-only preview · not stored evidence</span>
          <button
            type="button"
            onClick={onDismiss}
            className="wb-text-link"
          >
            Dismiss
          </button>
        </div>
      </div>
      <div className="grid gap-3 md:grid-cols-3 text-xs mt-2.5">
        <div className="wb-mini-tile">
          <span className="wb-mini-label">Aligned ports</span>
          <p className="mt-1 font-mono text-[11px] text-foreground m-0">
            S3.E1 φ_exp(q) ↔ S3.E4 φ_elu(k) · [B,H,N,r]
          </p>
        </div>
        <div className="wb-mini-tile">
          <span className="wb-mini-label">5/6 gates passed</span>
          <p className="mt-1 text-[11px] text-foreground m-0">
            Symbol, shape, unit, role, and causal regime match cleanly.
          </p>
        </div>
        <div className="wb-mini-tile">
          <span className="wb-mini-label">Conditional domain</span>
          <p className="mt-1 text-[11px] text-muted-foreground m-0">
            Requires <code>qᵀφ(k) &gt; 0</code> denominator obligation at Step 04.
          </p>
        </div>
      </div>
    </section>
  );
}

export function SpecReadinessInspector({
  walkthroughEnabled,
  onToggleWalkthrough,
  onCollapseRight,
}: {
  walkthroughEnabled: boolean;
  onToggleWalkthrough: () => void;
  onCollapseRight: () => void;
}) {
  return (
    <>
      <div className="wb-inspector-header">
        <span className="wb-inspector-title">Spec readiness & guarantees</span>
        <button
          type="button"
          className="wb-icon-btn"
          onClick={onCollapseRight}
          title="Collapse inspector (])"
          aria-label="Collapse inspector"
        >
          <PanelRightClose size={14} aria-hidden="true" />
        </button>
      </div>
      <div className="wb-inspector-body space-y-4">
        <section className="wb-inspector-section">
          <p className="wb-inspector-heading">Stage summary</p>
          <p className="text-xs text-muted-foreground leading-relaxed m-0">
            Define and freeze your research question, metric direction, and compute
            guardrails before compiling any candidate transformation in Step 04.
          </p>
          <button
            type="button"
            aria-pressed={walkthroughEnabled}
            onClick={onToggleWalkthrough}
            className={`wb-walkthrough-btn mt-2.5${walkthroughEnabled ? ' is-active' : ''}`}
          >
            <WandSparkles size={13} aria-hidden="true" />
            <span>
              {walkthroughEnabled ? 'Hide sample walkthrough' : 'Preview sample spec'}
            </span>
          </button>
        </section>
        <section className="wb-inspector-section">
          <p className="wb-inspector-heading">G1 spec invariants</p>
          <ul className="wb-guarantee-list">
            <li>
              <span className="wb-status-dot is-evidence" aria-hidden="true" />
              <span>Frozen specs lock a canonical SHA-256 digest; edits mint a new version</span>
            </li>
            <li>
              <span className="wb-status-dot is-ready" aria-hidden="true" />
              <span>Holdout dataset split stays sealed from parent selection and search</span>
            </li>
            <li>
              <span className="wb-status-dot is-derivation" aria-hidden="true" />
              <span>Step 04 compiler rejects unfrozen or drifted spec identifiers</span>
            </li>
            <li>
              <span className="wb-status-dot is-citation" aria-hidden="true" />
              <span>Ownership is isolated per authenticated SaaS workspace tenant</span>
            </li>
          </ul>
        </section>
        <section className="wb-inspector-section">
          <p className="wb-inspector-heading">Shortcuts</p>
          <div className="wb-shortcut-grid">
            <span>Switch stages</span>
            <kbd>Alt + 1..5</kbd>
            <span>Toggle sidebar</span>
            <kbd>[</kbd>
            <span>Toggle inspector</span>
            <kbd>]</kbd>
          </div>
        </section>
      </div>
    </>
  );
}

export function CompatibilityPolicyNote({
  walkthroughEnabled,
  onToggleWalkthrough,
}: {
  walkthroughEnabled: boolean;
  onToggleWalkthrough: () => void;
}) {
  return (
    <section className="wb-inspector-section mb-3">
      <div className="flex items-center justify-between gap-2">
        <p className="wb-inspector-heading m-0">6-gate compatibility policy</p>
        <button
          type="button"
          aria-pressed={walkthroughEnabled}
          onClick={onToggleWalkthrough}
          className="wb-text-link"
        >
          {walkthroughEnabled ? 'Hide sample' : 'Sample preview'}
        </button>
      </div>
      <p className="text-[11px] text-muted-foreground leading-relaxed mt-1 mb-0">
        Mappings require symbol, shape, unit, domain, role, and regime alignment plus a
        written human review rationale before Step 04 compilation.
      </p>
    </section>
  );
}
