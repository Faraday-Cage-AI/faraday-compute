# Saved models

Studio **Models** lists exported models, their measured evaluation results and
current inference eligibility. Search by name, base model, run ID, dataset name or ID, or part
of the artifact or weight digest. Open **Filters** to narrow the full list by
owner, project, LoRA rank, data origin, starting weights, base model, model type,
training method and evaluation result. Use
**Load more** to read older matches and **Clear search and filters** to reset. **Model files** verifies the
export and offers merged weights, the LoRA adapter and their manifest. For files over
32 MiB, choose **Save to disk** in a browser with a file picker. Pick a new
filename in a private folder. Studio streams the file through your current
sign-in and checks its byte count and SHA-256 before committing the download.
Keep the model open until you see **Saved and verified**. If you cancel or
lose the connection, the picker may leave an empty file. Retry from the start.

**Download command** also works without a browser file picker. In a private
folder, set `FARADAY_URL` to your trusted HTTPS operator origin and configure
`FARADAY_API_TOKEN` outside shell history. The command uses a POSIX shell,
curl, `sha256sum` or `shasum`, and a filesystem that supports hard links.
It saves each verified shard under its own filename and stops if that name
already exists. For nested files, run it in the matching subfolder.

Stopping compute, removing the active managed profile or restarting the API
does not remove an exported model. Its original artifact storage, source data
manifests, approved payloads and durable database must remain mounted and
readable. Saved compute configuration is checked against the original record;
it is never activated to read a model. Storage can continue to incur charges
after compute stops.

## Share a checkpoint with a project

In **Home → Models**, open an original language model with a passing
evaluation and select **Share privately**. Choose a named project workspace
you administer, its permissions and an expiry. Send the link only to members
of that project. Recipients sign in with their own company accounts. Studio
checks membership on each use. A link never accepts an invitation.

| Permission | What the recipient can do |
| --- | --- |
| Inspect | See the model name, source project, training run, artifact digest and evaluation summary. |
| Evaluate | Ask the owner's worker to evaluate the saved checkpoint on its pinned test set and return aggregate results. |
| Serve | Start a bounded inference session and send prompts through Studio. |

Inspection is selected by default. Operators and admins can use granted compute
permissions. Viewers can only inspect when that permission is granted. Current
and future members of the chosen workspace share the same link and allowance.
The link grants no file downloads, checkpoint transfers or access to training
records. It cannot prevent someone from saving answers already displayed.

The issuer must remain an active admin in Home and in the destination. A
project label alone conveys no access. For company data, every input policy
must include the exact destination workspace ID in `principals`. The original
source version and its training and evaluation permissions must stay valid.

For paid actions, stop the original run and wait for cleanup first. A managed
SageMaker worker, available capacity and Home budget are required. The owner
sets a cumulative USD ceiling for each link. **Review cost** spends nothing.
Starting a session counts its full compute estimate and request allowance
against the link, including when the session ends early. Home's existing
billing and budget controls still apply. The allowance tracks approved
estimates separately from actual charges. Revoke an old link before replacing
it to avoid granting two allowances.

Use **Access history** to check grant, view, start, prompt, stop and revoke
events. Views are recorded once per member per minute. History excludes prompt
and answer text. **Revoke and stop** closes access and requests shutdown of
the active session. Expiry or lost membership blocks new work on the next
authorization check. The controller handles cleanup. A provider request
already dispatched can still complete.

### Integration

Apply `faraday db migrate` before starting the updated operator. Use signed-in
company sessions and the normal CSRF header. Home admins manage access via
`GET` and `POST /v1/managed-runs/{run}/shares`,
`GET /v1/checkpoint-grants/{grant}/history` and
`DELETE /v1/checkpoint-grants/{grant}`. Use the returned `next_before` as the
`before` parameter to read older grants or events.

Recipients read `/w/{workspace}/v1/shared-checkpoints/{grant}`. Post an
`id` (fresh UUID), `action`, `seconds` and `requests` to its `/preview` path.
Use zero requests for evaluation. After approval, post the same fields and
`approval_sha256` to `/sessions`. Reuse that same ID and payload to confirm
an uncertain launch. Read the shared checkpoint again to follow the session.
Use `POST /sessions/{session}/prompt` with a fresh UUID, `prompt` and
`max_tokens` within the session limit, or `POST /sessions/{session}/stop`.
Do not automatically retry prompts.

