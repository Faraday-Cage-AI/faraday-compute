# Auto improve

Open **Training → Drafts**, resume a saved draft and select **Review trials**.
Check the model, number of steps, time limit and development split. Set a minimum
accuracy and a maximum p95 in milliseconds if the task needs them. **Start trials**
runs the whole search on the configured worker. The default is local. An operator can
also prepare a [single AWS training job](aws-auto-improve.md) for synthetic SFT. Closing Studio leaves the worker running.
Reopen the draft to see its latest run.

By default a candidate must solve more development cases without losing a previous
success. To keep looking for a faster checkpoint even after a perfect score, set
**Time reduction on a tie (%)**. For example, 15 requires both p95 and total
evaluation time to drop at least 15% on an accuracy tie. Both scores must include
a correct answer and no previously correct case may fail. The same rules apply
again at confirmation and on the reserved final test. A higher score still wins
under the existing accuracy and p95 limits. These timings measure the evaluation
worker and do not establish a saving on a hosting bill.

Use `min_latency_reduction_pct` (1–99) in the API or MCP preview. Omit the field
to keep existing approvals unchanged. AWS requires an exact matching preset.
Studio checks each saved run against the original draft revision in the active
workspace before reading results or contacting AWS. A private dispatcher can
belong to only one workspace.

A separate confirmation check can still reject a candidate. A passing result saves a checkpoint
for review. Deployment and final test evaluation are separate decisions.

Studio shows how many correct answers each split needs before you start.
For an 80% target, a trial needs 26 of 32 search cases and 13 of 16
confirmation cases. If the leading trial gets 20 search cases right, Studio
shows the six-case gap and reserves all 16 confirmation cases. A trial that
breaks a previous success cannot displace that leader even with a higher score.

MCP returns `accuracy_gap` when a completed trial missed its accuracy target.
For the same breakdown over HTTP, use `GET /v1/improvements/{run_id}?explain=true`
or add `?explain=true` when starting a run to cover a previously completed plan.
The explanation leaves the saved verdict unchanged.

## Review a stalled search

In **Training → Drafts → Auto improve**, open **Run history** to switch between
up to 30 runs of the same draft revision. Previous runs are read-only. The latest
run keeps its original trial history, source, price and limits.

If a busy worker explicitly refuses a start, Studio keeps the reviewed plan
available. You can try again when the worker is free. If the response is lost,
Studio checks the original run ID and never repeats the submission automatically.

**Run analysis** explains why a candidate was rejected. Expand a lost pass to
check its position and the first failed step. A search trial is compared with
its parent. Confirmation compares the proposed checkpoint with the baseline
on separate development groups. A new synthetic worker records up to 32 lost
passes per comparison. Customer runs and older receipts show aggregate counts.
Final tests and required checks never contribute examples to this view.

Select an underlined accuracy bar or the loss count next to **Confirmation**.
Choose **Compare checkpoints** on an example. A search trial is paired with
the previous leader. Confirmation uses the original baseline. The pass and
failure belong to that case. Correct counts and p95 cover the whole split.
You can see this comparison after the rejected checkpoint has been removed.

The operator checks the current source, permissions, revision and case ID
each time you open the comparison. Only built-in synthetic fixtures with
matching inputs and results show field values. Other synthetic workflows show
numbered tools, argument counts and result types. The first mismatched tool
is identified by its position in the recorded workflow, or marked unlisted.
No generated answers, token text or tool arguments are saved to the receipt.

For synthetic local SFT or GRPO workflows, operators can opt into
`"record_token_probability": true` on the replay profile. This changes the
profile digest, so review a new plan. The worker records the position and
probability of the least confident greedy token in the first failed action,
excluding EOS. Positions start at one within that action. This diagnostic
signal cannot establish which token caused the failure. The extra scoring work
counts toward measured latency. Default profiles, managed AWS SFT and older
receipts do not collect token probabilities.

The suggested change is a hypothesis to test. For example, a regression can
suggest an untried lower learning rate while holding the examples and rank fixed.
An experiment with new examples should keep the other settings unchanged.
Review the new plan separately. Reusing a billable duration and hourly rate
estimates compute only. The previous hold cannot fund another job.

