# Compare with a baseline

Open **Evaluations → Datasets**. Search by dataset name, project or version ID,
then select **View results**. You can also open **Data → select a dataset →
Model results**. Opening a version checks its files and permissions. It makes
no model requests. Choose a model name to open the original report or a missed count to
inspect its failed tasks. A renamed or disconnected endpoint still shows the
model and revision in the original approval. The history includes comparisons
made from that dataset's evaluation package. A separate upload with the same
name has its own history.

If a version has no saved comparisons, an operator can select **Check evals**
to check the grader. **Compare models** saves a separate copy of the approved
tasks and opens model selection. Review the request budget before starting.

`GET /v1/environments/datasets/{dataset_id}/benchmarks?offset=0&limit=10`
returns newest reports first. Follow `next_offset` until null. Only compare
matching, non-null `comparison_group` values. These bind the dataset version,
partition, task IDs, trials, grading runtime and evaluation settings. Each
model keeps its own row. A missing rate, percentile or recorded cost is
unknown. Recorded charges include warm-ups when present and exclude shared
infrastructure. Prompt searches show the original prompt only. Opening the
history makes no model calls.

For runs with warm-ups, choose **Request costs → After warm-up** to rank
models by the charges for scored requests alone. Both the original total
and its cost per correct answer stay visible.
**Include warm-ups** restores the original prices. Both views use the same
passing trials and include retries in the phase that incurred them. Switching
views leaves tokens, accuracy and latency unchanged. This measures request
charges only. It does not isolate GPU startup time or idle capacity.

## Compare prompts without reference answers

Use **Reviews → Replies → Compare prompts** for tasks where a person should
decide which response is useful. For example, a customer asking to change
a delivery date might be happy with several different replies.

1. Use a workspace that permits uploads. Choose **Use sample** for six
   fictional requests, or paste up to 25 distinct prompts, one per line.
   You can also import [the sample CSV](../examples/datasets/requests-to-draft.csv)
   or your own CSV, TSV, JSON, JSONL or text file. One column named `prompt`,
   `question` or `input` is enough. Use one prompt per line in plain text.
   Studio extracts the prompts locally. A failed import keeps your draft.
   Check the text and remove private details. **Use sample** selects synthetic
   data. Replacing or editing the sample, or typing your own instructions,
   switches the default back to company data and clears the sample endpoints.
   An explicit data selection takes precedence.
