# Validation boundaries

## December 12, 2026: Studio SvelteKit cutover (local)

Studio moved from plain JavaScript to SvelteKit in `packages/studio`. Validation used synthetic
data on a laptop; nothing was deployed.

- svelte-check reported 0 errors and 0 warnings; ESLint and Prettier were clean. Vitest ran 511
  unit tests and 504 browser component tests, all passing. Playwright ran 84 end-to-end tests
  against `faraday serve` at 1440 px and 390 px; 2 viewport-specific tests were skipped. Every
  end-to-end test fails on a CSP violation, a request to another origin or a serious axe finding.
- The operator image built from a clean checkout with `deploy/compose.yaml`. It served Studio with
  the strict CSP plus one startup-script hash, immutable caching for hashed assets, `no-cache`
  HTML, 404 for missing assets and a redirect from `/studio/index.html`.
- A scripted pass over every page at both widths found no CSP violations, page errors or requests
  to other origins. The first load is 203,793 bytes gzipped, against 194,209 for the old Studio.
- Every row in `packages/studio/PARITY.md` has a test or a recorded manual check. Design
  sign-off on the screenshots is still pending.
## December 10, 2026: AWS GPU qualification (Pacific)

The bounded synthetic pilot used SageMaker in `us-east-1` with native network
isolation and on-demand GPU compute. Its ordered instance preferences selected
one `ml.g6.xlarge`, reporting an NVIDIA L4 and CUDA 13.0. EC2 G/VT quota remained
zero; this used the separate SageMaker quota. No Capacity Block was purchased.

- Qwen3-0.6B LoRA SFT, reward-model training and GRPO each completed two optimizer
  steps. Device callbacks recorded CUDA for all six steps. Losses were finite,
  each exported adapter had changed LoRA weights, and artifact hashes verified.
- The successful job reported 195 billable seconds: estimated compute USD
  0.061046 at the verified USD 1.127/hour rate. Including three failed GPU
  attempts, recorded GPU training compute is estimated at USD 0.211419.
  Capacity-wait attempts stopped before training have no returned billable-time
  field; that absence is not an invoice-confirmed zero charge.
- A 960,618,063-byte owned-model archive was downloaded and hashed locally. It
  includes the merged SFT model, SFT and RL adapters, and qualification receipts.
  The private S3 pilot copy has seven-day retention; local retention is separate.
- Training had no AWS credentials inside its isolated container. Public,
  metadata and pod-identity TCP probes were denied. Model and data files were
  staged before execution; optional online Hub kernels were disabled.
- GPU qualification exposed missing offline-kernel configuration and a missing
  native compiler. PRs #82 and #83 fixed them. Compiler validation includes a
  real native extension built and loaded as UID 10000 without networking;
  the separate SageMaker pilot adapter itself ran as root. Production GPU
  execution under the restricted worker security context remains unqualified.
- PR #81 stops Kubernetes model work if startup probes can reach public or AWS
  metadata destinations. Initialized, pinned CPU nodes passed the bounded
  network checks, but a fresh-node race remains an automatic-scheduling blocker.
  SageMaker isolation does not qualify the EKS pool.
- After two L4 hosting capacity failures, one A10G (`ml.g5.xlarge`) served the
  verified SFT artifact. A real request through the local Faraday ASGI API returned
  HTTP 200 in 2.956 seconds, with 17 input and 7 output tokens. The response
  identified CUDA and the expected artifact. Unsigned AWS access, unauthenticated
  Faraday access, repeated request IDs and requests beyond the allowance were denied.
- AWS Scheduler deleted the endpoint independently. Absence was verified before
  removing its endpoint configuration, model resource and cleanup role. Both failed
  endpoints were also removed. Conservative creation-to-verified-absence hosting
  compute estimates total USD 1.144187, including the failed capacity attempts;
  these are not reconciled invoices. No GPU endpoint remains from this small-model test.

The [machine-readable GPU record](validation/aws-gpu-pilot-2026-12-10.json) includes
training, owned-weight download, inference, capacity failures, isolation and cleanup
evidence. The local API test used the real SageMaker transport and model; it did not
exercise the deployed production Studio.

