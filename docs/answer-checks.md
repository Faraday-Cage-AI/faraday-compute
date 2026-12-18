# From a wrong answer to a new evaluation

In Studio, connect to your workspace and open **Inference → Monitor**.
Choose **Try sample** to check six synthetic replies without setting up an endpoint.
Four fail a format check. A fifth gives the wrong decision in valid JSON.
An approved reference answer is what exposes that mistake.

## Check a real endpoint

1. Select a registered endpoint. **Review corrections** groups answers that
   disagree with a current, approved reference. Choose a group to inspect its
   newest example. Each mistake has one primary difference.
2. Choose **Add check**. For a JSON reply, paste a fictional example such as
   `{"decision":"ship","units":3}` and select **Use example**. Studio derives
   field names and types in this tab. Change `units` to **Nonnegative count**.
   Keep sensitive data out of field names and labels. Operators share the rule.
3. Choose **Preview on recent replies**. Check coverage, errors caught,
   errors missed and correct replies flagged. A structural flag alone never
   counts as a failed grade. Only graded replies contribute to those last
   three counts. Check some passing replies too.
4. Choose **Save check** to replace this endpoint’s rule. Open a reason to filter
   its flags. Each row links to the original trace. Review ungraded entries
   before using them. To disable the rule, choose **Edit check → Turn off this
   check**, preview, then confirm.

One rule runs per endpoint. JSON mode requires an object with up to 16 required
top-level fields. Extra fields are allowed. Supported types are `text`
(nonempty), `integer`, `count` (nonnegative integer), `number`, `boolean`,
`object` and `array`. Duplicate keys and nonfinite numbers fail. Labels mode
matches a whole trimmed reply against 2–20 distinct, case-sensitive labels.
Use public identifiers of up to 40 characters starting with a letter, then
letters, digits, underscores or hyphens.

### Catch a wrong decision in a valid reply

With **Order release · stock and QA**, a reply of `ship` gets flagged if the
order lacks enough stock after reservations or fails QA. For example, with
12 units in stock, 3 reserved and QA B, an order of 9 can ship. An order of
10 must wait. A label check alone accepts either `ship` or `hold`.

This check needs input and output capture with evaluation rights. It only
checks the exact policy below followed by the four worksheet fields. A missing
policy, extra instructions or incomplete fields leave the request outside
coverage. Check the number of replies checked before interpreting zero flags.

```text
Return ship only if QA is A or B and Stock minus Reserved covers the Order. Otherwise return hold. Label only.
Order 10 | Reserved 3 | Stock 12 | QA B
```

Flags appear on refresh. A reviewer still decides the grade. Until then the
flag cannot create training examples, affect accuracy or change a reply.
For an MCP or API preview use `{"mode":"order_release"}` as the rule.

### Check a decision with your own fields

In **Inference → Monitor → Add check**, choose **Check two fields**. Pick a
calculation and enter public field names. For example, approve an expense
only if the budget covers it. Set **Left field** to `Budget`, **Right field**
to `Expense` and the labels to `approve` and `defer`. When the two amounts
are equal, the expected answer is `approve`.

| Calculation | Input format | Expected reply |
| --- | --- | --- |
| Compare | JSON object or generated worksheet | First label for left ≥ right, second label otherwise |
| Subtract | JSON object or generated worksheet | Left minus right as a signed integer, no leading plus |
| Extract | Generated worksheet | JSON object containing exactly the two named integers |

Use JSON input only for an endpoint dedicated to that rule. The rule applies
to every eligible single object with exactly those two case-sensitive keys.
For example, replying `approve` to `{"Expense":10,"Budget":9}` raises a flag.
Use integers of up to 15 digits. For currency, use the same unit on both
sides, such as cents. Strings, decimals, booleans, extra fields, duplicate
keys and conversations with multiple messages fall outside coverage.

For a worksheet, keep the exact instruction shown in the editor. Either
field may come first. Both formats need input and output capture with
evaluation permission. Use **Preview on recent replies** and check the
skipped count before saving. Changing any field requires a fresh preview.

After saving, choose **Preview 60 cases for this rule**. The generator uses
the public rule and a new seed. Half the cases sit on or next to the
boundary. It reads no captured values, sends no model requests and saves
nothing until you review and approve the examples. For bare JSON the rule
is implicit, so keep different tasks in separate datasets.

For MCP `preview_answer_checks` or the API preview, pass this object as `rule`.

```json
{
  "mode": "numeric",
  "numeric": {
    "task": "compare",
    "left": "Budget",
    "right": "Expense",
    "yes": "approve",
    "no": "defer",
    "input_format": "json"
  }
}
```

Pass only the nested `numeric` object to `preview_synthetic` or
`POST /v1/data/synthetic-examples`, adding `count`, `seed` and
`edge_percent` as needed. Choose `input_format: "worksheet"` for the
original generated format. To use `difference` or `extract`, omit the
two labels. For direct API previews the approval steps below still apply.

## Practice a mistake

