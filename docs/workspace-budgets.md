# Monthly workspace budgets

Open **Studio → Budgets** to review current usage. A workspace admin can
select **Set monthly budget** or **Edit budget**, enter a USD limit, review
the effect on the balance and save. With company sign-in, admins can open the
same editor on [Billing](workspace-billing.md) even when online payments are off.

If you know how much you want available for new work, choose **Calculate
limit** and enter **Desired balance (USD)**. Studio adds recorded usage for
the selected period, outstanding holds, the storage reserve and any archive
reserve. With $3 recorded, $2 on hold and $1 reserved for storage, a $10
target gives a $16 monthly limit. Changing the reset day updates the estimate.

**Use $16.00 limit** fills the draft. Review the remaining amount, then choose
**Save budget** to apply it. The monthly limit stays in place at the next
reset. The available balance can change as jobs start and charges settle.
The calculator shows any project or compute shortfall before you choose
the limit. Ask an operator to check an unverified compute allowance.
Project caps, compute allowances and endpoint limits still apply.

The balance updates automatically while the page is visible. Choose **Refresh**
to check immediately. Admins can review the last ten revisions in **Budget history**.

If the connection drops while saving, Studio checks the saved limits. **Check
again** only reads the budget. If no newer version appears, **Keep editing**
returns to your draft. Changes require another explicit save.

When two admins edit the same budget, Studio shows the saved values alongside
the draft. Select only the draft values to keep, choose **Review edits** and
check the new balance before choosing **Save budget**. Unchecked values stay
as saved. Choose **View saved budget** to discard the draft. This also works
when an admin edits limits from Billing.

A workspace starts without a monthly cap. Existing operator allowances, endpoint
limits and application permissions continue to apply. Setting the cap to zero
blocks new paid reservations. Lowering the cap preserves charges, holds and
active jobs. Stopping a job still requires the normal stop action.

## Check training limits before upload

In **Training → Upload and train**, expand a shortfall to see the minimum
hold and the remaining balance. Workspace and project limits cover the same
run. Check them separately. A signed-in admin can open **Budgets** in a new
tab. Choose **Recheck budget** on the upload to read the latest balances.
The file stays in the form. You can still prepare examples and build evals.

If the compute balance is unverified, recheck it before requesting a quote.
For an actual shortfall, check holds on the selected compute profile. An
admin can review reservations on finished AWS runs. For active reservations,
check again when the runs finish. Otherwise ask the operator to review the
profile allowance. Raising the monthly cap cannot increase that allowance.

The minimum for new guided SFT and DPO runs covers 60 seconds of training,
60 seconds of evaluation, cleanup and any per-run overhead. It assumes no
inference requests. A monthly cap also includes the additional reserve for a
new checkpoint when archive pricing applies. The GPU allowance covers
compute alone. A full quote can require more. Starting a run always checks
the current limits again.

`GET /v1/managed-runs/catalog` and `faraday managed training-minimum` report
`minimum_text_compute_usd` and `minimum_text_budget_blocks`. Each blocked
scope includes the required hold, available funds, any existing overage and
the full shortfall. An empty list means no monthly cap blocked the minimum.
A null value means the operator needs to check the ledger. An absent field
means the check was unsupported or did not apply.