This is execution and artifact evidence, not a task-quality or speed benchmark.
Preferences were synthetic, so the RL result is not human-feedback RLHF. The
Harbor online rollout-to-policy loop and the production API/Studio managed
lifecycle remain open. Production Studio is still v62 with managed execution
disabled; the pilot did not enable it or use customer data. The approved total
pilot cap is USD 25, with USD 8.65 conservatively allocated across provider,
infrastructure, CPU and GPU work. Those allocations are holds, not reconciled
charges; storage, registry and shared infrastructure are accounted separately.

The [River pricing capture](validation/river-pricing-2026-12-10.json) records two
rendered public preview prices. It is not a same-model comparison to Qwen3-0.6B
or proof that Faraday is cheaper. Account rates, representative task evaluations,
complete usage and provider invoices are still needed for that claim.

## December 7, 2026: provider setup and request previews

- **163 tests passed** locally on Python 3.12, including the optional tiny CPU training stages.
  Provider tests cover request formats, preset endpoint restrictions, bounded metadata, missing
  credentials, no-network configuration/preview, request ceilings and changed-approval rejection.
- Studio generated a five-target config for Together, Fireworks, Baseten, Bedrock and a custom
  local endpoint using synthetic model names. No real provider was called. The generated file
  downloaded locally; model/revision availability remains unverified.
- The form and review fit a 390px viewport, with no horizontal document overflow. Reducing five
  targets to two excludes the hidden fields. Studio assets now revalidate after package updates;
  the asset URL revision also clears styles cached by older server versions.
- The GitHub repository shortcut was removed from the sidebar. Product navigation and technical
  documentation links remain available.
- A preview binds source/suite/config/policy digests and request limits. This is an operator
  review control, not data classification, an enterprise policy engine or a currency billing cap.
- Live provider qualification, paid competitive benchmarks and customer VPC qualification remain
  open. No customer data or paid provider credentials were used.

## December 7, 2026: guided setup, decisions and RLHF

- **144 tests passed** locally on Python 3.12. Three optional integration tests execute four real
  tiny-model CPU stages: SFT, DPO, reward training and learned-reward GRPO. The GRPO test loads the
  exported reward checkpoint. Results are synthetic smoke tests, not evidence of model quality.
- Policy tests cover full cost components, unknown usage, zero-success cases, uncertainty,
  quality/latency/cost gates, immutable records, pre-comparison binding and tenant/auth boundaries.
- Training submission rejects missing compute budgets and plans whose declared GPU-rate times
  deadline exceeds the ceiling. This is not a provider billing cap.
- Private setup tests validate namespace/policy/PVC manifests against Kubernetes 1.31 schemas,
  enforce explicit context and tenant boundaries, and check read-only diagnostics. No live GPU,
  VPC, network isolation, Docker-image or artifact-staging qualification was performed.
- Browser checks built a synthetic dataset with suggested mappings and train-only RL prompts,
  created an SFT draft from a prepared dataset and reused settings, and created a cost scorecard
  from a simulated report. Missing token usage remained Unknown and the report could not recommend
  a production model. Data and drafts work with no cluster context configured.
- Lint, formatting, JavaScript syntax and package build passed. Enterprise identity, retention,
  provider billing enforcement and automatic artifact staging remain open requirements.

## Earlier Studio interface update

Studio validation on December 7, 2026 (interface and workflow update):

- **113 tests passed** locally on Python 3.12, including CPU SFT/DPO smoke tests. Lint, formatting,
  JavaScript syntax and package builds passed. Studio HTML, CSS, JavaScript and the Faraday logo are
  bundled in the wheel.
- New operator API tests verify authentication on manifest/report/preview/export routes, tenant
  boundaries on manifest downloads, foundation-only resources, ZIP contents/checksums, corrupted
  bundle rejection, preview without activation and rejection of simulated activation evidence.
- Desktop browser checks created synthetic training, serving and evaluation plans; approved a test
  plan; inspected its audit events; and confirmed submission/deletion stayed disabled. A results
  request without a cluster returned the real configuration error rather than fabricated results.
