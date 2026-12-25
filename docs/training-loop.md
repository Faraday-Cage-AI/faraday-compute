# From a file to a measured model

In **Studio → Training → Upload and train**, choose **Try feedback pairs** for
60 synthetic support tickets. The example uses three teams and needs no company
data. Review the rows, confirm the approval and select **Save and check evals**.
Review the grader and the cost quote before starting a paid job.

Without AWS, open **Evaluations → Upload and train → Try a messy sample**.
Look at the exclusions, approve the synthetic rows and choose **Check sample evals**.
The workspace removes the temporary files after the check.

## Use your own examples

Upload CSV, TSV, JSON or JSONL (up to 1 MiB). Map a prompt, the approved answer
and an ID linking related rows. Keep follow-ups on the same case together. For
independent cases use a unique ID for each one. Add a rejected response for
preference training.

```csv
id,prompt,chosen,rejected
1,Who handles a broken login link?,access,data
2,Where should a duplicate charge go?,billing,access
3,Who can fix a truncated import?,data,billing
```

Studio checks the file in your browser. Inspect the excluded rows for missing
values, conflicting answers, duplicates and sensitive content. Automated checks
can miss sensitive data. Review what remains before approving it. Only mapped
examples, hashed group IDs and review metadata are sent. The server validates
them again. A dataset needs at least three independent groups, at most 1,000
examples and a nonempty training, development and test split.

Use **Why rows were excluded** to filter by issue, fix a missing answer or
restore one exclusion. You can undo edits in reverse order. Editing, masking
contacts or changing columns clears the data approval. None of these actions
edits the original file.

If both training paths are available, Studio counts usable pairs before
suggesting a method. It defaults to approved answers when that preserves
three independent groups and the pairs either lack three groups or cover
less than half of the usable answers. Change **Rejected answer** to override
the suggestion. Check the row counts again after changing the mapping.

The API accepts the reviewed projection at `POST /v1/data/reviewed-uploads`.
Each row has a positive `row` number, a `group` (64 lowercase hexadecimal
characters), `prompt`, `answer` and optionally `rejected`. Provide a different
rejected response for every row or omit that field throughout. Supply `name`,
`project`, `evidence_kind`, `approved_by`, `rights_ref`, `principals`,
`approved_for_training_and_evaluation: true` and `rows`. See
[company data](company-data.md) for approval boundaries.

## Check the grader

Studio checks the saved dataset automatically before quoting training, including
after you approve training variants. Retry a failed check on the same dataset.
For an existing dataset, open **Data → Datasets**, select it and click **Check evals**.

If Studio offers **Train and compare**, [try a small CPU model](cpu-trials.md)
on the development split before committing to managed training.

Use the operator API to run the same check. Send an empty POST with your usual
authorization header to `/v1/data/datasets/{dataset_id}/eval-check`.

* The server verifies the saved files, permissions and original group assignments.
  It accepts one independently approved source and up to 1,000 examples. Use the
  trace workflow for linked inbox data.
* On every development case the grader must accept the expected answer and
  reject a different one. It uses a different training answer where possible.
  The [Harbor worker](harbor.md) also replays up to three development reference
  cases when enabled. If configured Harbor fails, the check fails.
* `controls.constant_hits / controls.checked` is the score for always guessing
  the most frequent training answer. Ties use lexical order. A high score can
  indicate missing edge cases. This measures the difficulty of the split.
  No model runs and the final test set stays unscored.
* The result includes row and group counts, the metric, engine, control totals
  and `dev_sha256`. Studio verifies that digest when creating a separate package
  for a paid comparison. The check itself retains no extra package and places
  no budget hold. The operator permits one check at a time and two requests
  can wait for up to six seconds. Retry a busy response later.

For temporary practice, send the reviewed projection to
`POST /v1/data/reviewed-uploads/practice` with project `practice` and evidence
kind `synthetic`. Its dataset ID is temporary and cannot be used to train.
Use the normal reviewed upload endpoint for approved company data.

## Build an environment and preview a benchmark together

