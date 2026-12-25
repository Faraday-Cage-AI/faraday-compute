# Bring your own compute

Per Datta's Dec 21, 2026 product brief following the customer engineering
lead's question during the Dec 21 call at 15:13 ET, a team can choose where
its training, evaluations and managed inference run. Keep the existing Faraday
operator to use Faraday compute. Connect a dedicated operator to use an account
your team controls. Each operator accepts one reviewed placement at a time.

## Connect a workspace

1. Open **Training → Bring your own compute**. Choose your provider and the
   project that owns the examples. Check the [operator requirements](#what-the-operator-checks)
   for your existing account or cluster. Set the subscription or project
   variable shown in Studio for AKS or GKE.
2. Select **Create profile**. Copy the command and run it in a private directory
   on the dedicated operator. Have the approved local model folder, worker
   image digests, storage details and spending limits ready. The prompts
   create `profile.json` after your review. Keep credentials, tokens and
   kubeconfigs out of the file and browser.
3. Select **Check file** to repeat the offline checks. A `profile_checked`
   result confirms the file and selected destination. The next step checks
   provider access.
4. Choose **Connect operator**. Run that command on the dedicated operator
   with its workload identity. This checks the destination and writes a
   private `customer.json` via `--out`. It does not create a cluster, allocate
   a GPU, move a dataset or activate the profile.
5. Mount the file read-only and set `FARADAY_MANAGED_PROFILE` to its path.
   On a new operator, keep `FARADAY_APPLY_ENABLED=false` and restart with the
   existing workspace database and data directory. In **Training**, look for
   **Setup only** and confirm the project and account suffix. Choose the model
   and **Verify connection**. This performs provider reads without enabling jobs.
6. Confirm the inference budget in **Training** or **Budgets**. If it is missing,
   choose **Set up budget** and enter the approved allowance, per-request hold,
   concurrency and review reference. Studio uses the profile's project and budget
   name. Creating this budget starts no jobs. The allowance is immutable and
   separate from GPU time and any monthly cap. In **Budgets → Compute allowance**,
   confirm the account suffix and [check the operator's workspace](workspace-budgets.md#check-the-connected-account)
   before setting the monthly limit.
7. After verifying isolation, permissions and prices, the infrastructure owner
   can set `FARADAY_APPLY_ENABLED=true` on the dedicated operator. Restart it,
   select **Refresh profile** and verify the connection again. If you prepared
   examples in setup, choose **Upload and train → Use saved data**.
8. Review a small synthetic job and its full estimate. With explicit budget
   approval, test training, evaluation, inference and Stop. Confirm resource
   removal and reconcile the hold before enabling customer data.

### Check the cost before uploading

Open the connected account in **Training** or run
`faraday managed training-minimum` on the configured operator. Both work
during setup. The CLI uses the workspace in the connected profile, even if
the operator also has a Home workspace. It only reads the local ledger.

For a new guided LoRA run, check the [minimum hold](workspace-budgets.md#check-training-limits-before-upload)
against the GPU allowance and both monthly caps. The check uses your configured
rates before credits. It does not reserve a GPU.

### Before enabling jobs

Setup mode applies to a bound customer profile. It holds the operator lock
and leaves the managed dispatcher off. It cannot take over active runs.
If a restart reports active work, recover it on the original enabled operator
and confirm cleanup before switching modes. A generic profile and an
AWS-only host retain their existing restrictions.

During setup you can save permitted rows and a separate evaluation copy in
the bound project. The upload includes the reviewed profile digest. Check
the data policy shown in Studio. Kubernetes setup accepts synthetic examples
only. Starting new managed training or serving requires an enabled operator
and a separate approval. Other previously configured services and inference
endpoints have their own controls.

`GET /v1/managed-runs/catalog` reports `customer_setup_only: true` together
with `available: false`. A successful verification also reports
`customer_setup_only: true` in this mode. An unavailable controller without
that marker needs recovery.

### Workspace identity

Home uses `--workspace home` and the operator's `FARADAY_TENANT`. A named
workspace must already exist. Use its ID as both workspace and tenant. The
named connection does not give Home or another workspace its compute rights.

If the connection drops while saving, Studio checks the stored budget.
For an attachment, it checks the endpoint itself. **Check status** repeats
the check without resending the change. Keep your upload open. If the saved
settings differ, review the existing budget before approving a run.

## Create a profile without editing JSON

For example, to prepare the first model in the Home workspace of tenant
`demo`, run these commands in order on the operator. Use the values from
your own Studio connection.

```sh
faraday managed init-profile --provider aws --workspace home --tenant demo --project orders
faraday managed connect ./profile.json --provider aws --workspace home --tenant demo --project orders --check-local
```

These steps run offline. The first command offers one GPU per run, LoRA SFT
and synthetic examples by default. It computes a digest of the local model, leaves the
files in place, and previews the default compute hold before credits, including
any cleanup allowance and per-run overhead. Requests and storage are separate.
A warning about a low limit leaves your limit unchanged. Saving reserves nothing.

- For AWS, use training and serving image URIs with digests in the same
  regional ECR registry. Check the account suffix. Supply the three role
  names or ARNs, the bucket, prefix and approved instance types.
- For clusters, use the reviewed context, namespaces, storage claim, operator
  pod label and pool labels. Confirm isolation only after qualifying it.
  For AKS and GKE, use the same subscription or project at connection time.

The command creates a private file and refuses to overwrite an existing one.
The generated file records its intended destination and a checksum of the
settings. If either changes, repeat setup in a fresh directory. The checksum
helps detect accidental changes. Keep the file under operator control.
Only mount the verified `customer.json` on the running operator.

For multiple models, other training methods or custom limits, use **Set up
manually → Download profile.json** instead. Replace all placeholders, check
the model license and approval references, then use **Check file** and
**Connect operator**. A manual template has no destination checksum.

### Train on reviewed company examples

Choose **Allow reviewed company examples** before copying **Create profile**.
Switching project or provider resets this choice. The operator must confirm the
project and data path and supply an approval reference covering both compute
and company data. Use a fresh profile name and directory if upgrading a
synthetic setup. Finish any active jobs before replacing a connection.

For supervised training alone, keep `--reviewed-sft` in all three commands. On AWS
with an approved `orders` project, after checking the model and rate card,
the sequence is

```sh
faraday managed init-profile --provider aws --workspace home --tenant demo --project orders --reviewed-sft
faraday managed connect ./profile.json --provider aws --workspace home --tenant demo --project orders --reviewed-sft --check-local
faraday managed connect ./profile.json --provider aws --workspace home --tenant demo --project orders --reviewed-sft --out ./customer.json
```

The last command checks the provider. Mount the resulting file read-only and
verify the connection below. Check that the catalog shows `reviewed_sft_only`
and `customer_uploads` before sending company examples. SageMaker uploads
recheck the workload identity and storage. AKS, GKE and other Kubernetes
operators also require enabled jobs, isolation and a matching storage claim.

In **Upload and train**, review each prompt and approved answer, confirm the
rights to train and evaluate and review the split. Saving a separate evaluation
copy requires its own approval. This option supports supervised text training.
Preference pairs, traces and unreviewed sources are excluded. Check the quote
and account before approving any GPU work. The choice does not grant access to
other projects or authorize an external model comparison.

### Use reviewed preference pairs on AWS

If your team can use both accepted and rejected replies, choose **Allow
reviewed company examples** and **Include rejected replies for DPO** during
AWS setup. This creates a new SageMaker profile for LoRA SFT and direct
preference optimization (DPO). Existing connections keep their original scope.
Changing the project or provider clears both approvals.

In a fresh directory, use the same project and `--reviewed-dpo` throughout.
Leave `--reviewed-sft` off. The operator must confirm the approval covers
both replies, the account and this project.

```sh
faraday managed init-profile --provider aws --workspace home --tenant demo --project orders --reviewed-dpo
faraday managed connect ./profile.json --provider aws --workspace home --tenant demo --project orders --reviewed-dpo --check-local
faraday managed connect ./profile.json --provider aws --workspace home --tenant demo --project orders --reviewed-dpo --out ./customer.json
```

Mount the verified connection and check `reviewed_dpo`, `customer_preferences`
and `customer_uploads` in the catalog. In **Upload and train**, use a
`prompt` and an approved `answer` for SFT. Add a distinct `rejected` reply
for every row to get a DPO quote. Keep examples from the same case in one
`group`. Review the pairs and the split before saving. Then check the AWS
account, model and budget before starting a run. Reward models, GRPO and
raw traces remain outside this approval.

### Continue an upload after activation

During setup, a reviewed Kubernetes profile lets you preview a company file
in the browser. Only synthetic examples can be saved until the operator
enables jobs. Leave the preview open. After the operator restarts, select
**Refresh profile** in the upload. Studio checks the same account, project,
profile and workspace permissions. You still need to review and approve
the rows before sending them. If any destination changed, check the new
connection in Training before starting another upload.

For saved examples, select **Refresh profile** in Training and open
**Upload and train → Use saved data**. The refresh keeps loaded datasets
and reads the current upload rules without starting a job. API clients
can use `GET /v1/managed-runs/catalog?include_workspace_policy=true` for
the same settings. Check both the workspace policy and the compute profile.

## Check the live connection

Open **Training**, expand the account and check its provider and account suffix.
**Refresh profile** reloads the operator's configuration. An operator or admin can
select **Verify connection** to check provider access now. The result shows when
the check ran. After a failure, fix the role, storage or cluster settings and
try again. No examples are uploaded, no budget is reserved and no GPU starts.

- On AWS the operator verifies its account and role, the expected bucket owner,
  region, public access blocks and default encryption.
- On Kubernetes it checks the context, isolation requirements, namespace identity
  and shared volume. For Azure and Google Cloud it also checks the provider
  account on both GPU pools.

The provider determines credit eligibility and GPU availability separately.
A successful check does not guarantee either.

To check from the operator host, use the workspace and profile digest returned by
`faraday managed connect` with the operator's own provider identity.

```sh
faraday managed verify-connection ./customer.json --workspace home \
  --profile-sha256 "$PROFILE_SHA256"
```

For the running service, review `GET /v1/managed-runs/catalog` in the same
workspace. Send `POST /v1/managed-runs/verify-connection` with an empty body and
`X-Faraday-Profile-SHA256` set to the reviewed `compute.profile_sha256`. On a
409, refresh the profile and check the destination before retrying. Never
supply provider credentials in the request.

The operator checks the destination again before reserving budget for a new
customer run or saved-model session. An exact retry of an existing submission
can recover its receipt during a provider outage. On SageMaker the worker also
rechecks before staging new inputs or submitting a new training job.

## Check GPU quotas on a customer AWS account

In **Training**, open the connected account and select **Check GPU quotas**.
A direct link such as `/studio/training?workspace=ws-0123012301230123` uses
the signed-in member's access to that workspace. Replace the example ID
with the one from your workspace. No link grants access.

The quota check works in setup mode and after activation. It repeats the connection
check, checks the selected model files and reads two regional SageMaker
limits for each approved GPU type. A missing model can be fixed separately.

| Result | What to do |
| --- | --- |
| Zero | That use is blocked. Pick an approved type with a suitable limit or have the AWS admin review the quota. |
| Positive count | Check usage and available capacity before depending on that instance. Other jobs may already consume the limit. |
| No access | Ask the AWS admin to review the workload role's read permission. |
| Unknown | Check the account and Region in AWS Service Quotas. Retry after resolving connectivity, throttling or an absent value. |

Training jobs and real-time endpoints have [separate SageMaker limits](https://docs.aws.amazon.com/general/latest/gr/sagemaker.html).
The result shows the [applied account value](https://docs.aws.amazon.com/servicequotas/2019-06-24/apireference/API_GetServiceQuota.html).
Faraday never substitutes a public default. A verified connection only confirms
the destination and requested file checks. Inspect the two columns separately.
The check does not change placement, allocate instances, verify credits or
request an increase.

Run the first command on the operator for an offline IAM policy preview.
It prints private, account-specific ARNs. Only the AWS admin should decide
whether to grant the workload role that access. The second command performs
the live reads with the existing workload identity.

```sh
faraday managed quota-policy ./customer.json --workspace home \
  --profile-sha256 "$PROFILE_SHA256"
faraday managed verify-connection ./customer.json --workspace home \
  --profile-sha256 "$PROFILE_SHA256" --gpu-quotas
```

Allow access to the [regional Service Quotas endpoint](https://docs.aws.amazon.com/general/latest/gr/servicequotas.html)
and [`servicequotas:GetServiceQuota`](https://docs.aws.amazon.com/service-authorization/latest/reference/list_service-quotas.html)
on the listed quotas only. Training and model containers need no new permissions.
The normal connection and submission paths make no extra quota calls.

The API accepts `{"gpu_quotas":true}` on the same pinned verification route.
Include `"model":"your-model"` to check files too. Read
`gpu_quotas.region` and each entry in `gpu_quotas.instances`. Each
`instance_type` has `training` and `serving` values. Each value is an
integer count, `access_denied` or `unavailable`. No account, role, Region
or instance selection can be supplied by the caller.

## Check or install a model

In **Training**, expand the customer account, choose the model if there are
several, and select **Verify connection**. If the model is missing, open
**Install on the operator** and copy the command. Run it on the dedicated
operator with its shared storage mounted. No model files or provider credentials
pass through the browser.

Use an approved local Transformers snapshot with regular files. Review its
publisher and license, and run `faraday train inspect-model ./model` to obtain
the digest for the profile. After connecting, substitute your registered name,
workspace and profile digest below.

```sh
faraday managed install-model ./customer.json --workspace home \
  --profile-sha256 "$PROFILE_SHA256" --model orders --source ./model
faraday managed verify-connection ./customer.json --workspace home \
  --profile-sha256 "$PROFILE_SHA256" --model orders
```

The installer checks the operator identity and the connected storage. It verifies
the source against the registered digest, checks the staged copy and publishes
under `shared_root/models/<sha256>`. Allow space for a full copy. Repeating the
command reuses a matching installation. If existing files differ, the operator
must inspect them before proceeding. The installer never replaces them.

The verification API accepts `{"model":"orders"}` with the same profile header.
A successful provider check can still return HTTP 200 with
`status: "model_unavailable"`. Check `model_files.status` for `present`,
`unavailable` or `oversized`. The CLI exits unsuccessfully if the requested
files are unavailable. For SageMaker each input file must fit the operator's
5 GiB upload limit. To change the sharding, review the new digest and reconnect.

Verification, training quotes and admission check the layout, required files,
index references and sizes. They avoid reading all weight bytes. The worker
checks the full digest at staging. Missing files block new training before
reservation. If files change after approval, staging can fail and release the
run slot. Previously reserved amounts remain subject to charge review.
Reward models also require a matching `reward-manifest.json` and file list.

A saved merged checkpoint can still serve from its own archive. To look for
one after retiring a base model, use the Studio training preview,
`POST /v1/managed-runs/prepare?include_blocked=true` or MCP `quote_training`
with `inspect_only`. A `model_files` block prevents new training. If the
preview includes `saved_model`, review that checkpoint separately.

## Try the default synthetic profile

Open **Training → Upload and train → Try generated examples**. You can do this
before connecting compute, during setup or on a synthetic-only customer
connection. Studio requests 60 decisions using a fixed recipe. The request
contains no uploaded rows and uses no model calls. Each of 15 orders has four
variations. An order can ship when the available stock after reservations
covers demand and the quality grade is A or B.

Check the labels, data rights and destination. For a model that only supports
pairs, the sample includes a rejected answer. The rules supply both labels. They do not represent human
feedback. Approve the dataset and evaluation copy, then select **Save and build
evals**. The original sample keeps each order in one split. There are 36 training
rows, 12 development rows and 12 final test rows. This small sample tests your
setup. Use independent examples to measure production quality.

Once the operator enables jobs, open **Use saved data**, select the same ID and
choose **Check evals and cost**. Review the quote before approving a run.

Studio treats ordinary CSV uploads as company data, including files named
after the sample. If you edit any generated or built-in row, Studio also treats
the edited set as company data. On a restricted connection, undo all edits or
request a fresh sample. On a connection approved for company data, enter a
fresh approval reference. The API expects callers to declare accurate data
provenance.

## Use examples you saved before setup

In **Training → Bring your own compute**, choose **Project for training**
before creating or downloading the profile. Use `workspace` for examples saved with
**Save and build evals** before any operator was connected. All copied
commands include `--project` when you pick a project. They reject a profile
for another project before contacting the provider.

After setup, open **Training → Upload and train → Use saved data**. Pick the
dataset by name, project and ID. A version with approved training additions
appears separately, for example **+2 follow-ups**. Select it to see the original
dataset ID and split counts. Studio verifies both versions, including the source
snapshot, approval and unchanged development and test files. If the original is
unavailable, check its permissions in **Data** before continuing.

**Check evals and cost** rechecks source
permissions and the original split, then requests a fresh quote. This step
makes no model calls and reserves no compute. Review the account, budget
and limits before starting training. If the projects differ, connect the
operator for the original project. Studio leaves the data where you saved it.

### Continue in an MCP client

To return to a saved evaluation while training is disabled, open **Upload and train**,
choose the dataset under **Use saved data** and select **Check saved evals**.
Studio rechecks the original split and permissions without saving a second copy
or requesting a training quote.

On the saved evaluation, select **Use MCP**. Choose **Preview training** to
check the operator's default model, GPU and hold, or **Compare saved scores**
to read benchmark history for this dataset. Custom form settings stay in
Studio. Paste the copied prompt into a client connected to the same operator.
It includes workspace and tenant identifiers and hashes for the dataset,
development split and profile. It leaves out examples and credentials.

In setup mode, check the connection and repeat the prompt after activation.
If the operator reports a different account, project or split, reopen the
saved dataset in Studio and check it again before copying a new prompt.

## Check the first training quote

Per Datta's Dec 21, 2026 request after the customer engineering call, the
account and project stay fixed during setup. A connected worker still needs
an enabled inference budget. A paused budget can be reviewed and resumed.
If the name belongs to another project, have the operator correct the profile.
An enabled budget with zero requests remaining can still support a training
run that saves weights without serving when that option is available.

On a customer account, `GET /v1/managed-runs/catalog` returns the budget name
and `customer_budget.status` (`missing`, `wrong_project`, `paused`, `unavailable` or `ready`).
If the operator cannot verify the budget or its receipts, the catalog returns
`inference_budget_unavailable: true` and a null `inference_allowance`. The worker
can still be connected. New runs and requests against that budget are blocked.
Open **Training**, check active runs and stop idle workers. Ask the operator to
verify the original budget record and request receipts before retrying.
Only for `missing`, send an [inference budget](inference.md) to
`POST /v1/managed-runs/inference-budget` with the profile's exact project and
budget name. Set `X-Faraday-Profile-SHA256` to `compute.profile_sha256` from
that catalog. A changed profile, repeated header or existing budget returns
HTTP 409. Read the catalog again before retrying. No existing budget changes.

MCP `list_compute_targets` reports missing, paused or mismatched budgets
before upload. Follow `customer_preflight.studio_path` to the same workspace
and check `training_catalog` after setup. A quote still checks the actual
compute, serving and monthly limits.

### Compare compute costs before approval

Per Datta in Roma FC-19 and FC-63 on Dec 22, 2026, following the customer
engineering lead’s question on Dec 21 at 15:13 ET, show the payer and
estimate before credits. Open **Compute estimate** on the training review.
Each stage includes its full time limit and cleanup window. Training also
includes any one-time overhead. With automatic placement, training and
evaluation can use different GPUs. Pin one GPU to see a single estimate.

For example, a synthetic quote for ten minutes of training and fifteen
minutes of evaluation with thirty minutes of cleanup per stage came to
$1.63–$1.91 before credits. The operator still held room for up to $4 of
compute and $1 of requests at approval. Reviewing a quote reserves nothing.
Storage and shared infrastructure are separate. Actual charges depend on
the placement and usage. The quote cannot confirm capacity or credit eligibility.

**Save after evaluation** still includes evaluation. A reward model trains
without a serving stage. On AWS, an operator without a reviewed price sheet
shows the spending limits alone. Ask for [reviewed rates](#add-aws-hourly-prices)
to compare GPUs.

## Add AWS hourly prices

In the AWS connection panel, expand **Add GPU prices (optional)**. On the
dedicated operator, generate a blank rate file from your edited profile.
For an existing connection use `customer.json` in both commands.

```sh
faraday managed rates ./profile.json --template ./rates.json
```

Fill in the review date and both hourly USD prices for each instance before
credits. Use your approved [SageMaker price table](managed-aws.md#prefer-lower-hourly-prices).
The template contains only the region, approved instance types and placeholders.
The command keeps an existing edited file intact.

```sh
export FARADAY_SAGEMAKER_RATES="$PWD/rates.json"
faraday managed rates ./profile.json
```

This local check validates the file against your profile without a provider
request. Run `faraday managed connect` in the same shell. A configured file
that fails validation blocks connection before AWS is contacted. Mount the
file read-only and set the variable to its path in the operator environment
at startup as well. Select **Refresh profile**. **GPU prices loaded** shows the
date and rates in use. New jobs prefer lower rates when capacity allows.
Budget holds still use the approved ceiling.

Without the file, AWS connection and usage tracking still work. Session
prices remain unavailable until a charge is recorded. Cluster operators use
their own approved full hourly rate and need no AWS price file.

## What the operator checks

| Choice | Existing infrastructure and checks |
| --- | --- |
| AWS SageMaker | Follow the [AWS setup](managed-aws-setup.md). Use an auto-renewing workload role, execution and cleanup roles, approved ECR images and private encrypted S3 storage. The operator matches [caller identity](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetCallerIdentity.html) to the profile and checks the bucket owner, public access blocks, encryption and region. |
| Azure AKS | Use a qualified Kubernetes operator and set `AZURE_SUBSCRIPTION_ID` to the subscription UUID in lowercase. The operator checks node provider IDs in both GPU pools against the subscription. |
| Google Cloud GKE | Use a qualified Kubernetes operator and set `GOOGLE_CLOUD_PROJECT` to the project ID. The operator checks node provider IDs in both pools against the project. |
| Private Kubernetes | Use the same cluster checks without a cloud account assertion. Studio identifies the namespace by its UID suffix. |

For Kubernetes, set `FARADAY_KUBE_CONTEXT` to the exact context, mount the
shared artifact volume separately from operator state and qualify network
isolation before setting `network_policy_verified` in the profile and
`FARADAY_NETWORK_POLICY_VERIFIED=true` on the host. SageMaker-only operators
cannot connect a cluster. Configure read access to the namespace and PVC,
and permission to list nodes for AKS and GKE. Limit workload writes to the
reviewed namespace. Protect node and namespace labels from changes by tenants.

The namespace needs the `faraday.compute/tenant` label and the volume must
be Bound with ReadWriteMany. Their [Kubernetes UIDs](https://kubernetes.io/docs/concepts/overview/working-with-objects/names/#uids)
are pinned, so replacing either requires a new review. AKS and GKE need nodes
in both `faraday.compute/pool` selections at connection and creation time.
An empty pool or mismatched provider ID blocks new work. Keep
`kubernetes_customer_uploads` off until the data path has been approved.

## Upload and train

1. Open **Upload and train** and select a file. Check the input, approved answer
   and grouping. Verify the project and masked account before you approve.
2. Choose **Save and check evals**. Studio saves the reviewed rows, checks
   the grader and requests a quote. These steps allocate no GPU.
3. Check the operator's rate, the training and inference limits and the destination.
   Start the run only after reviewing the quote. Kubernetes uses the operator's
   GPU pools. Private uploads require explicit permission on that cluster.
   While the cluster is synthetic-only, use a synthetic example instead.

For company data on a customer account, direct uploads require the catalog's
`compute.profile_sha256` in
`X-Faraday-Profile-SHA256` on `POST /v1/data/reviewed-uploads` or
`POST /v1/data/eval-suites`. Studio sends it on managed uploads. MCP uses
the checked catalog for company rows. A stale or repeated header returns
HTTP 409. Refresh the destination and review again before retrying. The operator
rechecks the bound namespace, volume and cloud pools before saving company rows
and again before copying the training file to shared storage.

## Stop and reuse a checkpoint

For new inference sessions and base or checkpoint evaluations, review
**Full session estimate** before approving a start. Studio lists approved
SageMaker instances in the order the worker will try them. A Kubernetes
workspace shows its pool rate. Availability can change the final placement.

Each estimate uses the full time limit (including startup), cleanup time
and one fixed overhead charge, before credits. The **compute hold** uses
the workspace ceiling and can be higher. Requests have a separate hold.
When the operator has no reviewed instance prices, use the hold as a limit.
An existing session keeps its limits and adds no new compute hold.

If prices change, choose **Refresh prices** and review the new estimate.
This check starts no GPU. Reopen the model if the compute profile changed.
This review follows Datta's request in Roma FC-63 on December 22, 2026.

On a connected customer cluster, choose **Save and stop the GPU** in
**Upload and train** to evaluate the new weights and stop the worker.
The operator keeps the original training output on the shared volume.

To check a saved language model from your MCP client, open the original
checkpoint under **Models**. Choose **Use MCP → Copy prompt** and paste it
into the client connected to this workspace. It checks the same compute
profile and weights. A running or starting GPU keeps its existing limits
and billing. A busy session or one that has used its request allowance may
still cost money. Choose **View session** to check it and stop it if needed.
If the session has ended, the preview shows the maximum hold
for a new session with one request. Copying or running the prompt never
starts a worker or sends an inference request. See
[the MCP steps](workspace-mcp.md#serve-or-reuse-a-saved-model).

Open a passing checkpoint under **Models**. Choose **Start inference** to
review the account, serving time and request limit. If 15 minutes would
exceed the compute balance, Studio can suggest a shorter window. It includes
startup and accounts for cleanup costs. The final estimate also checks
request funding and shared limits. Starting a new session
requires a separate approval. The worker reads the original export from a
[read-only volume subpath](https://kubernetes.io/docs/concepts/storage/volumes/#using-subpath).
It checks the weights and reruns the held-out evaluation before serving.
**Review checkpoint evaluation** quotes a check that stops after grading
without exposing an endpoint. A running session keeps its existing limits.

If the check exceeds a compute or monthly limit, [review a shorter
deadline](workspace-budgets.md#recheck-a-saved-model-within-budget).
Confirm the account and new hold before starting. The check keeps the same
project, model and held-out cases.

The cluster uses its configured inference pool and a
[Job deadline](https://kubernetes.io/docs/concepts/workloads/controllers/job/#job-termination-and-cleanup).
Serving stops after at most five idle minutes or at the session deadline.
Use **Stop** to end it earlier. Confirm removal in the cluster. Stopping a
worker does not delete a node pool or end storage charges.

A replaced volume, namespace, account or unapproved source blocks reuse.
Reconnecting a different cluster does not move the weights. Scheduled starts,
NVIDIA L4 selection and base-model checks still require a compatible SageMaker
operator. The host's AWS-only policy takes precedence.

## Review a run

Use [managed runs](managed-runs.md) to prepare the job. The catalog, prepare
response, receipts and saved serving quotes carry `customer_compute` with
the provider, workspace and last four characters of the reference. Check
those fields. Submit the reviewed request with `profile_sha256` in
`X-Faraday-Profile-SHA256` and `workflow.version_sha256` in
`X-Faraday-Workflow-SHA256`. Both headers are required for new training
runs on a customer AWS account with configured per-GPU prices.

Expand **GPU prices** to see the reviewed hourly prices for training and
evaluation. With automatic selection each stage tries its cheapest available
instance first. A pinned instance limits both stages to that choice. The
hold still uses the approved ceiling. Changing the prices, review date or
destination invalidates the quote. Select **Review run** again in the upload
flow, or reopen the advanced form and check the run. If a submission timed
out, look up the original ID before retrying with its exact request and
headers. A retry returns the original receipt without a second hold.

[MCP clients](workspace-mcp.md#choose-compute) can discover
the target with `list_compute_targets` and keep that target through review.

The operator does not read balances or determine credit eligibility. Estimates
and limits use the full configured rate before credits. The provider bills the
connected account. Separate external model calls and services keep their own
billing. This setup does not migrate existing weights or change where Studio
stores data. To switch, stop active runs, verify cleanup and settle outstanding
holds on the original operator before replacing the profile. If checks fail,
repair the original connection. There is no automatic rerouting.

## Find compute after pausing a budget

**Pause budget** blocks new requests. It leaves running jobs, scheduled
starts and existing holds in place. In **Budgets → Review budget**, check
**Managed compute**. It lists active runs configured to serve requests
against that budget. It excludes reward models, runs with zero serving
requests and external endpoints.

1. Check the model, payer, status, serving hold and rate before credits.
   **Up to** shows the profile ceiling when the worker rate is unknown.
   An idle deadline can move after another request. A deadline alone cannot
   confirm cleanup.
2. Select **View session** to check charges and the current run. If the
   session is no longer needed, an operator can select **Stop run**. This
   stops the entire selected run, including any unfinished training.
3. Wait for cleanup. Use **Refresh sessions** to check again. For **Needs
   attention**, restore the original operator and verify the provider
   resources. Review outstanding holds separately under compute usage.

For the equivalent read, call
`GET /v1/managed-runs/budget-sessions?budget=order-requests` with your
budget name. The operator validates the saved profile and published
endpoint binding. A failed check leaves the result unknown. Check
`request_state` on a serving run to see if new requests can be admitted.

## Compare evaluation costs

In **Data → Model results → Compare checkpoints**, check the provider and
masked destination shown with each saved evaluation. Sort by cost per
correct answer with or without startup. The two [evaluation estimates](model-inventory.md#compare-two-saved-language-models)
use the rate saved with that run before credits. **View pair** shows changes
for the same tasks. **View run** opens the original evidence. Reading and
sorting results never requests compute or changes a hold.

Choose **Use latest rechecks** for the saved evaluation on that account.
Choose **Lowest recorded cost / correct** to rank dedicated evaluations by
the [recorded charge](model-inventory.md#compare-recorded-charges) when available.
**Evaluation details** shows reservations and revisions. A mixed session
shows its whole charge because it can include inference. The operator does
not query cloud invoices or apply a customer's credits during comparison.

For a stopped AWS run, open **Budgets → Review compute holds**, select
the current profile and choose **Check AWS billing**. Copy the query and
review commands to the connected operator. The [operator checks the final
amounts](managed-runs.md#record-approved-aws-charges) on the customer's
account before recording them. Keep payer files on that host. Refresh
Budgets and reopen the comparison after approval.

## Read serving costs

In Playground, choose the model and check the account suffix and hourly rate.
Select **Session costs** to inspect the run. This link requires a published
endpoint matched to a loaded run. For a split rollout, use **Session costs** on
the reply to see the model that answered. For older runs, open the run by ID.
After cleanup and request settlement, **Delivered replies** separates two
views of the same session. If an older receipt lacks GPU timing, you can still
review the delivered request and token counts.

- **Full session** includes startup, evaluation, idle time and cleanup.
  A recorded serving charge, including an explicit zero, takes precedence
  over the hourly estimate. The training stage remains separate.
- **Requests open** shows how long at least one customer request was in
  progress. Overlaps count once. This includes time spent waiting for the
  service and failed attempts. It cannot measure GPU utilization. The cost
  uses the hourly rate and is already part of the session.

Per-million rates divide by the combined input and output tokens from
completed requests. Per-thousand rates divide by completed replies. Shadow
calls and held-out evaluation cases contribute no delivered tokens or replies.
A missing token receipt hides the token rate. Missing or inconsistent times
hide the request window. A session without a rate or a recorded charge shows
usage only. No estimate changes a hold.

SageMaker estimates use the reviewed price for the observed instance. Cluster
estimates use the approved full hourly rate from the verified Job's
[creation time](https://kubernetes.io/docs/reference/kubernetes-api/definitions/object-meta-v1-meta/)
through [training completion](https://kubernetes.io/docs/reference/kubernetes-api/batch/job-v1/)
or confirmed serving cleanup. This includes scheduling delays. Runtime estimates
exclude fixed overhead, storage, shared infrastructure and provider credits.

Read `inference_cost.traffic` on `GET /v1/managed-runs/{id}` or MCP
`training_status` with the same compute target. Its `basis` is `estimated`,
`recorded` or `unpriced`. Use `usd_per_million` for delivered traffic.
The legacy API field `inference_cost.session` also counts evaluation tokens.
