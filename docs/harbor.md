# Harbor workflow scaffolding

Per Datta, Compute build chat, 9 December 2026: start with managed model training and
inference; use Harbor for RL environment scaffolding. Customers supply data through the
API, and Faraday trains and hosts the model. Data services and a customer VPC are optional.

The adapter runs **Harbor 0.28.0** jobs with a Faraday recorded-workflow environment,
model agent and verifier. It uses the actual upstream task and job lifecycle. Model-driven
comparisons use Faraday's existing inference service, request ledger, budget holds and trace
capture. A separate reference agent checks scaffolding consistency without calling a model.
Neither mode is a training run or a live ERP/code integration.

Approved workflow imports already create group-separated train/dev/test tasks. The adapter
binds each Harbor task to one exact environment ID, partition hash and task ID. It checks
current approval before construction, at each action, during verification and before returning
the result. Withdrawn/expired or tampered sources fail closed. Correctness and reference
answers are withheld from model-visible tool observations.

Recorded tools return only approved observations. Unknown actions are coverage failures;
they never run a shell, execute customer code, access the network or write to customer systems.
This supports evaluation against reviewed recorded paths; it does not simulate unrecorded
branches of an ERP or arbitrary program behavior. An unknown action is a coverage gap, not a pass.

## Run a local scaffolding check

The standard operator image includes the locked Harbor runtime and enables it with
`FARADAY_WORKFLOW_ENGINE=harbor`. No separate Harbor service or customer configuration is
needed. For a source install, use Python 3.12+ on a POSIX host:

```bash
uv sync --python 3.12 --locked --extra harbor
# Use the same FARADAY_DATA_DIR and FARADAY_TENANT as your local operator.
.venv/bin/faraday env harbor-check ENVIRONMENT_ID --split dev --max-cases 3
```

The check permits 1–10 tasks, one trial at a time and no retries. The Harbor job has a 60-second
deadline inside a worker process with a 75-second parent timeout. Provider credentials are not
inherited. `HARBOR_TELEMETRY=off` is set before importing Harbor. No Harbor Hub upload, model
request or infrastructure provisioning is configured. Temporary task files and logs are private
and removed after the run. Returned counts show selected versus available tasks; a partial check
does not certify a whole dataset.

The worker exposes only Faraday's fixed classes. It does not accept uploaded Harbor Python
plugins, arbitrary job configuration or executable task scripts. A fixed failing shell verifier
guards against accidentally running these internal task folders with Harbor's default verifier.

## Model-driven comparisons through the existing API and Studio

The operator image uses Harbor underneath the normal workflow.
Customers keep using **Compare models**, the comparison API or `env benchmark`. They do not
configure Harbor jobs or copy datasets into another service.

```bash
# Source installs: enable the runtime installed above. The image already sets this.
export FARADAY_WORKFLOW_ENGINE=harbor
.venv/bin/faraday host run

# The CLI uses the same engine and saved request/report ledger.
.venv/bin/faraday env benchmark ENVIRONMENT_ID --model APPROVED_ENDPOINT
# After reviewing the preview, add --run to authorize bounded model requests.
```

The existing `POST /v1/environments/{id}/benchmark-plan` response includes an execution
contract with the Harbor version and adapter digest. Submit its `approval_digest` to
`POST /v1/environments/{id}/runs` with a unique `Idempotency-Key`. Poll the saved report, or
reload its Studio view. Changing the engine or adapter requires a fresh preview. Reusing a
run ID never replays paid work. Restarted runs become interrupted and require explicit review.

The parent operator constructs prompts from its approved source session. Harbor can request
only the next step of a selected model alias and task. It cannot choose a new destination,
prompt, budget, credential or request ID. Model responses cross a private inherited socket;
there is no listening service or shared API token. The worker receives no provider credentials.
Temporary model-job files contain bindings and fixed instructions, not prompts, model responses
or reference answers. Telemetry is disabled and no Harbor Hub upload is configured.

Each request rechecks stop state and source permission before authorization, then follows
the existing inference admission and reservation path. Authorized requests may finish after
stop/withdrawal. Their records and holds remain. One Harbor trial runs at a time with no
automatic retry, the approved case/request limits and a ten-minute dispatch deadline.
Worker timeouts/crashes stop the run; they do not retry or release holds. Results count as
passed only after a complete Harbor job returns matching verifier rewards and the source is
still eligible. Comparison traces retain their held-out split and cannot become training data.

Bare package installs retain the dependency-free recorded engine unless explicitly configured.
An unavailable configured Harbor runtime blocks the preview rather than silently falling back.
Upgrading an operator from the recorded engine requires a new comparison preview; approvals
for the previous engine cannot authorize a Harbor run. Saved sources, drafts and reports remain.

CI runs real reference and model jobs inside the final operator image with one CPU, 1 GiB
memory, a read-only root, a 64 MiB temporary filesystem and networking disabled. The smoke
check uses synthetic loopback HTTP responses for both native tools and JSON actions. It verifies
saved reports, request accounting and duplicate-submission protection. This proves packaged
runtime behavior, not trained-model quality or paid-provider performance. Harbor's dependencies
do not provision GPUs or enable cluster writes; those remain separate operator capabilities.

## Training boundary

Training consumes only the approved training split. TRL/PEFT continue to provide
LoRA/SFT/DPO/reward-based RLHF; Harbor supplies environment/evaluation execution rather than
replacing the weight optimizer. Task-reward RL is not automatically human-feedback RLHF.
Routing Harbor trajectories into an online policy optimizer remains unfinished; held-out
comparison traces must never be fed into that optimizer.

Upstream references: [custom agents](https://docs.harborframework.com/agents/custom-agents),
[custom environments](https://docs.harborframework.com/sandboxes/custom-sandboxes),
[custom verifiers](https://docs.harborframework.com/jobs/custom-verifiers), and
[telemetry controls](https://docs.harborframework.com/telemetry/telemetry).