## Train again from a saved model

In **Models**, open a stopped SFT run that passed its evaluation, choose
**Start from weights**, and set the number of new steps. Review the dataset,
held-out cases, GPU and maximum hold. **Start new run** creates an independent
LoRA run with a fresh optimizer at step zero. The previous export stays intact.
The run evaluates and stops. Open **Models** to compare results or review a
separate serving session. A training interruption requires a complete training
checkpoint to resume its step and optimizer.

For the operator API, send this shape to `POST /v1/managed-runs/prepare`.
Substitute the saved run ID and its original dataset ID.

```json
{
  "name": "second-pass",
  "dataset": "<original dataset ID>",
  "method": "sft",
  "start_from": "<saved training run ID>",
  "max_steps": 32,
  "serving_requests": 0
}
```

Inspect `request.weights_from` and `workflow.limits_usd`. Preparation reserves
nothing. After approval, post the returned `request` unchanged to
`/v1/managed-runs` with `X-Faraday-Profile-SHA256` from `profile_sha256` and
`X-Faraday-Workflow-SHA256` from `workflow.version_sha256`. Retry the same
request ID if submission is uncertain. Changing inputs requires a new review.

This path requires managed SageMaker, the approved catalog model, the original
source and evaluation, current permission and the retained merged export.
Faraday verifies the merged files before starting compute. It never substitutes
the catalog weights, trains on the test split or loads private optimizer files.

## Move a LoRA adapter

In **Models**, select an evaluated synthetic language model, then **Export LoRA**.
The check reads the adapter and the original base's tensor headers. It skips
the merged weights. Review the base, number of layers, rank, file sizes and
SHA-256 checksums. Save both files in a new folder on the receiving machine.
For large weights use **Save to disk** or **Download command** as described above.