- Browser review checks recorded a correction, approved it, built a lesson set, previewed scoped
  lessons and prepared an authenticated ZIP export. Activation without eligible evidence was
  blocked. A separately seeded fixture report is labeled Synthetic / Simulated and ineligible.
- Dataset checks exercised an invalid group field, text-versus-JSON mismatch, recovery, split counts
  and zero-overlap results. Search, filters, serving-plan target selection, disconnect clearing and
  reconnect persistence were checked.
- At a 390px viewport, navigation and data filters worked and the document width remained 390px.
  Tables scroll inside their panels; the dataset form fits the viewport. The temporary viewport
  override was reset after inspection.
- Browser export preparation and authenticated response contents were verified; these are not a
  claim of independent operating-system download completion. Customer data was not used.
- The preview runs on loopback with synthetic data and cluster writes disabled. No hosted deployment,
  VPC setup, GPU workload, real-model quality gain or customer cost saving is established.

Local company-data validation on December 7, 2026:

- **100 tests passed** locally on Python 3.12, including tiny CPU SFT/DPO; lint and formatting passed.
- Twenty new cases cover repeatable snapshots, source edits, tamper detection, record/prompt
  duplicates, group holdouts, explicit-use permissions, tenant/project/evidence boundaries,
  CSV validation, Git committed-only reads, excluded symlinks/secrets/binary files, scan errors,
  semantically identical JSON preferences and the complete CLI demo.
- The offline demo imported 120 synthetic ERP observations from 60 entities and produced 92 training,
  18 development and 10 test cases. Exact normalized prompt and entity-group overlap were zero.
- Artifacts pass the existing SFT/DPO/evaluation validators. A repeat snapshot/build returns the same
  identity. The CLI prints metadata rather than source examples.
- The source distribution and wheel built. CI additionally runs the data demo. No new dependency
  was added; these tests do not establish live ERP access, real model gains or private deployment.

Company-learning validation on December 7, 2026:

- `make check`: **80 tests passed** on Python 3.12, including the existing optional tiny CPU
  SFT/DPO smoke tests. Lint and formatting checks passed.
- New checks exercise concurrent correction review, scope/workflow/tenant isolation, immutable
  versions, digest integrity, fixture activation rejection, evidence binding, withdrawal and stale
  activation prevention.
- Paired HTTP comparisons use a local deterministic server. Tests cover credentials preflight,
  common baseline context, redirects, provider errors, exact leakage, critical cases, slices and
  scope coverage. These are transport and gate checks, not real-model performance measurements.
- Exported runtime execution passed under `python -I -S`, without installed packages. Exported
  SFT/DPO/regression files pass the existing dataset validators; file hashes are checked.
- The CLI demo completed without cloud credentials and left its capability in draft. Its programmed
  scores are synthetic and must not be presented as evidence of learning or model portability.
- Source distribution and wheel builds passed. No new runtime dependency was added.

Automatic lesson extraction, real-model quality gains, expert-time savings and transfer across
actual model families remain unvalidated. No customer or cloud environment was modified.

Initial development validation on December 4, 2026:

The local suite passed **57 tests**, including both optional CPU training smoke tests, on Python 3.12.

- Local Python tests cover schema/policy generation, authentication, tenant scope, digest approval,
  durable state, concurrent submission, partial failures, cleanup and release eligibility.
- Generated model, evaluation and training manifests are checked against Kubernetes JSON schemas.
- HTTP evaluation tests use a local deterministic test server and deliberately exercise errors.
  They are protocol/metric tests, not evidence about a real model's quality.
- SFT and DPO smoke tests execute actual TRL + PEFT training on a tiny randomly initialized CPU
  model created locally, and inspect exported adapter/merged-model files.
- Formatting, lint, CLI examples and wheel/source builds are checked before publishing.

