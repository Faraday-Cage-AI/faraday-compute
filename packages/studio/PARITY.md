# Studio SvelteKit migration: parity checklist

This checklist tracks the cutover from the plain-JavaScript Studio to the SvelteKit app in
`packages/studio`. Every row must pass before merge, with a linked test or a recorded manual check.
The reference copy of the old Studio is `origin/main` at `dcf0765`.

Status values: `pending`, `test` (an automated test covers the row; see Evidence), `manual`
(a recorded manual check; see Evidence), `dropped` (with a written reason).

Reference screenshots of the old Studio (every page at 1440 px and 390 px, plus the signed-out
state, the connect dialog and search) live in `packages/studio/reference/legacy/`. They are not
committed. Regenerate them from `origin/main` with synthetic data (`POST /v1/data/demo`,
`/v1/environments/example`, `/v1/traces/example`).

## A. Existing functionality coverage (`docs/studio.md`)

| ID | Operation | Studio control | Boundary | Status | Evidence |
| --- | --- | --- | --- | --- | --- |
| A01 | ERP import, dataset build, integrity verification, artifact export | Data forms and artifact detail | Browser imports up to 1 MiB; full request up to 2 MiB | pending | |
| A02 | Multiple source selection, field projection, split fractions/seed | Import and build forms | Server enforces project, evidence and permission compatibility | pending | |
| A03 | Save and resume learning choices | Training → New learning draft; Edit choices; Revision history | No cloud setup needed; edits cannot overwrite a newer revision | pending | |
| A04 | Resume one workflow | Environments → Open environment; Back to workflow from reports/drafts | Exact data version with recent comparisons, drafts and job plans; refresh reads saved state only | pending | |
| A05 | Connect compute to a learning draft | Draft detail → Connect compute | Requires reviewed data, model choice, target context and compute budget; no workload submitted | pending | |
| A06 | Create model/training/evaluation plans | Page forms generated from the API schema | Creating a plan does not start a workload | pending | Partly: `src/lib/features/plans/new-plan.svelte.test.ts` (creates a serving plan draft, opens it and goes to its page; training fills the method's file and clears it when the dataset lacks it; an evaluation can target a serving plan; connecting compute to a learning draft creates a job plan from the draft), `plan-fields.test.ts` (labels, types and limits each schema property and skips the fixed ones; request bodies), `src/routes/deployment/page.svelte.test.ts` (offers a serving plan when there are no plans). The New plan actions on Models, Training and Evaluations land with those pages |
| A07 | Read plans, manifests and audit events | Plan detail; full or foundation YAML download | Foundation export omits Job, Deployment and Service | test | `src/lib/features/plans/plan-view.svelte.test.ts` (loads the plan, shows its record and renames the detail; downloads the manifest and the foundation resources; reads live status and the audit trail into the output), `e2e/deployment.e2e.ts` (the deployment page lists a saved plan and opens its review, including Download YAML). The server builds the foundation export (`manifests?foundation_only=true`) |
| A08 | Approve exact plan digest | Separate review dialog and acknowledgment | Server retains digest/context checks | test | `src/lib/features/plans/plan-view.svelte.test.ts` (approving posts the digest and reloads the plan); the review dialog names the plan, namespace and cluster context and requires an acknowledgment (`src/lib/features/plans/plan-forms.ts`); `e2e/deployment.e2e.ts` (Review and approve is enabled on a draft) |
| A09 | Submit workload | Separate dialog naming plan, namespace and cluster | Disabled when cluster writes are disabled; preflight still applies | test | `src/lib/features/plans/plan-view.svelte.test.ts` (submitting needs the plan name typed out; disabled cluster writes disable deletion and say why, which also checks Submit to cluster). Preflight stays on the server |
| A10 | Observe live state and collect evaluation results | Explicit buttons in plan detail | Reads the configured cluster; errors remain visible | test | `src/lib/features/plans/plan-view.svelte.test.ts` (reads live status and the audit trail into the output; collects an evaluation's results; a failed read shows its error and keeps the earlier output) |
| A11 | Release eligibility | Evaluation or Deployment form | Reports eligibility; never changes production traffic | pending | |
| A12 | Namespace deletion | Destructive action requiring typed namespace | Deletes associated PVCs/Secrets; completion requires live observation | test | `src/lib/features/plans/plan-view.svelte.test.ts` (deleting the namespace asks in an alert dialog and sends DELETE: types the namespace, acknowledges, then says to check live status; disabled cluster writes disable deletion and say why), `e2e/deployment.e2e.ts` (Delete namespace is disabled with its reason while cluster writes are off) |
| A13 | Correction capture and review | Reviews forms and answer comparison | Reviewer identity is an operator declaration | pending | |
| A14 | Lesson-set build, preview and active context | Version detail and scope form | Missing scope does not match; preview never activates | pending | |
| A15 | Activation/withdrawal | Separate review forms | Existing customer/HTTP/evaluation gates remain authoritative | pending | |
| A16 | Lesson-set export | Authenticated ZIP download | Includes runtime, license, provenance, SFT/DPO/regressions and checksums | pending | |
| A17 | Saved comparison reports | Evaluations and version detail | Lists up to 200; per-case details and JSON export | pending | |
| A18 | Local Git/doc sources, large exports, validators, offline demos | Exact commands in Developer tools | Host-local CLI; browser never supplies server paths | test | `src/routes/developer/page.svelte.test.ts` (offers the page actions and the host-local commands; copies a command), `e2e/developer.e2e.ts` (the developer page shows host commands and prepares API requests without sending them) |
| A19 | Provider configuration | Evaluations or Developer tools → Set up model providers | Download a validated config; no credential values or provider requests | pending | |
| A20 | Running a multi-endpoint comparison | CLI preview and approved command from a lesson-set detail | Execution and credentials stay on the host | pending | |
| A21 | Endpoint load tests | Evaluations → Load tests → View results / Download results | CLI execution; stopped and incomplete runs stay inspectable; never release evidence | pending | |
| A22 | Interactive inference | Inference → Add endpoint → attach budget → select model → Send | AWS-first setup; CLI registration; bounded text requests, streaming/Stop, tab-only conversations | pending | |
| A23 | Interrupted replies | Check request → Allow a new request | Partial text kept separate; original ID inspectable; explicit new paid attempt; no automatic retries | pending | |
| A24 | Inference budgets | Inference → Budgets → Create / Attach / Review | Shared local USD allowance, retained holds and recorded charges | pending | |
| A25 | Charge reconciliation | Review budget → Requests with held funds → request → Reconcile charge | Explicit evidence and revision check; no release on estimates | pending | |
| A26 | Inference usage | Recent requests → record detail | Metadata only; missing usage and cost stay unknown | pending | |
| A27 | Application inference | Inference → Applications | Review destinations/recording, issue a scoped secret once, check access, usage, replace/revoke | pending | |
| A28 | AWS readiness | Inference → Check AWS connection | Read-only checks; no prompts or allowance consumed | pending | |
| A29 | AWS access review | Endpoint review or Inference → Access plan | Download proposed policies before any grants | pending | |

## B. Interface

| ID | Behavior | Status | Evidence |
| --- | --- | --- | --- |
| B01 | Sidebar order: Overview, Training, Models, Inference; then Data & evaluation (Data with count, Trace inbox, Environments, Evaluations); Workspace (Reviews with count, Deployment); Developer tools in the footer | test | `src/routes/layout.svelte.test.ts` (groups the sidebar navigation in the original order; shows Data and Reviews counts only while a workspace is loaded). Developer tools renders in `Sidebar.Footer` in `src/lib/shell/app-sidebar.svelte` |
| B02 | Sidebar collapses to icons; the only local-storage value is `faraday.sidebar.compact` | test | `e2e/shell.e2e.ts` (the collapsed sidebar survives a reload and is the only stored value); `src/lib/components/ui/sidebar/sidebar.svelte.test.ts` (collapses to icons, stores `faraday.sidebar.compact`, writes no cookie, survives blocked storage) |
| B03 | On phones, navigation opens from the header; training rows become cards | pending | Navigation only so far: `e2e/shell.e2e.ts` (on phones the header opens the navigation and Escape closes it), `src/routes/layout.svelte.test.ts` (opens and closes the phone navigation from the header). Training cards land with Training |
| B04 | Data, Environments and Evaluations share the compact tab and list layout | pending | |
| B05 | Data has project and text filters | pending | |
| B06 | Environments has data-origin and text filters; comparisons on a separate tab with active/finished filters | pending | |
| B07 | Evaluation tabs: workflow runs, paired model comparisons, job plans; cost assumptions, load tests and release checks under "Quality, cost and load tests" | pending | |
| B08 | Filtering searches loaded records only, never sends a model request; "Clear filters" restores the loaded list | pending | |
| B09 | Source-blocked environments stay inspectable with Compare disabled; synthetic labels, partial-run statuses, source warnings and truncated-list notices stay visible | pending | |
| B10 | "New comparison" opens model selection and approval; with several eligible environments, choose one first; opening does not run or charge | pending | |
| B11 | Training combines status, base-model and text filters; Clear filters keeps the workspace; live updates preserve choices; last successful read time shown; 100-run limit labeled; setup details and advanced plans behind disclosures | pending | |
| B12 | "Try model" checks source permission, serving lease and budget before opening Inference (from Training or Models); never sends a prompt | pending | |
| B13 | Developer tools → "Start with a working request": examples and limits from OpenAPI; trace (timing or content), outcome, JSONL/CSV import, environment tasks; download JSON and copy matching cURL; never submits or includes credentials | test | `src/lib/features/developer/api-examples.test.ts` (is null until a workspace and the OpenAPI document are loaded; operator imports name the operator token and apply the tenant to their policy; the request file is indented JSON ending with a newline), `src/routes/developer/page.svelte.test.ts` (starts with the timing trace and copies or downloads its request without sending it; switches tasks and examples, keeping IDs, and adds service headers on request; asks for a refresh until the OpenAPI document is loaded), `e2e/developer.e2e.ts` (the developer page shows host commands and prepares API requests without sending them). The tasks are trace, outcome, data import and eval-task import (`src/lib/codegen/api-examples.js`); generated requests run against live receivers in `tests/test_studio_api_examples.py` |
| B14 | Example trace/outcome IDs and outcome observation time stay fixed until disconnect/reload; timing-only example does not permit outcomes | test | `src/lib/features/developer/api-examples.test.ts` (the timing trace uses the timing ID and accepts no later outcomes; the content trace and its outcome share one trace ID and a fixed observation time; keeps the choices and IDs for the connection and starts over after disconnecting), `src/routes/developer/page.svelte.test.ts` (switches tasks and examples, keeping IDs) |
| B15 | Header search and Cmd/Ctrl+K search names and IDs | test | `src/lib/shell/search.test.ts` (matches IDs as well as names, ignoring case; returns at most 12 results), `src/lib/shell/search-palette.svelte.test.ts` (opens with Cmd+K or Ctrl+K and starts from an empty query; ignores the shortcut while another dialog is open; asks for a token when the shortcut is pressed while disconnected), `e2e/session.e2e.ts` (the search shortcut asks for a connection, then searches pages and records; it also opens the palette from the header Search button) |
| B16 | Logo and favicon use `faraday-logo.svg`, still served at `/studio/faraday-logo.svg` | test | `tests/test_studio_workflows.py::test_studio_bundles_brand_asset_without_external_dependencies`; favicon link in `src/app.html` |
| B17 | Navigating stops polling, closes the detail view, resets the filter and selection, focuses `<main>` and scrolls to the top | test | `src/routes/layout.svelte.test.ts` (navigating resets the page state, closes the detail view, scrolls to the top and focuses main), `src/lib/state/studio.test.ts` (pageChanged stops page and detail work, resets the view and keeps connection polls), `e2e/shell.e2e.ts` (navigating moves focus to the main content) |
| B18 | Footer shows the last update time and links to `/docs` (API reference) | test | `src/routes/layout.svelte.test.ts` (keeps the skip link, main landmark, brand link and API reference; shows the gate until the workspace loads, then the page), `e2e/session.e2e.ts` (token mode keeps the token in memory only and asks again after a reload: "Updated" after connecting, "No data loaded" after the reload) |
| B19 | Notices appear in a `role=status` region | test | `src/lib/shell/notice-region.svelte.test.ts` (announces notices in one status region; shows errors with the destructive look), `src/routes/layout.svelte.test.ts` (refreshes the workspace from the header), `e2e/session.e2e.ts` (disconnecting clears the workspace and announces it) |
| B20 | Old `/studio/#page` links land on the matching page; unknown hashes land on Overview | test | `e2e/shell.e2e.ts` (old #page links open the matching page and unknown names open Overview), desktop and 390 px |

## C. Session and recovery

| ID | Behavior | Status | Evidence |
| --- | --- | --- | --- |
| C01 | Token mode: the operator token stays in tab memory only, never in a URL, storage or cookie; reload requires reconnecting | test | `e2e/session.e2e.ts` (token mode keeps the token in memory only and asks again after a reload: checks the URL, local and session storage keys and values, `document.cookie` and the browser context cookies), desktop and 390 px |
| C02 | Disconnect clears the token and loaded records | test | `src/lib/state/studio.test.ts` (disconnect stops every poll, aborts a stream, resets records and bumps the epoch) |
| C03 | Company sign-in opens the workspace automatically and survives a reload without a token | test | `src/lib/state/studio.test.ts` (start opens the workspace from the company session), `src/routes/layout.svelte.test.ts` (shows the gate until the workspace loads, then the page; sets the current page before starting the session). A reload mounts the layout again, which opens the workspace from the company session with no token. The e2e server has no Cloudflare Access, so e2e covers token mode only |
| C04 | Session shape validated (`cloudflare_access`, email, tenant, role `operator`, `expires_at`); header shows the signed-in email | test | `src/lib/state/studio.test.ts` (rejects an unexpected session response without retrying), `src/lib/session/gate.test.ts` (connectionStatus shows the signed-in email), `src/routes/layout.svelte.test.ts` (shows the signed-in email and tenant after a company sign-in) |
| C05 | Writes through a company session send `X-Faraday-CSRF: 1`; explicit invalid bearer credentials never fall back to cookies | test | `src/lib/api/request.test.ts` (sends the CSRF header and no token in session mode; sends the token, JSON headers and caller headers last in token mode), `src/lib/state/connections.test.ts` (authentication denials do not retry and local token mode remains available); server: `tests/test_access.py::test_explicit_invalid_bearer_does_not_fall_back_to_cookie_identity`, `tests/test_inference_recovery.py::test_company_actor_csrf_and_application_credential_boundaries` |
| C06 | Expiry clears loaded records; when idle, reopens the current page through company sign-in at most once per minute per tab (timestamp in session storage only) | test | `src/lib/state/connections.test.ts` (expiry during workspace load clears records and rejects late reads; session handoff is bounded and never redirects a write or open form) |
| C07 | The handoff never runs during a write, a streaming request or an open form, or after an access denial or identity change | test | `src/lib/state/connections.test.ts` (session handoff is bounded and never redirects a write or open form: open form, pending stream, outstanding write, denial, changed tenant, offline) |
| C08 | Disabled browser storage falls back to "Continue with company sign-in" | test | `src/lib/shell/workspace-gate.svelte.test.ts` (falls back to company sign-in when session storage is blocked at expiry), `src/lib/state/connections.test.ts` (blocked storage branch of the handoff test), `src/lib/session/gate.test.ts` (asks for company sign-in after a session issue) |
| C09 | No submitted request is replayed | test | `src/lib/state/connections.test.ts` (api never retries writes or exposes malformed response content; the handoff test checks no write is sent again) |
| C10 | Authentication and network failures show a focused recovery screen, not empty counters or dead controls | test | `src/lib/shell/workspace-gate.svelte.test.ts` (shows only the recovery screen while the workspace is unavailable; asks for company sign-in after a session issue and reloads to sign in; shows a busy loader without actions while opening or reopening), `src/routes/layout.svelte.test.ts` (shows the gate until the workspace loads, then the page: no page content, "No data loaded" and a disabled refresh) |
| C11 | Network/5xx failures while opening retry only the session and workspace reads, after 2, 5, 15 and 30 seconds | test | `src/lib/state/connections.test.ts` (session and workspace recover without replacing valid identity or writing; recovery stops after bounded reads and explicit retry starts a new check) |
| C12 | A verified session keeps its expiry timer while the workspace is unavailable | test | `src/lib/state/connections.test.ts` (session and workspace recover without replacing valid identity or writing) |
| C13 | Repeated failure offers "Retry connection" and "Check company sign-in" (reloads the page), with no token prompt. The label follows the old code; `docs/studio.md` still says "Reload page" and is updated in step 6 | test | `src/lib/shell/workspace-gate.svelte.test.ts` (offers a retry and a sign-in check, without a token prompt, when the workspace stays unavailable), `src/lib/session/gate.test.ts` (offers a retry and a sign-in check for a connection issue) |
| C14 | Invalid/expired identity stops retries and clears loaded data | test | `src/lib/state/connections.test.ts` (authentication denials do not retry and local token mode remains available; expiry during workspace load clears records and rejects late reads) |
| C15 | A changed account or tenant during recovery requires reopening | test | `src/lib/state/connections.test.ts` (identity change during recovery clears the old workspace), `src/lib/session/gate.test.ts` (explains a reopening session) |
| C16 | Disconnect and sign-out cancel pending recovery; responses from an older connection cannot reopen the workspace | test | `src/lib/state/connections.test.ts` (disconnect cancels retry and late session cannot clobber a new connection; late workspace response preserves a newer inbox read), `src/lib/state/studio.test.ts` (signOut clears the workspace silently, then leaves through Access logout) |
| C17 | An open comparison retries interrupted report reads on the same schedule, keeps the last saved result with a visible message, stops after the final attempt or a non-transient error; "Refresh report" starts a fresh read | pending | |
| C18 | Writes are never automatically retried, including when the response body is lost or malformed | test | `src/lib/state/connections.test.ts` (api never retries writes or exposes malformed response content), `src/lib/api/request.test.ts` (transportError distinguishes a failed read from a write with an unknown outcome) |
| C19 | "Sign out" explains that it ends Cloudflare Access sessions across the company's apps before redirecting to the logout endpoint | test | `src/lib/shell/sign-out-dialog.svelte.test.ts` (explains that signing out ends Cloudflare Access sessions, then leaves through Access logout; keeps the session when the operator stays signed in), `src/lib/session/gate.test.ts` (signOutIdentity) |
| C20 | Every page waits for a workspace; an empty workspace offers a synthetic example and is never confused with a workspace that has not connected | pending | Waiting only so far: `e2e/shell.e2e.ts` (every page loads from the fallback page under the strict CSP and waits for a workspace), `src/lib/shell/workspace-gate.svelte.test.ts` (offers to connect when no company session exists), `src/lib/session/gate.test.ts` (workspaceGate). The synthetic example for an empty workspace lands with Overview and Data |
| C21 | 422 details map to field errors and focus the invalid field; `X-Faraday-Request-Accepted: false` on 503 is surfaced | test | `src/lib/components/studio/form-dialog.svelte.test.ts` (shows a rejected submit's message and focuses the field it names; opens the advanced section to focus an advanced field a rejection names), `src/lib/api/request.test.ts` (joins validation issues into labelled lines and keeps them as fields; marks a write refused while the workspace restarts as not accepted), `src/lib/forms/validation.test.ts`. Page forms must open through `studio.openForm`, which shows this dialog |

## D. Page workflows

| ID | Behavior | Status | Evidence |
| --- | --- | --- | --- |
| D01 | Overview: actual dataset, plan and review counts, recent plans, pending corrections, workspace status | pending | |
| D02 | Data: load sample; import approved JSONL/CSV with record ID, project, origin, data-use declaration and optional included columns | pending | |
| D03 | Data: build dataset from compatible snapshots with preview and suggested input/expected/entity mappings; optional rejected field; JSON structure vs exact text metric; ambiguous fields left blank | pending | |
| D04 | Data: train/dev/test counts, overlap and lineage; download training and evaluation files; verify hashes and download manifests | pending | |
| D05 | Data: "Evaluate this dataset" and "Train with these examples" fill the exact file path and hash | pending | |
| D06 | Training: learning drafts for SFT, workflow SFT, DPO, reward model, learned-reward GRPO and workflow RL; resume after closing the tab | pending | |
| D07 | Training: managed runs (submit, poll, stop, metrics chart and export, verified downloads); recorded cloud training receipts | pending | |
| D08 | Models: owned model inventory with server search and pagination; serving plans; intended endpoint | pending | |
| D09 | Reviews: record corrections, compare answers, approve/reject the exact digest, build lesson-set versions, preview scope, export, activate, withdraw with a reason | pending | |
| D10 | Deployment: compute profiles, cluster check, storage preparation, plan live status, audit events, manifests, approval and submission | test | `src/routes/deployment/page.svelte.test.ts` (describes the page and shows the instance configuration; lists saved compute setups as not verified; checks the cluster on request and shows each result; saves a new compute setup; links the setup commands and lists every plan), `src/lib/features/plans/plan-view.svelte.test.ts` (preparing storage needs a compute setup for the plan's context; preparing storage downloads the setup's resources; the A07–A12 tests), `e2e/deployment.e2e.ts` (both tests) at desktop and 390 px |
| D11 | Developer tools: connector, dataset-check, comparison, runtime and API commands; API examples (B13) | test | `src/routes/developer/page.svelte.test.ts` (offers the page actions and the host-local commands; copies a command; opens the connection form, the provider setup and the trace guides), `e2e/developer.e2e.ts` (all three tests) at desktop and 390 px; API examples as in B13 |
| D12 | Environments: saved workflows with training/test counts first; import help and comparison worker details on demand; synthetic example; template download | pending | |
| D13 | Environments: comparison preview with destinations, data policy and conservative holds; background run with live per-model progress, request outcomes and token estimates; "Stop after current request"; "Recent comparisons"; queue availability; blocked-run explanation; admission rejection offers a fresh preview; "Review a new comparison" restores choices without reusing approval | pending | |
| D14 | Environments: evaluation rules (prepare final test, freeze criteria), workflow costs, paired comparisons | pending | |
| D15 | Environments: SFT and workflow RL open learning drafts with the data version selected | pending | |
| D16 | Trace inbox: metadata by default; content capture fields only when selected; review with independent reviewed answer; exports | pending | |
| D17 | Trace inbox: retention panel with "Check now" | pending | |
| D18 | Trace inbox: build environment with group-split and permissions preview and separate-copy retention acknowledgment | pending | |
| D19 | Trace inbox: live updates (serial, bounded, metadata routes only), pause, history, load more | pending | |
| D20 | Trace inbox: SDK example and delivery counters; application access credentials (issue once, inspect, replace, revoke); connect services; view related work; OpenTelemetry guide; outcomes | pending | Partly: application access credentials in `src/lib/features/traces/credentials/credentials.svelte.test.ts` (issues a credential and shows its secret once, outside Studio state; shows the credential's policy and use, and its SDK setup by delivery; revokes after asking and shows the revoked credential; creates a replacement with the same policy), `open.test.ts`, `logic.test.ts` and `e2e/developer.e2e.ts` (connecting an application shows its secret once, then lists and revokes it); connecting services and the OpenTelemetry guide in `src/lib/features/traces/guides/guides.svelte.test.ts`. The SDK example, delivery counters, related work and outcomes land with Trace inbox |
| D21 | Source permission: environment approval and expiry; blocked versions keep counts with download/compare/training disabled; job details block approval, submission, YAML export and staging when required | pending | Partly: job details in `src/lib/features/plans/plan-view.svelte.test.ts` (a blocked source disables its downloads and approval and says why); the shared note in `src/lib/features/environments/source-permission-note.svelte.test.ts` and `source-permission.test.ts`. Environment approval, expiry and blocked versions land with Environments and Data |
| D22 | "Where this trace is used" and "Withdraw trace" (opens the impact view first) | pending | |
| D23 | Comparison reports: "Review requests" and metadata-only request log; inspect attempt; return to the comparison after review or reconciliation; missing ledger evidence shown as unconfirmed | pending | |
| D24 | Pending request review: local runner check, "Mark outcome unknown", lost update offers "Check saved request" without retrying | pending | |
| D25 | Inference: endpoint setup (AWS first), saved setups, aliases, catalog, quickstart code, streaming chat with Stop, conversation reset, recent requests | pending | |

## E. Security and serving

| ID | Behavior | Status | Evidence |
| --- | --- | --- | --- |
| E01 | CSP equals today's policy plus `sha256-` hashes for SvelteKit's inline startup script in `script-src` only | test | `tests/test_studio_assets.py::test_csp_allows_exactly_the_inline_startup_script`, `::test_csp_hashes_inline_script_after_newline_normalization`, `::test_page_without_inline_script_keeps_the_base_policy`, `::test_served_page_is_the_startup_snapshot_matching_its_csp`; `tests/test_source_api.py::test_studio_is_public_but_every_data_operation_requires_auth`; operator smoke (`studio_csp_hash_and_immutable_asset`) |
| E02 | No inline `style` attributes in Studio code; no CSP violations in any e2e test | test | ESLint `no-restricted-syntax` rejects `style` attributes in Svelte markup; the `e2e/fixtures.ts` guard fails every e2e test on a CSP violation. SvelteKit's route announcer carries a static inline style (upstream sveltejs/kit#11747, still open), so `vite.config.ts` removes it at build time and `layout.css` styles `#svelte-announcer` (checked in `e2e/shell.e2e.ts`). bits-ui's Command wrappers carry a static `style="display: contents;"`, which a second `vite.config.ts` plugin swaps for `data-faraday-contents` (styled in `layout.css`); the build fails if that markup changes. `e2e/session.e2e.ts` (the search shortcut asks for a connection, then searches pages and records) runs the Command palette under the CSP. The bits-ui Checkbox hidden input and the Collapsible advanced section first run in e2e with the page forms (step 5) |
| E03 | `{@html}` banned by lint; untrusted text is escaped by Svelte | test | `svelte/no-at-html-tags` is an ESLint error. Escaping component tests: `src/lib/components/studio/form-fields.svelte.test.ts` (renders untrusted labels, hints and values as text), `key-values.svelte.test.ts` (renders markup in values as text), `raw-details.svelte.test.ts` (shows the JSON only after expanding, escaping markup), `code-card.svelte.test.ts` (shows the title, description and code as text). Pages add escaping tests for record names with their legacy scenarios (section F) |
| E04 | Storage limited to `faraday.sidebar.compact` and the sign-in handoff timestamp; Studio writes no cookies | test | ESLint limits storage APIs and `document.cookie` to `#lib/storage.ts`; the sidebar component test checks its key and that no cookie is written; `src/lib/state/connections.test.ts` checks the handoff stores one timestamp; `e2e/session.e2e.ts` (token mode keeps the token in memory only and asks again after a reload) allows only `faraday.sidebar.compact` and `faraday.studio.signin-at` and no cookies; `e2e/shell.e2e.ts` (the collapsed sidebar survives a reload and is the only stored value) |
| E05 | Only same-origin requests; no external fonts, CDNs or analytics | test | The `e2e/fixtures.ts` guard fails any e2e test that requests another origin; ESLint limits `fetch`, `XMLHttpRequest`, `WebSocket` and `EventSource` to `#lib/api`; `tests/test_studio_workflows.py::test_studio_bundles_brand_asset_without_external_dependencies` |
| E06 | `_app/immutable` assets cached as immutable; HTML, `_app/version.json` and the logo revalidate | test | `tests/test_studio_assets.py::test_immutable_assets_are_cached_and_everything_else_revalidates`; `tests/test_source_api.py::test_studio_is_public_but_every_data_operation_requires_auth`; operator smoke |
| E07 | `/studio/index.html` redirects to `/studio/`; POST returns 405; traversal returns 404 | test | `tests/test_studio_assets.py::test_index_redirects_and_other_methods_are_rejected`, `::test_path_traversal_never_leaves_the_studio_directory`, `::test_extensionless_paths_fall_back_to_the_spa_page` |
| E08 | Missing build returns 503 "Studio is not built. Run `make studio`."; API and CLI keep working; serve logs a warning | test | `tests/test_studio_assets.py::test_unbuilt_studio_answers_503_while_the_api_works` (missing and empty directory), `::test_serve_warns_when_studio_is_not_built_and_still_starts` (`serve` and `studio`) |
| E09 | Wheel from `uv build` contains `faraday_compute/studio/200.html` and `_app/`; a build without them fails with the guard message | manual | 12 Dec 2026: `uv build` produced an sdist and a wheel that both contain `200.html`, `faraday-logo.svg`, `_app/version.json` and 27 `_app` files. A copy of the tree without the build failed `uv build` with the guard message; an editable install of that copy succeeded |
| E10 | Operator image builds the Studio in a Node stage and the smoke test checks the CSP hash and an immutable asset | test | CI `operator-container` job runs `scripts/operator_smoke.py` (`studio_csp_hash_and_immutable_asset`). Local run on 12 Dec 2026: image built, no Node runtime in the final image, smoke passed |

## F. Legacy test scenarios

The 22 files below loaded the old scripts into `node` and cannot survive the rewrite. Each
scenario is ported (Vitest unit, Vitest component or Playwright e2e) or dropped with a reason.

The five Python files that run generated code against live receivers (`test_studio_inference_sdk.py`,
`test_studio_trace_sdk.py`, `test_studio_trace_otel.py`, `test_studio_api_examples.py` and
`test_trace_connection.py`) keep their tests and now import the ES modules in `src/lib/codegen`
through the `codegen()` helper in `test_studio_trace_sdk.py`. Before the old generators were
deleted, 26,102 generated examples were compared between the old and new modules with no
differences.

| Legacy test | Port | Status |
| --- | --- | --- |
| `test_studio_benchmark_entry::test_benchmark_entry_preserves_model_and_uses_compatible_protocol` | | pending |
| `test_studio_comparison_metrics::test_result_table_distinguishes_partial_unreviewed_and_measured_evidence` | | pending |
| `test_studio_connections::test_session_and_workspace_recover_without_replacing_valid_identity_or_writing` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_connections::test_recovery_stops_after_bounded_reads_and_explicit_retry_starts_a_new_check` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_connections::test_disconnect_cancels_retry_and_late_session_cannot_clobber_a_new_connection` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_connections::test_expiry_during_workspace_load_clears_records_and_rejects_late_reads` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_connections::test_session_handoff_is_bounded_and_never_redirects_a_write_or_open_form` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_connections::test_authentication_denials_do_not_retry_and_local_token_mode_remains_available` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_connections::test_identity_change_during_recovery_clears_the_old_workspace` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_connections::test_api_never_retries_writes_or_exposes_malformed_response_content` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_connections::test_late_workspace_response_preserves_a_newer_inbox_read` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_connections::test_comparison_read_recovery_is_bounded_resets_on_success_and_stops_after_navigation` | With Environments (step 5); needs the comparison report view | pending |
| `test_studio_connections::test_slow_workspace_refresh_cannot_restore_a_pre_request_allowance` | `src/lib/state/connections.test.ts` (same name) | test |
| `test_studio_console_lists::test_environment_filters_keep_blocked_records_visible_and_escape_names` | | pending |
| `test_studio_console_lists::test_comparison_search_and_status_do_not_treat_partial_runs_as_success` | | pending |
| `test_studio_console_lists::test_data_project_filter_and_tab_changes_remain_local` | | pending |
| `test_studio_console_lists::test_new_comparison_only_opens_review_and_never_uses_a_blocked_source` | | pending |
| `test_studio_environment_runs::test_report_polling_discards_stale_reads_and_stops_on_disconnect` | | pending |
| `test_studio_environment_runs::test_submission_recovery_never_blindly_retries_or_reuses_approval` | | pending |
| `test_studio_environment_runs::test_preview_requires_available_worker_and_escapes_diagnostics` | | pending |
| `test_studio_environment_runs::test_request_evidence_is_bounded_escaped_and_navigation_never_retries` | | pending |
| `test_studio_environment_runs::test_charge_review_keeps_explicit_submit_and_return_to_comparison` | | pending |
| `test_studio_inference_access::test_grant_preview_pins_the_chosen_model_and_budget_without_issuing_access` | | pending |
| `test_studio_inference_access::test_issued_secret_is_not_saved_in_state_or_generated_commands` | | pending |
| `test_studio_inference_access::test_generated_setup_uses_scoped_credentials_explicit_requests_and_no_implicit_proxy` | | pending |
| `test_studio_inference_aliases::test_selection_requires_review_and_apply_pins_both_target_and_previous_version` | | pending |
| `test_studio_inference_aliases::test_lost_response_requires_reading_current_version_and_disconnect_drops_result` | | pending |
| `test_studio_inference_aliases::test_real_send_uses_alias_and_reviewed_digest_without_retrying_stale_target` | | pending |
| `test_studio_inference_catalog::test_selecting_alias_preserves_its_public_name_and_never_dispatches` | | pending |
| `test_studio_inference_catalog::test_stale_selection_cannot_replace_newer_choices_or_a_disconnected_session` | | pending |
| `test_studio_inference_catalog::test_quickstart_switches_copies_and_downloads_without_a_model_request` | | pending |
| `test_studio_inference_catalog::test_trying_aws_model_checks_connection_without_dispatch_or_budget_reservation` | | pending |
| `test_studio_inference_recovery::test_review_is_read_only_guards_active_runner_and_discards_stale_reads` | | pending |
| `test_studio_inference_recovery::test_lost_acknowledgement_response_checks_saved_state_without_automatic_retry` | | pending |
| `test_studio_inference_recovery::test_disconnect_during_acknowledgement_never_restores_private_request_details` | | pending |
| `test_studio_inference_recovery::test_unfinished_comparison_does_not_claim_zero_usage_or_cost` | | pending |
| `test_studio_inference_setup::test_save_is_explicit_and_lost_response_retries_same_identifier_and_body` | | pending |
| `test_studio_inference_setup::test_edit_pins_original_digest_and_invalid_input_stays_editable` | | pending |
| `test_studio_inference_setup::test_registered_and_withdrawn_states_do_not_offer_another_approval` | | pending |
| `test_studio_inference_setup::test_resume_restores_fields_but_preserves_imported_content_policy_in_json_editor` | | pending |
| `test_studio_inference_setup::test_converse_profile_review_and_edit_preserve_all_destinations` | | pending |
| `test_studio_inference_stream::test_fragmented_utf8_stream_requires_a_completed_receipt_and_terminal_event` | | pending |
| `test_studio_inference_stream::test_partial_text_is_visible_and_stop_requires_review_before_a_new_attempt` | | pending |
| `test_studio_inference_stream::test_answer_is_visible_during_slow_accounting_and_failed_reads_block_new_spend` | | pending |
| `test_studio_managed_runs::test_allowances_round_up_and_only_supported_methods_and_feedback_are_submitted` | `src/lib/features/training/run-request.test.ts` (same name) | test |
| `test_studio_managed_runs::test_uncertain_submission_preserves_exact_request_and_never_automatically_retries` | `src/lib/features/training/managed.test.ts` (same name) | test |
| `test_studio_managed_runs::test_polling_cannot_undo_stop_or_write_into_another_session_or_dialog` | Partly: `src/lib/features/training/managed.test.ts` (loads the stopping run after a stop request; rejects incomplete responses and never replaces a newer revision); polling lands with Training | pending |
| `test_studio_managed_runs::test_download_verifies_bytes_and_digest_and_rejects_unlisted_files` | `src/lib/features/training/files.test.ts` (same name) | test |
| `test_studio_managed_runs::test_rendering_escapes_names_and_does_not_claim_streaming_metrics_or_rlhf` | Partly: `src/lib/features/training/managed.test.ts` (same name) covers the progress and result labels; the escaped run table lands with Training | pending |
| `test_studio_managed_runs::test_run_filters_combine_and_clear_without_losing_current_results` | Partly: `src/lib/features/training/managed.test.ts` (same name) covers matching, the list summary and clearing; the "No matching runs" text and the escaped model filter land with Training | pending |
| `test_studio_managed_runs::test_try_model_from_training_rechecks_current_serving_eligibility` | `src/lib/features/models/open.test.ts` (same name) | test |
| `test_studio_managed_runs::test_training_tabs_keep_drafts_reachable_without_compute_or_model_requests` | | pending |
| `test_studio_managed_runs::test_late_run_list_cannot_replace_drafts_and_run_polling_resumes_on_return` | | pending |
| `test_studio_managed_runs::test_draft_submission_keeps_exact_route_and_never_sends_bound_fields` | `src/lib/features/training/run-request.test.ts` (same name) | test |
| `test_studio_managed_runs::test_draft_history_has_linked_runs_and_never_enables_stale_or_blocked_review` | | pending |
| `test_studio_managed_runs::test_draft_availability_can_fail_without_hiding_saved_choices_and_stale_loads_are_ignored` | | pending |
| `test_studio_managed_runs::test_bound_form_shows_reviewed_choices_and_no_infrastructure_or_retyping_fields` | | pending |
| `test_studio_managed_runs::test_draft_model_choices_support_native_methods_and_preserve_unavailable_selections` | | pending |
| `test_studio_managed_runs::test_draft_model_refresh_preserves_edits_and_is_safe_when_offline_or_superseded` | | pending |
| `test_studio_managed_runs::test_serve_again_uses_only_the_latest_quote_and_preserves_interrupted_submission` (added on `main` in `6bdf5aa`) | `src/lib/features/training/serving.test.ts` (same name; disables submitting again while the limits differ from the estimate). The Serve again button lands with Training and Models (port log `6bdf5aa`) | test |
| `test_studio_managed_runs::test_serving_performance_and_warm_session_shortcut_use_real_measurements` (added on `main` in `1fcf7cf`) | Not merged into the branch yet; lands with Training | pending |
| `test_studio_model_inventory::test_server_search_paginates_and_late_replies_cannot_replace_current_query` | Partly: pagination in `src/lib/features/models/inventory.test.ts`; query changes land with Models | pending |
| `test_studio_model_inventory::test_failed_reads_keep_snapshot_and_never_claim_an_empty_or_complete_inventory` | Partly: data layer in `src/lib/features/models/inventory.test.ts`; wording lands with Models | pending |
| `test_studio_model_inventory::test_model_details_escape_content_and_inference_rechecks_availability_without_sending` | Partly: `src/lib/features/models/open.test.ts` (same name) covers the availability recheck without sending; the escaped model detail lands with Models | pending |
| `test_studio_trace_links::test_copied_example_links_real_http_handoff_with_separate_service_policies` | Kept in Python against `src/lib/codegen` (live receiver) | test |
| `test_studio_trace_links::test_related_view_shows_children_after_parents_and_handles_missing_parents_and_cycles` | | pending |
| `test_studio_trace_links::test_related_response_cannot_reopen_closed_or_replaced_detail_or_changed_session` | | pending |
| `test_studio_trace_live::test_a_slow_older_refresh_cannot_replace_the_newer_inbox` | Partly: `src/lib/features/traces/live.test.ts` (applies only the latest read for the current connection); live loop lands with Trace inbox | pending |
| `test_studio_trace_live::test_live_reads_are_serial_bounded_and_only_use_metadata_routes` | | pending |
| `test_studio_trace_live::test_updates_stop_while_hidden_offline_or_reviewing_and_resume_with_a_fresh_check` | | pending |
| `test_studio_trace_live::test_an_early_failure_waits_for_the_slow_batch_before_scheduling_a_retry` | | pending |
| `test_studio_trace_live::test_pause_navigation_and_disconnect_ignore_an_inflight_snapshot` | | pending |
| `test_studio_trace_live::test_failures_keep_the_last_snapshot_then_stop_until_explicit_retry` | | pending |
| `test_studio_trace_live::test_success_resets_failure_backoff_and_access_errors_are_not_retried` | | pending |
| `test_studio_trace_live::test_malformed_success_response_does_not_replace_valid_records` | Partly: `src/lib/features/traces/live.test.ts` (accepts only well-formed inbox pages); live loop lands with Trace inbox | pending |
| `test_studio_trace_live::test_history_preserves_loaded_rows_and_integrity_errors_until_returning_to_latest` | | pending |
| `test_studio_trace_live::test_older_history_read_cannot_restore_data_after_disconnect_or_a_new_latest_read` | | pending |
| `test_studio_trace_live::test_live_rerender_preserves_search_selection_and_scroll` | | pending |
| `test_studio_training_metrics::test_chart_uses_actual_steps_including_zero_negative_and_missing_metrics` | | pending |
| `test_studio_training_metrics::test_refresh_preserves_metric_selection_and_exports_without_requests` | | pending |
| `test_studio_training_metrics::test_stale_replies_and_missing_history_cannot_reopen_or_fake_progress` | | pending |
| `test_studio_training_metrics::test_temporarily_unavailable_metrics_keep_the_last_observations` | | pending |
| `test_studio_training_records::test_receipt_is_inspectable_without_a_serving_action_and_untrusted_text_is_escaped` | Partly: `src/lib/features/training/open.test.ts` (opens a recorded cloud run); the receipt view lands with Training | pending |
| `test_studio_training_records::test_history_failure_keeps_last_record_and_late_read_cannot_cross_session` | Partly: `src/lib/features/training/records.test.ts` (keeps the saved records with a notice when recorded training cannot be read); history lands with Training | pending |
| `test_studio_workflow_comparisons::test_unknowns_small_groups_and_escaping_are_explicit` | | pending |
| `test_studio_workflow_comparisons::test_closed_replaced_or_disconnected_results_never_reopen` | | pending |
| `test_studio_workflow_comparisons::test_change_baseline_and_export_keep_exact_snapshot_without_dispatch` | | pending |
| `test_studio_workflow_costs::test_unknown_stale_and_zero_costs_remain_distinct_and_references_are_escaped` | | pending |
| `test_studio_workflow_costs::test_closed_replaced_or_disconnected_dialogs_never_reopen_from_late_reads` | | pending |
| `test_studio_workflow_costs::test_forms_save_current_revision_clear_blank_fields_and_do_not_dispatch` | | pending |
| `test_studio_workflow_costs::test_late_save_does_not_replace_another_form_and_late_export_does_not_download` | | pending |
| `test_studio_workflow_evaluations::test_closed_replaced_or_disconnected_rule_reads_never_reopen` | | pending |
| `test_studio_workflow_evaluations::test_save_freezes_explicit_fields_with_stable_id_and_only_opens_preview` | | pending |
| `test_studio_workflow_evaluations::test_used_test_and_replaced_save_cannot_advance_the_form` | | pending |
| `test_studio_workflow_evaluations::test_cost_plan_requires_ceiling_and_blank_does_not_select_first_plan` | | pending |
| `test_studio_workflow_evaluations::test_results_distinguish_unavailable_incomplete_failed_and_escape_references` | | pending |
| `test_studio_workflow_evaluations::test_used_final_partition_has_no_new_run_approval_control` | | pending |
| `test_studio_workflow::test_navigation_ignores_closed_old_and_disconnected_reads` | | pending |
| `test_studio_workflow::test_failed_activity_keeps_data_and_failed_data_offers_retry` | | pending |
| `test_studio_workflow::test_next_actions_respect_permissions_incomplete_data_and_existing_runs` | | pending |
| `test_studio_workflow::test_partial_synthetic_results_cost_holds_and_plan_state_are_not_success` | | pending |
| `test_studio_workspace_gate::test_every_page_waits_for_a_workspace_and_saved_environments_come_first` | Partly: `e2e/shell.e2e.ts` (every page loads from the fallback page under the strict CSP and waits for a workspace), `src/lib/shell/workspace-gate.svelte.test.ts`, gate states in `src/lib/session/gate.test.ts`; saved-environments order lands with Environments | pending |

## G. Port log

Commits on `main` after `dcf0765` that touch `src/faraday_compute/studio/` or `tests/test_studio_*`.
Each must be ported with its tests before merge.

| Commit | Summary | Ported in | Status |
| --- | --- | --- | --- |
| `6bdf5aa` (#111) | Serve a saved model again without retraining. "Serve again" on a stopped run or owned model that passed evaluation (causal LM, AWS SageMaker catalog): a form with time and request limits whose submit stays disabled until a quote for the current values arrives (reads debounced 250 ms; older quotes ignored), sending only that quote; an interrupted submission is kept and blocks another. "View session" while a serving session exists, "View training run" from the session. Serving sessions read "Checking weights" while staging, "Inference session" as the method and "Reused" for training, and skip training metrics. Evaluation shows batch count, batch size and time when reported. An owned model shows its serving lease only while serving. Every form opening starts with an enabled submit | Partly: `src/lib/features/training/serving.ts` (`openSavedServing`: debounced quotes, only the latest quote is sent, an interrupted submission blocks another; `serving.test.ts`), `managed.ts` labels (Checking weights, Inference session, Reused, evaluation batches; `managed.test.ts`), `src/lib/features/models/open.ts` (lease only while serving, Serve again offer; `open.test.ts`) and `FormRequest.canSubmit`. The Serve again, View session and View training run buttons land with the Training and Models pages | pending |
| `1fcf7cf` (#112) | Serving performance in managed-run progress: AWS endpoint startup, worker initialization and model file loading in seconds, peak PyTorch GPU memory in GiB, and the concurrent request limit when above 1, from positive measurements only, with a note when startup includes initialization and loading. A stopped run whose serving session is warm (serving, not stopping, lease unexpired) shows "Try model" for that session, demotes "View session" and reads "Serving" for inference. New test `test_serving_performance_and_warm_session_shortcut_use_real_measurements` | Not merged yet; Training (step 5) | pending |

Last checked against `origin/main` at `1fcf7cf` on 12 Dec 2026.