Turn on **Build a reusable evaluation environment** during upload or on a saved
dataset. This permits a second retained copy of the approved tasks. Choose an
endpoint now or later. **Save and build evals** verifies the grader, preserves
the split, and prepares the selected benchmark. **Review benchmark** shows
destinations and maximum holds. Submitting a benchmark and starting training
are independent decisions.

For an existing dataset, open **Compare models and costs**, choose the model
or pair and select **Preview cost**. The maximum hold covers all selected
calls, including models sharing one budget. A missing budget leaves the total
unknown. The worker and budget checks do not contact the provider. For AWS
endpoints, **Check AWS access** verifies the role, model access and network
route without sending tasks or invoking a model. A passing check still needs
a live test. **Save for review** pins this development split and creates a
separate copy. Review the
updated plan before allowing any calls.

The API equivalent of **Preview cost** is
`POST /v1/data/datasets/{dataset_id}/benchmark-preview`. Send the same
`benchmark` object shown below, optionally with `expected_dev_sha256`, and
omit `approve_retained_copy`. Read `estimate.maximum_hold_usd` and
`estimate.issues`. This route only handles direct answers on development
tasks and cannot issue a launch approval. Use the returned `dev_sha256`
as `expected_dev_sha256` when you approve saving a copy.

For **Save and build evals**, the API uses one request. Omit `benchmark` to
save only the verified environment. If you ran a previous grader check, pass
its `dev_sha256` as `expected_dev_sha256` to reject a changed split. The
environment is content-addressed and may already be saved even if the endpoint
preflight fails. Repeating setup does not run a model.