No customer credentials or systems were used. No VPC, Kubernetes cluster, GPU deployment or
production endpoint was created. The training Dockerfile has not been built in this development
environment because the Docker daemon was unavailable. Container runtime/CUDA qualification,
network-policy enforcement, storage handoff and realistic model/evaluation behavior are required
before a customer deployment. GitHub Actions results are reported separately from local checks.
# Bounded endpoint load tests

December 7, 2026, FC-25:

- **181 tests passed** locally on Python 3.12, including the optional CPU SFT/DPO/reward/GRPO
  cases. Ruff lint/format, JavaScript syntax, source distribution and wheel build passed.
- Eighteen new cases cover seeded schedules, isolated batches, concurrency bounds, all load
  settings in approval digests, offline previews, credential/revision/request preflight, error
  limits, cancellation, dispatch deadlines, unknown outcomes after interruption, immutable
  finalized journals, tenant ownership and authenticated read-only APIs.
- CLI tests use deterministic local HTTP endpoints. One sends an actual SIGINT and verifies
  partial results, stopped dispatch, exit status and restoration of the previous signal handler.
  Load-run IDs cannot be used as release evidence. No paid provider request was made.
- Browser checks inspected completed, cancelled and incomplete fixture runs. A process-interrupted
  run showed one unfinished outcome, unknown token total and unknown batch throughput. A downloaded
  JSON report exactly matched the stored report. At 390px, document width stayed 390px and the
  dialog fit inside it; tables scroll within the dialog. The temporary viewport was reset.
- These measurements validate local orchestration only. Live provider qualification, full-workflow
  timing, currency spending enforcement, invoice reconciliation and customer deployment remain open.

# Provider setup draft reuse

December 7, 2026, FC-26:

- Browser checks covered review/edit/review, closing and reopening setup, three models reduced
  to two and restored, custom/Fireworks switching, retained Bedrock region, sampling and limits.
- A duplicate-name validation error left the draft intact. Correcting it and downloading produced
  a validated three-model file with the revised model/revision, custom endpoint, omitted temperature
  and 256-token limit. Hidden candidates and custom fields were excluded when not selected.
- Disconnect/reconnect restored empty model fields, two models and default limits. Drafts use only
  tab memory. A 390px viewport kept the document at 390px and dialog at 356px; the override was reset.
- JavaScript syntax and diff checks passed. No provider call or paid execution was made. Raw backend
  validation details were identified as a separate follow-up; this change preserves draft recovery.

# Clear validation errors

December 7, 2026, FC-27: 190 local tests passed. Request-body and nested schema validation
return at most 20 concise messages with field locations; input values, arbitrary field names,
validator contexts and framework URLs are omitted. Synthetic canaries cover malformed JSON,
missing/extra fields, invalid numbers/providers/custom URLs and nested errors. Authentication
and missing-resource boundaries remain intact. Studio preserves the provider draft, names the
affected field and focuses it; duplicate names show “Each model needs a unique report name.”
Lint, formatting, JavaScript syntax and package builds passed. Domain conflict and operational
error handlers retain their existing behavior; this change is scoped to schema validation.

# Interactive inference

December 7, 2026, FC-28: **216 local tests passed**, including optional CPU training. Twenty-six
new cases cover real local HTTP text transport, preserved whitespace, authentication, immutable
destinations, digest checks, missing keys, disabled endpoints, duplicate IDs, durable lifetime
allowances, cross-instance concurrency, interruption recovery, schema/body limits, token ceilings,
unknown usage, output truncation, failure accounting, CLI previews and Bedrock configuration.
Stored files are checked for synthetic prompt, answer, credential and provider-error canaries.
Ruff lint/format, both JavaScript syntax checks and wheel/source builds passed.

Browser checks verified the Bedrock default, region-specific URL and credential-variable name,
review/edit draft retention, downloaded endpoint validation, connection/refresh, a complete local
HTTP fixture response, disabled Send while pending, keyboard submission, usage/allowance display,
failed-request draft recovery, metadata inspection, new-chat clearing and disconnect/reload clearing.
The 390px mobile viewport kept the document at 390px. Temporary viewport overrides were reset.
The fixture explicitly labels its answer simulated and its prices synthetic; it is not an LLM.

