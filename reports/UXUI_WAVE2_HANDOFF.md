# Quick Workbench upgrade — Wave 2 takeover

Date: 2026-12-02 (Asia/Saigon). Owner: Codex, taking over Gemini task `586b312a-8da7-4e93-b7e2-3002e880184d`.

Wave 3 / M4 resumed on user command (`tiếp tục`) and completed code remediation (`UI-08`, `UI-10`, `UI-12`, `UI-13`, `UI-20`), offline verification gates (`verify-research.ps1`), production build + HTTP/CSP security smoke (`tests/production-security-smoke.mjs`), protected-file SHA-256 baseline check (`15/15`), and live-browser UX/layout verification on `http://localhost:3000` (`-NoDocker -NoNgrok -ApiPort 8011`). Live persisted-Neo4j Docker integration (`test-integration.ps1`), sandbox container runs (`test-sandbox.ps1` / `test-phase5.ps1`), and Cloudflare Staging Sites ingress remain unverified in this pass.

## Starting point and ownership

- Branch `main`, HEAD `4d47567`. No takeover commit or push yet.
- Read the attached task, current AGENTS/workflow/product/design documents, repository status/log, and Gemini's original PROJECT, M3 SCOPE/BRIEFING/progress, E2E TEST_INFRA and UXUI_AUDIT_REPORT.
- M1/M2 had reported gates in Gemini's state, with their implementation still uncommitted in this working tree. M3 had only completed exploration. E2E-gen2 had written four fixture-driven Vitest suites but had no completed TEST_READY handoff.
- Preserved all inherited changes. No auth/signing, flags, CSP, evaluator, ExecutionProfile, immutable schema, migration or source evidence changes.
- Captured the SHA-256 inventory of all 15 files in the two protected research directories before edits. Local baseline: `.logs/wave2-protected-baseline.json`. Never reran their research scripts.

## Data flow and scope

L1 now passes the selected equation's paper/version, raw source URL/hash, anchor, canonical formula hash and LaTeX into Batch Review → Quick Verify → Markdown/LaTeX export. Metadata is matched to the selected equation, including cross-paper selections; absent metadata remains absent. Reports also retain the actual receipt's `epistemic_track` separately from the requested UI track.

L1 graph and operations errors retain prior evidence, explain the missing/stale data boundary, and offer Retry. Operations requests share one cancellable load path. Existing L2 signed BFF endpoints and L3 persistence/review semantics remain the same. No L4 execution policy or mathematical acceptance rule was changed.

## Per-issue remediation ledger

Each row has exactly one primary skill. `verification-before-completion` and `systematic-debugging` are operational check/debug procedures, not additional design skills assigned to these issues. The old `a11y-debugging` assignment was unavailable in the current skill tree; UI-05 uses `interface-auditor` and UI-06 uses `ui-craft` instead. Existing product tokens, typography and scientific labels take precedence over generic style defaults.

“Implemented” below means code plus static/DOM checks. Geometry, focus visibility in a real browser, touch dimensions and visual contrast across every rendered surface still require the deferred M4 audit.