For reviewed numeric records, Studio suggests task types based on the question
and the approved JSON format (`id`, `units`, `yes_no`). The input has a question
and one record separated by a line containing `---`. Suggestions require both
training and evaluation rights and omit repeated inputs. Check that the task
fits your process. The generator accepts only a task type, seed and row range.
It never reads the source record, prompt, answer or endpoint.

| Task | Units | Yes when |
| --- | --- | --- |
| Repairs | Assigned minus completed | Work remains |
| Shipments | Ordered minus shipped boxes times box size | Another shipment is due |
| Inspection | Reported defects minus cleared defects | Defects exceed the limit |
| Parts | Demand minus stock and usable returns, floored at zero | Replenishment is needed |

Choose **Preview 60 examples**. Review the generated cases, including equality,
one-unit differences, shuffled fields and irrelevant numbers. Edit or exclude
rows before saving. For other numeric tasks, choose **Generate data** or
**Other numeric task** to [write a rule](synthetic-data.md). For other workflows,
use **Preview training and evals** with the approved traces and appropriate rights.

For **Stock and QA decisions**, choose **Preview 480 examples**. Studio suggests
this task only for a unique, permitted mistake on the built-in order worksheet
when the reviewed exact answer agrees with its stated rule. A reordered copy
counts as a duplicate. An order without the rule is never enough to infer
your shipping policy. You can also [try the generator](synthetic-data.md#test-four-versions-of-each-order)
with no traffic connected.

**Save and build evals** creates a dataset and a separate evaluation copy after
approval. Check the split and grader controls. Keep the final test separate.
Use development cases for iteration. For supported records, select **Train and
compare** to [fit two temporary CPU readers and inspect their mistakes](cpu-trials.md).
You can also try these tasks from **Inference → Monitor** in an empty
workspace without managed compute. Compare the candidate and current model on
the same independent cases from the original workload too. A better practice
score can hide regressions. Training, comparison, serving and deployment each
have their own controls. No check launches a model or changes production traffic.

## What runs on refresh

Checks read a single workspace snapshot. They compare the most recent N
admissions with the preceding N under the same rule. Changes are percentage
points among checked replies. Check coverage in both windows before interpreting
a change. Only the current window contributes to endpoint latency, quality and
cost. Live refresh is optional, every 15 seconds while this view is visible.
It pauses during editing, filtering, paging and trace review. Closing the page
stops polling. There is no background alert service.

The endpoint must allow output capture for evaluation. The operator rechecks
each trace, skips expired, revoked, redacted and unavailable replies, and
returns aggregate counts, public rule details and identifiers. New evidence
invalidates an earlier grade. Saving a rule extends no trace retention.
The workspace operator checks replies locally without an external judge.

## Through MCP

Use `faraday-monitor` or `next_step` with `goal="monitor"`. On multi-target
installations choose a target first and keep it fixed. Try `try_answer_checks`
with no endpoint. On a registered endpoint, call `monitor_inference` followed
by `preview_answer_checks` with a proposal like this.

```json
{"model":"orders-v1","limit":100,"rule":{"mode":"json","fields":{"decision":"text","units":"count"}}}
```

Show the exact endpoint, previous rule, proposal, coverage and results. Only
after explicit approval call `save_answer_checks` with the returned `preview_id`,
`approval_digest` and `approved: true`. Confirm the result with `monitor_inference`.

To try a task in `practice_tasks`, call `preview_record_practice` with
`{"task":"repair","count":60,"seed":42}`. Use a fresh seed for new practice.
Other task names are `shipment`, `inspection` and `parts`. Page through
`review_data` before using the separate [save and evaluation
approvals](workspace-mcp.md#preview-review-and-save).

## Through the API

Use a workspace operator session and the same workspace prefix for all calls.
Application keys cannot read the report or change checks. With the authenticated
`client` and `prefix` from the [API setup](synthetic-data.md#reproduce-it-through-the-api),
the following preview makes zero model requests.

```python
base = prefix + "/v1/inference/endpoints/orders-v1/monitor"
current = client.get(base).raise_for_status().json()["answer_checks"]
change = {
    "endpoint_digest": current["endpoint_digest"],
    "revision": current["settings"]["revision"],
    "rule": {"mode": "labels", "labels": ["ship", "hold"]},
}
plan = client.post(base + "/preview?limit=100", json=change).raise_for_status().json()
print(current["settings"], plan)
```

After reviewing the exact change, save it separately.

```python
if input("Type SAVE to replace this rule ").strip() == "SAVE":
    body = {**change, "approved": True, "approval_digest": plan["approval_digest"]}
    print(client.post(base + "/checks", json=body).raise_for_status().json())
```

A stale revision or changed proposal returns 409. Read the current configuration
and preview again. Approval binds to the tenant, endpoint, revision and rule.
Traffic can change between preview and save. Use `{"mode":"off"}` to remove a check.

`GET /v1/inference/checks/example` runs the built-in example.
`POST /v1/data/record-practice` accepts the same inputs as the MCP preview,
plus an optional zero-based offset. Generate 3–1,000 rows initially, then
append rows with the same task and seed up to 1,000 total.
For `order_release`, start with at least 12 rows. Use multiples of four for
both the count and offset to keep each order together.