No AWS inference request, customer data, cloud provisioning or GPU execution was used. Bedrock
account/region/model access, IAM roles, VPC routing, real model quality and provider billing are not
qualified by these tests. Text inference is non-streaming; tools and multimodal input are rejected.

# AWS IAM and private-route checks

December 8, 2026, FC-29: **255 local tests passed**, including optional CPU training. Thirty-nine
new cases cover SigV4 region/service/session-token scope, credential rotation and refresh failures,
account mismatch, denied/expired credentials, unavailable model/region access, reviewed policy hashes,
VPC/interface ownership, private DNS, TLS hostname preservation, no public fallback, immutable dispatch
limits, secret/error redaction, offline access proposals and authenticated API/CLI checks. An installed
botocore client is exercised with stubbed AWS responses; no real AWS credentials or network are used.
Ruff lint/format, JavaScript syntax checks and wheel/source builds passed.

Browser checks verified IAM as the Bedrock default, the optional later VPC connection, private-route
fields, credential-mode/provider switching, draft recovery, offline access-plan and endpoint downloads,
and readiness feedback for an intentionally missing synthetic profile. The failure leaves model and
route checks unclaimed, preserves the full request allowance and keeps Send disabled. Desktop and
390px mobile layouts were inspected; the document stays 390px wide and viewport overrides were reset.

No AWS resources, IAM grants, real model requests, customer data or GPU runs were used. Live account
access, effective invocation permissions, actual PrivateLink/VPC/EKS operation, model quality and
provider billing remain unqualified. Private runtime observation does not imply control-plane isolation
or ownership of Bedrock-managed weights.

# Shared inference budgets

December 8, 2026, FC-31: **275 local tests passed**, including optional CPU training. Twenty new cases
cover mandatory budget attachment, immutable definitions/bindings, shared atomic admission across
service instances and endpoints, duplicate IDs, durable holds, missing usage, failures and interrupted
runner recovery, revision-checked charge corrections, concurrent reconciliation, estimate/charge
overruns, pause/resume, exact decimal boundaries, paginated older holds, integrity checks, authentication,
safe validation, body/cursor limits and CLI parity. Existing inference and AWS tests use explicit
synthetic budgets. Lint/format, three JavaScript syntax checks and wheel/source builds passed; the new
budget UI asset is present in the wheel.

Browser checks created and attached a $0.20 synthetic local budget with a $0.10 hold per request.
A successful loopback HTTP response and a simulated HTTP failure both retained their holds, leaving
$0 available and Send disabled. Recording the failed fixture's evidenced $0 charge released only
that request's hold. Pause/resume preserved accounting; held requests, charge details and the audit
trail remained visible. The endpoint setup offers the budget selector. Desktop and 390px mobile
layouts were inspected with no document overflow; temporary viewport overrides were reset.

The loopback fixture is not a language model and incurs no provider charge. No AWS account, real
model request, customer data, IAM grant, provisioning or GPU run was used for budget validation.
This establishes local admission/accounting behavior, not an AWS invoice cap, automated billing
reconciliation, organization-wide authorization or a cheaper-than-provider performance claim.


## Workflow environments (FC-32, 8 December 2026)

Local verification: **300 tests passed** with optional training dependencies installed. This includes
approved task/chat imports, group holdouts, immutable file checks, replay isolation, hidden references,
coverage gaps, strict JSON rewards, dataset provenance, benchmark approval/idempotency, request holds,
provider failures, interrupted reports and two real CPU `grpo_env` optimization steps. The token-budget
check rejects a reviewed workflow that cannot fit before starting training. SFT/DPO/reward/learned-GRPO
CPU tests remain passing. The randomly initialized tiny model establishes adapter compatibility only.