To check a replacement during upload, select **Current model** and **Compare
against**. Set **Time per task (ms)** to your workflow's target. Review both
destinations and the budget for up to five shared development tasks. After
the run, open [cost per correct, on-time result](paired-workflow-comparisons.md#cost-per-correct-on-time-result)
to see which tasks changed and what each successful result cost. Use the
environment's full comparison form for larger samples, repeats or warm-up.
Prompt improvement remains a separate single-model experiment.

```python
response = client.post(
    f"/v1/data/datasets/{dataset_id}/benchmark-plan",
    json={
        "approve_retained_copy": True,
        "benchmark": {
            "protocol": "direct_answer",
            "split": "dev",
            "models": [endpoint],
            "max_cases": 5,
            "max_requests": 15,
            "prompt_search": True,
        },
    },
)
response.raise_for_status()
environment, plan = response.json()["environment_id"], response.json()["plan"]
```

With **Try to improve the prompt**, one approval covers the original and up
to two instruction prefixes. When every training example uses a single
lowercase or uppercase word and there are at least three examples, the
prefixes specify that format. A single endpoint sees the same development
inputs each round. No example answers go into the prefix. The search stops
early on a perfect round. An alternative must pass every previously passing
task and at least one more. Ties retain the previous choice. The selected
prompt must also beat the best possible score for repeating one answer on
these development cases. This is a diagnostic using answer frequencies on the
selected slice. It is separate from the earlier training-only constant guess.
If no prompt qualifies, the report recommends none. The report's
`prompt_search` contains the rounds and the suggested prefix to copy. The
comparison metrics cover the original prompt. Request accounting includes all
attempts. A stopped or incomplete run recommends nothing.

This is development feedback. It does not tune weights, deploy a prompt,
run final tests or establish that a change generalizes. Repeats, warm-ups,
recorded tools and final-test policies are excluded from prompt search.

## Clean a spreadsheet and review synthetic examples

Select **Data → Upload and train → Try multiple fields**. Each sample has an item,
a score and a minimum. The label is **pass** when the score meets the minimum
and **review** otherwise. Select **Show JSON** to see what the model receives.
Use **Edit** to correct a field or **Exclude** to leave a row out.

For your own export, select the primary input and use **Additional input
fields** for the other columns the model can see at decision time. Exclude
columns that reveal the outcome. The combined prompt is a JSON object of
strings, including its column names. Use the same format at inference. When
an extra field duplicates every answer across multiple labels, select
**Remove copied answers** and check the rows again. Review other columns
for subtler ways the outcome could leak.

- **Mask contact details** replaces common email addresses and supported
  phone numbers with a country prefix in inputs only. Check the results for
  missed identifiers and for different cases that now look identical.
- Fix missing or incorrect values in the browser. Fields flagged as sensitive
  open blank. Every change reruns the checks and clears the prior approval.
  Supply an independently verified answer for any missing label.
- After saving a supervised upload, preview any of the following recipes.
  Only select changes you can verify. Approving creates a new dataset and
  refreshes the quote. Starting a job is a separate action.

| Recipe | How to review |
| --- | --- |
| Input format (`format-v1`) | Check the same values in a different layout. The answer stays the same. |
| Reference numbers (`reference-v1`) | Confirm the ID has no bearing on the answer. Use `Order #123`, `Order No. 123` or `Order ID 123` for order IDs. Bare `Order 123` can mean a quantity. |
| Stock after reservations (`reservation-v1`) | For [raw shipment worksheets](lora-quality-protocol.md#try-the-same-order-format-in-studio), check that the proposed reservation flips the outcome under the printed QA and inventory rule. |
| Decision boundaries (`boundary-v1`) | Check a proposed integer comparison and each changed decision against your actual policy. |

Stock after reservations uses only training rows with the exact release instruction,
a matching answer, grade A or B and enough physical stock. It sets Reserved to
leave exactly enough units or one too few. It skips existing decisions, even
with fields reordered, and quantities found in development or test worksheets.

The decision boundary recipe needs two short labels, at least three independent training
groups per label and a consistent set of fields. It proposes a rule only
when one comparison fits every training example, including ties and cases on
both sides. An apparent match can be coincidental. If there is no clear rule,
use original examples or try another recipe.

Generation runs inside the workspace without an external model. Only training
rows supply examples and labels. Development and test inputs are checked for
collisions and both evaluation files stay byte-for-byte unchanged. Each
approved addition keeps its source group, parent row and recipe in
`lineage.jsonl`. Original plus generated examples share the 1,000-row limit.
Preference pairs and already augmented datasets cannot be extended this way.

### Use the API

With the operator client and the original supervised upload's dataset ID,
request a preview. Review the returned `variants` and `max_additions` before
selecting IDs. Send only explicit selections from that dataset and recipe.
For customer compute set the reviewed `X-Faraday-Profile-SHA256` header on
the client for both requests. A cluster's company upload policy and verified
destination must still permit use of that source when saving.

```python
base = f"/v1/data/datasets/{dataset_id}/training-variants"
recipe = {"recipe": "boundary-v1"}
response = client.post(base + "/preview", json=recipe)
response.raise_for_status()
preview = response.json()
```

After review, provide the selected IDs and the reviewer's identifier.

```python
response = client.post(
    base,
    json={
        **recipe,
        "selected": reviewed_ids,
        "approved_by": reviewer,
        "approved_for_training": True,
    },
)
response.raise_for_status()
new_dataset_id = response.json()["dataset"]["id"]
```

Use `new_dataset_id` for the next training estimate. The server regenerates
each selection and refuses stale or altered IDs.

## Add follow-ups to free-text replies

Use **Add follow-ups** on an original reviewed SFT upload. For example, if a
customer asks about a replacement, choose **Decision needed today**. A reviewer
can explain what shipping has confirmed and offer to check the date. A firm
delivery promise would require evidence. Skip the case if the follow-up makes
no sense for that request.

Studio offers this action for free-text replies on eligible SageMaker,
Kubernetes and evaluation-only workspaces. The check uses training targets
only. To avoid treating short labels as replies, each target must contain text
with at least three space-separated words and more than half the targets must
be distinct. Structured answers are excluded. This conservative check can
hide the action for terse replies or heavily reused templates.

Studio selects up to 20 eligible training rows in order. **Mix of situations**
rotates through urgency, written replies, missing references, a delegate and
a failed attempt. **Write a follow-up** applies one message to each selected
row. Keep that message free of answers, identifiers and private details.
The preview appends the message to the original request and its included facts.
It leaves the answer blank. Only an explicit draft request uses a model.

After you review the replies, **Save training version** writes a new dataset.
Each new row shares its source group. Both evaluation files keep their original
contents. The 1,000-row total still applies. You can compare models on the
same held-out requests, but this does not measure how well a model handles
the new situations. For that, set aside independent examples of those situations
before training and have reviewers compare the responses blind.

### Preview and save with the API

Use the reviewed dataset's actual `evidence_kind`. On customer compute, pin
the reviewed profile with `X-Faraday-Profile-SHA256` on both requests.

```python
base = f"/v1/data/datasets/{dataset_id}/follow-ups"
options = {"situation": "deadline", "limit": 5, "evidence_kind": "synthetic"}
response = client.post(base + "/preview", json=options)
response.raise_for_status()
preview = response.json()
for case in preview["cases"]:
    print(case["id"], case["prompt"])
```

After approval, supply `reviewed_replies` as a list of objects with `id`,
`answer` and a `model_assisted` boolean. Omit skipped cases. Submit only when
at least one reply is ready. The server checks the original source, the
preview digest and the selected cases before it saves.

```python
response = client.post(
    base,
    json={
        **options,
        "preview_digest": preview["preview_digest"],
        "approved_by": reviewer,
        "approved_for_training": True,
        "replies": reviewed_replies,
    },
)
response.raise_for_status()
new_dataset_id = response.json()["dataset"]["id"]
```

## Choose a method and review the quote

LoRA is how the worker adapts weights. The method determines what it learns
from. Studio defaults to **Auto** and shows the selected method before launch.
To request the same no-spend preview from a workspace advertising `auto_recipe`,
post `{"name":"orders","dataset":"<dataset_id>","method":"auto"}` to
`/v1/managed-runs/prepare`. The server verifies the saved training files and
returns `recommendation` and a concrete `request`. Review the resolved model,
limits and costs before submitting that request.

To train a reward model from human rankings, confirm that a person reviewed every
pair and supply `feedback_origin` of `human` and a `feedback_ref` in the API.
Studio uses the approval reference. A rejected column alone does not establish
human review. Synthetic feedback stays synthetic. An operator can pick a
specific supported method instead of Auto.

| What you have | Start with |
| --- | --- |
| Good examples | Supervised LoRA (SFT) |
| Preferred and rejected answers | DPO for direct preference training |
| Pairs to train a reusable scorer | Reward model, then **Continue RLHF with GRPO** from its completed run |
| Reviewed tasks with recorded tools | Build a workflow environment from Trace inbox and train on the recorded steps |

Use **Build environment** to turn a single approved dataset into a separate
retained task package for Harbor. It preserves the split, includes the chosen
answers and omits the rejected alternatives. A file of questions and answers
produces tasks without tools. For tool use, start with traces containing the
recorded calls and results.

`GET /v1/managed-runs/catalog` lists available models and restrictions. Some
workspaces allow only SFT on company data. Each training step has a separate
quote at `POST /v1/managed-runs/prepare` and an explicit submission at
`POST /v1/managed-runs`. The quote does not reserve capacity. See the
[AWS examples](managed-aws.md) for submission, status and shutdown.

## Choose when the GPU stops

Use **After evaluation** to save the model and stop the GPU, try up to four
requests, or keep the model available until idle. You can serve a passing
model later. The training and evaluation charges still apply. The AWS
workspace enforces an idle limit of at most five minutes, including restarts.
Check the run for completed cleanup before assuming billing has stopped.

## Compare models on the same inputs

Select **Compare models** from the dataset or training view. Both this action
and **Build environment** save a copy. Pick enabled endpoints, review the
destination and cost, then submit. Start on development data. Keep test data
for a final comparison. Direct answers send the input alone and check the
output against the approved answer using the saved metric. Use the recorded
tool protocols for tasks with tools. The report compares success rate, latency
and cost per success. Include training, idle time and failed starts separately
when deciding whether to keep a GPU warm.

This example uses an authenticated HTTP client and two registered endpoint
names. It saves the task package and previews the comparison without calling a model.

```python
def preview(client, dataset_id, candidate, baseline):
    response = client.post(
        "/v1/environments/from-dataset",
        json={
            "dataset": dataset_id,
            "approve_retained_copy": True,
        },
    )
    response.raise_for_status()
    environment = response.json()["id"]
    spec = dict(
        models=[candidate, baseline],
        protocol="direct_answer",
        split="dev",
        max_cases=3,
        max_requests=6,
    )
    plan = client.post(f"/v1/environments/{environment}/benchmark-plan", json=spec)
    plan.raise_for_status()
    return environment, spec, plan.json()
```

After review, post the spec with `approved_plan` set to the returned
`approval_digest` to `/v1/environments/{id}/runs`, with a new UUID as
`Idempotency-Key`. Follow [frontier comparisons](frontier-task-benchmarks.md)
for provider permissions and per-run keys. Approval to train alone does not
authorize sharing inputs with a provider.

## Reuse a warm session and collect corrections

For a passing model, check `GET /v1/managed-runs/{id}/serve?prefer_warm=true`.
Use an eligible running session or review the new start offer. The existing
idle and hard stop limits still apply. For nonstreaming `POST /v1/chat/completions`
with a text conversation, a direct managed model ID and explicit `max_tokens`,
send a separate UUID and these two headers on each concurrent request.

```http
X-Faraday-Queue-Seconds: 15
X-Faraday-Batch-Window-Ms: auto
```

The operator can combine up to 32 compatible requests for the same caller,
application, endpoint, window and token cap in one worker call. Each request
keeps its own system instructions, conversation history and response. Send the
full history on follow-up turns. Native tool calls use the ordinary queue.
The model, application and budget concurrency limits can lower the group size.
Choose a fixed window of 0–25 ms or use `auto`. Omitting the header disables
grouping. In auto mode the first arrival after a gap over 24 ms waits up to
2 ms. An arrival within 24 ms of another compatible arrival may open a group
for up to 24 ms. The leader sets the deadline. Additional arrivals cannot extend
it. A full group can dispatch immediately. This is a bounded heuristic, with
one recent arrival time per key and at most 128 keys per process. It uses no
prompt content. Neither grouping mode changes the selected model.
If the GPU is busy,
adjacent compatible requests can batch together when capacity returns. Each
still uses one queue slot and keeps its original deadline, permission check,
allowance and receipt. The [queue limits](inference-access.md) still apply.
Unmatched requests use the ordinary queue. Check
`GET /v1/inference/requests/{id}` before retrying an interrupted request.
Batching uses existing capacity and does not launch additional GPUs.

For full-attention Qwen3 and Llama text models, a packed invocation with very
different prompt lengths can run in two groups on the same worker. This avoids
padding every short prompt to the longest document. The split must save at
least a quarter of the padded input positions, at least 1,024 positions, and
at least 16 positions per requested output token. A batch with an active
shared-prefix plan, a custom history processor or an unsupported mask keeps
its original layout. The original padded token limit applies before splitting.

Both groups share one deadline and one request allowance. The worker returns
the results in caller order only after both groups succeed. A failure never
triggers an automatic retry. Check held-out answers as well as timing on your
model because a change in batch shape can change floating-point results.

For a queue of independent orders, issue several requests concurrently. Wait
for each order's own result before sending its next turn. Compare the number
of correct orders per minute and p95 latency at the same input and output
limits. A larger group can finish the queue faster while taking longer to
return each answer.

### Measure serving cost at real traffic levels

After cleanup, open **Inference cost** or read `inference_cost.delivery` from
`GET /v1/managed-runs/{id}`. The estimate per 1,000 completed requests is
`hourly GPU rate × session seconds × 1000 / (3600 × completed requests)`.
Startup, evaluations, idle time and failed attempts consume time. Only completed
inference receipts count as deliveries, including one per batch item. The
estimate is absent while requests are pending and null if none completed.
It excludes training, storage, network and other services.

For a model comparison, replay the same unseen tasks at their original arrival
times, including quiet periods. Check task accuracy and end-to-end p95 latency
first. Then divide the total cost across all sessions, including fallback calls,
retries and the training share for that period, by the number of correct tasks
that met the deadline. A task may take several requests. A completed response
can still be incorrect. Compare against the cheapest approved alternative that
meets the same quality and latency requirements.

For a trace-based environment, review and approve new captures in **Trace inbox**.
Select **Check for new feedback** in the environment or call
`GET /v1/traces/environments/{id}/updates`. This previews a new version with
compatible, newly approved examples. Duplicate or ambiguous prompts are skipped.
The existing version stays intact. Review the plan before building it and
retraining. Metadata-only captures contain no training answers.
