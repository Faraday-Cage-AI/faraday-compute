# Faraday Studio

[Generate synthetic data, add rows and build an evaluation](synthetic-data.md) from **Data** or **Evaluations**. For existing records, choose **Upload and train**, drop a file or paste a table or JSON, then review the cleaned examples before saving.

Final workflow comparisons support [frozen evaluation criteria](workflow-evaluation-rules.md).
Open an environment's Evaluation rules, prepare a final test and set its criteria before running.

Studio is the operator console bundled with the Python package. It uses the same plan, data and
review stores as the CLI. Its source is a SvelteKit app in `packages/studio`. Wheels and the
operator image include the built files, so the runtime needs no frontend build service, external
fonts or analytics. In a source checkout, run `make setup` once and `make studio` (Node.js 22.17+).
Until Studio is built, `/studio/` answers 503 with "Studio is not built. Run `make studio`.", the
API and CLI keep working, and `faraday serve` and `faraday studio` log a warning.

`make studio` runs `npm run build` in `packages/studio` and writes the static build to
`src/faraday_compute/studio/`. That directory is gitignored. Wheel and sdist builds stop when it is
missing, and the operator image builds it in a separate Node.js stage.

Built file names carry content hashes. Files under `/studio/_app/immutable/` are cached for a year as
immutable. Every other Studio response, including the page, `_app/version.json` and the logo, is
`no-cache`, so an upgrade takes effect even if a gateway or browser cached the previous version.
`/studio/` and any path without a file extension serve the app page, `200.html`. A missing file under
`/studio/_app/` or with a file extension returns 404. The Content Security Policy allows scripts only
from Studio itself, plus the page's inline startup script by its SHA-256 hash. The operator reads the
page and its hash once when it starts, so restart the operator after rebuilding Studio.

Each page has its own address: `/studio/` (Overview), `/studio/training`, `/studio/models`,
`/studio/inference`, `/studio/data`, `/studio/traces`, `/studio/environments`, `/studio/evals`,
`/studio/reviews`, `/studio/deployment` and `/studio/developer`. `/studio/chat` is the separate
company member chat. Older links such as `/studio/#training` open the matching page; an unknown page
name opens Overview. `/studio/index.html` redirects to `/studio/` and `/studio/chat.html` to
`/studio/chat`.

```bash
export FARADAY_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export FARADAY_TENANT=demo
uv run faraday studio
```

Open `http://127.0.0.1:8080/studio/` and connect with the instance token. The token stays in tab memory,
never in a URL or browser storage. Disconnect clears the token and loaded records. Reload requires
reconnection. Use a private TLS gateway for remote access. With the optional company sign-in below,
Studio opens the workspace automatically after authentication and survives a page reload without
copying a token. This remains a trusted-operator workspace, not a shared SaaS authorization system.

## Company sign-in

Put the entire hostname behind Cloudflare Access and enable Access verification on the tunnel
connector. Set all four variables on the operator:

| Variable | Value |
| --- | --- |
| `FARADAY_ACCESS_TEAM` | Cloudflare team name only, such as `example-company` |
| `FARADAY_ACCESS_AUDIENCE` | The application's 64-character AUD tag |
| `FARADAY_ACCESS_EMAILS` | Exact home administrators, comma separated. Put the recovery administrator first. |
| `FARADAY_STUDIO_ORIGIN` | Exact HTTPS origin, such as `https://studio.example.com`; no trailing slash |

Keep `FARADAY_API_TOKEN` for CLI access, health probes and recovery. Company sign-in is disabled
unless configured, and partial configuration stops startup. The server verifies the Access JWT's
RS256 signature, issuer, application audience, expiry, not-before time, subject and allowed email.
Unsigned identity headers and service tokens do not grant workspace access. The operator fetches
only the configured team's public signing keys over HTTPS, with a five-second timeout and a
five-minute cache; it fails closed if fresh keys cannot be verified. Signing-key rotation is
handled by the bounded cache. An unknown key can trigger a refresh after a 30-second cooldown.
See Cloudflare's [JWT validation guide](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/).

