# GPU qualification

Run the same synthetic order experiment inside an isolated, single-GPU job. A successful run
confirms the training and reload path. It does not qualify a model to make shipping decisions.

* Stage Qwen/Qwen3-4B at revision `1cfa9a7208912126459214e8b04321603b3df60c` in
  `MODEL_DIR` (default `/opt/ml/input/data/model`). Verify file hashes during staging.
  Use Python 3.12 with the training image's Torch, PEFT and Transformers versions.
* Supply a new, empty `RESULT_DIR` (default `/opt/ml/model`). Give the job one BF16 GPU,
  disable network access during the worker run, and keep credentials in the control plane.
  Check the live rate and reserve the job cost before provisioning. Set a provider-side
  deadline and confirm termination after collecting outputs. The process alarm alone cannot
  release a GPU.
* Run `python deploy/qualification/gpu.py` in the cloud job. It makes no provider calls.
  Training uses 256 examples, four passes and rank 8. The worker selects an epoch on 48
  validation orders, reloads the saved adapter onto a newly loaded base and scores both
  configurations on the same 96 unseen orders. The eight warmup orders are separate.
* Archive the contents of the output directory as gzip-compressed tar. Verify the archive in
  a separate trusted job at the same revision with
  `python -m deploy.qualification.verify model.tar.gz`. Keep the job receipt, input digests
  and archive digest in private storage. The verifier checks consistency. It cannot prove
  who produced a file. Check the provider job and storage identity separately.

The output limit is five tokens including the stop token. A truncated answer counts as
invalid and incorrect. Always report invalid outputs and false releases alongside exact
match. A strict-format failure cannot establish the base model's reasoning quality.
Latency is warm, single-request model time including tokenization and decoding. Separate
queue time, startup, training and shutdown from that figure. No endpoint remains running.

## Balance experiment

The default `raw` protocol uses the free-generation test described above.
For an independent, structured test set `ORDER_PROTOCOL=balance` in the worker
and pass `balance` after the archive path in the verification command. This
uses a different seed and computes the signed inventory balance from the input
fields. The model receives the raw fields, balance and policy. Inference takes
the higher of two single-token logits. Both the base and adapter receive the
same information. Do not attribute the difference across protocols to training.
A deterministic rule can solve this synthetic policy exactly.

For Modal, a cloud controller with an approved cost hold and deployment credentials
can call `deploy.qualification.modal_job.run_once(protocol)`. It creates one
ephemeral L4 app and returns the archive bytes and validated report. The worker
receives no deployment keys and has outbound networking blocked. It streams a
digest and 256 KiB chunks to avoid a separate storage connection. The controller
owns durable private storage, billing reconciliation and checking app termination.

## Reduce the cost of repeated decisions

For a sustained synthetic Qwen3-4B trial, the operator can set
`FARADAY_REPLICA_MLP_REUSE=1` on the serial replica. Short runs default to
the original forward pass to avoid extra calibration time. The replica
times both paths on 48 development prompts in batches of 16. Every
decision must match and the candidate must save over 5% of the time
without increasing the slowest batch. The worker reports its choice
as `mlp_prefix` or `full` in `kernel`.

The worker caches only the feed-forward outputs of the common development
prefix using synthetic suffixes and the observed padded widths. Attention
and the vocabulary projection keep their full shapes. Different batch sizes,
unknown widths, unmatched prefixes and excessive left padding use the original
path. Training always uses the original path. This optimization requires
a serial, frozen replica. Keep it disabled for concurrent model access.

Only the tested A10G runtime (Torch 2.14.1+cu130, Transformers 5.26.0)
is eligible. A paired run on 96 fixed orders and two sets of 400
synthetic orders matched all 19,040 decisions across repeated passes.
On the second 400-order set, the lowest pass score was 394/400
on both paths. The timed GPU cost per 1,000 correct answers fell from
$0.00455 to $0.00418 at $1.408/hour. The roughly 2.1 seconds spent on
calibration are separate. These are batch measurements with a supplied
balance field. The L4 trial changed 143 decisions across 16,960 requests
despite passing calibration, so it stays on the original path.

Check the resulting decisions on the separate test set, count false releases
and compare p95 before using a measurement. For warm GPU cost per 1,000
correct decisions, multiply the hourly rate by measured seconds and 1,000,
then divide by 3,600 and the number of correct decisions across all passes.
Report actual billed job time separately. A faster batch may have little
effect on a short session dominated by startup.

## Concurrent traffic and allocation loss

