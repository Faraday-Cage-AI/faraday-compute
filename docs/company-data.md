# Company data to owned model artifacts

The first platform task is local ingestion and dataset preparation. It runs without a GPU,
provider account, network access or customer-system writes. Live ERP/GitHub synchronization,
permission-aware serving and automatic training remain separate implementation tasks.

## Clean a messy export and check a first model

Open **Data → Upload and train** and drop in the
[stock example](../examples/datasets/stock-cleanup.csv). The file is fictional.
Studio treats file uploads as company data. Follow your workspace rules before saving.

1. Inspect the 72 usable rows. One duplicate, one missing answer and two
   conflicting answers stay out. The input includes Request, Available and Requested.
   Corrected Answer supplies the target. Model Reply and Internal Note stay out.
2. Review **Additional input fields**. The browser proposes complete numeric
   quantities and single-letter QA grades. Drop anything unavailable at decision time.
   Use **Match a second file** for a separate export with the same case ID and a
   single line of approved `context` per ID. Confirm the match before using it.
3. Check exclusions, group membership and answer coverage. The percentage measures
   retained rows. It says nothing about model accuracy. A single answer can make a
   constant guess look good. Contact checks cannot catch every private field.
4. After reviewing the rows and permissions, save and check evals. For eligible
   supervised uploads with six or more usable rows, Studio checks training data
   for supported gaps. It can suggest up to ten numeric counterexamples or new
   formats for rare answers with support from two independent training groups.
   Rare means at most a quarter as frequent as the most common answer.
   Confirm the rule and select examples to keep, or continue with the original.
   A revision rechecks the grader with unchanged development and final test files.
5. Review the method, model and maximum cost before starting. Start with SFT on
   approved answers. Reviewed pairs can use DPO on an eligible profile. A human
   reward run needs evidence of human feedback. GRPO then needs its reward model.
   The grader check tests the scoring rules. Model performance requires a run.