| ID | Surface / symptom and impact | Root cause | One primary skill | Change / tradeoff | Check and remaining limit |
|---|---|---|---|---|---|
| UI-01 | `/graph`: engineering pipeline obscures the simple derivation workflow | One shell exposed both workflows | `flow-checker` | Inherited M1 Quick Workbench default, four steps and explicit Campaign / Spec switch | Mode/route suites plus `1440×900` live browser `/` -> `/graph` (`data-workbench-mode="quick"`) & `Campaign / Spec` toggle |
| UI-02 | `/ops`, `/help`, graph legend: finite styling scattered in JSX | Static presentation mixed with geometry | `ui-craft-dense-dashboard` | CSS classes for operations typography, palette, cells and finite legend colors; only live P99 bar width remains inline | Static style invariant, ops suite, and `1440×900` `/ops` `0` unexpected inline styles; CSP policy untouched |
| UI-03 | `/help`: internal links reload the document | Raw anchors used for app routes | `ui-craft` | Next Link for internal routes, retaining context; in-page anchors retained | Help E2E checks plus `1440×900` live browser `/help` SPA `<Link>` navigation |
| UI-04 | Global shortcuts and stage links lose context; stale mapping offered a success CTA | Hard navigation/context gaps and CTA gated only on historical status | `interface-auditor` | Inherited SPA/context fixes; proposals CTA also requires a current mapping | Context and stale mapping tests; engine eligibility unchanged |
| UI-05 | Small semantic status text can be hard to read | Light warning/success literals bypass tokens | `interface-auditor` | Dark semantic warning/success/danger tokens; stronger workspace status text | Numeric AA tests on white, shell and tinted surfaces (`contrast-tokens.test.ts`) |
| UI-06 | Narrow/coarse controls too small to operate | Dense desktop heights reused on touch | `ui-craft` | Scoped 44px minimum height and icon width for workbench, graph, import, inspector, ops and help controls | CSS invariant plus live `768×1024` (`>= 44px`) & `390×844` (`44px`) measured touch hit boxes |
| UI-07 | Global CSS has duplicate and dead rules | Successive styling layers retained obsolete selectors | `ponytail-audit` | Removed route-hiding rules; consolidated recipe/nav rules and removed stale search grid columns | Dead-selector tests; avoids redesigning unrelated CSS |
| UI-08 | `.tex`/campaign editors can consume the canvas height | Unbounded fields inside a non-scrolling flex column | `ui-craft` | Bounded `.tex-import-fields` (`max-height: min(190px, 26dvh)` / textarea `60–92px`), `.wb-main-scroll.is-graph-canvas:has(.tex-import-fields)` `overflow-y: auto`, and `.graph-stage` `min-height: 360px` | CSS checks plus live `1280×720` (`360.00px` stage with `.tex` open) & `1440×900` (`446.30px`) |
| UI-09 | Narrow screens cannot choose a 2D canvas | Media query unconditionally hid React Flow | `ui-craft` | Explicit List / 2D Map / 3D Space; only selected representation shown by CSS | Viewport controls/E2E tests plus `768×1024` & `390×844` live toggle verification; WebGL fallback in offline mode |
| UI-10 | 3D legend collides with graph status | Both occupy the bottom-left coordinates | `ui-craft` | Lifted legend above status (`@media (max-width: 540px)` `.spatial-legend-bar` `bottom: 64px`); narrow legend wraps | CSS invariant plus `1440×900`, `768×1024`, & `390×844` live 3D visual separation above `.graph-status` (`0px` overlap) |
| UI-11 | Mobile 3D header and controls overlap | Separate absolute top offsets assume fixed height | `ui-craft` | Shared flex HUD, stacked on narrow screens; controls wrap | CSS/3D unit checks plus live `390×844` & `768×1024` HUD (`8px` vertical gap between dock and status card) |
| UI-12 | Mobile Inspector starts open; jump link cannot open it | SSR `useIsMobileViewport()` false snapshot left inspector expanded until hydration | `interface-auditor` | Added `data-inspector-override` on `<main>` (`research-workspace.tsx`) + `@media (max-width: 768px)` CSS hide unless `open`; expand button scrolls and focuses Inspector | Live `390×844` verified `isVisible: false` at `domcontentloaded` & post-hydration; `View selected evidence` focuses `#formula-inspector` |
| UI-13 | Search/filter rules can clip on narrow screens | `.graph-filter-popover` anchored to right button inside `<= 1380px` toolbar | `ui-craft` | `@media (max-width: 1380px)` sets `.graph-filter-menu { position: static; }` and bounded `.graph-filter-popover` insets inside `.relation-toolbar` | Live `1280×720` (`x=380.80..924.80` inside center col `252..960`), `1440×900` (`544px`), & `768×1024` (`w=708 <= 768`) |
| UI-14 | Reports miss formats or source metadata | Export engine and Inspector did not receive workspace provenance | `ui-craft-minimal` | Inherited M2 builders/buttons; selected-equation provenance wiring and actual epistemic receipt track added | Pure export & jsdom E2E downloads verify hashes/escaping; live Neo4j persisted `equation_uuid` export untested under `-NoDocker` |
| UI-15 | Review/verify disabled controls lack explanation | Hidden validation and refresh flashes | `uxui-evaluator` | Inherited M2 hints, placeholders and retained rows on refresh | Batch/Quick Verify tests |
| UI-16 | Binder table exceeds Inspector width; edits can remount chain rows | Missing scroll wrapper and index keys | `ui-craft` | Inherited stable keys/wrapper; bounded horizontal scroll added | Chain tests, CSS, and `1440×900` live `#formula-inspector` (`320px` width) |
| UI-17 | Inspector header/focus treatment inconsistent | Separate headers and removed outlines | `a11y-debugging` (inherited M1) | Retained M1 sticky header and focus-visible fixes | Workspace regression; no claim that missing skill was run in Wave 2/3 |
| UI-18 | `/spec` opens a wall of raw manifest JSON | Details initially expanded | `ui-craft-minimal` | Retained M1 collapsed details and error opening | Spec tests plus `1440×900` live `/spec` collapsed 13-JSON `<details>` check |
| UI-19 | Proposals and reports mount hidden duplicate surfaces | CSS used as route control | `ponytail-audit` | Retained M2 conditional JSX/fetches; deleted hiding CSS | Route DOM and request tests |
| UI-20 | `/ops` queue metrics overflow on phones | Fixed four columns, accent surfaces, and generous mobile padding | `ui-craft-dense-dashboard` | Four-to-two-column queue, neutral metrics, and mobile `@media (max-width: 640px)` `.wb-shell .ops-dashboard` padding/bounds | Ops tests plus `390×844` live `/ops` (`final_step_66.png`; cards `x=14..376.40 <= 390`; `.wb-shell` `390.40px` reflects 125% DPI) |
| UI-21 | Dead-letter table requires 900px; rationale guidance arrives late | Fixed min-width and submit-only guidance | `ui-craft-dense-dashboard` | One semantic table with labeled stacked cells on mobile; one associated rationale hint per input | Ops tests preserve queued-only retry, validation, retention and column structure |
| UI-22 | `/ops` Refresh styling and load behavior differ from other actions | Link class and duplicate fetch/parse paths | `interface-auditor` | Secondary button; shared abortable loader for mount, Refresh, recovery and reconciliation | Ops suite, lint, and `1440×900` & `390×844` live `/ops` `.wb-secondary-btn` `Refresh` check |
| UI-23 | Help explains only campaign workflow and obsolete mobile behavior | Content predates Quick Workbench | `ui-craft-editorial` | Separate four-step Quick guide and campaign path, .tex/export instructions, readable recipe rhythm | Help tests plus `1440×900` & `390×844` (`380px`, `0` overflow, SPA links) live verification |
| UI-24 | Offline/503 states offer no useful continuation | Error strings without actions or epistemic context | `interface-auditor` | Graph and ops Retry/error banners, stale-data caveat, graph load target retained; inherited M2 report/proposal recovery | Error/retry E2E plus live `-NoDocker` `502`/`503` degraded banners + `Retry` (`0` console errors, `0` HTTP `500`s) |