Use the operator-only AWS load runner with the plan field `exercise` set to
`allocation-loss`. It destroys only the disposable resources that it creates.
The runner needs a new per-run S3 prefix, a conditional claim, an approved
ceiling covering all three simultaneous rentals, and an independently armed
SageMaker deletion workflow. The Modal workspace must be pinned. Shadeform
accepts public synthetic inputs only. No live customer request belongs here.

1. Bundle the same pinned adapter, base revision, GPU script, replica script
   and continuation module on all three providers. Check the GPU type, run
   the full calibration set and rank by measured cost per correct result.
2. Run four clients. A bounded FIFO queue shares one transport per provider.
   Requests use the cheapest idle qualified GPU. If all are busy, clients
   wait within their original deadline. A timeout retires its transport.
   A bad response fails the request. Only pure reads can be replayed.
3. Train in segments of four optimizer steps of eight synthetic examples.
   Update the rank-eight LoRA matrices in the last attention value projection.
   Save both matrices, Adam moments and step number in private encrypted S3.
   Restore the serving adapter before measuring inference. Each successor
   reloads the committed state and checks the bytes again on its GPU.
4. Remove the current training provider's entire rental during inference.
   Discard late responses after provider-confirmed removal. Require a confirmed
   release before the next training segment. After the last outage, the
   expected result is a capacity error. Never rent a replacement in response.
5. Recheck the saved traffic file and committed checkpoints with
   `outage.verify` in a separate read-only job. Verify provider absence
   independently before clearing the budget hold and removing the watchdog.

This measures overlapping requests, transfer at a committed step boundary
and loss of a single allocation per provider. A regional outage, loss of the
controller or storage, arbitrary training recipes and many-tenant operation
need separate tests. No drill can qualify a model for automatic shipping.

### In-flight optimizer interruption

For a separate operator test set `exercise` to `training-loss` and pin the
approved training cost estimates in `prices`. This mode keeps the three
replicas warm. It trains three epochs of 256 examples with 32 steps per epoch.
Only the coordinator writes checkpoints. Start a new epoch on the current GPU,
withdraw its right to commit while the RPC is pending, and remove that rental.
Require confirmed removal before loading the last durable checkpoint on the
next eligible GPU. Report late replies separately from transport errors.
If removal cannot be proved, stop. Never retry a provider creation request.
Verify the final 96 decisions and checksums with `interrupted.verify`. This
does not migrate the full weights, qualify a new base model or grant permission
to run a customer job.

### Loss of both provider connections

Run `python -m deploy.qualification.socket_drill aws` from the repository root.
The **Provider transport outage drill** workflow rotates the first loss across
AWS, Modal and Shadeform. Six clients keep sending unique IDs. The runner drops
all replies on separate data and management sockets for the first route, then
the second, then the last. Each phase lasts 60 seconds. Require every client
to make progress while a route remains, no duplicate attempts on a failed
route, rejection with zero routes, and confirmed release after reconnect.
The echo responses and timing measure routing only. No credentials, models or
rented accelerators enter this test.

For an isolated GPU exercise choose `provider-blackout` in the operator runner
with the same preapproved plan, watchdogs, synthetic adapter and private
receipts as `allocation-loss`. It calibrates the real workers first, then
blocks both data and cleanup calls at the coordinator boundary for the selected
provider. This leaves unrelated tenants and provider networking untouched.
The study keeps the coordinator, clock and S3 journal online. Test loss of
that shared dependency separately before claiming regional fault tolerance.

The pool excludes idle workers, enforces an absolute lease even if a reply is
pending, and retries cleanup on independent threads. Release callbacks must
be idempotent and scoped to the original allocation. Keep provider-side TTLs
and an independent deadline guard armed through control-plane failures. If the
owner exits without an explicit absence check, retain the hold, block
replacement, and reconcile the original allocation before another rental.

### Two workspaces during the same outage

The workflow also runs `PYTHONPATH=. python3 tests/scoped_outages.py aws`
with each provider first. Two concurrent test workspaces reuse request IDs,
project and budget names, with different checkpoints, devices and rental IDs.
Each starts with its own cheapest provider. Each loses three data and control
connections in succession. The test expects scoped replies, continued service
on surviving workers, rejection during total loss, and six confirmed retirements
in a shared in-memory ownership table. Receipts explicitly report zero GPU runs.
This exercises the dedicated dispatcher and lease code with test fixtures.
Hardware, provider identity, isolation and task accuracy require separate live checks.

For a dedicated pool, supply the authenticated `scope` to `blackout.run`.
The transport receives the full allocation and each release callback must
verify that same allocation before confirming removal. Wrong scopes fail
before either traffic or cleanup begins. The lease monitor retires a worker
when its calibration becomes ineligible, even when there are no new requests.

