# Put reviewed inputs on compute

Per Datta's 9 December 2026 Compute build request and Roma FC-8, Studio's **Training →
job plan → Stage inputs** prepares the selected training data and copy commands. The same
workflow is available in the CLI. It works on existing, explicitly mounted directories;
it does not provision storage, mount PVCs, download models, call a provider or start training.

## Pin the local model

Use a complete approved Transformers snapshot with safetensors weights, configuration and
tokenizer files. First inspect it on your private staging host:

```bash
faraday train inspect-model /approved/model
```

Set the returned `base_model_sha256` in the job's compute settings before creating the plan.
Studio exposes **Base model snapshot SHA-256** under compute settings. The digest covers every
regular file's relative path, size and SHA-256. It does not verify the publisher, model revision
label, license, architecture compatibility or GPU memory fit. Review those separately.

The snapshot must contain ordinary files, not symlinks or special files. Materialize a complete
snapshot first if your model cache uses links. The limits are 4096 files and 4 TiB. Inspection
streams weights without importing or executing the model. A pinned training worker checks the
same identity before importing the training runtime and loading safetensors. Changed or additional
files fail. The training report carries the hash. Existing unpinned plans remain readable;
they do not gain runtime verification.

## Download training inputs

In Studio, select **Stage inputs → Download training inputs**. Or, on the operator host:

```bash
faraday train inputs PLAN_ID inputs.zip
```

The ZIP contains only `training-inputs.json` (the reviewed plan and source policy/provenance)
and `training.jsonl` (the exact training partition). Development and test examples are excluded.
Source permissions, tenant, artifact integrity and context are checked again before export.
The audit records actor, plan digest, dataset hash and size. This records package preparation,
not proof the browser received it. The CLI creates a new 0600 file and refuses to overwrite
an existing path. Limits: 32 MiB of training examples and a 1 MiB manifest. Browser download
permissions follow the browser/OS settings.

Downloaded and staged copies are private training data. Manage their retention, deletion and
backups separately from the operator's source and trace stores. An offline package cannot learn
about a later consent withdrawal; recheck current authorization before use. Only plans created
from reviewed learning drafts support this export. Handwritten plans must first bind their data
through that workflow.

## Stage on existing volumes

Use a private staging host that already mounts the exact PVCs in the plan's namespace and context.
Studio shows their names and paths. `/mnt/model` and `/mnt/data` below are example **volume roots**,
not model subdirectories. Run as UID/GID 10000 or arrange equivalent ACLs for the training worker.
The commands never change ownership or widen access to other users.

```bash
faraday train stage inputs.zip \
  --expected-plan-digest PLAN_DIGEST \
  --model-source /approved/model \
  --model-volume /mnt/model \
  --data-volume /mnt/data

faraday train verify-inputs inputs.zip \
  --expected-plan-digest PLAN_DIGEST \
  --model-volume /mnt/model \
  --data-volume /mnt/data
```

Use the digest from the reviewed Studio/CLI plan, not an untrusted package. Neither command
needs an operator token, operator database, network connection or kubectl. They derive destinations
from the bound plan and check dataset hash/schema. GRPO with a learned reward model also needs
`--reward-source /approved/reward --reward-volume /mnt/reward` when staging, and
`--reward-volume /mnt/reward` when verifying. Its recorded reward manifest is checked.

An older unpinned plan requires `--model-digest HASH` for local copying/verification. That does
not change its approval or make the worker verify the model. Create a new plan with
`base_model_sha256` to bind model identity into approval and runtime checks.

Matching existing inputs are verified and reused. Different inputs, symlinks, overlapping source
and destination directories, wrong plan digests and modified files fail rather than being
overwritten. Copies are verified in temporary destinations before publication. New directories
are 0750, files 0640; existing parent permissions are preserved. The separate output volume must
still be prepared and writable by the worker.

Copies across separate volumes are not one atomic transaction. An interruption may leave a
verified model but no dataset; rerunning reuses the model and finishes the data. A process kill
may leave `.faraday-copy-*` or `.faraday-*.lock` entries. After confirming no copy is active,
an operator can remove only abandoned temporary entries and retry. Never remove completed inputs
to bypass an integrity failure. These protections assume a trusted staging filesystem; a malicious
writer with filesystem access is outside the local trust boundary.

## What the result establishes

`local_inputs_staged` or `local_inputs_verified` establishes file identity at reported local paths
at that time. It does not establish that mounts are the intended PVCs, model compatibility, GPU
availability, encryption, network isolation or recovery. Studio does not mark compute ready from
a local receipt. Confirm target volumes, worker permissions, pinned image, GPU capacity, CNI
isolation and budget, then review/approve the exact job plan.

All six methods are covered with synthetic staging files. The CPU training integration exercises
pinned real local safetensors for SFT, DPO and reward/GRPO. No live AWS GPU run or customer-data
staging is qualified by those tests.
