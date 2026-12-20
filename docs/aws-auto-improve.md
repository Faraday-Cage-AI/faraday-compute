# Auto improve on AWS

Open **Training → Drafts**, resume a draft labeled **AWS SageMaker**, then select
**Review trials**. Check the GPU, region, time limits, trial settings and dollar
hold. **Start paid AWS trials** submits one job. Reopen the draft to follow it.
If an acknowledgement is lost, Studio checks the same job after restart.
It never submits a replacement automatically. A recommended adapter still
requires evaluation and a separate deployment decision.

The AWS path supports a single prepared **synthetic LoRA SFT** draft on one
`ml.g5.4xlarge` (A10G, default) or `ml.g6.2xlarge` (L4). Set the preset job's
`instance_type` and verify the matching regional hourly training price before
building the package. Other profiles keep the [local workflow](auto-improve.md).
Studio calls a private, versioned Lambda through IAM. SageMaker runs the search
in one network-isolated job. Studio needs no Kubernetes access. No public
function URL, inbound network listener or permanent GPU is required.

### Required checks

Optional [required cases](auto-improve.md#cases-that-must-pass) travel in
the private training bundle. Use only reviewed synthetic inputs and answers.
The preview shows the count. Include the extra scoring time in the runtime
limit and rebuild the package if any case changes. The dispatcher and Studio
receive only the aggregate results.

## When AWS access expires

If the start response is lost, Studio reads the approved run ID.
**Check original run** repeats that read if the service is still unavailable.
If SageMaker cannot yet confirm the job, `status_issue` is `aws_unconfirmed`.
An unconfirmed job may still be billable. Studio keeps the last verified state
and checks the same job again. Verify its name in SageMaker before considering
a new plan. A confirmed stopped or failed worker needs separate review.

If the operator can no longer read a submitted job, Studio shows **AWS updates
paused** and its last known phase. A job can keep running and incur charges
while access is unavailable. Refresh the operator host’s AWS session or
restore its existing permission to invoke the pinned dispatcher. Studio polls
the same run every 15 seconds while this warning is visible.

In HTTP and MCP, `status_issue` is `aws_access_required` during this interruption.
Treat the phase as historical. Read `improvement_status` with the same
`run_id` again after access returns. This check never submits a replacement.
Studio keeps the last verified progress on disk and drops the warning on a
successful refresh. A failed preview still blocks approval.

## Optional order inputs

Set `"order_balance": "v1"` in both the request and the operator's AWS preset for
supervised order decisions with exact match scoring. Studio shows the preset on
review. The MCP preview accepts the same field. Leave it out for normal text.

Each prompt must contain exactly four fields, for example
`Stock 12 | Reserved 2 | Order 6 | QA B` or the equivalent JSON object.
The input keeps the four fields and adds the signed balance (+4 here).
The base model and every candidate get the same inputs. Labels stay separate.
Review rejects ambiguous inputs and equivalent orders repeated across training
and development. The final test set stays out of the job. The artifact records
the recipe so Faraday's trained model server applies it to one raw order per
user message with thinking off. External adapter consumers must apply the same
format using `faraday_compute.local_lora.orders.format_order`. Always supply
`trained_grades` from the verified receipt's `training.order_grades`. Stop on
unsupported inputs and route them for human review.

Studio and MCP show which grades actually occur in training. A valid uppercase
letter alone does not establish coverage. Preview blocks development inputs with
unseen grades. Trained serving rejects unsupported grades before generation.
Old order receipts without coverage remain inspectable but require rebuilding
to use that server. Even a perfect confirmation score says nothing about grades
missing from the confirmation set.

For order plans, add `?coverage=true` to `POST /v1/improvements/preview` or
`GET /v1/improvements/{run_id}`. Studio and MCP show the same `order_coverage`
summary on preview and after a completed decision. `single_example_grades`
lists grades seen exactly once in training. `missing_confirmation_grades`
lists trained grades absent from the separate confirmation split. For example,
`"DQ"` means grades D and Q. Empty strings mean no gaps of that kind.
These checks describe the split even if the run stopped before confirmation.
They exclude required cases and the final test. A missing summary means coverage
could not be verified. The run ID and saved approval stay unchanged.

Add reviewed examples for rare grades and check them on independent orders
before use. Keep final test orders out of training.

## Prepare the operator

Start from a clean, reviewed checkout. Use a private staging directory outside
the repository. Configure `FARADAY_DATA_DIR`, `FARADAY_TENANT` and
`FARADAY_IMPROVEMENT_PROFILES`. Choose one existing synthetic dataset draft.
Use its current ID and digest in a request file, for example

```json
{
  "draft_id": "11111111-1111-4111-8111-111111111111",
  "draft_digest": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "trials": 3,
  "patience": 3,
  "min_accuracy_pct": 80,
  "max_p95_ms": null
}
```

Add a source-specific SFT profile with the exact model choice, tenant, project,
dataset ID and verified base model SHA-256. Set `base_model_path` to
`/opt/ml/input/data/model`. Use a fresh job name with 20 random lowercase
hex digits following `fc-auto-`. The function has the same name and version 1.
Set the profile's `aws` field as follows, substituting the actual account,
job and the entire request object for the empty preset.

```json
{
  "function_arn": "arn:aws:lambda:us-east-1:123456789012:function:fc-auto-0123456789abcdef0123:1",
  "job": {
    "region": "us-east-1",
    "job_name": "fc-auto-0123456789abcdef0123",
    "runtime_seconds": 1050,
    "hourly_usd": "2.03",
    "hold_cents": 73
  },
  "preset": {}
}
```

Allow at least 60 seconds between the profile worker timeout and the AWS
runtime limit. Confirm the current price, account quota, storage overhead
and remaining budget before preparing the job. Reserve the hold in the
operator's budget ledger before deploying the stack. The builder checks
the provided rate and a buffer. It cannot check the actual invoice, enforce
an account-wide budget or guarantee capacity. Provisioning time and storage
can add cost.

The sample rate is illustrative. Pin the verified `hourly_usd` as a decimal string in
the job before review. The builder rejects a different deployment rate. Studio and
MCP show the [SageMaker stage](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_DescribeTrainingJob.html)
and keep the budget hold separate. With the rate and billable seconds available,
the explained status (`?explain=true`) and MCP report include `estimated_compute_usd`
for this single instance. This equals the hourly rate times billable seconds divided
by 3,600, before credits and excluding storage and other services. Older presets
without a rate keep reporting seconds only. Existing pinned dispatchers keep their
original phase detail until the next job is prepared.

Create a separate deployment file with these operator-owned fields.

| Field | Value |
| --- | --- |
| `bucket` | Same-region private S3 bucket with public access blocked |
| `prefix` | Slash-terminated staging namespace, e.g. `pilot/` |
| `model_prefix` | Separate slash-terminated prefix containing only the pinned model files |
| `image` | Digest-pinned training image in the account's regional ECR registry |
| `training_role` | Existing SageMaker execution role ARN scoped to the image, model, inputs and outputs |
| `hourly_usd` | Current on-demand SageMaker training price for this instance and region |

```sh
umask 077
uv run python deploy/aws/improvement/build.py request.json deployment.json /private/path/job
```

The builder reads only the selected training file and development cases for
the payload. Final test examples stay out. Review the packaged source, inputs,
`spec.json`, IAM statements and `template.json`. Confirm the training role can
read the pinned model, training code and data, and write the configured outputs.

## Deploy and verify

1. Upload the contents of `objects/` to the private bucket with relative keys
   preserved, server-side encryption, and conditional creates. Check the hashes.
   Restrict writes to the deployment identity. Never overwrite a staged job.
2. Validate and create the generated CloudFormation stack in the job's region
   with `CAPABILITY_IAM`. The new Lambda role can read these exact input and
   result objects, pass the one training role to SageMaker and create, tag and
   describe one named job. Verify the pinned version ARN and code digest against
   the release. A deployment alone starts no training.
3. Give the Studio service identity only `lambda:InvokeFunction` for that
   version. A workstation can select an existing AWS profile with
   `FARADAY_IMPROVEMENT_AWS_PROFILE`. Credentials stay with the operator.
   An expired workstation login pauses remote reads. The job keeps its AWS
   time limit and can be checked after reauthentication.
4. Test the draft preview through Studio or MCP before approving a paid run.
   The AWS dispatcher accepts only the preconfigured run ID and exact hold.
   A credential with direct invoke access is itself an operator credential.
5. Check the terminal state in SageMaker. Reconcile billable seconds against
   the hold and AWS billing. Preserve verified output under your retention policy.
   The result contains aggregate trial history and, on recommendation, the
   selected adapter and its bound training receipt. The worker verifies the
   exported copy with `verify_adapter`. Repeat this check before reuse.
6. Remove the staged job inputs by exact version after completion. The stack
   can be retired after Studio caches the terminal record. Retire the matching
   profile or replace it with a freshly reviewed preset for another run.
   Never reuse a job name or repoint a pinned function.