Ruff lint/format, JavaScript syntax checks, `git diff --check` and wheel/sdist builds passed.
Browser checks at 1440×1080 and 390×844 verified no horizontal page overflow, synthetic example and
manual imports, reference-path checks, explicit destination/budget confirmation, comparison reports
and prefilled training-only file/hash for a workflow RL draft. A loopback fixed-response fixture ran
three dev tasks in six requests, retaining $0.60 of synthetic budget holds. It is not model-quality
or provider-price evidence. No customer data, AWS calls, live system tools, GPU jobs or provisioning
were used. CI without optional training dependencies skips the CPU model tests; local verification
above includes them.

Remaining boundaries: text-JSON benchmark wrappers differ from native TRL `act` tool calls, no
live capture/connectors, no arbitrary code execution, no durable job resumption/cancellation, no
representative pretrained-model or GPU qualification. Live-system success and cost advantage remain
unproven. See [workflow environment guide](workflow-environments.md).

## Native workflow tools (FC-33, 8 December 2026)

Local verification: **334 tests passed**, including the optional SFT, DPO, reward-model,
learned-GRPO and workflow-GRPO CPU tests. Added coverage for sequential native HTTP tool conversations,
AWS SigV4 and pinned private-route request bodies, bad/parallel/repeated calls, orphan results,
schema/input limits, capability registration, shared budget holds, content privacy, no automatic retry,
CLI defaults, benchmark reports and protocol/template provenance. Native transcript reward tests
reject parallel calls, wrong results and truncated observations even when an internal replay might
otherwise have reached the final answer. The serving parser option preserves internal networking
and passes Kubernetes schema validation.

The deterministic loopback demonstration completed three tasks in six responses with no external
requests. Its fixture knows the synthetic references; this proves wiring only. It deliberately omits
fabricated token usage and prices. Training preflight, export and reporting use the resolved training
template; actual server/template parity still requires operator verification.

Studio checks at 1440×1080 and 390×844 verified native/JSON selection, the unsupported-endpoint
blocker, edit-with-settings-preserved, explicit destination/budget approval, report revisions and
template details, and no document overflow. The native fixture completed three dev tasks in six
requests; its six $0.10 holds stayed reserved and unknown usage/cost stayed unknown. The endpoint
wizard produced a native configuration preview without registration or dispatch. The serving-plan
parser selector defaults to text only. Lint/format, JavaScript syntax, wheel/sdist builds and local
example plan rendering passed. The wheel contains the native contracts, runtime and Studio assets.

This closes the native transport gap described under FC-32. It does not establish pretrained-model
quality, GPU compatibility, live AWS inference, live-system success, total operating cost or a price/
speed advantage. See [qualification recipe and remaining evidence](native-tool-qualification.md).

## Training runs in CI (8 December 2026)

The `training-cpu` job runs the six optional training integration cases on every
push and pull request. It creates tiny random models and synthetic datasets
locally, then exercises SFT, DPO, reward-model training, learned-reward GRPO,
workflow SFT and rejection of workflow GRPO without reward contrast. It also
checks native tool-schema compatibility, actual LoRA weight updates, exported
model reload and the absence of exports when no reward signal exists.