Studio uses the existing secure Access cookie; it does not read or persist the JWT. The session
API returns only the verified identity, expiry, tenant and operator role. Browser writes require
the configured origin and a custom request header, and cross-site requests are rejected. CORS
remains disabled. Explicit invalid bearer credentials never fall back to cookie authentication.

The header shows the signed-in email. Expiry clears loaded records and, when idle, reopens the
current page through company sign-in. This lets an existing company session restore access.
The handoff is limited to once per minute per tab, with a timestamp in session storage. The selected workspace ID is also stored for the tab.
It never runs during a write, streaming request or open form, or after an access denial or
identity change. Disabled browser storage falls back to **Continue with company sign-in**.
No submitted request is replayed. Authentication and network failures show a focused recovery
screen instead of empty counters and workflow controls that cannot work.
Temporary network or server failures while opening Studio retry only the session and saved
workspace reads, after 2, 5, 15 and 30 seconds. A verified session keeps its expiry timer while
the workspace is unavailable. Repeated failure offers **Retry connection** and **Reload page**;
it does not require pasting an operator token. Invalid/expired identity stops retries and clears
loaded data. If recovery returns a changed account or tenant, Studio requires reopening.
Disconnect and sign-out cancel
pending recovery, and responses from an older connection cannot reopen the workspace.

An open comparison also retries interrupted report reads on that bounded schedule, retaining the
last saved result with a visible connection message. It stops after the final attempt or a
non-transient error; **Refresh report** starts a fresh read. A successful read resumes normal
updates. It does not replay a comparison, submit a model request, repeat a stop, or release funds.
Writes are never automatically retried, including when the response body is lost or malformed.
These controls work after Studio has loaded; they cannot replace a gateway error page or provide
continuous availability during single-instance maintenance.

Environments opens on saved workflows and their training/test counts. Import help and comparison
worker details are available on demand. An empty workspace offers a synthetic example; it is
never confused with a workspace that has not connected.

**Sign out** explains that it ends Cloudflare Access
sessions across the company's protected apps before redirecting to the official logout endpoint.
See [Cloudflare session behavior](https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/session-management/).

## Workspaces and invitations

Open **Workspaces** in the top bar. Home administrators can use **New workspace**. Each workspace has separate membership, records, data and artifacts. You can create up to 15 additional workspaces on this installation. New workspaces start without managed cloud compute, application credentials or inference endpoints. They inherit the installation’s workflow engine and any synthetic-only restriction for reviewed uploads. Switching clears the previous view and in-memory workspace records. Finish active requests first.

Choose **Manage access** for your current workspace or **People** for another workspace you administer. Enter an exact email and choose a role. **Create invite** adds a seven-day invitation. Copy its link or open an email draft and send it yourself. Signing in with the invited address and clicking **Join** activates access. Links alone grant nothing. The identity must also be allowed through Cloudflare Access. Studio does not change the gateway policy.

- Viewers can read and download workspace data.
- Operators can also change data, train and use the configured budget.
- Administrators can also invite, change roles, remove members and issue credentials.

Cancel a pending invitation to issue a new one. Removing access blocks later workspace requests. Previously issued application credentials are independent and must be revoked separately. Existing chat-only grants belong to the home workspace.

The first configured address is the protected recovery administrator. Other configuration entries seed home administrators once. Revoking a seeded account in Studio persists across restarts. The installation token can administer every workspace. Use this for one trusted organization. Shared server processes, storage and host authority remain a single trust boundary.

### Budgets and billing

Use [Budgets](workspace-budgets.md) for monthly limits and project caps.
Company admins can [choose a billing contact](workspace-billing.md) from active
workspace admins. The optional Stripe portal supports test payments only.

### Workspace API

Send directory requests to the installation root. Choose a workspace for all data, eval, training and inference calls by prefixing each path with `/w/{id}` for a named workspace. Home keeps the original `/v1/...` addresses. There is no global active-workspace setting.