### AWS worker loss with isolated model processes

Use the private operator runner with the fixed synthetic Qwen3-4B adapter and
`exercise=isolated-switch`. The controller needs a fresh, empty regional
`faraday-gpu-owners-qual-<12 hex characters>` table, a unique encrypted S3
prefix and a bounded reservation covering all three devices and shutdown.
Package the matching `src/faraday_compute/worker_egress.py` beside
`worker_proof.py`. Set `FARADAY_QUALIFY_ISOLATION=1` on the AWS worker.
Keep SageMaker network isolation, Modal network blocking, and the independent
provider lifetime limits in force. The Shadeform controller needs network
access to its mailbox. Only the child loading model weights is fenced.

For this exercise, a live Shadeform bootstrap must report before the controller
starts an AWS endpoint. If the Des Moines offer fails, confirm its deletion
and check the remaining budget before starting a fresh, independent exercise
with `qualification_region=kansascity-usa-1`. The same L40S, price and expiry
checks apply. This option has no effect on Studio routing.

The controller verifies the worker process, checks conflicting workspace
and physical device claims, and commits four optimizer steps on AWS. It
terminates that test CUDA process and retries an idempotent request through
the dedicated pool. Only after provider-confirmed deletion can two separate
qualification branches resume the saved optimizer state on Modal and
Shadeform. The test also checks concurrent requests for 60 seconds, loss
of the first standby CUDA process, a second automatic replay to the
remaining GPU and refusal with no workers. Score each checkpoint while
the updated weights are still loaded. Require at least 90 of 96 correct
and at most three false shipments. Compare every replay and traffic batch
to the same 16 orders on the same GPU during calibration.

Never publish a shared checkpoint across branches. Retain the ownership
claim whenever a termination is unconfirmed.

This exercises already-running alternatives under a customer-style scope
using public inputs. It cannot certify a provider's hardware tenancy, allow
private data transfers, or enable a managed Studio launch.

### Fresh orders after checkpoint recovery

A private operator can compare the original rank-8 adapter, its four-step
AWS update, and both independently recovered eight-step updates. Before
using `recovered_modal.py`, read the three committed records from one
completed drill, check each receipt digest and call `outage.verify_step`
against the original AWS parent. Provide the records under `aws`, `modal`
and `shadeform` on standard input. Package the fixed adapter, the replica
modules, the matching worker policy and `recovered_orders.py` together.
Only the public synthetic qualification artifacts belong in this job.

The runner scores 1,024 new orders twice, with raw fields and with an
explicit balance. Both views use the same orders. Raw performance must be
reported separately. Results include false shipments, false holds and
16-order batch latency. Only the two verified FP32 projection matrices
change between variants. Original weights are restored and checked on
exit. A second run with this seed repeats the same test. Treat the set
as spent when choosing another checkpoint. No score promotes a model,
changes an allowance or authorizes a production data transfer.

From the operator, run the following offline check before accepting a
recovered checkpoint for further testing. Select the candidate before
looking at the results. Feed one private JSON object on standard input.
Its keys are `drill` (the trusted completed isolation report), `saved`
(the three committed records indexed by provider) and `result` (the
authenticated GPU receipt). Obtain the first two from the operator's
immutable store independently of the evaluator. Never commit this input.

```sh
python -m deploy.qualification.recovered_review --candidate modal < evidence.json
```

A nonzero exit rejects incomplete evidence or a candidate with any false
shipment, accuracy below the original adapter, or accuracy below the
drill's 90/96 floor in either view. This conservative screen only applies
to this shipping fixture. A passing result permits further review only.
The program prints aggregate scores and reasons without checkpoint bytes.

### Train on the synthetic order preview

This isolated study spends all 480 preview rows on training. Recreate the
frozen input from the **repository root** with project dependencies installed.
The `deploy` tree is only in the checkout. Keep the answer key offline and
write the input files to a private directory outside the checkout.

```sh
umask 077
export STUDY_DIR="$(mktemp -d)"
uv run python - <<'PY'
import os
from pathlib import Path
from deploy.qualification.order_study import prepare
from faraday_compute.source_data import encode

payload, truth = prepare()
target = Path(os.environ["STUDY_DIR"])
(target / "inputs.json").write_bytes(encode(payload))
(target / "truth.json").write_bytes(encode(truth))
PY
```

Use the same pinned adapter directory, worker egress module and private Modal
runner as the recovery drill. In the staged qualification folder run
`python order_fit_modal.py < "$STUDY_DIR/inputs.json"` only with a reserved L4 budget and
a supervisor that stops the app. The APP line identifies the ephemeral app.
Store the RECEIPT line privately. It contains the adapter weights and outputs.
Verify shutdown and check the training receipt, artifact hashes and worker
isolation before accepting any scores. Pass the decoded receipt to
`deploy.qualification.order_study.review` from the repository root.