After deployment, review errors in **Inference** and use **Practice similar tasks**
for a new synthetic set. Only the supported task type carries over. For other tasks,
review corrected examples first. Unreviewed outcomes never serve as labels.
See the [MCP workflow](workspace-mcp.md#prepare-an-export-with-an-agent).

## Bring documents or recordings into Studio

In **Data → Upload and train**, choose the files together. For automatic label
matching include a UTF-8 CSV with a row for each filename. You can also fill the
fields in the browser.

```csv
file,group,answer
invoice.pdf,case-1,review
ticket.png,case-2,support
call.wav,case-3,repair
```

Studio reads TXT, PDFs including scanned pages, PNG/JPEG/WebP and English speech
in browser-decodable WAV, MP3, M4A, OGG, MP4 and WebM files. AIFF support covers
16-bit big-endian PCM. For video, review the soundtrack transcript. This produces
text examples. The model does not learn from pixels, motion or speaker identity.

Select up to 50 files, 32 MiB per file, 24 PDF pages, 24 megapixels per image,
and six minutes per recording. A failed read, missing answer or conflict needs
correction or explicit exclusion. Review near-matches before combining files.
Use the same group for the same case and supply at least three independent groups.
Only the text you choose to submit goes to the workspace. Studio downloads
readers from its own origin on demand. The first speech import loads about 32 MiB.
The [local MCP tool](media-mcp.md) uses an explicitly configured host directory.

The Studio build downloads a checksum-pinned English Whisper Tiny model. For
offline builds set `FARADAY_WHISPER_MODEL` to the local `ggml-tiny.en-q5_1.bin`
file with the SHA-256 in `packages/studio/scripts/prepare-media.mjs`. A damaged
file fails the build. CI reuses the speech model across jobs and verifies the
checksum even on cache hits. If the origin rate-limits a cold build, the downloader
honors a requested delay up to 90 seconds per retry. A longer delay stops the build.
Run the offline download checks with `node --test scripts/speech-weights.test.mjs`
from `packages/studio`. Regenerate readers with `npm run build` in `packages/studio`.

## Run the complete local example

From the repository root:

```bash
uv sync --locked --dev
uv run faraday data demo .faraday/first-data-demo
uv run faraday data snapshot .faraday/first-data-demo/source.yaml \
  --store .faraday/first-data-demo/artifacts
uv run faraday data build .faraday/first-data-demo/dataset.yaml \
  --store .faraday/first-data-demo/artifacts
```

Use a new demo directory on the first command. Subsequent snapshot/build commands are idempotent.
The synthetic inventory-review example contains 120 observations from 60 business entities.
It validates SFT and DPO training files, independent dev/test eval files, lineage and exact
prompt separation. It does **not** train a model or establish quality, savings or production readiness.

## Import an explicit source

```yaml
name: approved-erp-export
kind: erp_jsonl  # or erp_csv, git, documents
path: ./approved-export.jsonl
evidence_kind: customer  # use synthetic for fixtures
id_field: event_id
include_fields: [entity_id, question, reviewed_answer, rejected_answer]
policy:
  tenant: example-company
  project: inventory-review
  principals: [inventory-reviewer]
  allowed_uses: [training, evaluation]
  rights_ref: internal-approval-record-reference
  approved_by: authorized-data-owner
max_records: 1000
max_file_bytes: 262144
```

Source paths are relative to the YAML file. Permission fields record explicit operator declarations;
they are not authenticated approvals, an ACL server or proof of data rights. Only import information
already approved for that purpose. There is no network API for reading arbitrary filesystem paths.
Run the local CLI as a trusted operator inside one customer boundary and protect the artifact directory
with filesystem permissions and customer storage controls.

ERP adapters preserve external IDs and allow top-level field projection. JSONL supports nested
objects; dataset mappings can use dotted paths. CSV requires unique headers and consistent row widths.
Duplicate IDs, ambiguous JSON keys, nonfinite numbers and oversized inputs fail the import.

The Git adapter reads **committed HEAD blobs**, not staged, modified or untracked working files.
It records the commit; it does not checkout, fetch, clone, initialize submodules or execute code.
Use a fully available local checkout. Git transport and lazy fetching are disabled. Text-only document
and Git imports skip symlinks, hidden paths, common generated directories, known secret filenames,
binary and oversized files. The revision summary reports skipped entries; a skipped directory counts
as one entry. These filename rules are not a comprehensive secret scanner. Select curated source
directories and review content before import. PDFs, Office files and OCR are not supported yet.

The default store is `FARADAY_DATA_DIR/FARADAY_TENANT/sources`, shared with Studio;
an explicit `--store` chooses another local directory. Snapshots are stored under
`STORE/snapshots/SHA256/`. Their identity covers selected content,
record hashes, revision, schema, evidence label, declared permissions and source configuration.
It excludes the machine-specific filesystem path. Identical input/configuration produces the same
identity; changed content or policy creates another artifact. Neither command overwrites an existing
artifact. Reading verifies the manifest and every file hash; corruption fails instead of being repaired
silently. Hashes detect corruption, not a malicious authorized filesystem owner.

## Prepare labeled training and eval data

Use the snapshot ID returned by the import:

```yaml
name: inventory-review
snapshot_ids: [PUT_THE_64_CHARACTER_SNAPSHOT_HASH_HERE]
input_field: question
target_field: reviewed_answer
group_field: entity_id
rejected_field: rejected_answer  # omit when there are no approved preference pairs
metric: json_match             # or exact_match for text answers
train_fraction: 0.6
dev_fraction: 0.2
split_seed: inventory-v1
```

```bash
uv run faraday data build dataset.yaml --store .faraday/data
uv run faraday data verify datasets DATASET_SHA256 --store .faraday/data
```

All supervised source records must explicitly allow training **and** evaluation and share the same
tenant/project and evidence kind. The output preserves source approvals and the intersection of allowed
principals. A synthetic snapshot cannot be mixed with customer evidence. Document/Git snapshots are
reference material; this command never invents approved labels from arbitrary text.

Every entity goes into exactly one split using a deterministic hash of seed and group identity.
Choose a group key that keeps related examples together across sources. Fractions are targets.
Use at least three independent groups.

In Studio, leave **Split seed** blank for a new dataset, or omit `split_seed` from
`POST /v1/data/datasets`. If the default would leave a split empty, Faraday tries up to 63 more
seeds using group IDs alone. The first seed that fills all three splits appears in the dataset
details and in `manifest.json` under `spec.split_seed`. To keep existing groups in place as you
add examples, reuse that seed, the same group key and the same fractions. Explicit seeds stay
fixed. If a split is still empty, the build fails before publishing. The CLI uses a fixed seed.
This version does not implement temporal cutoffs or semantic near-duplicate detection.

Duplicate normalized prompts are rejected across the entire dataset, including within a split;
conflicting target labels also fail. Mapping, permissions, leakage and integrity checks complete before
the dataset is published. Inputs must be text; JSON-match answers may be structured JSON or serialized
JSON strings. Keep final test examples untouched while choosing prompts, recipes and thresholds.

The dataset package contains:

| File | Use |
| --- | --- |
| `manifest.json` | Content identity, source approvals, field mapping, metric, split counts and hashes |
| `train.sft.jsonl` | Existing TRL SFT runner format: prompt/completion |
| `train.dpo.jsonl` | Optional prompt/chosen/rejected preference pairs |
| `dev.eval.jsonl` | Development selection, in the existing evaluation format |
| `test.eval.jsonl` | Held-out evaluation, in the existing evaluation format |
| `lineage.jsonl` | Source snapshot/record hash, entity group and split per case |

These files are customer data. CLI summaries print counts/hashes rather than examples, but the package
contains raw approved content and must remain in its customer storage boundary. New artifact directories
and files use restrictive permissions; the tool does not reconfigure permissions on an existing store.
Keep output stores outside imported document/repository trees to avoid ingesting your own artifacts.

Set the evaluation runner's metric to the manifest's metric and use its file SHA-256 when creating
training/evaluation plans. See [training](training.md) and [evaluations](evaluations.md). A dataset's
evidence label remains a declaration, not proof that a customer workload or live model has been tested.

## Next delivery steps

Compare prompted/retrieval baselines before tuning. Then run a bounded LoRA experiment, load the exported
artifact, re-evaluate, and qualify the customer-VPC path. See [platform priorities](platform-plan.md).

## Start without a reference answer

In **Data → Upload and train**, drop a CSV, TSV, JSON or JSONL file, or
paste the rows. If you have only a list of independent questions, keep the
header and choose **Use independent questions**. Studio groups repeated
questions together. If several questions relate to one case, include a case
ID instead so one case cannot end up in both training and evaluation.

For example, try [this fictional support export](../examples/datasets/support-inbox.csv).

1. Select **Inbound** for **Primary input** and **Case ref** for **Group by**.
   Leave **Approved answer** at **No answers yet**. If Studio picked a status
   column, you can clear it here.
2. Choose **Facts** under **Supporting facts**. Review the messages with
   **Next**. Six requests have usable text. The last contains an email address
   and is excluded. Leave out staff notes, contact details and answer keys.
3. Select **Create answers** to start a local review. To adjust the fields,
   use **Map columns** before writing or drafting. Without a facts column,
   you can [match a second file](#match-requests-to-a-second-file) by the
   selected ID, including a custom header like `Case ref`.
4. Write a reply or [review two model drafts](#draft-replies-for-review).
   Only the selected request and any included facts go to the drafting model.
   Saving reviewed examples requires separate approval.

Studio recognizes these layouts automatically.

| Columns | What to do |
| --- | --- |
| `prompt,group` | Write a reply, review model drafts or skip the request. |
| `prompt,group,context` | Preview the facts for each request before choosing whether to include them. |
| `prompt,group,reply_a,reply_b` | Pick the better reply, mark both or neither, or write your own. |

Keep related requests in the same group. JSON and JSONL can mix requests
with and without reply pairs, including when you map facts. A request
missing both reply keys accepts a written answer. A
draft that requires preference pairs offers to skip that request. A record
with only one of the two reply keys opens the standard column mapper. Try the [six fictional support requests](../examples/datasets/replies-to-rank.csv)
and close the review before saving if you only want to explore it. Studio
treats uploaded files as company data. A synthetic-only workspace can
preview these rows locally.

The browser checks the inputs, randomizes which side each candidate appears
on and keeps choices in this tab. Use **Undo last choice** to go back.
After three choices, **Review so far** lets you inspect a partial dataset.
Continue reviewing or pick what to keep. Unreviewed, skipped and tied
requests stay out. A strict preference keeps a chosen and a rejected reply
if the workspace permits pairs. **Review answers** keeps only the selected
or written answers for supervised training. A rewrite never creates an
implicit ranking. Use three or more distinct groups to continue.

Review the resulting rows and provide a reviewer, approval reference and
permission to save. Choosing replies alone grants no training rights.
Human feedback for reward training needs a separate confirmation.
The existing upload API, data checks and training approval still apply.
Exact match can reject an equally good paraphrase, so use human review to
judge open-ended quality. A successful grader check only confirms that the
saved examples run through the grader.

### Review two replies from a file

In **Data → Upload and train**, open the [eight fictional cases](../examples/datasets/replies-with-facts.csv).
Choose **Review two replies** even if Studio suggested **Status** as the answer.
With named pairs like `reply_a` and `reply_b`, Studio can open review directly.
Use **Back to columns** if you want to predict status instead.
Map **Inbound** to the request, **Case ref** to the group, and **Baseline** and
**Challenger** to the two replies. Select **Facts** to include the same context
with both options. Check the preview, then select **Start review**.

Pick the better reply for each of the first six cases. Mark **Both work** for
the seventh. For the last case, edit a reply to say the return is still under
inspection. You can review six preference pairs or seven supervised answers.
If a model helped draft the uploaded pairs, mark that at review. Files remain
in the browser until you approve the upload.

### Practice a change in the customer's request

Save the supervised answers from the example above and choose **Add follow-ups**.
Try **Written replies only**. If the original case involved a callback, explain
what you can do in writing. Skip any situation that does not fit. You can write
an answer yourself or, where enabled, approve a request for two model drafts.
Review your answers and choose **Save training version**. The new version keeps
the original development and test files. Starting training is a separate step.

[See how follow-ups are generated and reviewed](training-loop.md#add-follow-ups-to-free-text-replies).
For open-ended answers, use blind human comparisons to check quality. A different
wording can be just as useful even when an exact-match grader rejects it.

### Include the facts that a reply depends on

Try [six fictional requests with facts](../examples/datasets/requests-to-enrich.csv).
Use **Previous** and **Next** to inspect the combined messages in your browser.
For example, the refund request includes when the refund was issued and how
long the bank may take. Leave out identifying details and reference answers.

- **Add row context** appends one space and the matching facts to each
  prompt. The same message appears during review, goes to the drafting model
  if you approve it, and becomes the input of any retained training or
  evaluation example. Group identifiers stay out of model requests.
- **Use prompts only** excludes the entire column. If any usable row has
  missing, multiline, non-text or flagged context, or the combined prompt
  exceeds 4,000 characters, Studio identifies the row and withholds all
  context. Fix the file or continue with prompts alone.
- **Map columns** lets you change the selection before the first choice.
  Use **Review two replies** for [unranked drafts with extra columns](#review-two-replies-from-a-file).
  For approved answers use the regular importer.

Selecting a layout makes no network request. Use **Change file** to start
over before saving. To measure quality after training, use different groups
of tasks in [Reviews](paired-workflow-comparisons.md#add-facts-to-each-request).

### Match requests to a second file

When the question and the facts live in separate exports, Studio can match
them in your browser. Only include facts available at the time of the request.
Keep reference answers, later outcomes and personal details out of the context.

1. In **Data → Upload and train**, open [support-requests.csv](../examples/datasets/support-requests.csv).
   It contains a question and a case ID. You can also use **Reviews → Replies →
   Compare prompts** for an independent evaluation.
2. Before writing a reply or changing the prompts, choose **Match a second file**,
   then **Choose context file**. Open [support-records.csv](../examples/datasets/support-records.csv).
   The columns are `case_id` and `context`. Each file can be a CSV, TSV,
   JSON array or JSONL export up to 1 MiB and 1,000 records. Comparisons
   support up to 25 requests.
3. Check the preview. The six requests match six records in a different
   order. The extra record stays out. Use **Next** to see the refund request
   on row 3 paired with the bank timing on context row 7.
4. Select **Use matched context** to include the facts, or **Back to requests**
   to leave them out. You can remove the context before drafting or making
   a choice. Upload, model requests and training still need separate approval.

For your own exports, use one shared ID column such as `ticket_id`, `order_id`
or `group`. Multiple questions can use one record. Use the same column name
in both files and one record per ID in the second. ID values must match
exactly, including case and leading zeros. Quote long numeric IDs as text.
The second file contributes only the `context` column. If a request has no
match, an ID is duplicated in the second file, or matched facts fail the
checks above, Studio leaves every prompt unchanged. Correct the rows shown
and choose the file again. Always review the matched facts before using them.

### Draft replies for review

Try [six fictional requests](../examples/datasets/requests-to-draft.csv) in
**Data → Upload and train**. You can write replies offline. To get suggestions,
choose **Draft replies with a model**, pick a funded endpoint, then check the
prompts you have permission to send. Studio shows up to ten distinct pending
requests at a time. Check the destination, data policy, selected row numbers
and total budget hold before choosing **Approve and send**.

Each selected prompt goes to the chosen model in a separate request for two
alternatives. This includes the facts if you selected **Add row context**
or **Use matched context**.
The file, group IDs and other rows stay in the browser. The
provider can charge for an unusable response. The hold is an allowance
reservation and actual charges may differ. **Stop after this request** leaves
earlier drafts available. A failed request stops the batch. Check request
history before sending that prompt again.

Review the facts and the right to use the replies for training. Choose a
winner for preference training, edit a draft for supervised training, or
skip the request. Both options come from one model. This step supplies
candidates only. It never grades the model or approves an upload. Measure
performance on independently reviewed tasks.

Supervised and preference runs using exact text grading can reject a
useful paraphrase. After checking an upload, choose [Compare replies
blind](paired-workflow-comparisons.md#review-replies-without-a-single-right-answer)
to rate two models on the same development questions. Each question costs
up to two calls. You review the budget and capture settings before starting.
If you only have prompts, start in [Reviews → Replies](paired-workflow-comparisons.md#check-whether-one-exact-answer-is-enough).

Drafting requires operator access, a workspace that accepts company
uploads and a direct endpoint with available budget and no content
capture. A private training account does not make another provider
private. Check the destination separately. Provider retention rules
still apply. A synthetic-only workspace can review examples locally.

For the API, send one `POST /v1/data/reply-drafts` per approved prompt.
Use a new `request_id` (UUID), the `prompt`, the endpoint name as
`model`, `endpoint_digest`, `budget_digest` and `approve_one_request: true`.
Use the current values from `GET /v1/inference/endpoints`. Include
`X-Faraday-Profile-SHA256` for a connected customer compute account.
The result includes `request_id`, `model`, `model_requests` and two unranked
`replies`. Request IDs are single use after admission. A separate reviewed
upload can mark assisted rows with `model_assisted: true`. Studio does this
for retained rows that used the drafting tool. The declaration stays in
the source snapshot and is excluded from training and evaluation inputs.

## From a spreadsheet to an AWS run

Studio's **Upload and train** action is available in Data, Training and Evaluations. Use a workspace
dedicated to the organization. Operators in the same workspace can inspect stored data.
The browser parses flat records and displays exclusions locally. The authenticated
`POST /v1/data/reviewed-uploads` endpoint receives a projected dataset, never a workbook.
The input includes `name`, `project`, `evidence_kind`, `approved_by`, `principals`, `rights_ref`,
`approved_for_training_and_evaluation: true` and `rows`. Each row has a unique integer
`row`, a `prompt`, an `answer` and a `group` (a lowercase SHA-256 hex digest).
Keep IDs stable between related examples. A hash can be guessed for simple IDs.
Do not put personal information in prompts or answers. Include at least three groups.

The response contains a snapshot and dataset summary. Structured JSON answers use JSON
comparison. Other answers use exact matching, best suited to short classifications.
Studio checks the saved partition with [a temporary grader run](training-loop.md#check-the-grader).
Use the same dataset ID with `POST /v1/managed-runs/prepare` (method `sft`, dataset metric),
then explicitly submit the quoted request to `POST /v1/managed-runs`. Generation limits
and the quality gate still apply. A tiny test split is useful for plumbing checks only.

Synthetic-only AWS profiles reject company uploads. To allow supervised training in a
dedicated workspace that also runs synthetic Harbor workflows, provision a new reviewed
profile with `compute.aws.synthetic_only` false and `compute.aws.customer_sft_only` true.
This restricts company training to dataset SFT. Harbor, preference and reward runs
remain synthetic under this policy.

For SFT and DPO on your own AWS account, use the
[reviewed preference setup](customer-compute.md#use-reviewed-preference-pairs-on-aws)
with `--reviewed-dpo` on a new profile. Each pair requires an approved answer
and a rejected reply. This option limits training to these two methods.

For a separately authorized mixed workspace, set `compute.aws.synthetic_only`
and `compute.aws.customer_sft_only` to false and `compute.aws.customer_preferences`
to true on a new reviewed profile. Preserve the tenant, project, spending controls
and dataset review. For DPO, add a `rejected` column to each chosen answer.
Reward training requires human review with evidence. GRPO requires the completed
human reward run for that same dataset. Company Harbor tasks, raw traces and
unreviewed uploads are excluded. Existing SFT-only profiles retain their scope.
Use `training_catalog` to check the active policy and compatible models before
requesting a quote. No profile setting replaces data authorization.

## Import ERP-Bench in Studio

Download [ERP-Bench 1.0.0](https://hub.harborframework.com/orgs/agentic-labs/datasets/erp-bench)
with the Harbor CLI.

    harbor download agentic-labs/erp-bench

Open **Data → Upload and train → Choose ERP-Bench folder**. Select the entire
download, or drop the folder or a ZIP (up to 64 MiB). The
[repository ZIP](https://github.com/agentic-labs/erp-bench/archive/refs/heads/main.zip)
also works. Studio uses the standard tasks when both the standard and UI versions
of a scenario are present. A single folder lets you inspect a task. Saving requires
at least three independent task patterns.

Studio scans the files in your browser and shows how many tasks it has read.
Choose **Cancel import** to stop or **Choose another file** to replace the
current selection with a ZIP or data file. To switch to a folder, cancel first.
Opening a different workspace cancels the import. Nothing is saved during preview.

Choose **Read orders** for the order count, units and earliest deadline, or
**Audit a plan** for stock, purchases, builds and unmet demand. The latter includes
proposed quantities as input. Open a task to review the exact prompt and expected JSON.
Studio checks the brief against the scenario and matches allocations by customer
reference, quantity and deadline. A missing file or inconsistent plan stops the import.

Review and approve the examples to save a dataset. Each task pattern stays together
in one split. Only the pinned public set of 300 projected tasks is recognized
automatically as synthetic. Modified or partial imports follow company data controls.
Files stay local. Studio sends the reviewed rows and approval details to the workspace.

These exercises measure structured order reading and plan arithmetic. The original
ERP-Bench score requires an agent operating Odoo and the benchmark's own verifier.
Studio never starts Odoo or runs uploaded scripts.

## Review where an upload is used

Open **Data → Datasets** and select the original dataset. Under **Data permissions & sources**, choose **Review source use**. Open an active run to inspect it, or choose **Download report** to keep a JSON copy. Studio checks again when you open the withdrawal confirmation. An incomplete scan never prevents you from withdrawing approval.

An operator can request the same report with `GET /v1/data/datasets/{dataset_id}/impact`. It links the exact source snapshot to prepared datasets, generated variants, retained evaluation environments, managed training runs, checkpoint digests and serving sessions. It includes the declared approver, run submitters and the first withdrawal decision. Approval does not establish legal ownership. A null retention date means Studio has no scheduled deletion for this upload.

Studio records file authorizations from this release onward. These include requests for data, adapters and model weights. They do not confirm a completed transfer. Review earlier downloads, backups and external copies separately. Keep the report private because it contains project names, operator identities and internal IDs.

## Withdraw approval for a reviewed upload

In Studio, open the original dataset under **Data → Datasets**. Expand **Data permissions & sources**, choose **Withdraw upload approval** and confirm. The confirmation applies to that exact source snapshot in this workspace, including versions with added training rows and evaluation environments built from it.

Operators can also send `POST /v1/data/datasets/{dataset_id}/withdraw` with
`{"snapshot_id":"<original snapshot ID>","confirm_withdrawal_and_stop":true}`. Read the snapshot ID from the original dataset manifest's `sources[0].id`. A repeated request keeps the first actor and timestamp.

Studio retains the original files and history for audit. New managed training submissions, grader checks and downloads that depend on this snapshot are blocked. This includes submissions based on earlier quotes. At the next permission check, the controller starts stopping active managed runs that use the snapshot. This can discard training progress. Check the run's cleanup status. Withdrawal cannot recover prior compute charges, recall exported copies or identify a separate import as the same data.
