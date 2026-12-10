# Harbor workflow scaffolding

Per Datta, Compute build chat, 9 December 2026: start with managed model training and
inference; use Harbor for RL environment scaffolding. Customers supply data through the
API, and Faraday trains and hosts the model. Data services and a customer VPC are optional.

The first adapter runs **Harbor 0.28.0** jobs with a Faraday recorded-workflow environment,
reference agent and verifier. It uses the actual upstream task and job lifecycle. The
reference agent follows reviewed examples to check scaffolding consistency. It is not a
model agent, model benchmark, training run or live ERP/code integration.

Approved workflow imports already create group-separated train/dev/test tasks. The adapter
binds each Harbor task to one exact environment ID, partition hash and task ID. It checks
current approval before construction, at each action, during verification and before returning
the result. Withdrawn/expired or tampered sources fail closed. Correctness and reference
answers are withheld from model-visible tool observations.

Recorded tools return only approved observations. Unknown actions are coverage failures;
they never run a shell, execute customer code, access the network or write to customer systems.
This is suitable for checking recorded workflow scaffolding; it does not simulate unrecorded
branches of an ERP or arbitrary program behavior.

## Run a local scaffolding check

Use a separate Python 3.12+ worker environment with the pinned dependency. The standard
operator does not need Harbor installed to ingest data or run the existing APIs.

```bash
uv venv --python 3.12 .venv-harbor
uv pip install --python .venv-harbor/bin/python -e . -r deploy/harbor/requirements.txt
# Use the same FARADAY_DATA_DIR and FARADAY_TENANT as your local operator.
.venv-harbor/bin/faraday env harbor-check ENVIRONMENT_ID --split dev --max-cases 3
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

## Next integration gates

Model-driven rollouts must use Faraday's authorized inference path, reserve budgets, preserve
usage and trace provenance and return resumable execution state. Training must consume only
the approved training split. TRL/PEFT continue to provide LoRA/SFT/DPO/reward-based RLHF;
Harbor supplies environment/evaluation execution rather than replacing the weight optimizer.
Task-reward RL is not automatically human-feedback RLHF.

The managed API worker, UI integration, model-driven rollouts and managed GPU-to-serving
qualification remain unfinished. This local adapter does not establish any of them.

Upstream references: [custom agents](https://docs.harborframework.com/agents/custom-agents),
[custom environments](https://docs.harborframework.com/sandboxes/custom-sandboxes),
[custom verifiers](https://docs.harborframework.com/jobs/custom-verifiers), and
[telemetry controls](https://docs.harborframework.com/telemetry/telemetry).