Both fits start from the same adapter. One sees shuffled raw fields, the
other sees the Studio order format with the computed inventory balance.
The scorer checks the generated IDs for one exact label, EOS and only batch padding. Forced
two-label predictions are diagnostic only. It reports 1,024 fresh orders
and 384 paired edge cases separately. Each group needs at least 90/96
accuracy, no false shipments and no invalid outputs. Durations cover
warm batches of 16 on the worker. They exclude provisioning and transport.
No live routing, customer access or promotion is changed by this study.

### Continue the Studio-format checkpoint

The follow-up experiment uses 2,304 new examples. It varies the stock level
and grade within each group. All 26 grades have examples at balances of
−1, 0 and +1. The input starts as a shuffled raw worksheet and goes through
Studio's existing order parser and balance calculation. This measures the
whole decision path with that feature, including the model's original
mistakes before any review. It does not measure unaided arithmetic.

From the repository root, repeat the preparation above with
`from deploy.qualification.order_boundary import prepare` and a new private
directory. Keep the truth file on the evaluator. The worker gets only
formatted inputs, opaque test IDs and training labels. The original study's
verified receipt contains `training.v1`. In the isolated runner stage its
base64-decoded `weights` and UTF-8 `config` as `adapter/adapter_model.safetensors`
and `adapter/adapter_config.json`. Check both digests against `PARENT_SHA`
and `PARENT_CONFIG` in `order_fit.py` before staging. These pins refer to the
synthetic qualification artifact only.

Use the same private supervisor and shutdown checks, with
`python order_fit_modal.py --continue-orders < "$STUDY_DIR/inputs.json"`.
The worker runs four more epochs on one L4, saves and reloads the adapter,
then compares it to the saved parent. Pass the decoded private receipt to
`deploy.qualification.order_boundary.review`. Both checkpoints get the same
two sets of 1,024 standard and 384 stress orders. Keep the final batch of
five previous errors and eleven controlled variations out of the fresh scores.
Every panel must pass independently and the replay must be perfect.
The fixture is now a regression set. Freeze new groups before any further
tuning. This study never registers a model or authorizes fulfillment.

### Verify the merged candidate

Use only the approved synthetic continuation receipt. In the private
controller, call `order_portable.portable(receipt_bytes)` to get the two
adapter files. The conversion spells out the sixteen attention modules
and removes the worker's base directory. It keeps the original tensors
and leaves Studio's adapter checks unchanged. Use
`order_boundary.serving_input(receipt_bytes)` for the confirmation input.
The example pins the exact completed run. Other checkpoints require a
new review and new test groups.

Stage those two files in `adapter/` and only the tracked Python sources
from `src/faraday_compute/` in `faraday_compute/` next to the private runner.
With the same supervision and budget controls, use
`python order_fit_modal.py --check-merged < "$STUDY_DIR/confirmation.json"`.
The worker validates the base, checks the LoRA layout, merges the adapter,
saves and reloads a temporary artifact, and runs Studio's candidate handler.
It checks authentication and malformed input using the in-process ASGI
transport. The private check never opens an endpoint. Grade the returned
RECEIPT with `order_boundary.review_serving`. Report the new 512 standard
and 384 stress cases separately from the 16 repeats and their API replay.
The temporary merged files are removed at the end of the check.

### Simultaneous recovered checkpoints

Use `paired_orders.projection_inputs` only after checking the trusted parent
and both step-eight receipts with `recovered_review.verify_sources` and
`recovered_orders.verified_tensors`. Stage one branch as
`adapter/paired-input.json` per dedicated replica. Leave the file absent for
the existing single-workspace exercise. No request may select a model, change
weights or supply custom text.

Run `paired_run.Workspace` for each of Modal and Shadeform with one shared
qualification registry and distinct grants. The controller must check the
worker identity, a new network namespace on Shadeform, and exact checkpoint
digests. Retain the active claims until provider termination has been confirmed.
The online supervisor and upload process stay outside the model worker. The
same namespace, privilege drop and syscall checks apply to Shadeform training.
A missing proof blocks acceptance. This does not upgrade historical public
benchmark entries or authorize sending private data to a provider.

The matched panel has 1,024 new orders. Compare the same cases with and
without a precomputed inventory balance. Compare the original and recovered
weights using GPU batch timings, since only the recovered path also measures
transport and queueing. Two clients per workspace then send raw orders from
disjoint synthetic panels for at least 90 seconds. Report first-pass accuracy
separately from repeated traffic. Test the contracts with
`uv run pytest tests/test_cloud_paired.py`. A successful transport test
cannot authorize shipments or promote a checkpoint.