For a configured S3 or SFTP destination, expand **Check transfer destinations**
and choose **Copy MCP check**. Paste the check into your MCP client to see
compatible stores or setup instructions. It checks policy for these exact files.
[Approving a copy](workspace-mcp.md#transfer-a-lora-checkpoint) is a separate step.

The export covers only `adapter_config.json` and `adapter_model.safetensors`.
It excludes the dataset, model card, base weights and optimizer state.
Use the copy for evaluation against the same base snapshot. If training started
from another checkpoint, use that exact starting snapshot. This flow grants
no new rights to the base or data. It starts no compute and reserves no budget.

An operator can get the same review with
`faraday managed adapter-review RUN_ID` or
`GET /v1/managed-runs/{run_id}/adapter-review`. The optional
`include_manifest=true` query parameter includes the verified artifact manifest.
A missing or incompatible base blocks the review. This check supports Faraday's
dense causal LoRA recipe with paired A and B matrices, a fixed rank and
FP16, BF16 or FP32 tensors. Unsupported configurations require separate review.
[Transfer through MCP](workspace-mcp.md#transfer-a-lora-checkpoint) to move the
pair to an approved SFTP or S3 destination.

### Check the receiving machine

Take `checkpoint_sha256` directly from the trusted Studio, operator or MCP
review. A digest bundled with a downloaded file cannot establish its origin.
Use the existing private base snapshot, the directory holding only the two
files and an existing private destination directory owned by the operator.
For S3, verify the completed transfer and stage only the two files from the
committed adapter prefix.

```sh
# Set BASE, ADAPTER and DEST to absolute paths and CHECKPOINT to the reviewed digest.
faraday managed import-adapter --base "$BASE" --source "$ADAPTER" \
  --into "$DEST" --checkpoint-sha256 "$CHECKPOINT"
```

The command hashes the complete base snapshot, checks the pair and previews
the destination `$DEST/$CHECKPOINT`. Review that directory and both hashes.
To copy, repeat the command with `--approve` followed by the returned
`approval_digest`. A change to the paths or files calls for a fresh review.
Publication follows a second check on the staged bytes. An identical copy
returns `verified`. A different copy stays untouched.

This offline check cannot see a later withdrawal. Confirm current authorization
before moving or using the files. Keep the imported directory private. Load it
with the matching base in the approved evaluation runtime. Importing leaves
the model inactive, records no training progress and does not resume training.

## Estimate archive storage

To reserve funds for model archives automatically, set a rate in
[Budgets](workspace-budgets.md#reserve-space-for-model-archives). Changing the
estimate in Models leaves the saved budget unchanged.

In **Models → Archive storage**, enter your rate in USD per GiB-month. Studio
shows the monthly estimate for each recorded serving archive and groups the
loaded results by project. Clear filters and load all pages to include all
visible exports. A trial rate stays in the browser and never changes a budget.

The API, CLI and MCP inventory use the original run's publication receipt.
Serving sessions add no extra copies to this report. The optional `storage`
field includes `project` and `archive_bytes`. Set
`FARADAY_ARCHIVE_USD_PER_GIB_MONTH` on the operator to supply a default and
include `usd_per_gib_month` and `estimated_monthly_usd` as decimal strings.
The estimate equals the recorded byte count divided by 1,073,741,824 times
the rate. Without a rate, only the size and project are reported.

An inaccessible source or missing or inconsistent receipt leaves storage
unknown. The report never polls S3 and cannot confirm current retention,
removal or actual billing. Private optimizer state, other file copies, requests,
transfers and GPU charges are outside this estimate.

## API and operator CLI

Use operator access, not an application inference or trace-capture credential.
The same API authentication and company-access requirements as other operator
routes apply.

```sh
curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" \
  "$FARADAY_URL/v1/trained-models?limit=50&query=invoice"
curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" \
  "$FARADAY_URL/v1/trained-models/$RUN_ID"

# On the operator host, using FARADAY_DATA_DIR and FARADAY_TENANT:
faraday managed models --query invoice --limit 50
faraday managed model "$RUN_ID"
```

For example, to find a language model that passed evaluation after SFT, send
`GET /v1/trained-models?query=invoice&kind=causal-lm&method=sft&evaluation=passed`.
On the operator host run
`faraday managed models --query invoice --kind causal-lm --method sft --evaluation passed`.
From MCP use `list_models` with the same fields.

| Exact filter | Values |
| --- | --- |
| `dataset_id` | Full 64-character ID of the dataset used for training |
| `base_model` | Registered model name |
| `kind` | `causal-lm`, `reward-model` |
| `method` | `sft`, `sft_env`, `dpo`, `reward`, `grpo`, `grpo_env` |
| `evaluation` | `passed`, `failed`, `unscored` |
| `project` | Exact project from the original compute profile |
| `owner` | `mine` with company sign-in, `operator` for a shared operator key, `unknown` for unassigned exports |
| `lora_rank` | An integer from 1 through 128 |
| `evidence_kind` | `synthetic`, `customer` |
| `starting_point` | `base`, `checkpoint` |

In Studio, choose **Owner → My checkpoints** to see your own runs. Use
**Choose model columns** to show project, owner or LoRA rank. You can type
the exact project name even if it is missing from the current page.

The operator records the submitting workspace membership at admission.
A retry preserves the original owner. Other members appear as `member`
without their names, emails or IDs. Older runs without a recorded identity
remain `unknown`. A shared operator key cannot select `mine`.

Project, owner, LoRA rank, data origin and starting point come from verified
export metadata. These filters and the dataset filter respect workspace
permissions and skip rows whose source approval or integrity cannot be verified.
For example, to find rank 16 exports from synthetic data on the operator host, run
`faraday managed models --evidence-kind synthetic --lora-rank 16`.

A recorded true or false gate determines passed or failed. Unscored means no
boolean gate was recorded. These results describe the original evaluation.
Current access, capacity and serving status are checked separately. Results
include exported models only. Private optimizer state stays out of this list.

The response echoes `query` and `filters`. Pass the returned `next_cursor` as
`before` and keep all filters and search terms unchanged for each page. A page
without metadata filters can include `errors` for unreadable records. The
cursor advances past them. `checked_at` is the status snapshot time.

The inventory checks recorded model identity and current source approval. It
does not rehash every weight file, run inference, or launch compute. Accordingly,
`files_verified_now` is false. Opening the existing
`/v1/managed-runs/{id}/artifact` or `/files/{path}` route verifies the original
source payload and model bytes. Source approval is checked again after hashing
and before each streamed file chunk. Withdrawn approval or expired source access
blocks remaining bytes; bytes already downloaded cannot be recalled.

The manifest covers weights for inference or starting another training run.
It does not contain resumable optimizer state.

## Compare two saved language models

Open a dataset in **Data** or expand its version in **Evaluations → Datasets**.
Under **Model results**, choose **Compare checkpoints**. With two accessible
language models, Studio uses the older checkpoint as the baseline. With one
and a recorded base model, Studio looks up the original base comparison.
For three to ten checkpoints on a complete first page, Studio opens a
[comparison table](#compare-several-checkpoints) with the oldest as the baseline.
For larger or incomplete lists, select the checkpoints yourself.

To get the same list, pass the full dataset ID to
`GET /v1/trained-models?kind=causal-lm&dataset_id=<id>` or run
`faraday managed models --kind causal-lm --dataset-id "$DATASET_ID"`.
The filter applies before pagination. It excludes models trained on another
upload with the same name, a derived dataset or a Harbor environment.

In **Models**, select your baseline first, then up to nine other checkpoints.
Use **Load more** to select across pages. For two models, choose **Compare
models**. For three to ten, the comparison button shows the count and opens
a table with just those checkpoints. Removing the baseline makes the next
selected checkpoint the baseline.

After choosing one baseline, **Select N from this dataset** selects all
eligible checkpoints in the current results with the same dataset version
ID. The shortcut appears only when the list is complete and the group fits.
Changing the search or filters clears the selection. You can also use
**Compare** to pick models from the filtered list or from a model's details.
Studio reads existing evaluations without starting a session or using the
compute budget. You can also use the workspace
MCP tool `compare_models` with `baseline` and `candidate` set to training run IDs.

```sh
curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" \
  "$FARADAY_URL/v1/trained-models/$BASELINE/compare/$CANDIDATE"
faraday managed compare-models "$BASELINE" "$CANDIDATE"
```

The default is the original evaluations. **Use latest rechecks**, `?latest=true`,
`--latest` or MCP `latest=true` select each model’s most recently admitted
inference session with a recorded evaluation, including a failed evaluation.
A model with no recheck keeps its original result. Use the run links to see
which evaluation was selected. Neither selection changes a saved score.

The change column shows candidate minus baseline. Accuracy uses percentage
points. The API returns `difference: null` and explains why in `reasons` unless
the models have distinct weights, matching test file digests, sample counts,
evaluation settings and grader versions, and verified evaluation receipts.
The worker image, precision, attention mode, generation limits and batching
come from the recorded launch. Missing worker evidence prevents ranking.
Older runs can show totals without enough evidence to rank them. These
managed reports retain aggregates only. They contain no case answers.

P50 and P95 measure latency per case for text evaluations and per model
request for Harbor. The two dollar estimates use the recorded serving rate
before credits. When customers supply the compute, each result shows the
provider and masked account, project, subscription or namespace from that
evaluation. Switching the active profile does not reprice earlier results.

- **Eval only / correct** divides the cost of the timed evaluation, including
  failed attempts, by the number of correct answers.
- **With startup / correct** adds the measured startup for this evaluation
  once before dividing. Open **Evaluation details** for its estimated share.
  For example, a $1.20/hour cluster with 30 seconds of startup, 6 seconds of
  evaluation and two correct answers costs $0.001 per correct answer during
  evaluation and $0.006 including startup.

Both exclude training, later traffic, idle time outside the test and cleanup.
A missing rate, timed evaluation or correct answer leaves both costs unknown.
A measured zero startup leaves the prices equal. If startup is missing,
Studio shows a dash for the second price. These estimates cannot predict
sustained production costs or establish provider charges.

The CLI and MCP request both estimates. Add `include_compute=true` to the
pair, base or table HTTP query to include `customer_compute` and
`estimated_usd_per_correct_with_startup`. The original
`estimated_usd_per_correct` always covers evaluation alone. Each difference
uses candidate minus baseline and requires both corresponding prices.

### Compare recorded charges

Per Datta, Roma FC-19 and FC-53, Dec 22, 2026, keep the operator's recorded
charge separate from both estimates. **Use latest rechecks** to see the
charge for that specific evaluation. In **Evaluation details**, check the
total and revision. Compare two prices only for the same tasks, settings
and grader. A lower price can come with fewer correct answers.

- **Recorded / correct** divides a dedicated evaluation's recorded serving
  charge by its correct answers. For example, $0.06 for three correct answers
  gives $0.02 per correct answer. A recorded zero is valid. A run with no
  correct answers has no unit cost.
- **Session total only** means the endpoint could also serve traffic. Keep
  that whole charge separate. The operator cannot attribute it to grading.
- **Charge pending** means cleanup finished and the operator is waiting
  for evidence. A reservation is the amount held against the budget.
  Refresh after recording a charge or correcting it.

Studio, CLI and MCP include these fields. Add `include_charges=true` to
the HTTP query for the pair, base or table. `scores.serving_charge` gives
the selected evaluation ID, scope, status, held and recorded amounts and
revision. `recorded_usd_per_correct` and the signed difference are nullable.
Older operators can omit these fields. A missing receipt never implies free
compute. Reads neither reconcile a charge nor contact a cloud provider.

### Recheck a saved result

When a grader or receipt is missing, check the latest rechecks first. For
eligible models, **Review evaluation** quotes a single checkpoint on the
same test cases. The GPU stops after grading and accepts no customer traffic.
Check the selected model and maximum hold before starting. After both checks
finish, choose **Use latest rechecks**. Earlier operators without evaluation-only
support show **Review cost** for a full inference session instead. If a session
already exists, **View session** takes you there. A comparison
cannot override a failed gate or restore withdrawn source access.

### Use the same test settings for two checkpoints

In **Models → Compare**, choose **Match test settings** when the saved
evaluations cannot be ranked. Check both model names and the number of cases.
Studio keeps the entire held-out file, the higher pass threshold, the shorter
timeout and the smaller output limit. Both checkpoints must have different
weights, the same dataset version and grading rule, and permission to use the
full file. Harbor tasks and raw-order checks keep their own evaluation paths.

A compatible verified score counts even if the model missed the threshold.
Studio keeps a complete pair scored under the same conditions after an upgrade.
If a score is missing or the two checks used different workers, Studio compares
each existing score with the grader, worker and batch settings for a new check.
**Recheck required** explains why a previous score cannot count toward this pair.
Choose **View previous run** to see that score. If the training sequence limits
differ, the private test uses the smaller input limit. For example, a 512-token
checkpoint and a 2,048-token checkpoint both use 512 input tokens. The worker
rejects oversized prompts. The held-out file and original training recipes stay intact.
When one score is reusable, Studio shows which model still needs a check.
It shows the saved pass count only when the evaluation ID, weights, test
and limits match the verified result you opened. Otherwise use **View run**
to inspect the saved evaluation.

For two synthetic checkpoints on managed AWS, check the estimated maximum
hold before choosing either model. Studio prices only missing checks and
shows any budget shortfall. If every missing check has measured startup
history, Studio may offer a shorter time limit. It uses the slower estimate
plus two minutes of buffer. A shorter limit can time out before grading.

Choose **Review baseline cost** or **Review candidate cost** to check the
current price. **Start evaluation** reserves only the selected check. Wait
for cleanup and review the second cost separately. A quoted hold can exceed the
eventual charge. Reopen the same pair to resume or read the scores.

This uses saved weights. No training or customer traffic starts. A passing
result here cannot release the model. The original scores, release checks and
single-use evaluation approvals are unchanged. Only rank the models when the
worker, grader and execution details also match.

`GET /v1/trained-models/{baseline}/compare/{candidate}/matched?include_execution=true`
returns the test, progress, any shared `max_input_tokens`, any `refresh_reason`
for a previous score and the available comparison.

To include a cost preview on managed AWS, send
`GET /v1/managed-runs/{baseline}/recheck-plan?candidate={candidate}&matched=true&include_execution=true`
with the current `X-Faraday-Profile-SHA256` header. For each available limit
(`standard` or `shorter`), compare the per-check `hold_usd` with the total
`remaining_hold_usd` and any `shortfall_usd`. A completed pair has
`remaining_checks=0` and no prices. During an active check use the matched
progress route above. The preview does not reserve funds or approve a start.

For each missing side, use the same profile and the chosen limit in seconds.
For example, for a 15-minute check call
`GET /v1/managed-runs/{id}/recheck?target=checkpoint&match_with={peer}&serving_seconds=900`.
Include the same `match_with` ID in the approved recheck POST together with a
new request ID, target, duration, quote digest and maximum hold. Read the
matched comparison again to get the results.

### Reuse a check across several pairs

In **Models → Compare**, select **Use latest rechecks** when available.
For eligible synthetic checkpoints with the same full test file and request
settings, choose **Review evaluation** beside each model that needs a grade.
This option works even if the original workers differed. Review the hold
before starting each check. Five compatible grades cover ten pairs.

In **Several checkpoints**, choose **Estimate remaining checks** to see
the maximum hold for the group, including cleanup. Studio counts each
checkpoint once. If training sequence limits differ, use **Match test settings**
on a pair. Ordinary checks keep each model’s own input limit.
A compatible verified grade counts even when the score fell below the threshold.
The estimate uses the latest ordinary grade for each
checkpoint. Pair-specific tests stay separate.

On managed AWS, **Shorter limits** uses measured times for eligible older
exports and leaves other limits unchanged. Compare the shortfall against
your current budget. Nothing is reserved. **Review** gets a fresh quote
for just that checkpoint. **Start evaluation** requires a separate decision
each time. Refresh the comparison after each run finishes.

To estimate through the API, copy the current compute profile digest from
`GET /v1/managed-runs/catalog` and pass two to ten original training IDs.

```sh
curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" \
  --header "X-Faraday-Profile-SHA256: $PROFILE_SHA256" \
  "$FARADAY_URL/v1/managed-runs/$BASELINE/recheck-plan?candidate=$FIRST&candidate=$SECOND&include_execution=true"
```

The optional `include_execution=true` returns the target `settings_sha256`
for comparing worker and batching settings against saved scores.
Use `standard.hold_usd` and `standard.shortfall_usd` for the default
estimate. The optional `shorter` total includes the standard hold for
any check that has no shorter window. Neither amount predicts the final
charge. Budget fit does not guarantee an available GPU or a matched
comparison. Worker and batch settings must still match after grading.

**View test for this pair** opens a separate comparison. When the original
limits differ, use **Match test settings**. Checks started inside either
pair view apply only to that pair. A failed grade counts. Ranking still
requires verified receipts and matching tests, workers, settings and grader.
A checkpoint left ungraded by a capacity failure may require its original
compute profile for a paired check.

For an older, passing synthetic text checkpoint, Studio can quote the current
AWS profile. The workspace, project, account, region, roles, storage, model
identity and thinking setting must still match. Each check needs a new approval
and a full hold on the current profile. Earlier charges, funding grants and the
original release decision stay in place. A saved GRPO policy keeps its original
reward lineage. Evaluation never restarts reward training.

When earlier startup and grading times are available, **Review … min limit**
requests a new estimate with at least two minutes beyond the earlier elapsed
time. The test set stays intact. A shorter limit can expire during startup or
grading and still incur costs. Check the new maximum hold before starting.
**Review default limit** restores the original duration.

## Compare several checkpoints

In **Models → Compare**, select **Several checkpoints**. Choose a baseline
and two to nine other saved models. Use **Choose checkpoints** to narrow a
larger selection and **Compare selected** to apply it. If you need an older
model, use **Load more** first.

The comparison identifies the training method, LoRA rank, completed steps
and recorded token limit per training example when available. A sampling
interval indicates how often development samples were requested. The
training token limit is separate from the evaluation output limit. Two
checkpoints called “SFT” and “LoRA” can both use LoRA for supervised
fine-tuning. Use **Original base** to measure the change from the original
model on the same test when a verified base grade is available.

Studio keeps the baseline at the top. Sort the matched candidates by highest
accuracy, lowest P50 or P95 latency, or lowest estimated cost per correct task.
Choose **Lowest cost · eval only** or **Lowest cost · with startup**.
If a matched candidate has a dedicated evaluation price, choose
**Lowest recorded cost / correct** to sort by that price.
Unknown values sort last in either view. A shared dataset name does not
guarantee matching test cases, settings or grader. **Excluded from comparison**
lists the reason for each mismatch. Use **View pair** for the full evidence
or **Use latest rechecks** to compare recorded rechecks where available.
A match does not override a failed evaluation gate.

```sh
curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" \
  "$FARADAY_URL/v1/trained-models/$BASELINE/comparisons?candidate=$FIRST&candidate=$SECOND&include_compute=true&include_charges=true"
faraday managed compare-models "$BASELINE" "$FIRST" --also "$SECOND"
```

Repeat `candidate` in the URL or add more `--also` options in the CLI.
Use distinct training run IDs. A single read returns the baseline and one
row per candidate in request order. Each row has its own `difference` or
`reasons`. If a checkpoint is inaccessible, the whole request fails. Reading
these scores launches no jobs and reserves no budget.

## Check what training changed

Choose **Models → Compare → Original base** and select a checkpoint. Studio
uses the newest recorded evaluation of the original base for this training run.
It selects the latest graded checkpoint by default. Switch to **Original
checkpoint score** to see the score from training. A missing base score stays
empty until an evaluation finishes. Reading results never starts a worker.

```sh
curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" \
  "$FARADAY_URL/v1/trained-models/$RUN/compare/base?latest=true"
faraday managed compare-base "$RUN" --latest
```

The API, CLI and MCP default to the original checkpoint score. Use
`latest=true` or `--latest` for a recheck. A base evaluation has its own run
ID and cannot be downloaded or served as a trained export. A failed evaluation
remains visible. Comparisons use the same evidence requirements as two saved
models. The result is specific to this test set. Repeatedly selecting a model
on these scores makes the set unsuitable for an independent final estimate.

To fill a gap, open **Review base check** or **Review checkpoint recheck**.
Review the exact maximum hold for that one check before selecting **Start
evaluation**. The check uses the original held-out file and current grader.
It stops after grading and accepts no customer requests. Opening an active
run avoids duplicating work. Older checkpoints without a recorded grader
may need both checks. Each one requires separate approval.

If the check exceeds a limit, Studio lists the overlapping shortfalls. Choose
**Review** next to the shorter time to price the same model and held-out cases,
or **Recheck limits** after a budget change. Review the new maximum and select
**Start evaluation** separately. Startup counts toward the deadline. A timeout
can spend money without producing a score.

The API uses `GET /v1/managed-runs/{id}/recheck?target=base&serving_seconds=900`.
Add `&include_blocked=true` to inspect a refusal. A blocked response has
`action="blocked"`, `reserved=false`, `launch_blockers` and no `quote_sha256`.
If `evaluation_budget.serving_seconds` is present, repeat the GET with that
duration, the original target and the same profile pin. A concurrency limit
requires a free slot. The default GET still returns a conflict when blocked.
Use `target=checkpoint` for the saved weights. After approval, POST to the
same path with a fresh UUID in `id` and the quoted `target`, `serving_seconds`,
`quote_sha256` and `max_serving_usd`. Keep the UUID and body on a lost response.
Read the child run to track the check and the original training ID to compare.
The source must remain approved and the original training run must have stopped
after a passing evaluation. See [worker setup](managed-aws.md#evaluate-the-original-base).

## Inference is separate

An exported model may be stopped, below its quality threshold or a reward model.
Export ownership does not imply a running endpoint. Studio checks the run,
source access, serving lease, controller, endpoint configuration and budget
before offering **Try model**. Opening inference never sends a request.
Availability can change after any read; dispatch still rechecks its own gates.
No provider health request is sent by the inventory.

`/v1/models` retains its OpenAI-compatible inference contract. The owned-model
inventory lives at `/v1/trained-models`; configured external inference endpoints
are not presented as weights owned by the workspace. Advanced serving plans
remain available in the collapsed section below the model list.

Aliases, rollback and production AWS serving qualification remain separate work.