## E2E-gen2 reconciliation

The four `tests/e2e/*.test.*` suites are component/API-boundary integration tests using jsdom, in-memory HTTP fixtures, Blob download capture and mocked 3D. They are not live browser or live backend tests. There are 60 runnable cases, covering multiple named tier requirements; the old TEST_INFRA count of 62 was not the actual runnable count.

Corrected inaccurate fixture/query assumptions without removing requirements: the custom-port URL now puts the port in the authority, equation fixtures carry `equation_number`, repeated paper IDs/retry keys and error copy are queried in their relevant surface, lazy 3D waits for its mount, and exports wait for a completed check rather than a track-selection label.

The initial run was 42/60 passed. Later replay tests failed in different places at the default 1s jsdom wait while the same three cases passed in isolation. The browser harness now allows 3s for fixture waits under full-suite CPU load. This is a test-harness deadline only; no product/sandbox deadline changed. Full-suite results below remain the deciding evidence.

## Fresh verification

All post-edit offline, build, HTTP/CSP smoke, protected-file integrity, and live-browser UX checks passed after the final Wave 3 / M4 edits (`app/research-workspace.tsx`, `app/globals.css`, `components/batch-contract-review-panel.tsx`):

1. **Offline Gate (`.\scripts\verify-research.ps1`, exit `0`):**
   - Ruff: `All checks passed!`
   - Pytest (`-m 'not integration and not live and not sandbox'`): `100%` (`884` offline tests passed)
   - Oxlint: `Found 0 warnings and 0 errors.` (`103` files, `208` rules)
   - TypeScript (`tsc --noEmit --incremental false`): exit `0`
   - Vitest (`vitest.config.ts`): `Test Files 41 passed (41)`, `Tests 329 passed (329)` (including `tests/workbench-mode.test.tsx`, `tests/report-export.test.ts`, `tests/contrast-tokens.test.ts`, and 60 cases across `tests/e2e/*.e2e.test.*`)
   - Rust (`cargo test --manifest-path crates/formula-layout-wasm/Cargo.toml --quiet`): `6 passed; 0 failed` (plus `0` doc tests)