Use `GET /v1/improvements?draft_id=<uuid>&history=true` to list that revision's
runs, then `GET /v1/improvements/<run_id>?explain=true` to inspect one.
`losses` positions start at one within search or confirmation. `case_refs` maps
those positions to development IDs only when the current authorized source and
plan still match. No prompt, reply, tool arguments or expected answer crosses
this interface.

## Try it on a CPU

From the repository root, use a new directory and a local operator token.
The example creates a tiny GPT-2 model, fits a synthetic reward model on the training
pairs, and saves six drafts. It uses fictional inventory decisions with two labels and
recorded tool responses. The model learns output syntax before the trials. This is a
functional exercise with repeated patterns, unsuitable for estimating production quality.

```bash
uv sync --locked --extra training --extra mcp
npm ci --prefix packages/studio --ignore-scripts
npm run build --prefix packages/studio
export FARADAY_DATA_DIR="$PWD/.faraday/improve-demo"
export FARADAY_TENANT=demo
export FARADAY_IMPROVEMENT_PROFILES="$FARADAY_DATA_DIR/profiles.json"
export FARADAY_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
.venv/bin/python -m faraday_compute.improvement.demo "$FARADAY_DATA_DIR"
.venv/bin/faraday serve
```

Connect [local Studio](http://127.0.0.1:8080/studio/training) with the instance token.
Try **stock-sft** for individual decisions, then **stock-sft-env** and
**stock-grpo-env** to replay a stock lookup before answering. Set **Min. accuracy
(%)** to **80** before reviewing each plan. That requires at least 15 of 18
search cases and 7 of 8 confirmation cases. With the field left blank, improving
from zero correct decisions to half can qualify a candidate for review.

Both workflow examples start with rank 8 LoRA, a 0.004 learning rate and 120
steps per trial. The search stops early when all 18 search cases pass. In
**Settings and evidence**, check the trial parameters, policy updates and
checkpoint digest. The stock example is synthetic and repeats two possible tool
results. Use independent tasks to measure generalization.

Use a new directory for a fresh demo. If the panel is absent, check that the
draft has an eligible source and exactly one matching profile.

## What runs

| Draft method | Learning signal | Development check |
| --- | --- | --- |
| `sft` | Approved completions | Exact or structured JSON match |
| `dpo` | Preferred and rejected responses | Generated answer against the approved target |
| `reward` | Ranked pairs with feedback provenance | Chosen score must strictly exceed rejected score |
| `grpo` | Verified scalar reward model | Generated answer against the approved target |
| `sft_env` | Recorded tool demonstrations | Replay the required calls and final answer |
| `grpo_env` | Demonstrations followed by sampled trajectories and verifiable rewards | Same recorded replay check |

Workflow methods use Faraday's portable Harbor JSON action protocol. The runner never
executes a customer tool or launches a Harbor container. Learned rewards with synthetic
provenance stay labeled synthetic. Workflow RL must report policy updates. Learned
GRPO must report a logging interval with within-group reward variation and a nonzero
gradient. Intervals are distinct from optimizer step counts.

1. The operator verifies the saved draft revision, permissions and artifact hashes.
   Whole development groups are deterministically reserved for confirmation
   (one third rounded down, at least one). At least two development groups are needed.
   Only training rows go into the optimizer. Test artifacts are integrity-checked
   and never scored. Reward evaluation recovers reviewed development pairs by
   matching their source snapshot and lineage.
2. The base checkpoint sets the baseline. For a scalar reward model, the first
   fit provides the baseline and consumes a trial. Each fit starts from the same
   pinned weights with a fixed seed. The search varies learning rate, LoRA rank
   and, for RL, the KL penalty around the best settings so far. Failed reward
   checks consume trials. Search stops on a perfect score by default, exhausted settings,
   patience, trial budget or wall-clock deadline.
3. Every case counts, including malformed and truncated completions. Any lost
   correct case or p95 violation vetoes the proposed step. An intermediate gain
   below the requested accuracy can guide later trials. Only a winner meeting
   the floor can proceed to confirmation. The final pair must pass all the same
   gates there too. Confirmation is evaluated once per search. Reusing the same
   source in another search reuses its groups. Use fresh untouched data for
   release decisions.
4. p50 and p95 measure local, sequential case wall time including tokenization,
   generation and scoring. A workflow case covers the entire replay and a
   preference case covers both forward passes. These figures exclude model
   loading, queueing, network and idle time. They do not predict serving cost.

## Cases that must pass

On a supervised dataset with exact match scoring, an operator can add 1 to 64
reviewed examples to the matching profile. Use the exact dataset ID. For example,
a warehouse may have stock available and still need to hold an order for review.

```json
{
  "source_id": "<dataset SHA-256>",
  "required_cases": [
    {
      "input": "Stock 2 | Reserved 0 | Order 1 | QA C",
      "expected": "hold",
      "evidence_kind": "synthetic"
    }
  ]
}
```

Merge those fields into the existing profile. Each case must have the same
evidence kind as the dataset. Keep real data in the approved local workspace.
For order balance, use only grades present in training. Review rejects duplicate
inputs and overlap with any dataset split, including alternate spellings of the
same order. The operator checks input overlap locally. The reserved test set
stays out of training and scoring. Check related groups for leakage yourself.

The preview shows `required_count`. Changing a case invalidates the approval.
Only the final challenger answers these questions, after search. Regular
confirmation scores and timing stay separate. The extra inference counts toward
the same job timeout. If a check fails, the model cannot be recommended, even
with perfect ordinary scores. A candidate that otherwise passes gets the
decision `required_miss`. Earlier rejection reasons remain visible.

Studio, HTTP and MCP show the aggregate `confirmation.required` score.
Case text and individual answers stay out of these responses. If no candidate
reaches confirmation there is no score. Omitting `required_cases` keeps the
original approval format. The CPU demo includes two synthetic checks for
`stock-sft`. Use separate, unseen examples for a release decision.

## Test a local recommendation

After a trial passes confirmation, choose **Review final test**. Review the
source, number of cases, checkpoint, time limit and original targets. **Cancel**
keeps the test available. **Run final test** uses it once. No test runs during
training, preview or page load.

The worker scores the original model and the recommended checkpoint on the
same reserved cases. Studio shows correct answers, p50 and p95 per case, how
many mistakes the checkpoint fixed, how many earlier successes it lost and
how many cases both models missed. A single lost success blocks an improved
verdict. A gain also has to meet the accuracy and p95 limits reviewed for this
run. Timing excludes loading the models. A good result never changes serving.

The local worker supports SFT, DPO, learned-reward GRPO and both replay
methods. Scoring uses the trial's template, order handling and recorded tool
results. No tool is called on a live system. Reward-only runs lack a retained
reference reward head. SageMaker outputs remain on AWS. Neither offers this
local comparison.

**One use per source.** The workspace records use when it accepts the request,
including if the worker subsequently fails, stops or times out. It also checks
for the identical test file from an earlier local test. Workflow comparisons and
Auto improve share the reservation for a given environment. A later run can
show scores from a previous test, labeled separately. Use fresh independent
groups for another test. This check cannot detect copies outside this workspace,
all reformatted duplicates or tests run in other systems.

The worker checks the approved source, base weights, merged checkpoint and
receipt. Reports contain aggregate scores and digests. The workspace stores the
approval and report in its local database. A paid host may still incur compute
cost. This action provisions no resources and sends no data to model providers.

### HTTP

Use the same authenticated shell as the [API example below](#mcp-and-http).
Set `id` to a recommended improvement run. Preview first.

```bash
test_url="$url/$id/final-test"
review=$(curl -fsS -H "$auth" --json '{}' "$test_url/preview")
echo "$review" | jq
```

Only after reviewing that exact test, start it once.

```bash
approval=$(echo "$review" | jq -e -c '{approved_test_id:.test_id}')
curl -fsS -H "$auth" --json "$approval" "$test_url"
```

Check progress or recover a lost reply with a read.

```bash
curl -fsS -H "$auth" "$test_url" | jq
```

`test` contains this run's report or is null. If `test_used` is true, another
comparison has the source. Any `previous_test` belongs to that earlier run.
Repeat submissions of the exact approved test return its existing state.

## Try the checkpoint

After an improved local final test, **Try checkpoint** runs one batch of new
inputs on the operator host. It loads the merged checkpoint once, answers in
input order, then exits. No endpoint, traffic switch, cloud provisioning or
external model request is involved. An existing paid host still costs money.

1. Enter one new prompt or select **One per line** for up to eight. Use the
   same kind of data as the training run. Use only approved inputs and leave
   out contact details, credentials and control tokens.
2. For a workflow, enter one task and use **Add recorded result** for each
   expected step. Include the tool name, description, arguments and recorded
   result. Keep text results as text. Select **Result is JSON** for structured
   results. The model must request each recorded action with matching arguments
   in order. The worker never calls a live system.
3. Select **Review prediction**. Confirm the checkpoint, inputs and limits
   before **Run prediction**. A review expires in five minutes. After a failure
   or lost response, review again only if you want a new attempt.

The worker uses the same tokenization, decoding and order handling as the
test. It rejects known training, development, test and required inputs.
The check uses normalized text and canonical order fields, and cannot detect
all paraphrases. The answers are ungraded. The per-input time includes
tokenization and any replay steps. The total includes model loading and
verification. Token counts cover all generation steps, including replayed
context and stop tokens.

Studio and the operator do not journal these prompts or answers. A connected
client can retain its own history. Use a trusted client and operator host.
The feature is for local SFT, DPO, GRPO and recorded SFT or GRPO policies.
Reward heads, AWS runs, previous tests for other checkpoints, failed tests and
checkpoints without an improved verdict remain ineligible.

### Make a prediction over HTTP

Use the same authorized shell as the final test. For the synthetic
`stock-sft` demo, set `id` to the improvement run that passed its final test.

```bash
predict="$url/$id/predict"
batch='{"evidence_kind":"synthetic","examples":[{"prompt":"lot-999 low"},{"prompt":"lot-999 full"}]}'
review=$(curl -fsS -H "$auth" --json "$batch" "$predict/preview")
echo "$review" | jq
```

After checking that exact preview, send the original examples and approval
to the same operator process with the same identity. For sensitive inputs
use a private client without shell history.

```bash
payload=$(jq -ec --argjson batch "$batch" '$batch + {
  approved:true, approved_prediction_id:.prediction_id, review_id:.plan.review_id
}' <<<"$review")
curl -fsS -H "$auth" --json "$payload" "$predict" | jq
```

Each prediction has a status. Only `answered` includes usable output.
`incomplete` means generation stopped without finishing all required steps,
`unrecorded_action` means a tool or arguments differed from the trace, and
`invalid_output` means the answer could not be interpreted or was withheld.
An invalid request or worker failure returns no partial batch.

## Register your model

Set `FARADAY_IMPROVEMENT_PROFILES` to an operator-owned JSON file outside any writable
upload area. Without it the feature is off. The file contains a list of profiles.
The draft's tenant, project, method and model choice must match exactly. Use
`faraday_compute.model_snapshot.inspect_model` to calculate the base model digest.
Supply a real absolute path to a complete local Transformers safetensors snapshot.
The following is a template. Replace the path and digest before use.

```json
[
  {
    "tenant": "demo",
    "project": "inventory-review",
    "method": "sft",
    "model_choice": "inventory-v1",
    "base_model_path": "/models/inventory-v1",
    "base_model_sha256": "<snapshot SHA-256>",
    "start": {"learning_rate": 0.0002, "lora_rank": 8, "kl_beta": 0.04},
    "step_limit": 100,
    "trial_limit": 4,
    "timeout_seconds": 900,
    "max_rank": 16,
    "batch_size": 1,
    "max_length": 1024,
    "max_completion_length": 64
  }
]
```

- `source_id` restricts a profile to a dataset or environment. It is mandatory
  for both reward training and learned GRPO.
- Reward profiles need `feedback_origin` (human or synthetic) and a review
  reference in `feedback_ref`. GRPO profiles need `reward_model_path` and
  `reward_model_sha256` for a verified reward manifest from that dataset's
  exact training pairs. Never mark synthetic feedback as human.
- Both GRPO methods use one prompt group per optimizer step. Leave `batch_size`
  at 1 and set `num_generations` from 2 to 16. Workflow RL needs at least two
  training steps. For large models, budget for the reference policy, reward
  head, activation memory and merged checkpoints.
- The default worker uses CPU or available CUDA on the operator host. It creates no cloud
  resources. An already running paid host can still accrue charges. Choose a host
  with sufficient RAM, VRAM and disk for the base and concurrent on-disk artifacts.
  Use `FARADAY_IMPROVEMENT_PYTHON` for a separate local training interpreter.
  Install training dependencies and isolate the host at the OS/network layer.
  Offline library flags and a limited child environment are not a network boundary.

## Start with reviewed data

After saving an evaluation set in Studio, choose **Create training draft** to
carry the same data version into training. You can also open **Training → New
draft** and select the learning method and reviewed data. Models marked **Local trials** match this project's data and
method. Select one to see the worker's limits. A new draft starts with up to
100 steps, capped at the selected worker's limit. Use **Advanced settings** to
change the step count. Saving creates a draft, with no compute reservation.

Open **Training → Drafts** and resume the draft. In **Auto improve**, review
the trials before starting them. Managed training has its own setup and run
history. If no local worker is configured, you can still save your choices.

The authenticated read-only endpoint
`GET /v1/improvements/draft-options?source_kind=datasets&source_id=<id>&method=sft`
returns split sizes and compatible local models. It omits file paths,
duplicate model mappings and AWS presets. Training still validates the exact
draft and current profile. For a complete tool sequence, see
[the MCP example](workspace-mcp.md#go-from-saved-data-to-a-training-draft).

## MCP and HTTP

Call `improvement_drafts` on the chosen compute target, then `preview_improvement`
with a draft ID, digest and trial limits. Show the exact preview. After approval,
pass its `review_id`, `approved_run_id` (the plan's `run_id`) and `approved: true`
to `start_improvement`. Use `improvement_status` with that run ID. Keep the
target fixed. The normal [MCP start switch](workspace-mcp.md) must be enabled.
For a draft with `aws_preset`, use those request fields exactly. Show the region,
instance, runtime and hold before approval. Send the exact integer `approved_hold_cents`
from `plan.aws.hold_cents` with the start. MCP also checks its own per-action limit.
A local start has no provider reservation.

The authenticated operator API uses the same contracts. This example stops for
review before launching. It uses `jq` and the first eligible local draft.

```bash
url=http://127.0.0.1:8080/v1/improvements
auth="Authorization: Bearer $FARADAY_API_TOKEN"
request=$(curl -fsS -H "$auth" "$url" | jq -ce '[.items[] | select(.aws_preset == null)][0] | {draft_id,draft_digest,trials:3,patience:2,min_accuracy_pct:80,max_p95_ms:500}')
preview=$(curl -fsS -H "$auth" --json "$request" "$url/preview")
echo "$preview" | jq
```

After reviewing the plan, run the following in the same shell.

```bash
id=$(echo "$preview" | jq -er '.run_id')
body=$(jq -n --argjson request "$request" --arg id "$id" '{request:$request,approved_run_id:$id}')
curl -fsS -H "$auth" --json "$body" "$url"
curl -fsS -H "$auth" "$url/$id"
```

Identical submissions return the existing run. A changed draft, operator profile
or limits require a new preview. Local workers run one at a time per workspace. A timeout or
interrupted run fails closed. Review the failure, then use a revised draft or
limits for another attempt.

Results live under `$FARADAY_DATA_DIR/<tenant>/improvements/<run_id>/`. The
recommended local `trial-<number>/` contains the adapter, merged snapshot and verified
training receipt. The receipt remains in `requires_evaluation`. Rejected trial
folders are removed. Run summaries expose scores, hashes and the bounded synthetic
regression evidence described above. Treat
retained weights and local records as private workspace data under the operator's
retention policy.
