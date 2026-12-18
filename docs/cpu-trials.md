# Train and compare on the workspace CPU

Use this to check whether a small classifier can handle a repetitive task before
paying for a GPU. The CPU belongs to the workspace operator. No model provider
receives the examples.

1. On **Overview**, choose **Stock decisions**. Review the synthetic stock
   decisions, approve the dataset and evaluation copy, then select **Save and
   build evals**. You can also use **Upload and train** with approved labels.
2. Choose **Train and compare** after the grader passes. Studio fits on training
   examples and scores both approaches on the same development cases.
3. Open **Review errors** or **Review cases**. Check new mistakes even when
   the total score improves. **Edit and try this input** lets you change one
   case without updating the dataset or score.
4. Under **Try an input**, enter 24 available and 25 requested. Try 25 of each.
   Compare the predictions with the learned rule. Only use inputs permitted
   in the current workspace.
5. To repeat the trial, open **Data → Datasets**, select the same dataset
   and choose **Check evals**. The trial keeps no model, log of examples or
   new environment. The approved dataset and any explicitly saved evaluation
   remain in the workspace.

### Start with messy orders

Under **Evaluations → Upload and train**, select **Try a messy sample**.
Review the 60 usable orders and the five excluded rows. Approve **Check sample
evals** for a temporary check. In a workspace without managed compute, choose
**Review for training** to carry those same cleaned rows into the save flow.
Review the storage terms and approve again before **Save and build evals**.
**Train and compare** now fits a word classifier. Try an active hold and a
released order to see how the wording affects the prediction.

### Improve a classifier after a wrong answer

1. In **Try an input**, use a new synthetic order such as
   “Order 803 was cleared to ship. Reply hold or release.” Run the prediction.
   Choose **Teach this example**, select the correct label, then **Add for review**.
   For a batch, select **Upload corrections** and choose a CSV, TSV, JSON or
   JSONL file with input and answer columns. Use the existing training labels
   and include group IDs for company data. Review the staging list. Adding a
   batch clears the approval and keeps all examples local until preview.
   Edits to development examples stay out of this flow.
2. For an independent comparison, add a CSV, TSV, JSON or JSONL file in
   **Test on fresh cases**. Include `input` and `answer` columns. For company
   data, use a group ID column consistent with the original upload. Only use
   examples covered by the same rights and permissions as the original dataset.
   Studio hashes the group IDs locally. Check the parsed cases before approving.
3. **Preview retraining** refits the previous model and the proposed one on the
   workspace CPU. Compare the fresh cases, then inspect the same development
   cases and check new errors. For classification tasks, select a label in
   **Wrong predictions by label** to see the cases where either version chose
   that label incorrectly. A model can reduce unnecessary holds and still
   release more orders by mistake. The practice score shows whether the model
   learned the additions. It cannot tell you how well the model generalizes.
4. Choose **Edit examples** to revise the batch, or **Save new version** to keep
   the additions in a separate dataset. The original and both evaluation splits
   stay unchanged. Fresh checks are temporary. They disappear when you leave
   the comparison. Reopening the new dataset compares against its parent.

Use 1–64 new training examples per revision, up to 1,000 total rows, and
optionally up to 64 fresh checks. Repeated inputs, group aliases and recognized
order or ticket references across these sets are rejected. Verify independence
yourself, as wording changes can hide duplicate cases. These comparisons do
not score the reserved final test.

## What gets trained

| Approved training data | Baseline | Candidate |
| --- | --- | --- |
| Four fields, Stock, Reserved, Order and QA | Most frequent training label | A stock balance threshold or constant label learned separately for each QA grade |
| Two labels with one clear integer comparison | Most frequent training label | A rule inferred from the fields, labels and equality cases |
| Other short repeated labels | Most frequent training label | A multinomial naive Bayes classifier using up to 256 words per input |
| [Record practice](answer-checks.md) for repairs, shipments, inspections or parts | Reader using nearby words | Reader that also uses field labels and the record heading |

Try [four versions of each order](synthetic-data.md#test-four-versions-of-each-order).
The classifier uses stock minus reservations minus the order quantity.
It needs at least two training groups per grade. A constant label requires
observations on both sides of zero. The classifier skips unseen grades,
conflicting labels and balances inside the gap between two observed classes.
Each skipped prediction counts as a mistake. This tests a structured decision
and does not measure how a language model reads a new document.

Both record readers learn to select the operation and quantities. A fixed
calculation produces the answer. Training annotations come from matching the
practice fields and checking the calculation against the approved answer.
Label trials require 2–32 distinct training labels of up to 64 characters each
and at least twice as many examples as labels. Model selection uses training
data only. If no trial is offered, use [managed training](managed-runs.md) or
compare existing endpoints.

The grader checks the split first. The trial measures the two prediction
functions on development cases. A missing prediction counts as wrong.
The p50 and p95 values exclude fitting, storage and network time. Tiny samples
can be misleading. Keep the final test for a separate release decision. A CPU
trial does not start LoRA training, serve a model or deploy an endpoint.

### Check for repeated wording

For a word classifier, Studio shows a separate score on development inputs
whose text pattern does not occur in training. The check folds case, collapses
whitespace and replaces each run of digits with a placeholder. Changing only
the order number does not count as new wording. Open **Review cases** or
**Review errors** and filter by **New wording** when available. A new pattern
can still mean the same thing. Test a few independent examples before making
a release decision.

## Operator API

Use an authenticated workspace client and its workspace prefix. Check the
dataset, split and CPU method with the operator before approval.

```python
base = f"{prefix}/v1/data/datasets/{dataset_id}"
check = client.post(base + "/eval-check").raise_for_status().json()
if mode := check.get("cpu_trial"):
    print(dataset_id, mode, check["counts"], check["dev_sha256"])
    if input("Type TRAIN to compare temporary CPU models on this split ") == "TRAIN":
        trial = dict(mode=mode, expected_dev_sha256=check["dev_sha256"], approved=True)
        scores = client.post(base + "/cpu-trial", json=trial).raise_for_status().json()
        print(scores["baseline"], scores["candidate"], scores["fixed"], scores["regressed"])
```

The default response contains aggregate metrics. Set `include_examples: true`
only when permitted to see development inputs, references, predictions and
any learned rule. For a single manual prediction send `probe` instead, with
the same mode, approval and digest. The operator rebuilds the models from the
training split, skips development scoring and returns the two predictions.
The probe accepts up to 4,000 characters. Never submit secrets or contact data.
Use [workspace MCP](workspace-mcp.md#compare-a-cpu-candidate) for scores without examples.

For the HTTP API, submit a preview to
`POST /v1/data/datasets/{id}/cpu-revisions/preview`. Use the
[review fields](workspace-mcp.md#review-additions-and-check-fresh-cases)
with the dataset ID in the URL. Include `include_examples: true` only when
you can view the individual decisions. For an approved save, send the same
training rows and review fields to `POST /v1/data/datasets/{id}/cpu-revisions`
with the returned `preview_id` and `approve_storage: true`. Leave out
`checks` and `approved_for_evaluation` entirely. Storage is idempotent for an
identical dataset and review. No GPU or provider request is made.