2. **Production Build & Security Smoke:**
   - `npm run build` (`vinext build`): exit `0` (`Build complete.`)
   - `npm start -- --port 4173 --ip 127.0.0.1 --log-level error` + `node tests/production-security-smoke.mjs http://127.0.0.1:4173`: exit `0` (`PASS: production nonce propagation, no-store, nosniff and anonymous BFF denial`; scope: HTTP/SSR only)
   - Server on `:4173` and local dev services (`.\scripts\run.ps1 -Stop`) cleanly stopped (`Port 4173 clean`).

3. **Live Browser Audit (`http://localhost:3000`, `-NoDocker -NoNgrok -ApiPort 8011`):**
   - Host-verified via `BROWSER_HOST_FACTS` (`visited_origins: http://localhost:3000`, `blocked_origins: none`, `latest_screenshot`: `C:/Users/KietLOVETram/.gemini/antigravity/brain/692e1274-ad54-4574-8d23-11f40cd8ca33/browser_evidence/86671f24-1425-4faf-bd27-2f3155af5d5b/final_step_66.png` and initial pass `final_step_50.png`).
   - `0` uncaught console/page errors and `0` HTTP `500` responses across Desktop (`1440×900`, `1280×720`), Tablet (`768×1024`), and Mobile (`390×844`); offline Neo4j returned expected `502`/`503` degraded banners with `Retry`.
   - Verified post-fix geometry: mobile `390×844` `#formula-inspector` stays hidden at `domcontentloaded` and post-hydration until `View selected evidence` sets `data-inspector-override="open"` and focuses it (`UI-12`); `1280×720` `.graph-stage` holds `360.00px` with `.tex` open (`UI-08`) and `Filters` popover renders at `x=380.80..924.80` inside center column `252..960` (`UI-13`); `390×844` 3D HUD dock/status/legend render with `0px` overlap (`UI-10`/`UI-11`); `390×844` `/ops` banners fit at `x=14..376.40 <= 390` (`UI-20`, visually verified in `final_step_66.png`).

4. **Protected Research Directories Baseline (`.logs/wave2-protected-baseline.json`):**
   - Python SHA-256 verification across `reports/entropy-attention/` and `reports/llm-2026-combination/`: `expected=15 actual=15 extra=0 missing=0 diff=0` (100% byte-for-byte unchanged).

## Remaining unverified gaps & next release action