The job uses Python 3.12 and versions constrained by `uv.lock`, with the matching
CPU build of PyTorch from its official index. This CPU wheel differs from the
default Linux CUDA wheel in the project lock. The job verifies the runtime imports,
requires a CPU build and fails if any selected integration case is skipped.
Hugging Face downloads and telemetry are disabled during the tests; no pretrained
model, cloud credentials, GPU or paid model endpoint is needed. The job has a
15-minute timeout. See the [uv PyTorch integration guide](https://docs.astral.sh/uv/guides/integration/pytorch/)
for the CPU backend selection used during installation.

The six cases also passed locally with the training dependencies installed and
Hugging Face offline mode enabled. These checks establish training compatibility
and export/reward behavior on tiny synthetic inputs. They do not establish model
quality, production GPU compatibility, customer-workflow success or cloud readiness.

## Existing Porter cluster (8 December 2026, Pacific)

The CPU operator from revision `a2635961eda4890b932d1ef9e3e7c0975a62159b`
was built for Linux amd64, passed the local container smoke check, and was pushed
to the existing project's private ECR registry. The image index digest was
`sha256:607bdb9fbc512ad2905c1b5e48c90905dbd386be57eb9298be43e5bd9585d4b1`.
No new GitHub integration or cluster was needed. The existing autoscaler added one
small application node because the previous nodes had no remaining pod slots.

Live verification on the existing AWS EKS cluster established:

- One ready operator, uid/gid 10000, a bound 5 GiB gp3 claim mounted as ext4 at
  `/data`, `Recreate` rollouts, a read-only root filesystem and exec health probes.
- A ClusterIP service, no Ingress, and deny-all ingress/egress NetworkPolicy.
- Authenticated health and Studio delivery returned 200 from inside the pod;
  unauthenticated health and operational API requests returned 401.
- The synthetic environment passed 60 reference-path consistency checks with
  zero model requests. This is not a model-performance result.
- After a full redeployment created a new pod, the same environment and budget
  remained available with an unchanged digest and creation timestamp.

Only synthetic data was used. No GPU, model endpoint, customer system, paid model
call or application-driven infrastructure apply was used. Local fresh-volume
restore passed; a cloud fresh-volume restore has not yet been demonstrated.
Private browser access, EBS encryption and retention verification, automated
off-host backups and restore drills, and backup failure alerts remain open.
See [Porter setup and its current limits](porter-hosting.md).

## Protected Studio access (8 December 2026, Pacific)

The operator was upgraded to `6d464be7bfdf884e52e88e397f46af6798d1fa06`,
including the fresh-ext4 `lost+found` restore fix. The image index digest is
`sha256:9ef2c22e4dd41e1c7b5f94c667d929bf198e2676761a2942641b5abd1fec1842`.
Authenticated exec health passed. This upgrade does not itself prove cloud restore.

An adjacent pinned `cloudflared` connector now supplies the Studio route through
Cloudflare Access. The policy allows the approved operator's exact company email,
uses the existing company identity provider and a six-hour session, and validates
Access at the connector. The operator still has no Kubernetes Ingress and no
internet egress. The connector has only the destination/port rules documented in
the [setup guide](porter-hosting.md#add-company-sign-in-with-cloudflare-access).

Normal TLS requests without an Access session to `/studio/`, `/healthz` and
`/openapi.json` all returned 302 to company sign-in. After company authentication,
the browser loaded Studio, connected with the operator token and displayed the
retained synthetic environment: 32 training, 10 development and 18 test tasks.
The initial signed-in 502 was fixed by matching the gateway's egress pod labels
to the Service selector, as required by the Amazon VPC CNI. No broad network
exception was added. No customer data or paid inference was used.

The browser path is now verified; application authorization still uses the shared
operator token. Volume encryption/retention qualification, off-host backup,
fresh-cloud-volume recovery, backup scheduling/alerts and marginal operating cost
remain open. An off-host bucket exists, but upload and recovery have not been
qualified. Access and runtime readiness must not be reported as data-recovery
readiness.

## Application company sign-in (8 December 2026, Pacific)

Local verification: **399 tests passed**, including the optional CPU training
integrations. Authentication tests use locally generated RSA keys and mocked public
key responses, with real JWT verification and API requests. They cover exact
identity admission, invalid signatures/algorithms/claims, expired and future tokens,
wrong issuer/audience, service-token rejection, explicit bearer precedence,
cross-origin reads/writes, partial configuration, key-fetch failure, cache use and
unknown-key refresh throttling. Follow-up targeted checks also cover a short
cooldown after failed key fetches. No real identity credentials are in tests.

A localhost synthetic-identity fixture opened Studio without a token prompt,
created an example environment, and reopened it after reload. The sign-out dialog
explained the company-wide Access session effect. Expiring the fixture's signed
token caused the next request to clear loaded records and offer sign-in again,
without retrying submitted work. The 390px mobile expired-session layout had no
horizontal overflow. This fixture verifies UI behavior, not a live identity-provider
integration. Live deployment evidence should be recorded separately after rollout.

Lint/format, JavaScript syntax, wheel/source builds and diff checks passed.
Fine-grained authorization roles, full actor attribution and data retention remain
open; all explicitly configured company identities receive the existing trusted
operator role for one tenant.

Live follow-up: operator revision `b39b6625a80dd950192b99e9940cb9f7272802fb`
ran on the existing Porter cluster with one ready pod. The actual company identity
opened Studio without an operator token and read the retained environment. A
signed-in browser POST passed all 60 recorded-path checks without calling a model.
The key endpoint was reachable through the configured DNS/Cloudflare-only egress.

This check also found an upgrade issue: the browser retained old scripts at the
same versioned URL even while HTML and the operator were current. The origin sent
`no-cache`, but the observed browser asset response had a four-hour cache lifetime.
Disabling the browser cache temporarily confirmed the stale code; normal cache
behavior was then restored. Studio now generates asset URLs from content hashes.
Regression checks cover all bundled assets, unchanged file sizes/timestamps across
an upgrade, index aliases, method restrictions and static path traversal protection.

Normal-cache follow-up: PR #24 is merged and main `b5c70ca` runs as Porter operator
v8, healthy 1/1 with zero restarts. A normal browser reload loaded content-hashed
scripts, the real signed company identity and the retained environment. Cache
bypass was not enabled. All five main CI jobs passed in run `48246324015`.

## Consented trace inbox

Tests exercise explicit field consent, tenant ownership, common-secret redaction,
immutable review, competing reviewers, retry idempotency, transaction rollback,
expiry, withdrawal, export impact, permission mixing, pagination, storage caps,
API authentication/body limits and safe CLI output. Sixty synthetic approved trace
exports build an actual group-split environment and pass all recorded paths without
model calls. The local signed-identity browser fixture exercised capture, answer
correction, approval and a real ZIP download; the downloaded archive contained the
corrected target and capture/review lineage. A discovered filter bug was fixed.

These tests do not establish customer capture, automatic SDK instrumentation,
streaming telemetry, background retention, residency enforcement, reviewer RBAC,
complete erasure or downstream model/dataset revocation. See [trace limits](trace-inbox.md).

## December 8, 2026: background trace capture

- The full local suite passed 465 tests, including real tiny-model CPU training.
  Follow-up focused checks passed 97 tests after queue-bound validation was added.
  Final direct-submission size and forked-worker regressions were then added;
  all 36 SDK tests passed.
- SDK tests exercise actual loopback HTTP delivery, redirects/auth failures, bounded
  retry bytes and idempotent storage, queue saturation, expiry, bounded shutdown,
  redaction before transmission, content omission and sync/async/stream cancellation.
- Inference tests verify metadata-only defaults, explicit content, native recorded
  tool arguments/results, failure isolation, attributable request IDs and shutdown
  draining. No real model provider is called by these fixtures.
- Local Studio walkthrough verified metadata-only and consented-content inference
  records, a separate SDK trace delivered over HTTP, capture counters, the Python
  copy button, opt-in and opt-out setup previews, and retained edit choices.
  Desktop and 390px mobile layouts had no horizontal document overflow.
- Remote workload credentials, guaranteed telemetry delivery, live provider quality
  and cost comparisons, downstream revocation, reviewer roles and backup recovery
  remain unqualified. The existing Cloudflare browser session does not authenticate
  remote SDK clients. No customer data, GPU workload or paid inference was used.

## Linked source permissions

`tests/test_source_eligibility.py` covers withdrawal and expiry across retained
environments, drafts, input packages, job approval/apply and benchmark dispatch.
It checks withdrawal during preflight, withdrawal after a job claim, stopping a
benchmark after its first response, direct managed dataset paths, receipt-bound
CLI imports, source/storage corruption, incomplete inventory, authorization and
download-audit rollback. The synthetic fixtures make no external provider or
customer-system request. Existing CPU training integration tests remain enabled.

Local browser verification covered an eligible 60-task replay, a withdrawn
source's linked environment/draft/job inventory, disabled environment/job use,
retained history and a 390-pixel mobile layout without horizontal overflow.
This is not qualification of a real customer workload, GPU training, cancellation,
remote copy removal or model unlearning. See [source permissions](source-permissions.md).