The top-level minimum assumes automatic GPU selection. When the operator
approves a lower [single-instance ceiling](managed-aws.md#a-smaller-hold-for-a-single-instance-type),
`pinned_text_minimum` reports the instance type, its minimum and the monthly
checks for that amount. Request that exact type to use it. A pinned run can
wait for capacity even when another type is available.

## Recheck a saved model within budget

In **Model results → Compare checkpoints**, review a base or checkpoint
evaluation. The same GPU hold counts toward the compute allowance, workspace
cap and project cap. Use the tightest remaining balance. Keep existing
overages, cleanup time and run overhead in the calculation.

For example, 15 minutes at a ceiling of $1.515 per hour with 30 minutes for
cleanup and no fixed fee requires $1.136250. With $0.946875 available, the
longest affordable deadline is 7 minutes 30 seconds. Choosing that duration
only requests a new quote. These are illustrative holds before credits.

The suggested time is at least one minute and covers any recorded startup
and grading time on the original run, rounded up to whole seconds. Missing
timings leave more uncertainty. Shortening a deadline never removes cases
or changes the grader. Rechecks still require an enabled budget for the
same project. They use no inference slots or request funds. An active job
limit or a paused budget still blocks launch.

## Find the runs holding funds

Select **Budgets → Review compute holds** as an admin. All projects includes
earlier profiles and holds carried across monthly resets. Select the current
profile to match the allowance in Training, or pick a project. The report
counts stages. A run with both training and GPU serving holds has two rows.
A saved model evaluation appears once under its own activity.

- **Open** includes jobs still running or needing attention.
- **Check shutdown** means the run ended without a cleanup confirmation.
- **Check charge** means cleanup was confirmed. An operator still needs
  [provider billing evidence](managed-runs.md#find-outstanding-compute-reservations).

Choose a stage to open its run receipt at **Compute charges**. For training
rows marked **Review in the Go operator**, use that operator to verify the
job and final charge. These rows count toward the balance and never enter
the AWS billing command in Studio.

For a canceled SageMaker job, choose **Check AWS billing**. **Stopped before
dispatch** applies to one stage only. Expand **Review this reservation** to
copy a [read-only operator command](managed-runs.md#review-a-canceled-stage).
A training job can leave an unused serving reservation even if AWS accepted
the training job. **No training meter saved** means the job was observed but
its billable time is missing. Open the run and select **Verify AWS training usage**.
Studio may report time pending without a price. Both holds stay in place.

Admins can request the same details with `review_stops=true` on
`GET /v1/workspace-budget/aws-billing` or on MCP `list_compute_holds` with
`aws_billing=true`. Select one profile or group by profile. The optional
`receipt_check` field is never a billing query entry. On MCP, call
`training_status` with the run ID and `verify_aws_usage=true` for the AWS
check. A `stopped_pending` result gives `pending_ms` only. It never supplies
a charge, GPU or billable duration.

A reservation is the amount held toward a limit. Neither a finished run nor a meter reading
establishes the final provider charge.

Use `GET /v1/workspace-budget/compute-holds` or the local read-only command
`faraday managed compute-holds --project orders --status needs_evidence`.
Optional `project` and `profile` narrow the totals. The `status` filter
(`active`, `needs_cleanup`, `needs_evidence`) only narrows the page.
Request 1 to 50 rows with `limit` (default 20). Use `next_after` as
`after` with the same filters until null. Each page reads a fresh snapshot.
Refresh the budget if totals change during review. The report does not call
a provider, include provider resource identifiers or change the ledger.

For AWS review across current and earlier profiles, choose **Review AWS by
profile** or request `GET /v1/workspace-budget/aws-billing?group_by_profile=true&limit=50`
as a workspace admin. The same project, status and cursor filters apply.
For a single profile, use `profile` in place of `group_by_profile`. Group
the returned stages by their saved profile and use only `billing_status=ready`
entries from one group at a time for a [billing query](managed-runs.md#check-several-runs-in-one-aws-query).
This review reads the local ledger. The operator separately verifies charges.

## Find the requests holding funds

When inference or evaluation requests hold funds, an admin can open
**Budgets → Review request holds**. Filter by project, then choose an outcome.
Select a request to see its receipt. A completed, failed or unknown outcome can
still hold funds. A pending request may still be running. Check the provider
record before reconciling a charge. Opening the report never retries a request
or moves money.

Use `GET /v1/workspace-budget/request-holds` or the local read-only command
`faraday managed request-holds --project orders --status failed --limit 10`.
Each read includes all outstanding requests in scope, even across monthly resets.
`total` and `by_status` cover all outcomes in the selected project or workspace.
The optional `status` filter narrows only the rows. Choose `completed`, `pending`,
`failed` or `unknown`. Pass `next_after` as `after` with the same filters for
another page of up to 50 requests. Each page reflects current holds. A charge
confirmed between reads drops out of subsequent pages. Never add page totals
together or add them to the monthly balance a second time.

## Why a larger budget can still block a run

If a SageMaker training run is short on funds, Studio checks how many
inference requests still fit. For example, if $0.029999 remains after
compute and storage and each request costs $0.01, choose **Use 2 requests
and recheck**. If none fit, **Recheck without serving** keeps training and
evaluation in place and saves the model for later use. Neither action starts
a job or changes a budget. If the GPU cost alone exceeds a limit, reducing
requests won’t help and Studio skips this choice.

If a run hits a funding limit, a signed-in workspace admin can select
**Open Budgets in a new tab**. The original tab keeps the draft. Review the
shortfall, return to the draft and check again. The link includes only the
workspace ID. Token connections stay in their original tab.

When a managed profile is configured, admins can see its **Compute allowance**
on **Budgets**. Choose **Review in Training** to open the compute breakdown on the
Runs tab. Choose a receipt by name, date and the stage still on hold. Its charges appear first. If a receipt falls
outside recent history, use the numbered link to open it. Under **Run reference**
you can find the full ID for [provider reconciliation](managed-runs.md#find-outstanding-compute-reservations).
Opening a receipt never starts a job or settles a charge.

For AWS, choose **Check AWS billing** on the current profile. Copy the billing
command for the eligible stages on this page. With the original files,
**Copy review command** previews those charges on the operator host. Follow
[Record approved AWS charges](managed-runs.md#record-approved-aws-charges)
before refreshing balances. Neither button submits a query or releases funds.

The operator sets this allowance across the life of the profile. It does not
reset each month. If the workspace has $40 left but the profile has $3,
a $5 compute reservation still fails. A lower project limit or a separate
request allowance can also block a launch.

The admin API and MCP `list_budgets` return this summary as `compute_profile`
alongside the monthly amounts. The two views can include the same charges
and holds. Never add the totals together.

## Check the connected account

In **Budgets → Compute allowance**, check the provider and last four characters
against the account you connected. Select **Copy budget check**. Run the copied
command on the dedicated operator with its usual environment. It checks the
workspace and the full profile digest before reading the monthly policy,
holds and remaining compute allowance. It needs no cloud credentials or GPU.

```sh
faraday managed workspace-budget --workspace "$WORKSPACE" --profile-sha256 "$PROFILE_SHA256"
```

The two flags are checks. They cannot redirect a command to a different
workspace. For a reviewed change, append `--set-from policy.json` to that
same command. If the check fails, verify the mounted profile and refresh
Studio before reviewing the new account or limit.

Admin clients can read `compute_profile.customer_compute`, `execution` and
`profile_sha256` from the workspace budget. For a connected account, include
that digest as `expected_profile_sha256` alongside `expected_revision` in
the policy request. Studio and MCP do this automatically. The server checks
both in one transaction. A changed account returns HTTP 409 even when the
monthly revision is identical. The digest stays out of policy history.

## What the balance covers

- Faraday subtracts recorded charges, outstanding holds and the storage reserve
  from the monthly limit. A $20 limit with $4 recorded, $3 held and $2 reserved
  for storage leaves $11. The fixed reserve covers storage you estimate yourself.
  You can also reserve a full month of SageMaker serving archives automatically.
- Training, GPU serving, saved-model evaluation sessions and metered inference
  requests share this balance. Evaluation requests use the inference ledger.
  Each launch checks the full plan. Compute is held at launch and individual
  requests are held at dispatch. A preview does not guarantee capacity for
  future calls. Other work can consume the remaining balance in between.
- Add up to 32 optional project limits using exact project IDs from the managed
  profile or inference budget. A project with $2 left can reserve at most $2 of
  the $11 above. Projects without their own limit still share the workspace cap.
  Either the operator or the endpoint can impose a tighter limit.
- The next reset occurs at 00:00 UTC. Days 29–31 fall on the last day of
  shorter months when necessary. Changing the reset day preserves the current
  period's charges. For a first limit, the selected reset day sets the start
  of the period. The preview includes charges since then, even if that date
  falls in the previous month. Holds count across resets until reconciled.
  The ledger counts a confirmed charge once at its latest reconciliation.
- Studio warns admins at 80% committed and when a limit runs out. The banner
  shows the workspace or project with the least left and counts other warnings.
  **Review budget** opens the full breakdown. These are in-app notices.
- Studio checks every 30 seconds while visible and when a hidden tab returns.
  Edits pause automatic checks so a new balance cannot overwrite a draft.
  Usage can change while you edit. If a background check fails, Studio marks
  the displayed amounts as stale and disables editing until a read succeeds.
- If a request is blocked, review the workspace and project balances, then
  check **Inference → Manage → Budgets** for the endpoint allowance.
  Ask a workspace admin about monthly limits and an operator about provider
  holds. An outstanding hold can only be settled using verified cost evidence.

Provider invoices may include usage outside Faraday or charges above the
original holds. Use provider controls for account-wide spend.

## Get a budget warning with Studio closed

Open **Budgets → Budget alerts** as a company admin and choose **Turn on
budget emails**. This applies to your own company sign-in in the current
workspace. Each admin can choose independently. The billing contact
and payment settings are unchanged. **Turn off budget emails** cancels
future notifications. Removing admin access also turns them off.

While editing a limit, check the 80% warning amount and how much more you
can commit before the warning. With a $10 cap, $4 of holds and a $2 storage
reserve, the warning starts at $8 and another $2 would trigger it.
A draft never sends a message. The estimate works even with email disabled.

When configured, the operator checks saved budgets approximately once a
minute. It groups new warnings for the workspace and projects into one
message per admin. An exhausted limit takes precedence over its 80%
warning. Releasing a hold and crossing the same threshold again in the
same period does not trigger another message. Removing and restoring a
project cap also preserves these warnings until the next monthly reset.
Very short spikes between checks can be missed. Admission still enforces
limits synchronously.

Messages include the warning level, the number of affected projects and the
Studio link. The link includes an opaque workspace ID. Studio checks access
to that workspace before displaying its budget. Workspace and project names,
balances and training data stay out of the email. Sign in to review the amounts.
An alert already handed to the email service cannot be recalled.

### Operator setup

Email is off by default. Configure the **operator** with a verified sender
and a region, then restart it. Leave both variables unset to disable delivery.
Company sign-in must be enabled. No Stripe configuration is required.

```sh
FARADAY_BUDGET_EMAIL_FROM=alerts@example.org
FARADAY_BUDGET_EMAIL_REGION=us-east-1
```

Use a sender identity verified in the selected region and grant the
operator role [SES sending permission](https://docs.aws.amazon.com/ses/latest/dg/control-user-access.html)
for that identity only. Allow HTTPS to the regional SES API. In the
[SES sandbox](https://docs.aws.amazon.com/ses/latest/dg/request-production-access.html),
use verified recipients. Check the sender and delivery events in a test
workspace before rollout. Keep credentials out of training jobs and Studio.

- `GET /v1/workspace-budget/email` returns availability, the signed-in
  admin's preference, revision and last attempt. Availability means that
  the sender is configured. It does not test sending permission.
- `POST /v1/workspace-budget/email` accepts only `enabled` and
  `expected_revision`. Refresh after a conflict. Both routes require
  company admin access. Machine tokens cannot subscribe a recipient.
- An `accepted` result means [SES accepted the request](https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html).
  Check provider events for delivery. For a known rejection or a failure
  before submission, the worker checks again after five minutes and only
  retries if the warning still applies. An uncertain handoff stays
  `unconfirmed` and is never automatically replayed. Check the current
  balance in Studio if an email is missing.

## See where the money is committed

Admins can open **Budgets → Project spending** before setting a limit. Expand
a project to see recorded costs and holds for training, GPU serving, saved
model evaluations and inference requests. Finished jobs can still have holds.
They remain reserved until the operator reconciles the provider charges.
The active and finished amounts divide the compute holds already shown.
Request holds stay in the inference row.

Select **Set limit** beside a project to fill in its exact ID. For a new project,
use **Add project** in either budget editor. The preview includes existing holds,
charges in the selected period and the proposed archive rate. The smaller of
the project and workspace balances determines monthly headroom. A fixed storage
reserve applies once at the workspace level. Project limits share the available
balance, so two projects can compete for the same funds. Saving does not
reserve those funds for a project. Provider and endpoint allowances still apply.

For example, a $10 workspace cap with $2 set aside for storage, $4 in finished
compute holds and a $0.10 inference hold leaves $3.90. A $5 cap on the inference
project would allow $3.90 more across both monthly limits. Setting its cap to
$0.10 instead blocks new paid requests for that project.

## Measure uploads and private checkpoints

Open **Budgets → Set monthly budget** or **Edit budget**. Select **Measure
storage** to see the logical file sizes on this workspace’s volume. Enter your
volume’s rate in USD per GiB-month. For example, 4 GiB at $0.08 gives $0.32
for one month. Faraday rounds the combined estimate up once to a microdollar.

**Use estimate** raises the draft fixed reserve to that amount. Include any
other storage costs by editing the field. Review the remaining balance and
select **Save budget**. Only the fixed reserve persists. It applies to the
workspace across monthly resets. Measure again after adding or removing files.

The count covers retained source snapshots, datasets, workflow environments,
private training state and its receipts, including manifests. Withdrawing
access leaves stored files in the count. A repeated import that reuses the
same files counts once. Temporary imports and in-progress saves are excluded.
Model archives have a separate reserve below. The estimate excludes transfers,
other copies, database storage, and provider-specific fees or minimums.

Admins can also use `GET /v1/workspace-budget/storage?usd_per_gib_month=0.08`,
`faraday managed workspace-storage --usd-per-gib-month 0.08` on the mounted
operator volume, or `list_budgets(storage_usd_per_gib_month="0.08")` in MCP.
Omit the rate in the API or CLI, or use `list_budgets(measure_storage=true)`,
to get sizes alone. These reads return aggregate counts without file names
or contents. No scan runs during inference, budget admission or ordinary
budget reads. Two passes compare file counts and bytes for each category.
Each pass allows up to 100,000 entries. Both share a five-second deadline.
If the volume changes during a count or a file cannot be inspected, retry
the measurement. An incomplete count never supplies an estimate.

## Reserve space for model archives

In **Budgets → Edit budget**, enter the **Archive rate** in USD per GiB-month.
This setting is optional. If the operator supplied a positive estimate in
**Models**, you can copy it into the budget. Review the rate before saving.
The budget remembers the saved value independently. Leave the rate blank for
a fixed allowance alone. Avoid including the same archives in both figures.

For example, with $11 left and a rate of $0.25 per GiB-month, 2 GiB of
published archives leave $10.50. A new job with a 4 GiB archive ceiling
needs another $1 of headroom alongside compute and requests. If the job
publishes a 1 GiB model, the reserve drops by $0.75. The same archive counts
against its project's cap and the overall cap. The fixed allowance is only
subtracted at workspace level.

- Training admission holds the largest serving file the profile permits.
  A verified publication replaces the ceiling with its byte count. Stopping
  before an upload can start releases its reserve. An uncertain upload keeps
  its ceiling. Serving or evaluating the same model adds no second archive.
- Existing runs count when you enable the rate. Reservations carry across
  resets. The budget rounds the aggregate for each limit up to a microdollar.
  Per-run previews round up separately and include that maximum in the
  reviewed workflow and MCP approval amount.
- These are monthly estimates from the managed journal. Faraday does not
  poll S3, infer deletion, prorate retention or charge a payment method.
  Withdrawing source access does not prove deletion. Private optimizer
  state, raw uploads, additional copies, transfers and other providers need
  a separate allowance. [Models](model-inventory.md) lists only accessible
  archives, while Budgets counts all commitments in the workspace.

## API, CLI and MCP

Read `GET /v1/workspace-budget` in the intended workspace. Admins can read
`GET /v1/workspace-budget/notice` for just the most urgent alert and the count of
other affected limits. The API returns `{"alert": null}` when no limits need
attention. Application keys have no access to this route. Admins can preview
a proposed reset day with `GET /v1/workspace-budget/preview?reset_day=15`.
The response includes the revision, covered dates, charges and holds. Previewing
does not change the policy or reserve money. Usage can change before saving. For a named
workspace prefix the route with `/w/{workspace}`. Admins can include
`?history=true`. Use the returned `revision` as `expected_revision` on
`POST /v1/workspace-budget`. Send the complete policy, including all projects.
A first policy might look like this.

```json
{
  "expected_revision": 0,
  "limit_usd": "20.00",
  "reset_day": 1,
  "storage_reserve_usd": "2.00",
  "projects": [{"project": "pilot", "limit_usd": "5.00"}]
}
```

Use up to six decimal places for USD amounts. For automatic archive reserves,
add `"archive_usd_per_gib_month": "0.25"` to the policy. Supply a positive
decimal string below 10000 with up to eight decimal places. When editing
an existing rate, include it or send explicit `null` to turn it off. Read
`archive_bytes` for total published and pending bytes, `archive_pending_bytes`
for the portion held at its ceiling and `archive_reserve_usd` for the additional
reserve. If the service cannot reconstruct an old hold, it blocks automatic
pricing until the operator checks the managed journal.

Admin reads and successful changes also include `project_usage`, ordered by
committed amount, with project ID as the tie breaker. Each item covers one
project with activity, a configured limit or an archive. `projects` still lists
only configured limits. The `active_compute_held_usd` and
`finished_compute_held_usd` fields exclude request holds. Add
`&include_projects=true` to the reset-day preview to get the same breakdown
for that period. These reports use the same ledger snapshot as the total.
An unavailable archive inventory omits project byte counts.

A stale edit returns HTTP 409. Reload the current
revision and review the intervening changes before trying again. Application
keys cannot read or change workspace budgets. A monthly refusal during inference
returns HTTP 429 with code `monthly_budget` before the request is sent.

### Preview a balance from the operator CLI

Run this on the mounted operator for the intended workspace. Omit
`--desired-balance-usd` to read the saved budget and history.

```sh
faraday managed workspace-budget --workspace "$WORKSPACE" --desired-balance-usd 10
```

With $3 recorded, $2 held and $1 reserved, `proposed.limit_usd` is
`"16.000000"`. Add `--reset-day 15` to preview a different billing cycle.
Review `balance_target.tighter_limits` for project or compute limits that
could still block $10 of new work. Each shortfall includes any existing
overage on that limit. Check each one separately. When
`balance_target.compute_check.status` is `unavailable`, the operator did
not report a compute allowance. Confirm it before scheduling a run, even
when `tighter_limits` is empty.

The preview changes nothing. When `balance_target.change_required` is true,
the output includes a `policy` object. Review the workspace, compute profile
and absolute cap. To apply it, save just that object to `policy.json` and run
`faraday managed workspace-budget --workspace "$WORKSPACE" --set-from policy.json`
on the same operator. Keep any `--profile-sha256` check on both commands.
The cap stays fixed if spending changes between preview and save.
Read the budget again to check the actual remaining balance.

The [workspace MCP server](workspace-mcp.md) includes a read-only monthly summary in
`list_budgets`. On `faraday-studio-mcp`, admins can also
[preview a change and approve it](workspace-mcp.md#review-and-save-a-monthly-budget).
Saving requires the host to opt in. The single-workspace `faraday-mcp` connection
can only read monthly budgets.

## Checking performance with a long request history

The operator keeps daily inference totals for each shared budget. Database
triggers index the latest charge date and update the totals in the same
transaction as the underlying receipt, request or correction. `faraday db
migrate` and `faraday db import-sqlite` build the totals from existing receipts,
so allow time for a one-time scan on upgrade. A mismatched receipt count uses
the original receipts for reads and triggers a rebuild on operator startup or
the next budget write.
Application and endpoint limits still check their own usage directly.

Run `uv run python scripts/benchmark_budget.py` in a checkout to compare versions.
It creates temporary workspaces with up to 50,000 synthetic receipts against the
same shared budget. One quarter remain on hold. It checks the shared and monthly
balances after a series of requests on a new endpoint. Each line reports 21
timed requests after four warmups, with p50 and p95 in milliseconds. Admission
includes the database transaction and the endpoint, application and monthly
checks. Settlement and reading the monthly balance are timed separately.
The benchmark makes no model calls and measures no GPU or network time.
