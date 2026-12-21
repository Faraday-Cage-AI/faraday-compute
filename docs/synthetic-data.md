# Generate examples and build an evaluation

In Studio, open **Data** or **Evaluations** and choose **Generate data**. Choose a task and edit the two field names. For a decision, enter the two possible answers. Choose a count, an edge case percentage and a seed. Preview the distribution, download JSON or select **Review all**. You can fix individual rows and exclude examples before approving anything.

**Save and build evals** saves the approved rows and a separate task environment. Review the split and grader results. To train, use the home workspace with an approved project. Choose the [model and GPU](managed-runs.md#choose-a-gpu) and review the separate run cost. A configured local qualification profile also accepts synthetic examples for CPU checks. It rejects company examples. New workspaces can prepare data and evals without compute.

## Test a comparison with unfamiliar wording

In **Generate data**, select the comparison task. Set **Extra tests with new wording**
to add questions with fresh numbers and four sentence patterns. The preview shows
the train, development and test counts. The extra questions stay together in the
final test. Studio locks this set during review. To make changes, regenerate it.

For the same example in Studio, MCP `preview_synthetic` or
`POST /v1/data/synthetic-examples`, use these settings.

```json
{
  "task": "compare", "left": "Stock", "right": "Demand",
  "yes": "yes", "no": "no", "pairs": true,
  "count": 320, "seed": 2612197, "edge_percent": 50,
  "wording_test": { "style": "stock_request", "count": 120 }
}
```

The 320 originals retain their assignments. The 120 extra questions bring the
total to 440 rows, with 201 for training, 57 for development and 182 for testing.
Choose `fields` for other labels. The API accepts multiples of 24 up to 1,000
total rows in one worksheet, with no offset. Previewing makes zero model calls.

After review, pass the last row's `group` as `test_only_group` on the reviewed
upload. The server rejects a missing group or one assigned to training or
development. Studio does this automatically. For SFT or DPO, Studio also asks
to evaluate the whole split. On the API or MCP, set `full_test_split` to
`true` in the training quote and check `request.evaluation.max_samples`
before approving compute. An evaluation on synthetic cases only measures
the chosen rule and inputs.

### Reserve less time for a short training run

When preparing a reviewed upload on AWS, select **Save and stop the GPU**
under **After evaluation**. If shorter windows are available, set **Time limit
per stage** and review the new hold. The default remains unchanged. A shorter
deadline can interrupt training or evaluation. It does not reduce the test set
or remove the cleanup reserve.

If skipping inference still leaves a new text run over budget, Studio can
offer the longest time limit that fits both stages. Choose **Preview** to
check that limit against the latest balance. Compare the revised hold and
deadlines before starting. If even 60 seconds per stage is too expensive,
Studio shows the minimum compute hold and how much more is needed. Previewing
leaves the run unstarted and reserves nothing.

In the compact training API or MCP `quote_training`, set `serving_requests` to
zero and `stage_limit_seconds` to 720 for up to 12 minutes of training and
another 12 minutes of evaluation. Use a new text run with SFT, DPO or GRPO.
The requested seconds must fall between 60 and 900 and fit both workspace
limits. Check both deadlines in the quote before approval. This lowers the
maximum reservation, with no guaranteed reduction in the measured bill.

## Check stock and quality together

Choose **Release an order · stock and QA**. Each order has a quantity, stock,
reservations and a QA grade. The rule allows shipment only for grade A or B
when stock minus reservations covers the order. All other orders are held.

Use the same request in MCP `preview_synthetic` or
`POST /v1/data/synthetic-examples` with the following JSON.

```json
{"task":"order_release","count":96,"edge_percent":50,"seed":42,"pairs":true}
```

Each complete block of 48 includes all 26 grades. Twelve orders ship, twelve
are short on stock, and 24 have enough stock but fail QA. Edge cases sit at
the stock limit or one unit away. Use **Generate more** to extend a preview
without repeating its inputs. Review the split before training. A grade in
the preview can still be missing from confirmation.

### Test four versions of each order

Check **Test four versions of each order** to see what changes a decision.
Keep the order and reservation fixed. Cross a passing and a failing QA
grade with enough stock and a shortage. Only one combination ships.
All four versions stay together when Studio splits the data.

The default 480 rows contain 120 orders. Saving the unedited set with the
default split gives 288 training rows, 96 development rows and 96 reserved
test rows. Each split covers grades A through Z. Smaller sets or edits can
reduce coverage. Review the groups again after changing rows.

Use MCP `preview_record_practice` or `POST /v1/data/record-practice`.

```json
{"task":"order_release","count":480,"seed":42,"offset":0}
```

Start with at least 12 examples. Extend the preview in groups of four with
the same seed, up to 1,000 rows. For MCP review, pass each `next_offset` to
`review_data`. The default page shows eight rows. Use a limit of 20 to
review five complete orders at once.

Half the cases are at the threshold or one
unit short. The generator uses no source orders or model calls. Review the
rows before saving, then [try a CPU comparison](cpu-trials.md#what-gets-trained).
Use the original single-order generator for preference pairs or a custom
edge percentage.

### Check whether the model understands a new phrasing

Under **Test four versions of each order**, choose **Use different wording for evaluation**.
This writes order notes in plain English. For the same seed, the quantities, grades,
correct decisions and group IDs match the worksheets. The release rule stays visible.
Each order has four versions written in the same style, so phrasing alone cannot
tell the model which one ships.

Use this recipe with MCP `preview_record_practice` or `POST /v1/data/record-practice`.

```json
{"task":"order_release","count":480,"seed":42,"varied_wording":true}
```

The generator uses six sentence patterns for training, three for development and
three for the final test. With the original groups and default split, all 96 development
examples use patterns absent from training. Check the wording count again after edits.
The grader checks the development answers and leaves the final test unscored.
Guessing `hold` every time scores 75%. Compare models on the same saved version,
including the cases where a shipment should go ahead.

Use a text model for these notes. The stock worksheet parser and its specialized
classifier require the default worksheet format. The wording check measures template
overlap. It cannot establish how well a model performs on real customer orders.

## Control the amount

| Control | Effect |
| --- | --- |
| `count` | 3 to 1,000 unique inputs per preview, default 60. At least three independent groups are needed to form the splits. |
| `edge_percent` | 0 to 100, default 25. This share of rows has values within one unit of each other. For order release, compare unreserved stock with the order quantity. The count rounds to the nearest row, with ties up. |
| `seed` | Integer from 0 to 2,147,483,647, default 42. Repeat the same recipe and seed on the same generator version to reproduce the preview. |
| `task` | `order_release` checks stock and QA. `compare` selects `yes` for left ≥ right and `no` otherwise. `difference` returns left minus right. `extract` outputs both numbers keyed by the field names in JSON. |
| `pairs` | When true, adds one incorrect answer per example. This doubles the number of answers and keeps the same number of rows. The pairs are synthetic. |
| `input_format` | Defaults to `worksheet` with instructions. For `compare` or `difference`, `json` produces a bare two-integer object for a dedicated endpoint. [Practice a saved endpoint rule](answer-checks.md#check-a-decision-with-your-own-fields) with the same fields and format. |

Select **Generate more** in the preview or during review. Enter the additional row count. Existing rows stay in place, including edits and exclusions. Reapprove after adding rows. Studio accepts 1,000 rows per dataset. To bring existing data in directly, use **Upload and train** and drop a file or choose **Paste a table or JSON**.

The API can return up to 10,000 distinct rows for one recipe across multiple requests. Set `offset` to the number already generated and `count` to the number to add, from 1 to 1,000 after the first page. Keep the other settings identical. For example, 60 rows followed by 40 at offset 60 give the same rows as a single 100-row request. Edge counts round over the cumulative total. Review and save each dataset within the 1,000-row limit.

Preview is stateless. The generator calculates labels and checks uniqueness without dispatching inference. Edits and exclusions can reduce the final count. Use real, independently reviewed cases to measure production quality. Scores on these rule-based synthetic tasks alone do not measure business performance.

### Start from an export

Open the upload preview to inspect field choices, duplicates, missing values
and conflicting labels. For an unfamiliar export, **Suggest columns with a model**
is available with a configured, funded endpoint. Check the column names and
reservation before authorizing one request. It sends headers and counts only.
Review the proposed fields before applying them. Local cleanup and the training
variant preview require zero model requests.

Auto uses training rows to look for a consistent numeric decision rule or a
supported reservation rule. Check every proposed label, especially near a
threshold. Without a supported rule, it varies input formatting and preserves the
answer. It cannot supply ground truth for unlabeled data. Preference pairs stay
separate. An [MCP client](workspace-mcp.md#prepare-an-export-with-an-agent)
can run the same review with an approved export.

To augment an existing eligible SFT dataset, open it in **Data → Datasets** and choose **Max new examples** before **Preview examples**. Send the same optional `limit` (1–1,000) to `POST /v1/data/datasets/{id}/training-variants/preview` and `POST /v1/data/datasets/{id}/training-variants` along with the recipe and selected IDs for the second call. This is a ceiling. The available training rows, duplicate checks and total capacity can leave fewer candidates. The original development and test sets stay fixed.

## Reproduce it through the API

Use a trusted server with the installation token in its environment. Keep that token out of browser code and invitation links. On a local operator, set `FARADAY_URL=http://127.0.0.1:8080`. A remote operator requires its approved private connection. See `/docs` on the operator for the OpenAPI contracts.

```python
import os
import httpx

client = httpx.Client(
    base_url=os.environ["FARADAY_URL"].rstrip("/"),
    headers={"Authorization": "Bearer " + os.environ["FARADAY_API_TOKEN"]},
    timeout=90,
)
spaces = client.get("/v1/workspaces").raise_for_status().json()["workspaces"]
space = next(s for s in spaces if s["id"] == os.getenv("FARADAY_WORKSPACE", "home"))
prefix = "" if space["id"] == "home" else "/w/" + space["id"]


def post(path, payload):
    return client.post(prefix + "/v1/data/" + path, json=payload).raise_for_status().json()


preview = post(
    "synthetic-examples",
    {
        "task": "compare",
        "left": "Budget",
        "right": "Expense",
        "yes": "approve",
        "no": "defer",
        "count": 250,
        "edge_percent": 40,
        "seed": 213,
        "pairs": True,
    },
)
print(preview["count"], preview["edge_cases"], preview["labels"])
for row in preview["rows"]:
    print(row["row"], row["prompt"], row["answer"], row["rejected"])
```

Only after reviewing the output, save it to a workspace without managed compute. For a configured managed workspace, use the project from `GET /v1/managed-runs/catalog`. The existing upload rules apply. Supply a meaningful reviewer and permission reference.

```python
reviewer = os.environ["FARADAY_REVIEWER"]
result = post(
    "eval-suites",
    {
        "name": "purchase-review",
        "project": "workspace",
        "approved_by": reviewer,
        "principals": [reviewer],
        "rights_ref": "Reviewed synthetic purchase rule, seed 213",
        "evidence_kind": "synthetic",
        "approved_for_training_and_evaluation": True,
        "approve_retained_copy": True,
        "rows": preview["rows"],
    },
)
report = result["evaluation"]
print(result["dataset"]["id"], report["environment_id"], report["counts"])
print(report["engine"], report["controls"], report["harbor"])
```

The reviewed payload is limited to 2 MiB. For your own rows, supply a row number, a SHA-256 group identifier, prompt and approved answer. Keep the same group identifier for all rows from one case. Use `customer` for company data, subject to workspace policy. Leave out unapproved columns. Include a rejected answer on every row or none.

The API separates groups, chooses exact or structured JSON matching, and exercises the grader with positive and negative controls on development cases. The final test set stays untouched. With [Harbor configured](harbor.md), the service also runs up to three development reference checks. Check `engine` to distinguish Harbor from recorded replay. No training or benchmark requests are sent. If verification fails after the dataset was saved, find it in **Data** before retrying. `POST /v1/data/datasets/{id}/benchmark-plan` with `{"approve_retained_copy":true}` can retry building the environment.

## Optional model assistance

With a funded, enabled direct endpoint, open **Draft a rule with a model**. Enter a non-sensitive description and choose the endpoint. Check the hold and click **Draft rule · 1 request**. Only your description and the fixed rule instructions go to the model. Endpoint recording policies still apply. Review or edit the proposed rule before previewing. No code from the model executes.

For the API, read `GET /v1/inference/endpoints` in the same workspace. Use the selected endpoint’s `config.name`, `digest` and `budget.digest`. Post the following fields to `/v1/data/synthetic-examples/draft` with the workspace prefix.

```python
import uuid

endpoints = client.get(prefix + "/v1/inference/endpoints").raise_for_status().json()
endpoint = next(e for e in endpoints if e["config"]["name"] == os.environ["FARADAY_MODEL"])
draft = post(
    "synthetic-examples/draft",
    {
        "brief": "Approve when budget covers expense, otherwise defer.",
        "model": endpoint["config"]["name"],
        "endpoint_digest": endpoint["digest"],
        "budget_digest": endpoint["budget"]["digest"],
        "request_id": str(uuid.uuid4()),
        "approve_one_request": True,
    },
)
print(draft["recipe"])
```

A rejected or incomplete model response can still incur a charge. Check the request ledger before retrying. After reviewing the rule, pass `**draft["recipe"]` alongside the count, seed, edge percentage and optional pairs to the preview endpoint.

## Design references

[NVIDIA Data Designer](https://github.com/NVIDIA-NeMo/DataDesigner) separates sampling, generation and validation. [Self-Instruct](https://arxiv.org/abs/2212.10560) describes filtering invalid or redundant examples. Faraday uses explicit numeric rules for the labels so every row is checkable. The environment uses the existing [Harbor task and verifier flow](https://docs.harborframework.com/tasks/overview).