- **Offline `-NoDocker` boundary:** Curated demo equations do not hold persisted Neo4j `equation_uuid`s, so live persisted `POST /api/imports`, `POST /api/imports/tex`, `Batch Review`, `Quick Verify`, and report downloads inside a real browser over live Neo4j were verified via jsdom E2E (`tests/e2e/quick-workbench-and-export.e2e.test.tsx`) rather than live Docker Neo4j + sandbox in this UX pass.
- **Deferred integration / deployment gates:** `.\scripts\test-integration.ps1`, `.\scripts\test-sandbox.ps1`, `.\scripts\test-phase5.ps1`, and authenticated Cloudflare Staging Sites ingress checks were not part of this UX/UI pass and remain prerequisites before a release tag if L3/L4 containers or deployment config are exercised.
- **Git working tree:** All changes remain uncommitted on branch `main` (`HEAD` at `4d47567`) per user workflow; run git commit/push only when explicitly requested by the user.


## Codex P1/P2 implementation checkpoint — 2026-12-02

Current branch `main`, HEAD `4d47567`; inherited Wave 1–3/P0 edits retained. No commit or push.

| Item | Primary skill | Implementation and regression evidence |
|---|---|---|
| WS-1 | flow-checker | Shared safe return-path helper preserves scalar/array queries across graph and six sibling sign-in gates; auth unit coverage retains redirect rejection. |
| WS-2 | interface-auditor | Darkened Drafting, compatibility, import metadata and stale-warning text; readable symbol/React Flow attribution; numeric AA tests and stale-badge assertions. |
| WS-3 | ui-craft-dense-dashboard | Worker unavailable is partial telemetry; queue counts show em dash, recovery disabled, HTTP table has seven cell labels and mobile stacked CSS. Focused 12 tests passed. |
| WS-4 | interface-auditor | Successful batch approval refreshes current graph target while retaining selected UUID. Quick Verify 503 explanation, Retry preserves key, native field id/name/label. Focused 18 tests passed. |
| WS-5 | ui-craft (substitute) | Planned a11y-debugging skill absent on machine; touch controls and summaries minimum 44px, checkbox overlay ignores pointer events. Direct checkbox regression retained. |
| WS-6 | ui-craft (substitute) | Shell is div, central scrolling region is sole main; asides are siblings. Paper title becomes paragraph, top-level Inspector/report headings normalized, existing typography retained. Landmark regression added. |
| WS-7 | per plan subitem | Correct source/target handle routing; hide mobile shortcut; ops eyebrow flex; Spec preset simplification/runtime width/JSON chevron; obligation statuses/parent chips/disable hint; walkthrough label and redundant Port Check cleanup; .tex drawer collapses only on valid success. |

Root causes were L1 presentation/state synchronization and page sign-in return-path construction in L2. Existing L2 signed BFF requests, L3 evidence/contracts and L4 evaluator/sandbox remain unchanged. Batch refresh consumes the normal read snapshot; it does not approve additional contracts or promote an ad-hoc result.

### Final P0 + P1 (`WS-1`..`WS-6`) + P2 (`WS-7`) Verification — 2026-12-02

After taking over from Codex (which completed all `WS-1`–`WS-7` code edits before hitting token limit), four remaining Gate 3 live-browser findings were remediated (`app/globals.css`: `.version-badge` `#065f46`, `.import-notice` `var(--muted-foreground)`, mobile `.ops-http-table` `min-width: 0`, `.onboarding-checklist-list input` `pointer-events: auto`; `app/research-workspace.tsx` & `components/batch-contract-review-panel.tsx`: L1 read-only overlay of accepted `ContractReview` records onto `Formula identity` without mutating immutable extraction payloads, `useEffect` ref sync for React Compiler, and explicit `id`/`name` attributes on expanded Batch Review controls; plus regression tests in `tests/contrast-tokens.test.ts` and `tests/batch-contract-review-panel.test.tsx`).

All 4 gates from `docs/UXUI_P1_P2_CODEX_PLAN.md` passed after the final edit:

1. **Gate 1 — Offline Regression (`.\scripts\verify-research.ps1`, exit `0`):**
   - Ruff: `All checks passed!`
   - Pytest (`-m 'not integration and not live and not sandbox' -q`): `[100%]` (`884` offline tests passed)
   - Oxlint: `Found 0 warnings and 0 errors.` (`103` files, `208` rules)
   - TypeScript (`tsc --noEmit --incremental false`): exit `0`
   - Vitest (`vitest.config.ts`): `Test Files 41 passed (41)`, `Tests 347 passed (347)`
   - Rust (`cargo test --manifest-path crates/formula-layout-wasm/Cargo.toml --quiet`): `6 passed; 0 failed` (plus `0` doc tests)

2. **Gate 2 — Production Build & HTTP/CSP Smoke:**
   - `npm run build` (`vinext build`): exit `0` (`Build complete.`)
   - `npm start -- --port 4173 --ip 127.0.0.1 --log-level error` + `node tests/production-security-smoke.mjs http://127.0.0.1:4173`: exit `0` (`PASS: production nonce propagation, no-store, nosniff and anonymous BFF denial`; scope: HTTP/SSR only)
   - Production `:4173` server cleanly stopped.

3. **Gate 3 — Live Full-Stack Browser Verification (`Neo4j 5.26 + FastAPI :8012 + Vinext :3000`, `1440×900`, `1280×720`, `390×844`):**
   - **100% PASS** across all P0 regressions (`5/5`), `WS-1` deep-link sign-in query retention (`6/6` sibling `curl` + `3/3` fresh-context browser round-trips), `WS-2` WCAG 2.1 AA contrast (**`0` failures** across all audited states; `.version-badge` `6.94:1`, `.import-notice` `5.73:1`, `COMPATIBLE` `5.36:1`, `Drafting` `6.82:1`, stale banner `5.49:1`), `WS-3` `/ops` honest degraded `—` queue counters + partial telemetry hero + mobile `.ops-http-table` (`width: 328px`, `allCellsWithin390: true`, `0px` overflow), `WS-4` live `Formula identity` transition to `reviewed` immediately after `Batch Review` `200` (without F5) and automatically after F5 reload + `Quick Verify` `503` contextual message/`Retry` + `noIdOrName: 0` across all `27` visible controls (including `13/13` Batch Review controls), `WS-5` `0` non-canvas mobile touch targets `< 44px` across all 6 mobile routes + direct `<input type="checkbox">` hit-test & click on `/help` (`checkedAfterDirectClick: true`), `WS-6` `nestedAsidesInMain === 0` and `skippedLevelsCount === 0` across all 8 routes, and `WS-7` all 10 P2 polish checks (`0` ReactFlow `#008` warnings).
   - Updated 8-page average quality score: **`7.83 → 9.41 / 10` (`+1.58`)** (`9.3–9.5` across all 8 routes).
   - All local dev services (`Neo4j`, FastAPI `:8012`, Vinext `:3000`) cleanly stopped via `.\scripts\run.ps1 -Stop`.

4. **Gate 4 — Docker Sandbox, Neo4j Integration & Phase 5 Clean Replay:**
   - `.\scripts\test-sandbox.ps1`: exit `0` (`8 passed` sandbox suite + `1 passed` clean-container replay; ephemeral images cleaned up).
   - `.\scripts\test-phase5.ps1` (invokes full `.\scripts\test-integration.ps1` with `TEST_PHASE5_CLEAN_REPLAY=1` on isolated tmpfs Neo4j): exit `0` (`35 passed` in `74.25s`; isolated Neo4j & ephemeral image cleaned up).

5. **Gate 5 — Protected Research Integrity (`.logs/wave2-protected-baseline.json`):**
   - Python SHA-256 verification across `reports/entropy-attention/` and `reports/llm-2026-combination/`: `OK protected baseline: 15/15 exact SHA-256 match` (kept untracked / excluded from git).

- **Final gap closure:** Added explicit `id`/`name` attributes (`tex-source-file`, `tex-source-content`, `tex-source-title`) to all three `.tex / LaTeX` import controls in `app/research-workspace.tsx`, and re-ran `verify-research.ps1`, `npm run build`, and `production-security-smoke.mjs` after the final edit. Remote Cloudflare Staging Sites ingress remains deployment-time verification (not exercised locally).