| Method and path | Purpose |
| --- | --- |
| `GET /v1/workspaces` | List memberships and pending invitations for the signed-in identity |
| `POST /v1/workspaces` | Create with `{"name":"Document review"}` |
| `GET /v1/workspaces/{id}/members` | List people, roles and invite status |
| `POST /v1/workspaces/{id}/invitations` | Invite with `{"email":"reviewer@example.com","role":"viewer"}` |
| `POST /v1/workspaces/{id}/invitations/{invite}/accept` | Join using the invited company identity |
| `PATCH /v1/workspaces/{id}/members/{member}` | Change an active role with `{"role":"operator"}` |
| `DELETE /v1/workspaces/{id}/members/{member}` | Revoke membership or cancel an invitation |

Use `home` as the directory ID for the original workspace. The browser invite URL is `/studio/?invite={invite}`. Company writes require the matching Origin and `X-Faraday-CSRF: 1`. The installation token cannot accept an invitation on someone's behalf. Keep the API private.

See [Porter networking and deployment](porter-hosting.md#add-company-sign-in-with-cloudflare-access).

## Interface

Training, Models and Inference stay at the top of the sidebar. Collapse the sidebar for
more working space, or press Cmd/Ctrl+B. Studio saves this choice as
`faraday.sidebar.compact`, the only value it keeps in local storage.
On phones, navigation opens from the header and training rows become cards.

**Data**, **Environments** and **Evaluations** share the compact tab and list layout.
Data has project and text filters. Environments has data-origin and text filters, with
comparisons on a separate tab and active/finished filters. Evaluation tabs separate workflow
runs, paired model comparisons and job plans; cost assumptions, load tests and release checks
remain under **Quality, cost and load tests**. Filtering searches the loaded records only,
never sends a model request, and **Clear filters** restores the loaded list. Source-blocked
environments remain inspectable, but their Compare action is disabled. Synthetic labels,
partial-run statuses, source warnings and truncated-list notices remain visible.

**New comparison** opens the existing model-selection and approval flow. With multiple eligible
environments, choose one first. Opening this flow does not run the comparison or incur a charge.

**Training** combines status, base-model and text filters. Clear filters restores the loaded
list without reloading the workspace. Live updates preserve those choices, and the list
shows when its last read succeeded. The API loads the latest 100 runs; the console labels
that limit when reached. Setup details and advanced plans stay behind disclosures.
**Try model** checks the model's current source permission, serving lease and budget before
opening Inference, from either Training or Models. Opening it never sends a prompt.

**Developer tools → Start with a working request** reads examples and request limits from
this operator's OpenAPI document. Choose a trace (timing only or request/tool content), a later
outcome, a JSONL/CSV source import, or reviewed environment tasks. Download the JSON and copy
its matching cURL command. These controls never submit a request or include credentials.

The examples use synthetic records and the current workspace tenant. Trace and outcome IDs,
and the outcome's observation time, stay fixed until disconnect/reload so identical retries
remain idempotent. Send the request/tool trace before its outcome; the timing-only example
does not permit outcomes. A refreshed example represents new evidence. Adjust the policy to
the approved workload before using company data. Application capture credentials must match
that policy; imports require operator access.

Set `FARADAY_API_ORIGIN` to an approved HTTPS machine route and supply the named token from
your secret manager. If Cloudflare Access protects that route, the optional service headers
require a separately approved Service Auth policy and service token. Browser company sign-in
does not authorize a script. The command requires HTTPS, does not follow redirects or retry,
ignores local cURL configuration, and prints the HTTP status. `201` means the request was saved;
an Access redirect is not a successful import. See [application access](application-access.md).

The three-task environment example exercises partitioning and recorded tool replay. It does
not call a live ERP or model, start training, or establish useful model quality. Imports of
actual trace-export files must retain the original `trace_export_id` and exact exported tasks
to preserve their live source-permission link.

- **Overview:** actual dataset, plan and review counts, recent plans and pending corrections.
- **Data:** import approved JSONL/CSV, project columns, select source snapshots, map fields, configure
  group splits, verify hashes and download manifests, lineage and training/evaluation files.
- **Training:** save a learning draft with SFT, workflow SFT, DPO, reward-model training,
  learned-reward GRPO or workflow RL. Add reviewed data and a model choice as you go;
  resume after closing the tab. Connect compute and a budget later to create an unapproved
  job plan. Existing job plans remain separate. See [learning drafts](learning-drafts.md).
- **Evaluations:** create evaluation plans, collect results, inspect saved paired model comparisons
  and check release eligibility. Freeze cost assumptions and create quality/cost scorecards.
  Set up two to five provider targets and download a comparison config without entering provider
  keys. Inspect concurrent load-test batches, partial runs and request journals. Simulated reports
  are identified explicitly.
- **Models:** list trained models with their method, evaluation result and inference status.
  **Choose model columns** lets you show the run ID, base model, creation time, training steps,
  project and archive size. Project and size require an accessible archive receipt. A dash means
  the field is unavailable. **Reset columns** restores the default view. Studio remembers the
  selected column names for each workspace in this tab until you close it. The preference
  contains no model values or search text.
  Search runs on the server, and models ready for requests sort first. While a session starts
  or serves, its row refreshes every few seconds if the tab is visible and no form or detail is
  open. **Try model** opens Inference without sending a prompt. **Run batch** sends 2 to 32
  prompts, up to the session's limit, once in one request to an idle ready session and shows
  each reply with its receipt ID. **View session** opens a session that is still starting.
  **Start inference** serves saved weights that passed evaluation, on connected SageMaker
  compute. A model's detail shows its serving lease, files and hashes, and offers **Serve again**.
  Serving asks for a compute and request hold estimate first and stays disabled until it arrives.
  **Advanced serving plans** creates serving plans and shows the intended model endpoint.
- **Reviews:** record corrections, compare original/corrected answers, approve or reject the exact
  digest, build lesson-set versions, preview scope, export bundles, activate qualified versions and
  withdraw active guidance with a reason. Open **Replies** to
  [compare two models on prompts without reference answers](paired-workflow-comparisons.md#compare-prompts-without-reference-answers)
  or [compare saved replies blind](paired-workflow-comparisons.md#review-replies-without-a-single-right-answer)
  and see reviewer agreement, latency and cost per accepted reply.
- **Deployment:** save reusable compute profiles, check cluster pools/storage and render private
  storage preparation. Open a plan for live status, audit events, manifests, approval and submission.
- **Developer tools:** local connector, dataset-check, comparison, runtime and API commands.

Search names and IDs with the header search or Cmd/Ctrl+K. Tables have filters; the sidebar collapses
on narrow screens. The logo and favicon use the existing Faraday website's `logo-mark-blue.svg` asset.

**[Local LoRA](local-lora.md)** adds an optional Qwen3-4B run in Training on an Apple GPU.
Compare a fresh adapter with the base on the same synthetic orders, inspect mistakes and
save both the report and the adapter.

## Existing functionality coverage

| Existing operation | Studio control | Boundary |
| --- | --- | --- |
| ERP import, dataset build, integrity verification, artifact export | Data forms and artifact detail | Browser imports up to 1 MiB; full request up to 2 MiB |
| Multiple source selection, field projection, split fractions/seed | Import and build forms | Server enforces project, evidence and permission compatibility |
| Save and resume learning choices | Training → New learning draft; Edit choices; Revision history | No cloud setup needed; edits cannot overwrite a newer revision |
| Resume one workflow | Environments → Open environment; Back to workflow from reports/drafts | Exact data version with recent comparisons, drafts and job plans; refresh reads saved state without starting work or checking the cluster |
| Connect compute to a learning draft | Draft detail → Connect compute | Requires reviewed data, a model choice, target context and explicit compute budget; no workload submitted |
| Create model/training/evaluation plans | Dedicated page forms generated from the API schema | Creating a plan does not start a workload |
| Read plans, manifests and audit events | Plan detail; full or foundation YAML download | Foundation export omits Job, Deployment and Service |
| Approve exact plan digest | Separate review dialog and acknowledgment | Server retains digest/context checks |
| Submit workload | Separate dialog naming plan, namespace and cluster | Disabled when cluster writes are disabled; existing preflight still applies |
| Observe live state and collect evaluation results | Explicit buttons in plan detail | Reads the configured cluster; errors remain visible |
| Release eligibility | Evaluation or Deployment form | Reports eligibility; never changes production traffic |
| Namespace deletion | Destructive action requiring typed namespace | Deletes associated PVCs/Secrets; completion requires live observation |
| Correction capture and review | Reviews forms and answer comparison | Reviewer identity is an operator declaration |
| Lesson-set build, preview and active context | Version detail and scope form | Missing scope does not match; preview never activates |
| Activation/withdrawal | Separate review forms | Existing customer/HTTP/evaluation gates remain authoritative |
| Lesson-set export | Authenticated ZIP download | Includes runtime, license, provenance, SFT/DPO/regressions and checksums |
| Saved comparison reports | Evaluations and version detail | Lists up to 200; per-case details and JSON export available |
| Local Git/doc sources, large exports, local validators and offline demos | Exact commands in Developer tools | Remain host-local CLI operations; browser never supplies server paths |
| Provider configuration | Evaluations or Developer tools → Set up model providers | Download a validated config; no credential values or provider requests |
| Running a multi-endpoint comparison | CLI preview and approved command from a lesson-set detail | Execution and credentials remain on the host; refresh to see results |
| Endpoint load tests | Evaluations → Load tests → View results / Download results | CLI execution; stopped and incomplete runs stay inspectable; never release evidence |
| Interactive inference | Inference → Add endpoint → attach budget → select model → Send | AWS-first setup; CLI registration; bounded text requests, live streaming/Stop and tab-only conversations |
| Interrupted replies | Check request → Allow a new request | Keep partial text separate, inspect the original ID, then explicitly choose another paid attempt; no automatic retries |
| Inference budgets | Inference → Budgets → Create / Attach / Review | Shared local USD allowance, retained holds and recorded charges; no AWS invoice cap |
| Charge reconciliation | Review budget → Requests with held funds → request → Reconcile charge | Explicit evidence and revision check; no release on estimates; pause/resume retains accounting |
| Inference usage | Recent requests → record detail | Metadata only; missing usage and cost stay unknown; failed attempts consume allowance |
| Application inference | Inference → Applications | Review model destinations/recording, issue a scoped secret once, check access, inspect usage, replace/revoke |
| AWS readiness | Inference → Check AWS connection | Read-only identity/model/TLS/private-route checks; no prompts or inference allowance consumed |
| AWS access review | Endpoint review or Inference → Access plan | Download proposed policies before any grants; no cloud resources changed |

The UI covers the operator API. Host-local filesystem tools and batch model comparisons retain
CLI entry points. Interactive inference shares its request and budget limits with the API and CLI. A VPC is
optional for getting started: imports, datasets, policies and saved reports
work locally. Connect compute when ready to run private workloads. This does not add a training queue,
provider credential management, canary routing or cloud-account provisioning.
See [inference setup and data boundaries](inference.md) for Bedrock and private AWS endpoints.

## Data workflow

For requests without answers, open **Data → Upload and train**.
You can [match a second file](company-data.md#match-requests-to-a-second-file)
to include the relevant facts for each request. Write replies or [request two drafts for review](company-data.md#draft-replies-for-review)
before choosing supervised training or preference pairs.

1. Open **Data → Load sample**, or **Import source** for an approved ERP export.
2. Supply a record ID field, project, origin and data-use declaration. Optional included columns
   project records before they enter the snapshot. Permission metadata is not authentication or
   proof of legal rights.
3. **Build dataset:** choose compatible source snapshots, review the preview and suggested
   input/expected/entity mappings, and optionally map rejected answers for DPO or reward training.
   Ambiguous fields are left blank. Choose **JSON structure** for object/array
   expected answers; **Exact text** expects nonempty text.
4. Review train/dev/test counts, entity/prompt overlap and lineage. Download the exact files needed
   for training and independent evaluation.
5. Select **Evaluate this dataset** or **Train with these examples**. The exact file path and hash are
   filled automatically. Reuse a compute setup and review advanced settings. Move data into the
   configured PVCs separately; a local artifact is not already mounted in Kubernetes.

Default artifact directory: `FARADAY_DATA_DIR/FARADAY_TENANT/sources` (usually `.faraday/demo/sources`).
An explicit CLI `--store` overrides it. Standalone demos retain their requested output directory.

## API additions

All operational routes require bearer authentication and return `Cache-Control: no-store`.

| Route | Purpose |
| --- | --- |
| `POST /v1/data/reply-drafts` | Request two unranked drafts for one approved prompt using a funded model |
| `GET /v1/data/workspace` | Verified metadata, corruption notices, configuration flags |
| `POST /v1/data/imports` | Approved JSONL/CSV content, without server paths |
| `POST /v1/data/datasets` | Dataset mapping and split validation |
| `POST /v1/data/demo` | Synthetic sample in the instance store |
| `GET /v1/data/artifacts/{kind}/{id}` | Integrity verification and manifest |
| `GET /v1/data/artifacts/{kind}/{id}/files/{filename}` | Declared artifact download |
| `GET /v1/plans/{id}/manifests?foundation_only=false` | YAML export of saved manifests |
| `GET /v1/learning/reports` | Latest 200 saved comparisons |
| `GET /v1/learning/load-tests` | Latest 200 endpoint load runs, including incomplete runs |
| `GET /v1/learning/load-tests/{id}` | Persisted plan, batch results and request journal |
| `POST /v1/learning/capabilities/{id}/preview` | Scoped draft/historical preview |
| `GET /v1/learning/capabilities/{id}/export` | ZIP export with audited provenance |
| `GET /v1/data/snapshots/{id}/preview` | Verified bounded source preview and mapping suggestions |
| `POST/GET /v1/decisions/policies` | Immutable quality/cost assumptions |
| `POST/GET /v1/decisions/scorecards` | Recommendations or exploratory scenarios over saved reports |
| `POST/GET /v1/cluster/profiles` | Reusable images and storage for an explicit cluster context |
| `GET /v1/cluster/check` | Read-only pools/storage diagnostics, never a production qualification |
| `GET /v1/providers` | Documented provider endpoints and credential-variable names |
| `POST /v1/providers/configuration` | Validated comparison config; no provider requests or credential reads |
| `GET /v1/plans/{id}/preparation?profile_id=ID` | Private namespace and PVC resources; no cluster write |
| `POST /v1/inference/configuration` | Validated endpoint file only; no registration or provider request |
| `GET /v1/inference/endpoints` and `/v1/models` | Registered destinations and limits; no discovery request |
| `POST /v1/inference/endpoints/{name}/readiness` | Explicit read-only checks from the operator host; no inference request |
| `GET /v1/inference/endpoints/{name}/access-plan` and `POST /v1/inference/access-plan` | Offline AWS policy proposal; no grants or registration |
| `POST /v1/chat/completions` | One bounded text request; optional UUID Idempotency-Key rejects repeats |
| `GET /v1/inference/requests` and `/v1/inference/requests/{id}` | Request metadata without conversation text |

Static assets and OpenAPI documentation are public but contain no operator token. Studio's CSP uses
only self-hosted scripts/styles and rejects framing. The workspace lists up to 200 artifacts and
reports corruption and truncation; plan and learning lists are bounded at 200 by the existing API.

## Workflow environments

The **Environments** page prepares reviewed task or sequential chat/tool exports, separates business
groups into train/dev/test, checks reference paths without model calls and compares registered
endpoints under shared inference budgets. Each preview shows destinations, data policy references
and conservative request holds. Reports survive reloads and separate coverage gaps from incorrect answers.
SFT and workflow RL buttons open learning drafts with the data version already selected;
compute setup can happen later. Job creation binds the training partition and its hash.
[Formats, protocols and limitations](workflow-environments.md).

## Trace inbox

**Trace inbox** records explicit work from applications, ERP, code or inference.
Metadata is the default. Content capture exposes permission and retention fields
only when selected. Review shows the original request, answer and tool results;
the operator writes an independent reviewed answer before approving an example.
Exports contain reviewed tasks, permissions and source history for environment build.
Expiry and withdrawal block later downloads. [Capture contract and governance limits](trace-inbox.md).

**Retention** shows automatic inbox cleanup, the last completed check and records
waiting. It warns when cleanup stops or storage fails. **Check now** runs one batch
without extending retention or changing a capture policy. This clears expired
inbox content; external copies, trained models and backups need their own controls.

**Build environment** takes approved inbox examples through a group-split and
permissions preview, then creates a local package after a separate-copy retention
acknowledgment. It carries the original policy and review hashes into the package.
Insufficient groups block the build. The resulting environment opens directly to
recorded-path checks, model comparisons and SFT/RL plan creation. Model comparisons save an
approved background run and display live per-model progress, request outcomes and token estimates.
You can close the panel and return through **Recent comparisons**, or use **Stop after current
request**. Stopping preserves budget holds. Operator restarts interrupt saved runs without replaying
them; review their request IDs before approving a new comparison. See
[workflow comparison execution](workflow-environments.md) for the API and single-host limits.
The environment workspace and preview show checked-at queue availability. A saved blocked run
explains what to fix. Confirmed admission rejection offers a fresh preview; uncertain responses
offer saved-report inspection. **Review a new comparison** restores earlier choices without
reusing approval or automatically retrying model requests.

Hosted inference metadata capture can be selected during endpoint setup. The trace inbox
shows process-local delivery counters and a copyable Python SDK example. Content capture
requires a separate reviewed policy; endpoint conversation privacy text reflects the
selected fields and retention. [SDK and delivery limits](trace-sdk.md).

**Application access** issues a one-time, write-only trace credential for one workload.
**Connect services** shows explicit context propagation and a runnable synthetic HTTP
handoff with separate credentials. In a capture, **View related work** follows received
parent links across the same project and evidence kind. Missing parents, truncation and
integrity failures remain visible; per-step duration is not total request latency.
See [linked requests](linked-requests.md) for SDK, inference and upgrade details.

**Use OpenTelemetry** selects an existing Python tracer's scope and operation
names. The runnable synthetic example updates as you type. Timing is the default;
approved text requires both named attributes and field-level consent. The inbox
and related-work view show the selected operation while keeping workflow provenance.
See [OpenTelemetry setup](opentelemetry.md) for application attachment and delivery limits.

Studio guides metadata/content selection, expiry and capture limits, then supplies SDK
code and a downloadable policy without embedding the secret. Operators can inspect use,
create a replacement with the same policy, and revoke old credentials. Network access
and company sign-in remain separate. [Setup and limits](application-access.md).

### Source permission and affected work

An environment shows its current source approval and earliest source expiry.
Blocked versions retain their counts, provenance and history; download, compare
and training controls are disabled. Checks also run on the server before use.
Job details show source status and block approval, submission, YAML export and
input staging when required. Foundation YAML and inspection remain available.

In a trace, **Where this trace is used** lists linked environments, learning
drafts, job plans and export receipts. **Withdraw trace** opens this view first.
It labels an incomplete inventory and jobs that need a separate run/output
review. Refresh for current status. Withdrawal does not cancel authorized work
or erase external copies. See [source permissions](source-permissions.md).

Comparison reports have a **Review requests** shortcut and a metadata-only request log. Inspect an
attempt to see its task/step, reservation status, failure reason and hold; return directly to the
comparison after reviewing or explicitly reconciling a charge. Missing historical ledger evidence
is shown as unconfirmed, not as a free request. Reading or navigating these views never retries a
model call or changes funds. Reports display current ledger holds and operator-recorded charges;
those charges are not verified against provider invoices.

For a pending request, **Review unresolved request** checks the local runner before offering
**Mark outcome unknown**. Active runners block recovery. Record how you checked the original process
and confirm it stopped; older or missing tracking requires an independent check. The outcome review
releases only the local concurrency slot. Its money hold and used request allowance remain. Billing
reconciliation is a separate explicit action. A lost update response offers **Check saved request**;
it never retries inference or automatically repeats the review. Comparison return navigation survives
both outcome and charge review. Reviewer identity and the reference appear in the saved request.
