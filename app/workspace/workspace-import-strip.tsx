'use client';

import type { SyntheticEvent } from 'react';
import { CircleDot, Link2, Plus } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';

export function WorkspaceImportStrip({
  hasPersistedGraph,
  isImportExpanded,
  onExpandImport,
  paperId,
  paperTitle,
  paperVersion,
  evidenceNodeCount,
  importNotice,
  localTex,
  onToggleLocalTex,
  texSource,
  onTexSourceChange,
  onTexFilenameChange,
  texTitle,
  onTexTitleChange,
  onNotice,
  paperUrl,
  onPaperUrlChange,
  isImporting,
  importPhaseIdx,
  importPhases,
  onSubmit,
}: {
  hasPersistedGraph: boolean;
  isImportExpanded: boolean;
  onExpandImport: (expanded: boolean) => void;
  paperId: string;
  paperTitle: string;
  paperVersion: number;
  evidenceNodeCount: number;
  importNotice: string;
  localTex: boolean;
  onToggleLocalTex: (localTex: boolean) => void;
  texSource: string;
  onTexSourceChange: (value: string) => void;
  onTexFilenameChange: (value: string) => void;
  texTitle: string;
  onTexTitleChange: (value: string) => void;
  onNotice: (value: string) => void;
  paperUrl: string;
  onPaperUrlChange: (value: string) => void;
  isImporting: boolean;
  importPhaseIdx: number;
  importPhases: readonly string[];
  onSubmit: (event: SyntheticEvent<HTMLFormElement>) => void;
}) {
  return (
    <section
      id="paper-import"
      className={`import-strip ${hasPersistedGraph && !isImportExpanded ? 'is-compact' : ''}`}
      aria-label="Import a paper"
    >
      {hasPersistedGraph && !isImportExpanded ? (
        <div className="import-compact-row">
          <div className="import-compact-info">
            <Link2 size={14} className="text-primary shrink-0" />
            <span className="font-semibold text-xs text-foreground">
              Active:
            </span>
            <span className="text-xs text-muted-foreground truncate font-medium">
              {paperId.startsWith('tex_') ? 'local .tex · ' : 'arXiv:'}{paperId} &mdash; {paperTitle}
            </span>
            <Badge
              variant="outline"
              className="text-[10px] py-0 h-4 border-emerald-500/40 text-emerald-800 dark:text-emerald-400 bg-emerald-500/10 shrink-0"
            >
              v{paperVersion} · {evidenceNodeCount} nodes
            </Badge>
            <span
              className="import-compact-notice text-xs text-muted-foreground truncate hidden xl:inline"
              aria-live="polite"
              title={importNotice}
            >
              · {importNotice}
            </span>
          </div>
          <div className="import-compact-actions flex items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              className="h-6 text-xs text-muted-foreground hover:text-foreground px-2"
              onClick={() => onExpandImport(true)}
            >
              Change Paper
            </Button>
          </div>
        </div>
      ) : (
        <>
          <div className="import-label">
            <Link2 size={16} />
            <fieldset aria-label="Paper source">
              <button type="button" aria-pressed={!localTex} onClick={() => onToggleLocalTex(false)}>arXiv HTML</button>
              <button type="button" aria-pressed={localTex} onClick={() => onToggleLocalTex(true)}>.tex / LaTeX</button>
            </fieldset>
          </div>
          <form className="import-form" onSubmit={onSubmit}>
            {localTex ? <div className="tex-import-fields">
              <input id="tex-source-file" name="tex_source_file" type="file" accept=".tex,.txt" aria-label="Upload LaTeX source" onChange={async event => {
                const file = event.target.files?.[0];
                if (!file) return;
                if (file.size > 512 * 1024) { onNotice('LaTeX source exceeds 512 KiB.'); return; }
                try {
                  onTexSourceChange(await file.text());
                  onTexFilenameChange(file.name);
                } catch { onNotice('Could not read the selected file.'); }
              }} />
              <textarea id="tex-source-content" name="tex_source" aria-label="Paste LaTeX source" required value={texSource}
                onChange={event => { onTexSourceChange(event.target.value); onTexFilenameChange(''); }} />
              <Input id="tex-source-title" name="tex_title" aria-label="Optional document title" placeholder="Document title (optional)"
                maxLength={2000} value={texTitle} onChange={event => onTexTitleChange(event.target.value)} />
            </div> : <Input
              id="arxiv-paper-url"
              name="paper_url"
              aria-label="arXiv HTML paper URL"
              value={paperUrl}
              onChange={(event) => onPaperUrlChange(event.target.value)}
              className="paper-url-input"
              spellCheck={false}
            />}
            <Button
              className="import-button"
              type="submit"
              disabled={isImporting}
            >
              <Plus size={16} />
              {isImporting ? 'Importing…' : 'Import paper'}
            </Button>
            {hasPersistedGraph ? (
              <Button
                variant="outline"
                size="sm"
                type="button"
                className="h-10 px-3 text-xs shrink-0"
                onClick={() => onExpandImport(false)}
              >
                Collapse
              </Button>
            ) : null}
          </form>
          {isImporting ? (
            <ol className="wb-import-stepper" aria-live="polite">
              {importPhases.map((phase, idx) => (
                <li
                  key={phase}
                  className={
                    idx < importPhaseIdx
                      ? 'is-done'
                      : idx === importPhaseIdx
                        ? 'is-active'
                        : ''
                  }
                >
                  <span className="wb-status-dot" aria-hidden="true" />
                  <span>{phase}</span>
                </li>
              ))}
            </ol>
          ) : (
            <p className="import-notice" aria-live="polite">
              <CircleDot size={13} />
              {importNotice}
            </p>
          )}
        </>
      )}
    </section>
  );
}