2. Choose the data origin. For a temporary comparison, select
   [**Compare in this tab**](#compare-in-this-tab). For a saved review,
   continue here with two funded endpoints that have the same evaluation
   permissions. **Check budget** sends the prompts to the workspace for
   validation and checks their combined hold, including shared budgets.
   Neither provider receives a request at this step.
3. Check the model revisions, destinations, retention periods and allowance.
   Each model receives the same single user message and output token limit.
   Both keep their own sampling and provider settings. Only approve if you
   have permission to send and retain the prompts and responses.
4. Keep the tab open while requests run. **Stop after this request** finishes
   the current request. Changing views or losing the connection can leave
   a partial run. To continue, the original operator can select **Resume**.
   Reimport the same prompts in order, including context and reply instructions.
   Check the remaining hold and approve only those requests. If one model
   already answered a prompt, only the second receives it. If a request is
   unconfirmed, refresh and check usage. Studio never retries that request.
5. Choose **Review pairs** to reopen a run. Reviewers can prefer either
   reply, accept both or reject both. Only completed pairs with two eligible
   captures enter the acceptance and latency figures. Cost per accepted
   reply includes the other reviewed attempts for that model. It stays blank
   if charges are missing or there are no acceptances. Unpaired requests can
   still cost money. The results describe human judgments on these prompts.
   They do not enter automatic scores, release decisions or training.

If fewer than two endpoints are available, expand **Why endpoints are
unavailable** to see the first check each endpoint failed. Fixing one issue
can expose another. The budget preview checks both endpoints together.
If you already have two replies per request, choose **Review replies from
a file** to [review them locally](company-data.md#review-two-replies-from-a-file).
Closing the file brings back your prompt draft. File choices are separate
from model comparisons and have no measured costs or timings.

When setting up a dedicated endpoint for saved reviews, turn on **Capture request metadata**
and **Also keep prompts and replies for evaluation**. This applies to every
request on the endpoint. Set the same project, approver and evaluation
permission reference on both endpoints. Specify the redaction check and
retention for each. The existing endpoint setup still requires host approval.
The workspace stores prompt fingerprints and request IDs in the journal.
The original text stays in the consented traces. Withdrawing or redacting
either source removes the linked decisions. Expired pairs are unavailable.

### Compare in this tab

Use this option to try two models without saving a review. It appears when
two funded, direct endpoints have trace capture turned off. A metadata-only
trace policy also excludes an endpoint. Studio leaves endpoint policies alone.

1. Enter your prompts, choose **Compare in this tab**, then select two models.
   **Check trial budget** validates the text and shared limits in the workspace.
   It sends nothing to the providers.
2. Check the destination, revision, policy, output limit and total hold.
   A hold is the amount reserved across requests. Each request still needs
   available funds when it starts. An official OpenAI or Anthropic endpoint
   without a workspace key can use your key over a secure connection.
   Only the requests to that provider carry its key.
3. Approve only if both destinations can receive this data. Keep the tab open.
   Choose A, B, both or neither for each complete pair. Identical answers get
   the same vote. Results reveal the model names after the last vote.
4. Compare accepted counts and p50/p95 latency on the same complete pairs.
   The estimated token cost uses all returned requests, even if their replies
   were filtered or cut short. Missing prices or usage leave the estimate
   unknown. A provider can bill separately. Check request history after
   interruptions before starting another trial.

Studio keeps ordinary usage and budget records. It does not save the trial
prompts, replies, keys or votes. Returning to the draft discards the replies
and votes. Trials cannot be resumed or used for training. Provider retention
policies still apply.

#### API for a temporary comparison

Send the [same preview body](#prompt-comparison-api) to
`POST /v1/data/reply-trials/preview` with no provider keys. Use a new run
UUID for each trial and keep the operator and compute profile fixed.
After approval, call `POST /v1/data/reply-trials/requests` once per position.
Send `run_id`, `models`, `evidence_kind`, the returned `prompt_digests` and
`approval_digest`, plus `position`, the matching `prompt`,
`approve_one_request: true` and the selected endpoint's `personal_provider`.
Positions 0 and 1 send prompt 0 to the first and second endpoint respectively.
Continue alternating for the remaining prompts.

For `openai` or `anthropic`, supply only the corresponding
`X-Faraday-OpenAI-Key` or `X-Faraday-Anthropic-Key` header. For a null
`personal_provider`, omit both. Each position uses a stable request ID.
A repeated position cannot spend twice. Stop after an ambiguous failure.
A null reply still counts toward usage. Skip the pair when voting.

### Compare saved runs on the same requests

In **Reviews → Replies**, choose **Compare runs** beside a finished comparison.
The button appears when at least two of the 100 most recent runs finished
with the same ordered requests, included context, evidence type, compute
profile, permission policy and output limit. The first run stays in view as
you page through up to four others at a time.

For example, compare a baseline against a 4B model, then use the same requests
to compare the baseline against an 8B model. Finish your blind reviews.
**Accepted** includes ties. **Preferred** counts only replies you chose over
the alternative. Each run keeps its own baseline results. Preferences can
depend on the other reply, so the table never pools votes or names an
overall winner.

**Refresh results** rechecks the underlying records and reads the latest
charges without sending any prompts. If a reply expires, is withdrawn or
becomes ineligible, the entire run loses its scores here. Open an individual
review for the remaining pairs. A dash means a measurement is missing, or
there are no accepted answers to divide the cost by.

For the API, send `POST /v1/data/prompt-comparisons/results` with
`{"run_ids": ["<first UUID>", "<second UUID>"]}`. Choose two to five distinct
IDs with the same `comparison_key` from `GET /v1/data/prompt-comparisons`.
Only `ready` rows contain scores. Other rows report `needs_review`,
`incomplete` or `unavailable`. The response omits prompt text, replies and
suggested edits. Reading results never opens a new assignment.

### Add facts to each request

Try [six synthetic requests with records](../examples/datasets/requests-with-context.csv)
or **Use sample**. Supply a single line of approved facts per row in a column
named `context`. Check the source before adding it. Exclude answers, grades
and any data you cannot share with the endpoints.

- Studio starts with the prompt alone. **Add row context** appends the facts
  from the same row. **Remove row context** undoes that step. After manual
  edits the text stands on its own. Import the file again to restore the links.
- A missing, non-text, multiline or flagged context cell disables the entire
  column. Studio explains which row to check. A repeated prompt needs distinct
  context or a manual edit before comparison.
- For separate exports, [match a second file](company-data.md#match-requests-to-a-second-file)
  before editing the prompts. Review the records and select **Use matched context**.
  Both models receive the same facts. Repeated questions must have distinct
  combined messages before you can check the budget.
- **Reply instructions** adds the same optional text to the end of every prompt.
  For example, ask for one customer-facing sentence. **Use example instructions**
  fills in a suggested format for the sample. A successful import resets these
  instructions. Check the full messages and the budget before sending.

The API still receives one user message per task. Studio joins the prompt,
any selected context and any instructions with single spaces before the preview.
Each complete message must fit the 4,000 character limit. The same approved
message goes to each endpoint. To study the effect of context alone, keep
the model settings, requests and reply instructions fixed between comparisons.

### Prompt comparison API

The operator can list the last 100 runs with `GET /v1/data/prompt-comparisons`.
Use a fresh UUID for each run. Include the current `X-Faraday-Profile-SHA256`
header on preview, start and dispatch for a connected customer compute account.
Run `faraday db migrate` before upgrading existing installations. Workspace
migration `0005_prompt_comparisons` adds these runs. Migration
`0006_reply_criteria` adds optional ratings to both kinds of reply review.
Earlier votes remain final and have no ratings.

Send the following body to `POST /v1/data/prompt-comparisons/preview` with
your endpoint names.

```json
{
  "run_id": "dbeedd47-f25f-4642-95fb-280a10bf32cd",
  "models": ["baseline", "candidate"],
  "evidence_kind": "synthetic",
  "prompts": ["How can I change my delivery date?"]
}
```

After approval, send the same body plus the returned `approval_digest`
and `approve_evaluation_capture: true` to `POST /v1/data/prompt-comparisons`.
This creates a journal without calling either model.

For each zero-based position in order, call
`POST /v1/data/prompt-comparisons/{run_id}/requests` with the same
`approval_digest`, `position`, the exact `prompt` and `approve_one_request: true`.
Positions 0 and 1 use the first prompt, positions 2 and 3 use the second,
and so on. Even positions go to the first endpoint. Require the returned
`completed` count to equal the position plus one. Stop on any error
or uncertain result. Use the same operator identity throughout dispatch.

To continue a run with `can_resume: true`, post the original preview body
including its UUID to `/v1/data/prompt-comparisons/resume-preview`. Keep the
same operator, workspace, compute profile, models, permissions and budget.
The server checks the original fingerprints and current funds. It returns
the original plan and approval digest along with `completed`,
`remaining_requests` and `remaining_hold_usd`. The original `hold_usd`
covers the full run. For example, after one of twelve calls at $0.01 each,
the remaining hold is $0.11. Holds are allowances. Actual charges can differ.

Check progress against the saved run before approving. Continue with
`position` equal to `completed` on the same request route. Do not start
another run. A changed prompt, missing first reply for an unfinished pair,
unconfirmed request or stale position blocks continuation.

Use `POST /v1/data/prompt-comparisons/{run_id}/reply-review` with the
two original model names in `models` and the optional `vote` described
below. Checking the remaining hold, opening a pair, voting and refreshing
results make no model calls.

## Review replies without a single right answer

For a support response, two different phrasings might both solve the problem.
After an upload or from an approved dataset, choose **Compare replies blind**.
Studio retains a separate evaluation copy if needed. Pick two models and
a number of development questions. **Review budget** shows the destinations,
capture settings and maximum charges held. Only after approval does each
model receive the same questions, one call per question. Reference answers,
rejected replies, training rows and final tests stay out of these calls.
Select **Review replies** before revealing the model scores.

Use two endpoints that save output for evaluation. The project, tenant,
data origin, approver, access list and rights reference must match the
dataset approval. For this review, an endpoint can restrict a dataset
approval to evaluation only. Other changes to the policy block the run.
Studio never turns on capture or changes endpoint permissions for you.

For the API, include the following fields in the benchmark plan for an
environment built from that dataset. Set the same options in MCP
`plan_benchmark` with the environment ID.

```json
{
  "models": ["baseline", "candidate"],
  "blind_review": true,
  "split": "dev",
  "protocol": "direct_answer",
  "max_cases": 5,
  "max_requests": 10
}
```

For existing runs, open **Reviews → Replies** or a saved comparison, then select **Review replies**.
Choose two models if the report contains more. An operator sees one request
and two replies. Each pair has its own random order that stays the same on
reload. Pick a reply you would use, **Both work**, or **Neither works**.
If neither works, you can suggest a replacement of up to 1,000 characters.
Leave out private details. Saving a decision is final. Return to the same
comparison and model pair to continue.

Open **Review checklist** to mark which replies meet specific requirements.
For example, two replies may both stick to the facts about a late shipment,
yet neither asks for the missing order number. Mark **Both** for facts and
**Neither** for the next step. Skip irrelevant checks or select again to
clear one. Save the overall choice with the checks. Each model's results
show how often it met each requirement out of the pairs you rated for it.
Skipped checks stay out of that count. The overall vote alone determines
acceptance, cost per accepted reply and agreement. Only you see your ratings.

For the saved benchmark path, start with a development comparison on fixed prompts using
`direct_answer` or `json_actions`. These benchmark tasks still require references.
Both models need approved output capture for evaluation. Only matched
measured trials with two pending, unredacted, unexpired final replies
qualify. For recorded workflows you see the tool results in the order both
models received them. The review omits arguments, reference answers and
tool descriptions. If a request, reply or result trips the private-data
checks, the entire pair is excluded. The review checks eligibility on every
request. It excludes
one-sided trials and keeps frozen assessments, prompt searches and final
tests out. Losing either source removes the pair from results. Withdrawing,
purging, redacting or changing a source's pending status also deletes its
linked votes and edits. Review adds no inference calls.

Results appear after the last pair. Each preferred reply counts as accepted.
**Both work** gives each model credit. **Neither works** gives neither credit.
Agreement counts matching decisions between you and each other reviewer on
the same pairs, regardless of which side each person saw. Only you see your
suggestions. A shared operator token counts as a single reviewer.

Cost per accepted reply divides the recorded charges for that model across
all reviewed trials, including losses, by the number accepted. It excludes
other trials, warm-ups and shared infrastructure. Missing charge attribution
or zero acceptances leaves this rate blank. Median and P95 use measured
trial times for those same pairs. Review leaves the reference grades,
training data and release decision unchanged.

For the API, post `{"models":["baseline","candidate"]}` to
`/v1/environments/reports/{run_id}/reply-review`. Read `pair.id` and submit
the same models with `"vote":{"id":"<pair.id>","choice":"neither","revision":"I’ll confirm the date today."}`.
Choices are `a`, `b`, `tie` and `neither`. Only `neither` accepts an optional
revision. Identical replies allow only `tie` or `neither`. Repeating a saved
vote is safe. A conflict means you should reopen the review. Invalid edits
can be corrected and resubmitted. The response contains the next pair,
a summary, or a zero count if no trials qualify.

Both reply review endpoints accept an optional `criteria` object inside
`vote`. Use the same choices for each check. The value `tie` means both
replies meet that requirement. Identical replies allow only `tie` or
`neither` on each check. Available keys are `grounding`, `relevance`,
`next_step`, `instructions` and `tone`. For example, send this vote with
the two original model names and the current pair ID.

```json
{
  "models": ["baseline", "candidate"],
  "vote": {
    "id": "fae4014f0bb34f1b83802e00426ae15e",
    "choice": "neither",
    "criteria": {"grounding": "tie", "next_step": "neither"},
    "revision": "Could you send your order number so we can look up the shipment?"
  }
}
```

On completion, `summary.models[].criteria` maps each rated check to
`{"met": 2, "rated": 3}` for that model. The field is absent if you skipped
all checks on the remaining eligible pairs. A retry must include the same
overall choice, checks and suggested revision. Removing either source
removes its ratings along with its vote.

### Check whether one exact answer is enough

For each pair you mark **Both work**, Studio compares the two replies
using the text exact-match grader. The result counts pairs where one reply
would fail if the other were the reference. For example, “Please send
your order number” and “Could you share the order number?” can both be
useful even though their wording differs.

Both review APIs return this count as `summary.exact_match_conflicts`.
Only your completed, eligible pairs count. Leading and trailing whitespace
is ignored. A checklist tie alone does not count. This check uses no
reference answers or additional model calls. It leaves the original
grades and release requirements unchanged.

### Find the reply behind a missed check

After voting on all available pairs, select **Review declined replies** on
a model to step through the replies you did not accept. Select an underlined
checklist score to see just the replies that missed that requirement. A reply
you preferred overall can still miss a check. Skipped checks stay out of
both the score and the list for that check.

Each page shows one request, its recorded tool results when available, the
selected model's reply, your overall decision and any checks or suggested
revision you saved. Select **Back to results** to refresh the comparison.
Opening or paging through these details makes no model calls and saves
nothing. Your evaluation data stays separate from training.

Both `reply-review` endpoints accept `inspect_miss` in place of `vote`.
Read `review_digest` from your completed comparison. For example, to read
the first reply that missed a facts check, post this body with your model
names and the digest returned by Studio.

```json
{
  "models": ["baseline", "candidate"],
  "inspect_miss": {
    "review_digest": "<review_digest>",
    "model": "candidate",
    "criterion": "grounding",
    "index": 0
  }
}
```

Omit `criterion` for all declined replies. Use the zero-based `index` up to
`miss.total - 1`. The response adds `miss` to the refreshed result. Its
`accepted` and `criteria` values describe your judgment of this reply.
Each request rechecks the original permissions and retention. The digest
binds the ordered pairs to your review. On HTTP 409, discard the previous
detail and reopen the review with just `models`.

Operators upgrading an existing installation should run `faraday db migrate`
for its workspaces before serving the new review route.

## Check what changed between two saved models

Under **Model results**, open **Compare task outcomes**. Pick a baseline
and a candidate, then choose **Show changes**. Both can come from one report
or from separate runs on the same tasks. Two models can each pass 36 of 37
orders and miss different orders. That comparison shows one fix, one regression
and 35 orders both got right. Swapping the selections reverses the direction.

Use **Sort each test set** to order the loaded results by accuracy, cost per
correct answer, p50 or p95 latency, charges or tokens. Each verified test set
keeps its own order. Incomplete and unknown values sort last. Load earlier
runs to include them. Sorting keeps the selected pair and makes no model calls.

The change column subtracts the baseline from the candidate. For example,
going from 75% to 80% is a gain of 5 percentage points. Latency is measured
per trial and includes waiting for any configured request limit. Check the
limits on both models before attributing a speed difference to the model.
Charges cover recorded model requests including warm-ups and
retries. Divide these charges by the number of passing measured trials to get
cost per correct answer. A dash means a measurement is missing or undefined,
including cost per correct answer when no trials passed. Budget holds, token
estimates and the cost of running the rest of the service are excluded.

Open a count to see task IDs and grader outcomes. Each measured repeat counts
once. Warm-ups are excluded. The view is descriptive and makes no deployment
decision. For training examples, investigate development misses. Keep final
test inputs and labels out of training.

Use `GET /v1/environments/datasets/{dataset_id}/benchmarks/changes` with
`run_id`, `baseline`, `candidate_run_id` and `candidate` as query parameters.
Both endpoint names come from the saved reports. The server verifies the dataset
and original approvals, matches task IDs and repeat numbers, and rejects
incomplete, incompatible or prompt-search results. All four counts are included.
Individual entries omit shared passes, task text and model output.
Each entry in `metrics` has `baseline`, `candidate` and `delta` values.
`pass_rate` uses fractions, latency uses milliseconds and USD values are
decimal strings. If either measurement is unavailable, its delta is null.

With warm-ups, saved scores and paired metrics also include `warmup_usd`,
`measured_usd` and `measured_usd_per_correct`. A phase needs charges for
all of its requests and a verified match to the saved trials. If a warm-up
charge is pending, the scored price can still be available. Missing fields
on older reports do not imply zero cost. Check both prices before choosing
a model for short runs.

### Compare several models to a baseline

With at least three complete, fixed-prompt scores in the same task set, open
**Compare task outcomes**, pick a baseline and choose **Compare all to baseline**.
Larger sets use **Compare to baseline** and show up to twelve alternatives per page.
Every row compares the same graded trials. **Inspect tasks** opens that exact
pair, even when two runs reuse an endpoint. Switch **Request costs** to see
whether warm-ups change the result.

Studio highlights an improvement on all three metrics only when more trials
pass, the recorded cost per pass falls and measured p95 falls at the same
request limit. This describes the sample. Check regressions and try a fresh
held-out set before choosing a model.

For the API, call `GET /v1/environments/datasets/{dataset_id}/benchmarks/baseline`
with `run_id` and `baseline`. Repeat `candidate_run_id` and `candidate` once per
choice in matching order. The response returns one `rows` entry per choice,
with counts and metrics in request order, from one database snapshot. It
omits individual tasks. If any candidate fails validation, the whole request
fails. No model calls or new reservations are made.

## Cover the whole split

In **Compare models**, select up to four endpoints, then select **Use every
task in this split**. Studio fills in the direct-answer request limit until
you edit it. The review step shows the maximum number of requests and budget
holds. Stay on development while iterating. Admitting even a partial held-out
test consumes the one final comparison for that environment.

The API and MCP take `max_cases: "all"`. The CLI takes `--full-split`.
The operator runs at most 20 tasks per batch, with the same task IDs for each
model, under a single approval. Each batch continues where the previous
batch ended. The shared limit of 256 requests covers tools, trials and warm-ups.
An oversized run stops at preview. Prompt search still takes a numeric limit
of at most 20 development tasks. A restart leaves the original report incomplete.

## Continue an interrupted full split

For direct answers, open the original report and choose **Review remaining
tasks**. Check the additional hold and any unconfirmed outcomes, then approve
**Resume comparison**. The original task set, model contracts, test claim and
run ID stay fixed. Each already journaled request is skipped, even if the worker
stopped before it could record the response. Unresolved cases keep that model's
score incomplete. A partially timed batch has no published throughput.

The API accepts the original settings plus `resume_run_id` on the same
`benchmark-plan` and `runs` routes. Send the new approval digest and the
original ID as the idempotency key. A duplicate, stale approval, manual stop
or changed contract cannot authorize additional calls. The request ceiling
still applies across the entire run. The reviewed time limit starts again for
the remaining work. Automatic recovery stays off.

## Paired comparisons

Per Datta's Compute build requests and FC3 acceptance criteria, compare models on
the same reviewed tasks and keep uncertain results visible. In a saved workflow
comparison, choose **Compare with baseline**. Select the baseline, inspect the
changes and download the JSON snapshot. Updating this view reads existing evidence;
it never submits a comparison, spends a request allowance or deploys a model.

The view compares:

- Pass rate: candidate minus baseline, in percentage points. Failures and recorded
  tool coverage gaps stay in the denominator.
- Recorded rollout p95: candidate minus baseline, in milliseconds. This includes
  recorded model/tool-result replay, not live tool work, queueing or Harbor verification.
- Estimated total cost per passing task: candidate minus baseline, in USD. Uses
  expected monthly volume, amortized training/data preparation, hosting/storage/
  platform costs, review/tools/network/fallback and measured request charges.

For costs, frozen evaluation-rule assumptions take precedence. Otherwise the view
uses this run's latest saved, current cost plan. An absent, incomplete or stale plan
keeps cost unknown. A corrected charge invalidates a previously reviewed run cost
plan until reviewed again. Frozen assumptions remain fixed while current charges
are rechecked. Inference explicitly included in hosting is not charged twice.
Zero passing trials never become zero cost. Warm-up is excluded from these measures;
the original report still retains its requests and charges.

## Cost per correct, on-time result

Set **Time per task (ms)** before submitting a comparison. The preview includes
this target in the approval digest. The separate request deadline still controls
when dispatch stops. In the saved report, change **Current model** or the time
limit and choose **Recalculate**. Studio labels a different limit as exploratory.
For older reports, the initial exploratory limit is 2,000 ms.

Each measured task and repetition counts once. Passing the grader **and**
finishing within the limit are both required. Three tool calls on one task can
produce at most one success. Repeated trials do not increase the number of
independent business groups. The report lists which previously successful
trials regressed, even if another task improved. No new calls are made.

All measured attempts, including incorrect and late answers, contribute to
spend. Warm-up charges are listed separately. Startup, queuing, live systems
and Harbor verification are outside the recorded rollout time. A stopped,
unverified or unpaired comparison has no result. Zero successes leave unit
cost undefined.

Choose one basis for every model.

- **Recorded charges** uses the reviewed ledger for measured requests. Unsettled
  charges stay unknown.
- **Token estimates** uses reported usage and the endpoint's configured rates.
  Missing usage or prices stay unknown.
- **Full cost plan** uses the [reviewed worksheet](workflow-costs.md) at expected
  monthly volume, including allocated setup, hosting and per-task expenses.
  Include idle time and startup in the hosting estimate. Use included-in-hosting
  billing for dedicated compute to avoid counting its request cost twice.

For the plan, divide projected monthly spend by monthly attempts times the
observed fraction of correct, on-time results. The volume crossover is the
first integer number of monthly attempts where the candidate is strictly
cheaper per success and stays cheaper at higher volumes. It assumes fixed
capacity costs, per-attempt rates and success rates. A change in capacity,
traffic or latency can move that point. Require separate held-out evidence
before switching. This analysis never changes deployment or final-test rules.

The operator API reads the same report. Set `task_deadline_ms` in the benchmark
spec to record your target. The read takes a required `deadline_ms` from
1 to 600,000 and an optional baseline endpoint, defaulting to the first.

```python
result = client.get(
    f"/v1/environments/reports/{run_id}/task-economics",
    params={"deadline_ms": 2000, "baseline": "current"},
).json()
if result["state"] == "analysed":
    for row in result["rows"]:
        price = row["prices"]["recorded"]["usd_per_success"]
        print(row["model"], row["correct_on_time"], row["lost"], price)
```

## Uncertainty and its limits

The implementation uses a paired, nonparametric group percentile bootstrap. Each
resample draws the original number of independent business groups with replacement.
Every selected group's tasks, repeats and all endpoint results travel together.
Measures are recomputed from the resampled trials; larger groups retain their trial
weight. Repeated trials do not add independent groups. Pairing requires matching
task/repetition identities and a complete verified schedule for every endpoint.

There are 9,999 deterministic resamples with seed 20261210. The displayed approximate
95% family intervals use a Bonferroni adjustment for all unordered model pairs times
three measures, including unavailable measures. This covers changing the baseline
within the same report; it does not cover searching across runs, changing group
definitions or selecting a favorable subset. The individual interval confidence and
comparison count are included in the download. A range crossing zero is inconclusive.

At least 20 independent groups are required for an interval. This is a conservative
product floor, not a proof that 20 groups are sufficient. Small or unrepresentative
samples and tail percentiles can still yield inaccurate intervals. Constant
resamples, collapsed bounds or any undefined cost resample with no successes withhold
the affected interval. Missing timings do not become zero. Missing or withdrawn
sources, mismatched schedule identities and unverifiable evidence withhold analysis.

Bootstrap intervals are approximate. Bonferroni does not repair inaccurate individual
intervals. Independence and representative sampling are assumptions, not externally
verified facts. Cost uncertainty reflects the sampled tasks with fixed assumptions;
it does not capture invoice accuracy, price changes, capacity scaling or future load.
Synthetic or recorded-path results do not prove live-system performance.

This view is always **exploratory**: the baseline and relative question are selected
after observing results. Existing frozen absolute evaluation criteria remain separate.
There is no automatic winner or deployment recommendation. A pre-agreed relative
non-inferiority/superiority decision still requires a separately frozen protocol and
representative provider qualification.

Method references: [SciPy percentile bootstrap and paired resampling](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.bootstrap.html),
[Cameron and Miller on cluster inference and small-cluster limitations](https://facultysites.dss.ucdavis.edu/research/Cameron_Miller_JHR_2015_February.pdf),
and [NIST Bonferroni intervals](https://www.itl.nist.gov/div898/handbook/prc/section4/prc473.htm).

## API and CLI

Operator identities only; scoped application/trace keys cannot read the report.

```text
GET /v1/environments/reports/{run_id}/paired-comparison?baseline=baseline
```

On the operator host with the same tenant and data directory:

```sh
faraday env compare-results RUN_ID --baseline baseline > comparison.json
```

Omitting `baseline` selects the first endpoint in the approved comparison. A report
needs at least two endpoints. Old reports without a verifiable batch schedule remain
readable in the original report but cannot acquire fabricated paired results.
The snapshot carries its evidence digest, method version, source/data identity,
assumption revision or frozen-rule digest, check time and explicit scope. A download
is the displayed snapshot; refresh to incorporate subsequent charge/source changes.
