# From a file to a measured model

In **Studio → Training → Upload and train**, choose **Try feedback pairs** for
60 synthetic support tickets. The example uses three teams and needs no company
data. Review the rows, confirm the approval and select **Save dataset and review
cost**. Stop here to explore the quote without starting a paid job.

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

The API accepts the reviewed projection at `POST /v1/data/reviewed-uploads`.
Each row has a positive `row` number, a `group` (64 lowercase hexadecimal
characters), `prompt`, `answer` and optionally `rejected`. Provide a different
rejected response for every row or omit that field throughout. Supply `name`,
`project`, `evidence_kind`, `approved_by`, `rights_ref`, `principals`,
`approved_for_training_and_evaluation: true` and `rows`. See
[company data](company-data.md) for approval boundaries.

## Choose a method and review the quote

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
X-Faraday-Batch-Window-Ms: 8
```

The operator can combine up to eight compatible requests for the same caller,
application, endpoint, window and token cap in one worker call. Each request
keeps its own system instructions, conversation history and response. Send the
full history on follow-up turns. Native tool calls use the ordinary queue.
The model, application and budget concurrency limits can lower the group size.
The window is optional (0–25 ms). A full group can dispatch immediately.
If the GPU is busy,
adjacent compatible requests can batch together when capacity returns. Each
still uses one queue slot and keeps its original deadline, permission check,
allowance and receipt. The [queue limits](inference-access.md) still apply.
Unmatched requests use the ordinary queue. Check
`GET /v1/inference/requests/{id}` before retrying an interrupted request.
Batching uses existing capacity and does not launch additional GPUs.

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