## Two authenticated workspaces

Use a disposable Studio database with no live accounts. Generate the two panels with
`raw_cases.make()` before provisioning. Each worker receives its own
`raw_cases.payload(cases[provider], workspace_id)` as `adapter/raw-fit.json`.
The payload includes training labels and omits test labels. It uses the same base and
adapter hashes as the recovery drill. Verify the new adapter hash after reloading it.
Bind each rental and physical device to its own workspace in the ownership registry.

Use `raw_studio.issue` for each workspace. After acquiring both leases, call
`raw_run.qualify` with the two scoped transports and a private artifact writer.
It sets up `StudioLane` with separate application keys. Run
`challenge` in both directions before traffic and `verify` after it. Run both lanes
together for each view. Clients always submit raw worksheets. The inventory view
computes the balance from those fields inside the controller. Report direct model
accuracy, withheld decisions and latency separately for each view.

Endpoints that opt in with `"shipment_policy": "qa-stock-v1"` accept a single
complete order. Shipping requires QA A or B and stock minus reservations at least
equal to the order. Invalid worksheets return 422. A conflicting decision returns
409 for human review. The policy never substitutes its own prediction.

For a custom HTTP classifier trained on the inventory view, register
`"shipment_policy": "qa-stock-inventory-v1"` on the Python operator. The client
still submits one user message with the exact reviewed instruction
(`local_lora.orders.HEADER`) and the original worksheet. Only the classifier
receives `Order.inventory_facts()`. The operator checks the reply against the
original input. Unknown inputs, caller-provided balances and streaming fail
before admission. The Go operator refuses policy-bound destinations before
reserving funds. Keep unverified checkpoints out of customer routing.

The follow-up panel excludes the first run's quantity and reservation pairs.
Each blocked grade gets eight training orders including both sides of zero.
The second view includes the signed balance and its sign in words, with the
original grade unchanged. The adapter sees two passes over both views and
three more over the inventory view. Compare each score with its own baseline.
No decision or grade approval flag is supplied to the model.

## Serving new order inputs

Use the Python operator in a dedicated workspace with an application credential
scoped to one immutable endpoint. Register the custom classifier with
`shipment_policy` set to `qa-stock-import-v1`. The operator accepts exactly one
order in the user message. The following request uses the ordinary workspace
chat route at `POST /w/{workspace_id}/v1/chat/completions`.

```json
{"model":"orders","messages":[{"role":"user","content":"Order qty: 220 | on hand: 1,200 | reserved: 980 | QA grade: b"}],"stream":false}
```

The importer also accepts a JSON object encoded as message text, or two lines
of CSV or TSV with headers. Repeated fields, missing numbers, invalid grouping,
caller-supplied balances and additional instructions return 422. The signed
balance is computed from all three quantities. The original QA letter is
normalized to uppercase. The worker receives only the resulting four fields
and balance. The operator independently checks the answer before returning it.
A 409 `order_review` requires review. Do not retry it as a new order.

For a private loopback relay, use `FARADAY_PRIVATE_ORDER_SESSION` as the
credential selector, pin the adapter SHA-256 and bind a budget. The operator
starts a short-lived `order_session.active_key` context in the same private
runtime as the relay. No environment value is used for this selector. Each
workspace and endpoint configuration has its own token. End the session,
disable the destination and revoke its application key when the lease ends.

Supply a trusted, verified LoRA bundle with `adapter/live-order.json` containing
`scope` (workspace digest), `sha` (adapter hash) and `config` (adapter config
hash). Use separate device leases. The controller checks the manifest, device
and tenant before each batch. Every batch contains the current projected
orders, a fresh ID and a binding. Verify the returned input hash and ID.
Only synthetic orders are authorized in these qualification workers.

The import policy requires the session selector. Supply trusted operator evidence
to `active_key(..., evidence=rows)` from the pinned adapter's held-out dataset.
Every row needs `raw`, `sha`, `status` and `answer`. The operator regrades at
least 96 distinct examples, including stock boundaries and QA exclusions.
Importing a custom endpoint alone grants no inference access.

For each private relay batch, extract the single user message from each
authenticated chat request. Pass those projected strings to
`order_relay.classify` with the lease assignment from `order_relay.manifest`.
Bind its transport to `live_controller.forward` with the controller's allocation,
regional claim and single-worker transport. Return one chat completion per
request, in the submitted order. The controller checks both rental and device
records before and after dispatch. Never use the index replay interface here.
