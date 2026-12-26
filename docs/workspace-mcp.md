# Use a Studio workspace from an MCP client

The `faraday-mcp` process speaks MCP over stdio and calls the same authenticated
operator REST routes as [Studio](studio.md). It opens no listening port. Use one
process per workspace. Open Studio on the selected operator to see saved datasets,
environments, training jobs and comparisons by ID. Switching browser tabs or
changing the Studio selection leaves the MCP process pinned to its original workspace.

MCP can retry a workspace lookup or session check after a gateway error.
It waits two seconds for a 502, 503, 504 or 530. Only consecutive 502s allow
two more retries, normally after six and sixteen seconds of total waiting.
A numeric `Retry-After` on a 502 sets the minimum wait for that attempt.
This counts toward the total. All retries wait at least two seconds.
Other `Retry-After` values stop recovery.
The default retry window is 22 seconds, including time waiting for responses.
For a client that can stay connected longer, call
`list_workspaces({"wait_for_restart": true})`. A 502 asking for 22–60 seconds
can then schedule one final lookup within 65 seconds of the first attempt.
Closing the call cancels the wait. Other tools keep their usual limits.
Authentication failures still follow the normal sign-in flow.

Recovery never repeats a tool call, changes workspace, or resubmits a write.
An explicit refusal on the final training submission consumes the approval.
Review a fresh quote before starting again. If the receipt was lost, wait
for the indicated interval and call `training_status` with the original
`run_id`, workspace and compute target before considering another start.

For an IAM-only benchmark deployment with a frozen budget and workload, see
[Private comparison MCP](private-comparison-mcp.md).

## Prepare examples before signing in

Install the MCP extra and start `faraday-data-mcp` as a stdio command. This
process has no operator credentials, database or network client. It keeps up to
eight previews in memory for 20 minutes each. Closing it discards them.
Use only data cleared for your MCP client. The client can retain tool results.

- For an export, call `inspect_data`, then `preview_paste` with `clean: true`.
  Review omitted columns, excluded rows, group assignments and the proposed method.
- For synthetic data, use `preview_synthetic` or `preview_record_practice`.
  Follow `review_data` using `next_offset`. Check `split_preview` for missing labels,
  undersized group sets or missing order cases. Counts use the same partition
  function as Studio. They describe dataset coverage, not a trained model's accuracy.
- Local media preview requires the explicit host media directory and extraction
  approval described below. The local server cannot save, train or spend money.

For example, ask for these arguments with `preview_record_practice` to check
orders where changing the stock level or QA grade changes the right decision.

```json
{"task":"order_release","count":480,"seed":2612208,"pairs":true}
```

The generator keeps four variants of each order together. The 120 groups
produce 288 training, 96 development and 96 test rows. Each split covers
passing and failing QA with and without enough stock. Set `varied_wording: true`
for distinct sentence patterns in each split. With `pairs: true`, the opposite
decision supplies the synthetic rejection for DPO. Omit it for SFT. These
preferences come from the rule, not human review.

To continue with a connected Studio client, call `list_workspaces`, choose the
intended workspace and replay the synthetic `studio_preview` tool and arguments
with that workspace ID. For an approved export repeat the same projection in
that client. Review the new preview and compare `preview_sha256` with the local
result. This digest covers every projected row, its group, ordering, targets,
rejections, evidence kind and metric. Pass the original digest as
`expected_preview_sha256` to `save_data` with the **new** preview ID and normal
approvals. A mismatch stops the save. The local ID never grants remote access.

## Use several Studio workspaces from one client

Use `faraday-studio-mcp` for the Studio directory. It connects to one installation
over stdio. It starts in read-only mode, with no local compute, credential tools,
automatic retries of writes or cross-installation transfers. The existing
`faraday-mcp` and Private Studio connections keep their single-workspace behavior.

Install the MCP extra as below. Choose **one** host identity.

- For Studio behind Cloudflare Access with browser cookie binding, use
  [Managed OAuth](#sign-in-with-cloudflare-managed-oauth) if enabled for the app.
- For company sign-in, set `FARADAY_URL` to the HTTPS Studio origin,
  `FARADAY_MCP_AUTH=cloudflare`, and `FARADAY_MCP_EMAIL` to your company email.
  Sign in outside chat with `cloudflared access login --quiet --app "$FARADAY_URL"`.
  Set `FARADAY_CLOUDFLARED` to the trusted binary path if needed. This requires
  an Access application that accepts CLI tokens. A browser-bound cookie will
  not work. Keep browser binding enabled where required. When access expires
  sign in again and call `list_workspaces` once outstanding calls finish.
  Tool discovery works before login. The server reads the CLI cache on each
  `list_workspaces` call and drops previous previews and approvals when the
  token changes. It never retries a write or selects an installation credential
  after a failed login. If the application rejects the CLI session, separate
  local previews remain available through `faraday-data-mcp`.
- An installation administrator can run the command on a trusted host with
  `FARADAY_MCP_AUTH=operator`, `FARADAY_URL` and the existing
  `FARADAY_API_TOKEN_FILE` configured. This identity can read **all** workspaces,
  including member lists. Use only with a trusted operator client. Keep secrets
  on the host and out of client config, arguments, prompts and recordings.

Ask the client to run `list_workspaces`. Use the returned `id` as
`workspace_id` on every subsequent call. Multiple chats can use different
workspaces. The server checks the directory on each call. A missing workspace
or pending invitation never routes to home.

> In the home workspace, check list_compute_targets. Check my dataset with
> check_dataset, then use quote_training. Stop before reserving compute.
> If the quote is blocked, show the available allowance from training_catalog.
> For an existing job use training_status and training_metrics with the same ID.

To train again on a passing SFT model, use `model_status` to get its saved run
and dataset IDs. Pass the run ID as `start_from` to `quote_training` with a
new `name`, the original `dataset`, `method="sft"`, `max_steps` and
`serving_requests=0`. The run starts at step zero from the verified merged
weights and keeps the evaluation fixed. Show the checkpoint and combined
hold, then use `start_training` only with the exact approved quote. See
[Train again from a saved model](model-inventory.md#train-again-from-a-saved-model).

The host can opt into workflow writes with `FARADAY_MCP_READ_ONLY=0`.
Starts that require a hold also require `FARADAY_MCP_MAX_HOLD_USD`, a ceiling
per action. Existing Studio budget and approval checks still apply. A host
allowance alone never approves a quote. Restarting discards pending approvals.

`starts_enabled` reports whether the host has a positive spending ceiling.
An explicit zero ceiling still permits approved free local trials. Check the target's
`managed_training_available` and `customer_preflight` separately. Before
sending examples, check `minimum_text_compute_usd` for a guided LoRA run.
It covers the shortest training and evaluation windows, including cleanup.
`minimum_compute_shortfall_usd` measures the gap in the shared allowance.
`minimum_host_shortfall_usd` measures a shortfall in this connection's limit.
Check `minimum_text_budget_blocks` for monthly workspace and project
shortfalls, including incremental checkpoint storage. These limits overlap.
Never add the gaps. If present, `studio_path` opens the workspace budget
review. A null list signals incomplete accounting. Older operators omit
the check. Get a [fresh quote](workspace-budgets.md#check-training-limits-before-upload)
for the actual compute, storage and inference limits.

When `customer_preflight.minimum_text_instance_type` is present, the minimum
requires that exact GPU. The training catalog keeps the automatic minimum
and exposes the cheaper option separately under `pinned_text_minimum`, with
its own `instance_type`, `minimum_text_compute_usd` and monthly checks.
Show the user that this choice prevents hardware fallback. To preview it, pass
the chosen `instance_type` to `quote_training` with `inspect_only=true`. Keep
that instance on any shorter quote. The specific GPU, rate file and both
stage limits are bound to the approval. A quoted hold is separate from the bill.

If compute blocks a quote, read `customer_preflight.compute_next_step`.

| Value | What to do |
| --- | --- |
| `recheck_allowance` | Refresh the catalog. For `compute_allowance_unverified`, the balance and shortfall are unknown and omitted. |
| `review_finished_holds` | Have an admin review outstanding charges from finished AWS runs on this profile. |
| `recheck_after_run` | Check the balance after active runs finish. Final charges may still apply. |
| `contact_operator` | Ask the operator to check the profile limit. Monthly caps are independent. |

A verified zero balance still returns `no_compute_allowance`. Recheck each
limit independently before requesting a quote.

A read-only MCP connection can inspect a funded workspace. In
`customer_preflight`, `host_blockers` apply to this connection and
`operator_blockers` apply to Studio. `ready_for_studio_quote` checks only
the latter. The existing `ready_for_training_quote` checks both. Neither
reserves capacity. Use `quote_training` with `inspect_only=true` to check
a specific run. A missing raw order score threshold returns
`review_policy` even when this client cannot start runs.

For synthetic text SFT on managed AWS, `quote_training` accepts the optional
flag `retry_on_capacity=true`. The conditional cost appears in
`workflow.limits_usd.capacity_retry`. Both the approval limit
(`total_hold_usd`) and the MCP spending cap account for it. Only the initial
compute is reserved when the run starts. On confirmed capacity loss before
grading, Studio can start one extra session with the saved weights, subject
to the remaining budget. With zero serving requests, both attempts stay
private and stop after evaluation. Use `training_status` on
`capacity_retry.run_id` to check the new session. No retry is enabled by default.

For synthetic order worksheets you can combine `retry_on_capacity=true`
with `order_balance=true` and `full_test_split=true`. The operator must
configure a shipment score threshold first. A confirmed allocation failure
can trigger one retry only after the first AWS endpoint is gone. The retry
uses the original checkpoint, test file, grading code, score threshold and
workspace. A failed evaluation or an unsafe shipment cannot trigger another
attempt. A review without the retry option grants no recovery rights.

When `next_action` is `review_in_studio`, open the relative `studio_path`
on the same Studio deployment. An operator or admin can select **Review run**
to refresh the quote, then **Start run** to approve the displayed maximum.
Opening the link and reviewing the quote reserve nothing. This applies to
new text SFT and DPO jobs on the default target with automatic placement.
The fragment carries recipe settings, a request ID and fingerprints. It
contains no rows, dataset names, credentials or approval. Studio resolves
the data and model in the signed-in workspace and checks the workflow and
price again. Request a new quote if anything changed. A Studio release
without the review panel cannot consume this link.

For
`quote_training` or a new session in `quote_serving`, check `host_limit`.
It compares the **combined** compute and request hold to this connection's
ceiling. A $2.25 hold on a $0.01 connection shows a $2.24 shortfall even
if Studio has enough budget. `starts_disabled` and `exceeds_limit` return
an inspection without an approval digest. Keep the selected workspace and
target, review the limit with the operator, then get a fresh quote. Never
increase limits or switch accounts automatically. `within_limit` still
requires workspace capacity and explicit approval of the exact quote.

For directory changes the host must additionally set `FARADAY_MCP_ALLOW_ADMIN=1`.
Use `list_workspace_members` to get an existing member ID as an administrator.
Call `preview_workspace_change` with the workspace ID and one change, for example
`{"action":"invite","email":"teammate@example.com","role":"viewer"}`.
Other actions are `create` from home with a name, `accept` for the signed-in
invitee, `set_role` with member ID and role, and `remove` with member ID.
Review the exact workspace, target and change with the user before sending
`apply_workspace_change` with the same workspace ID, preview ID, approval digest
and `approved: true`. The preview expires in five minutes. Refresh the directory
afterwards. If a response is lost, inspect membership before trying again.
Approvals bind requests to previews. They do not authenticate a human.
Enforce human confirmation for writes in the MCP client.

### Review and save a monthly budget

On `faraday-studio-mcp`, call `list_workspaces` first. Choose a workspace
where you are an admin. Call `list_budgets` to inspect spending. For connected
compute, check `workspace.compute_profile.customer_compute` for the provider,
workspace and account suffix. Check these again in `current.compute_profile`
during review. The approval covers the full profile digest and the current
budget revision. If either changes, reload the balance and review again.

Call `preview_workspace_budget` with an edit like this one.

```json
{
  "workspace_id": "home",
  "change": {
    "limit_usd": "20",
    "storage_reserve_usd": "2",
    "projects": [{"project": "support", "limit_usd": "6"}]
  }
}
```

With no usage or archive reserve, this leaves $18 for the workspace.
Support can use up to $6 of that balance. Read the proposed period, holds,
charges, storage costs and remaining amounts to the user before asking for
approval. A preview works on a read-only connection.

If the user wants $10 left for new work, call the same tool with a balance
target. Use up to six decimal places.

```json
{"workspace_id": "home", "change": {"desired_balance_usd": "10"}}
```

With $3 recorded, $2 held and $1 reserved, the preview proposes a $16 monthly
cap. Review `balance_target.tighter_limits` with the user. Each entry shows
the project or compute allowance, its shortfall including any overage, and
who can review it. Also check `balance_target.compute_check.status`.
It compares the reported compute allowance with the target. If it says
`unavailable`, ask the operator to verify that allowance even when the list
is empty. The preview makes no reservation. If `change_required` is
false the saved cap already matches and there is nothing to approve.

- For the first budget, supply either `limit_usd` or `desired_balance_usd`.
  The reset day defaults to 1 in UTC. Approval saves the proposed absolute cap,
  which repeats each month. New spending can reduce the available balance.
- A zero balance target covers existing commitments. To block new paid work
  across resets, use `limit_usd: "0"` with compatible reserves and project
  caps. Lowering a limit leaves current jobs and holds in place.
- Later edits keep omitted settings. Use `reset_day` (1–31) to change the cycle.
  Supply USD amounts as decimal strings. To remove a project cap, name the
  project in `remove_projects`. An empty `projects` list preserves existing caps.
- Set `archive_usd_per_gib_month` to reserve archive costs automatically.
  Set `disable_archive_reserve` to true to turn that reserve off.

Saving requires both `FARADAY_MCP_READ_ONLY=0` and
`FARADAY_MCP_ALLOW_BUDGETS=1` on the host. The first flag enables other
workflow writes too. Keep directory changes and the per-action spending
allowance disabled unless separately needed. Check `budget_changes_enabled`
in `list_workspaces` after reconnecting.

Require explicit human confirmation in the client. Send the returned
`workspace_id`, `preview_id` and `approval_digest` to `apply_workspace_budget`
with `approved` set to true. The preview expires after five minutes and a
submission consumes it. If the reply is lost, inspect `list_budgets` before
making a fresh preview. Another admin's edit requires a new review.
Saving changes the monthly policy only. It never enables payments, adds
funds or starts compute.

## Sign in with Cloudflare Managed OAuth

Use this mode on a trusted Mac or Linux host. The host signs in through the
browser once per grant. The MCP server can refresh short-lived access tokens
without seeing browser cookies or opening a browser from a tool call.

The Access administrator must enable [Managed OAuth](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/)
on the Studio application. Keep the existing identity policy.
Allow the exact redirect URI `http://127.0.0.1:49363/callback` and leave
unrestricted localhost, loopback and device registration off. Choose a short
access-token lifetime and a grant within the organization's sign-in policy.
Check for clients that rely on the previous unauthenticated redirect or a
custom origin authentication challenge before enabling this option.

Set the following environment on the host for both commands. Replace the
example origin, team subdomain and email with your deployment values.

```sh
export FARADAY_URL=https://studio.example.com
export FARADAY_ACCESS_TEAM=example-team
export FARADAY_MCP_EMAIL=operator@example.com
export FARADAY_MCP_AUTH=cloudflare-oauth
export FARADAY_MCP_READ_ONLY=1
faraday-studio-login
```

After sign-in, launch `faraday-studio-mcp` from the MCP client. Call
`list_workspaces` and then `training_catalog` in the selected workspace.
Discovery alone does not confirm access. If sign-in fails, first verify that
your Access team advertises public client registration and the exact callback.
Check the browser login separately. Never supply a login link or token in chat.

The login command checks the protected resource and its Access team before
registration. It also reads `/v1/workspaces` before saving a new session.
If verification fails, it preserves the existing login and requests revocation
of the new grant when the configured team advertises a revocation endpoint.
For a failed login, identify which service returned the error.

- A Cloudflare challenge with `resource_metadata` after token issuance means
  Access rejected the request before Studio could verify it. Check Access
  events and [binding cookie compatibility](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/#binding-cookie).
  Keep browser protections in place unless the administrator approves a change.
- If Studio rejects the identity, confirm the team, audience, email and origin.
  Access must consume the OAuth bearer and deliver the signed
  `Cf-Access-Jwt-Assertion` to Studio. If a proxy also sends the bearer to
  Studio, Studio treats it as an explicit API credential and rejects it.
  Preserve Studio's checks for explicit credentials.

The login command listens only on IPv4 loopback during authorization, uses
PKCE, verifies the Studio company email and writes the session to an owner-only
file under `~/.local/state/faraday-compute/oauth/`. Protect this directory
like a credential store. Each origin, team and email has a separate session.
Start with `list_workspaces`. After an idle period, reads and previews can
renew the same OAuth session automatically if it expires within 45 seconds.
Studio checks the signed-in email and workspace access before returning data.
A changed login or token discards earlier previews and approvals.

If a change needs a fresh sign-in, let active calls finish, call
`list_workspaces`, then preview and approve the change again. If the grant
has expired, run `faraday-studio-login` on the host first. The connection
never replays a request. Check existing runs before resubmitting an action.

## Connect to the open Private Studio on a Mac

This optional connection shares the running Studio operator, its home datasets and
the current MLX worker. Both clients see the same run and active adapter. It
does not create another operator, open a network port or share an installation
token. Keep Studio open while training. A client can disconnect and look up
the run again. Closing Studio stops the link and can interrupt a running trial.

1. Install the wheel with the MCP extra. Follow [local dataset setup](local-lora.md#train-on-a-reviewed-file).
   Use an absolute data directory owned by your login with mode `0700`.
   Set `FARADAY_PRIVATE_MCP=true` before starting the standalone operator
   bound to `127.0.0.1`. Leave managed and company access profiles unset.
2. Open a saved dataset in **Data**. Select **Use MCP → Connect a client**.
   Copy JSON or Codex TOML to a trusted client on this Mac and restart the client.
   For a source installation put `faraday-private-mcp` on the client's PATH.
   It accepts exactly one argument, the absolute Studio data directory.
   Long paths work without moving your workspace. For a path that exceeds
   the macOS socket limit, the launcher uses a temporary owner-only directory
   under `/tmp` to reach the same socket in your private directory. It removes
   the temporary link immediately after opening the connection.
   Studio copies an absolute executable path only when the desktop app confirms
   that its fixed, owner-controlled launcher is installed and executable.
3. Copy **Ask your agent** to check the selected dataset. The prompt includes
   the dataset ID and workspace, with no row text. For a new dataset, call
   `list_compute_targets` and `next_step` or start with `inspect_data` for an approved export.
4. Check `local_lora_status` and `quote_local_lora` for the saved dataset.
   Review any replacement and the exact training recipe before starting.
   After training, check `active_model` before predicting, grading or switching.
   A model can be available locally while managed training is unavailable.

Only enable this on a trusted, single-user machine. While it is enabled, other
processes with access to your login can use the private socket to read previews,
save approved data, train, stop or select local adapters, and run local inference.
The connection exposes the local dataset and LoRA tools only. It has a zero
provider budget, no remote targets and no automatic retries. The client you
choose may send tool inputs and outputs to an outside service. Keep sensitive
rows out of chat. Use Studio to upload them directly and use dataset IDs in MCP.

Each client session owns its pending previews and approvals. After reconnecting,
read status before requesting a new preview. To disable the link, close Studio
and reopen it without the opt-in. If the OS rejects the socket path length,
use a shorter private directory when setting up a new installation.

### Preview a messy file

Use [`inspect_data`](#prepare-an-export-with-an-agent) to check an approved,
sanitized CSV, TSV, JSON or JSONL export. Call `preview_paste` with `clean: true`
and override any ambiguous column names. The default is strict.
For example, map `group_column` to `group` if that is your group header.
The optional cleanup mode skips incomplete records and keeps the first of
identical examples. If a normalized prompt has different answers, rejected
answers or groups, it excludes every conflicting record. Unsupported types,
malformed input or detected private content in mapped values still fail the
preview. Unmapped fields and original group names are discarded.

Review `excluded_records` by reason. Record numbers start at one after the
header. Use `review_data` to page through all retained examples before approving
`save_data`. Saving in standalone Studio uses project `workspace` with a
separately approved evaluation copy. The original file is unchanged.

## Connect to an existing operator by URL

Use Python 3.12+ and a trusted computer. From a checkout, install the optional
dependencies and start the process through your MCP client.

```sh
uv sync --locked --extra mcp --no-dev
```

For a built distribution, install the wheel with its `[mcp]` extra. The entry
point is `faraday-mcp` or `python -m faraday_compute.mcp`. A checkout can also run
`uv run --locked --extra mcp faraday-mcp` without a separate install.

Example stdio client configuration (replace the paths and origin locally)

```json
{
  "mcpServers": {
    "faraday-compute": {
      "command": "/absolute/path/to/faraday-compute/.venv/bin/faraday-mcp",
      "env": {
        "FARADAY_URL": "http://127.0.0.1:8080",
        "FARADAY_WORKSPACE": "home",
        "FARADAY_API_TOKEN_FILE": "/absolute/path/to/private/operator-token"
      }
    }
  }
}
```

Use an existing operator token file readable only by the operator, or inject
`FARADAY_API_TOKEN` from a secret manager instead. Never put the token in a
prompt, tool argument, URL or checked-in configuration. This installation credential
has administrative access across workspaces. A Studio member login or an application
inference credential cannot substitute for it. Only connect clients trusted with
operator access. The workspace restriction is enforced inside the bridge. It does
not reduce the token's privileges outside this process.

- `FARADAY_URL` defaults to `http://127.0.0.1:8080`. Use a trusted HTTPS origin
  for remote access with the approved private connection. Omit paths, including
  `/v1`. The bridge disables redirects and environment proxy discovery.
- `FARADAY_WORKSPACE` defaults to `home`. For another workspace use the exact
  `ws-…` ID from the operator's `GET /v1/workspaces`. The bridge checks the scoped
  session before every tool call. A missing workspace fails without fallback.
- **Paid-operation starts are disabled by default.** To enable them, set
  `FARADAY_MCP_MAX_HOLD_USD` in the process environment to a reviewed per-run
  limit in USD, then restart the process. A value of `0` admits only zero holds.
  Previewing, saving approved data and reading results do not require this setting.
- Require human confirmation in your client for `save_data`, `retain_evaluation`,
  `build_trace_environment`, `train_table_model`, `train_cpu_trial`, `start_training`, `start_serving`,
  `start_local_lora`, `stop_local_lora`, `select_local_lora`, `predict_local_lora`, `evaluate_local_lora`, `start_inference`, `start_benchmark`, `stop_training` and `stop_benchmark`.
  Approval fields record the caller's
  assertion. The MCP server cannot authenticate a person sitting at the client.

For the optional [Apple GPU exercise](local-lora.md), read `local_lora_status` or preview
with `quote_local_lora` before starting. The built-in demo keeps only its last export.

If `training_catalog.local_dataset_lora` is true, provide the saved `dataset_id` to
`quote_local_lora`, `local_lora_status` and `stop_local_lora`. Omitting it selects
the built-in example. Compare the quoted development hash with `check_dataset`,
review label gaps and show the exact quote before approval. `start_local_lora`
uses the approved run ID, approval digest, affirmative approval and a zero dollar
hold. It binds the source from the quote. Summaries omit examples and labels.

When `local_lora_status` includes `can_calculate_balance: true`, a standalone
order dataset can use [order balance](local-lora.md#calculate-order-balance).
Pass `order_balance: true` to `quote_local_lora` and check
`recipe.order_balance` is `"v1"` before approval. Omit the flag to quote the
original inputs again. Send raw orders to prediction and evaluation in both
cases. `result_balance` and `earlier_balance` refer to the latest and earlier
saved runs respectively, even after switching models.

For a standalone dataset, `quote_local_lora` optionally accepts the full
[`label_names` array](local-lora.md#use-names-for-labels). The model trains on
the supplied names and the operator maps guesses back to the original codes.
The MCP client sees the pairs you submit. Use Studio for private mappings.
Verify the pairs and quote together before approval. The quote includes only
their digest, and omitting the array selects the original vocabulary.
After a second successful run, `last_completed.previous` gives the previous
adapter's score and the number of cases fixed or regressed on the same split.

To add independent training examples on a standalone dataset, supply
[`examples`](local-lora.md#add-examples-to-one-run) to `quote_local_lora`.
Use the original label codes even with `label_names`. The quote includes
`recipe.added_examples` with a count and digests. Confirm the exact examples
and quote before `start_local_lora`. The preview temporarily holds the raw
rows in MCP memory until use or expiry. Use Studio directly for inputs that
must stay out of the assistant. Omit `examples` in the next quote to train
on the original data alone. Keep all prior evaluation cases separate.

On standalone datasets, a new quote includes `keeps_run_id` when a current model
exists. The next successful run keeps that model in use. If the quote includes
`replace_id`, save that inactive adapter first if needed. Show the exact ID before
approval. Stopped and failed training leave both adapters intact.

Use `local_lora_status` to compare `active_model` with the alternative in
`review.alternative_id`. Show the operator `switch_fixes`, `switch_regressions`
and both IDs. Only after explicit approval, call `select_local_lora` with
`dataset_id`, the alternative as `run_id`, `review.sha256` as `review_sha256`,
`switch_regressions` as `regressions`, `confirm_workspace`, and `approved: true`.
Verify the returned `active_model`. To restore the prior selection, use the new
review and obtain fresh approval. This changes local predictions only.

When status returns `can_predict` and `active_model`, use the ID and hash from
`active_model` for `predict_local_lora`. Call it after approval with `dataset_id`, `run_id`, `adapter_sha256`, `confirm_workspace`,
`approved: true` and a fresh sanitized `prompt`. Pass a string for one input or a
list of 2–8 strings for one shared model load. The list returns `predictions`
in input order with a base and tuned label for each. Approve the entire list
before submitting. The client and model calling the tool can see each prompt
and both predicted labels. Use Studio for private inputs.

Use `evaluate_local_lora` to grade 1–64 approved new cases on either retained model. Keep the same
compute target, workspace confirmation, dataset, run, adapter and approval
fields as `predict_local_lora`. Replace `prompt` with the
[`cases` array](local-lora.md#score-a-file-of-new-cases). Show the exact
inputs and expected codes for approval first. Your MCP client can see those
records. Studio can perform the same check without giving the MCP client the file.

The tool returns the score totals, one-based case numbers for fixes, regressions
and remaining errors, the ordered case digest and the overall elapsed time.
It omits request text, answer values and predictions. Results are temporary.
Changing a case, answer or their order changes the digest. Use the same cases
and dataset to compare successive runs.

For order datasets, inspect `review_qa` before acting on a prediction. It lists
one-based rows with a QA grade the balance adapter did not train on.
Paired evaluations report it independently under `earlier` and `latest`.
Those rows still count. If the expected labels are all shipping decisions
and include `hold`, `false_releases` counts predicted `ship` or `release` on
those holds for each model. The summary omits the order contents.

For two or more cases, the optional `prediction_warnings` object flags each
affected model. Its keys are `base` and `tuned` for one adapter or `earlier`
and `latest` for a pair. A `single_label` result means every answer was the
same valid label on a set that required multiple labels. A `no_valid_answers`
result means every prediction was invalid. The warnings describe this file
only. Check them before interpreting a score increase.

To compare both saved versions on a new file, check that `local_lora_status`
returns `review.alternative_id`. Use `last_completed.run_id` and its adapter
hash in `evaluate_local_lora` and add `compare_to` set to `review.sha256`.
The model loads once. The response has one elapsed time and two summaries,
`earlier` and `latest`. Their scores compare each adapter with its own
base. The top-level `case_numbers` show changes from the earlier adapter to
the latest, even after a switch. The `active_id` shows which model handles
predictions. Scoring changes neither the selection nor the development
counts used to approve a switch. Refresh the review after every switch.

Call `workspace` to check the ID, tenant, name, available datasets and environments.
For large workspaces pass `next_offset` as `offset` and repeat the first page's
`inventory` until `next_offset` is null. Restart the list if the saved data changes.
Datasets come before environments. An integrity failure counts toward the page
size, so follow the offset even when a page is empty. `operator_truncated` still
flags incomplete checks on the operator's mixed source list or environment list.
Call [`find_open_models`](open-models.md) with a family like `Inkling` or an exact
`owner/model` ID to see setup options, registered endpoints and approved training snapshots.
Use `training_catalog` and `list_endpoints` to inspect compute and inference separately.
New workspaces start without managed compute or registered endpoints.

## Pick a task in your client

Open the prompts menu in a client that supports MCP prompts. Choose
`faraday-auto` to resume work or `faraday-sample` to try synthetic stock
decisions. The other tasks are `faraday-train`, `faraday-runs`, `faraday-infer`,
`faraday-compare`, `faraday-monitor`, `faraday-performance` and `faraday-budgets`. All open without arguments
or network requests to the operator. Submitting one asks the client to follow
the read-only steps for the configured workspace.

For a specific job, open it in Studio and choose **Use MCP**. The prompt
includes its run ID and workspace checks. Alternatively, pass the run UUID
as the optional `run_id` argument to `faraday-runs`, or call `next_step`
with `goal="runs"` and `run_id`. The suggested `training_status` call
reads only that job, even when several runs are active. A plan alone does
not verify that the run exists.

In Studio, press **⌘K** or **Ctrl K**, type **MCP** and select a task.
**Copy prompt** includes the workspace and tenant checks. Paste it in
a trusted client connected to the same instance. Use **Connect a client**
for JSON or Codex TOML setup.

## Get one suggested next step

Ask your client to **call `next_step` and show the plan**. On a multi-target
installation, first call `list_compute_targets` and choose a target. Keep that
target for every call. Example for a fresh workspace:

```json
{"goal":"sample","expected_workspace":"home","compute_target":"default"}
```

The result includes a title, a Studio path and ordered `calls`. Each call has
a tool name and arguments. Inspect each result before continuing. The guide
makes no model requests, retains no examples and reserves no budget. Its
suggestions only use read-only tools. A quote can still identify blockers.

| Goal | Where to start |
| --- | --- |
| `auto` (default) | Follow an active run, inspect existing data, or try the sample |
| `sample` | Preview 60 score comparisons without a GPU |
| `train` | Check the development split and preview a LoRA run when available |
| `runs` | Inspect a running job or browse recent runs |
| `compare` | Check the evaluation environment and choose endpoints for matched tasks |
| `infer` | Check endpoint readiness and quote a short synthetic request |
| `monitor` | Review recurring mistakes, try a rule and preview new practice cases |
| `performance` | Inspect home inference studies or scoped workspace comparison reports |

The optional `expected_workspace` and `expected_tenant` fields let a Studio
handoff fail closed if the client is connected elsewhere. Neither changes the
connection. The process still checks the operator session on each call.
Inspect `capabilities` for the complete tool list and approval rules.

### Continue with a saved managed dataset

On **Training → Upload and train**, open a saved dataset and check the
evaluation. Select **Use MCP** beside the dataset name to copy a request.
Use the current operator and MCP client together. Keep the same compute
target for every call.

For a direct request, pass the full `dataset_id` to `next_step` with
`goal="train"` or `goal="compare"`. Studio also sets `expected_profile_sha256`
and `expected_dev_sha256`. Keep both when continuing from Studio. The
operator rechecks source permissions, project and development examples.
Inspect `dataset_check` for the exact dataset, profile and split. If your
operator is too old to report the project, update it before retrying.

* Training uses an inspection-only quote with the operator defaults. Keep
  `expected_profile_sha256` on the suggested `quote_training` call. In setup
  mode, verify the connection first. A missing or paused inference budget
  links to Budgets. Neither case offers a launch.
* Comparison calls `list_runs(kind="benchmark", dataset_id=…, include_checkpoints=true)`.
  The first page shows up to four recent language model checkpoints in `training_scores`.
  A checkpoint without an original score can have a verified `recheck_score`.
  Its output limit applies to that recheck. The original remains ungraded. Pass `evaluation_run_id`
  to `training_status` to inspect it. Follow `checkpoint_lookup` when there is a cursor.
  With exactly two checkpoints, follow `checkpoint_comparison` to check the test settings
  before comparing scores. These reads never start a model.
  Standalone benchmark runs are separate. For later pages omit `include_checkpoints`
  and pass `next_offset` as `offset`. Compare benchmark rows only within the same nonempty
  `comparison_group`.

## Recover a saved model after an AWS capacity failure

Call `training_status` with the original run ID. A failed run can have saved
weights even when AWS could not allocate the evaluation GPU. Check
`checkpoint_recovery` before proposing another training job.

* For `graded`, `next_action` is `view_recheck`. Follow `check_result`
  to open the independent evaluation.
  Report its passed count, total, gate and output limit as a recheck.
  The original evaluation stays empty, and the recheck does not authorize serving.
* For `review_evaluation` or `review_retry`, follow `review_model` to inspect
  the export. A review does not reserve a GPU. Any new check or session still
  requires its own quote, budget and approval.
* If the field is missing, no recovery path was confirmed by this read.
  Check active sessions and source access before suggesting a retry.

In Studio, open the failed training run. Use **View recheck** for the saved
grade. For an eligible ungraded export, **Check evaluation cost** opens
a fresh estimate for the saved weights without launching a GPU. **Review
GPU retry** opens the saved model for workloads that also requested serving.

## Choose compute

For a [customer-owned connection](customer-compute.md), confirm the provider,
workspace and masked reference in `customer_compute` before approving a quote.

Start with `list_compute_targets` (no arguments). Each row identifies an operator,
its connection status, training availability, project, methods, placements and
per-action limit. Newer operators also report the device, GPU count, profile digest,
company upload policy and support for workflow training and saved-model serving.
Discovery makes no model calls and reserves no compute. A connected target can be
inference-only. Check `list_endpoints` there. Capacity can change after discovery.

Open the `studio_path` from `next_step` on the same operator. It includes the
connected workspace, even for Home. Studio checks access there before loading
data, environments, training runs, models, evaluations, inference or budgets.
A link cannot grant access or change the compute target. Check the workspace
name before uploading data. If access fails, check the operator and membership.

For customer compute, call `training_catalog` on the selected `compute_target`.
Confirm the account suffix and pass `compute.profile_sha256` as `profile_sha256` to
`verify_compute_connection` on that same target. An operator or admin can use
this to check the provider and storage before transferring data or requesting
a quote. The check reserves no budget and grants no approval. It does not test
GPU availability or credit eligibility. If verification fails, refresh the
catalog and check the operator configuration before continuing.

On customer AWS, add `gpu_quotas: true` to `verify_compute_connection` for
[regional SageMaker limits](customer-compute.md#check-gpu-quotas-on-a-customer-aws-account).
Review `gpu_quotas.instances` for the same profile before choosing a GPU.
A zero in `training` or `serving` blocks that use. Treat `access_denied` and
`unavailable` as unknown. Even with a positive limit, other workloads may
occupy the quota.

For company examples, confirm `customer_uploads` and pass the same
`profile_sha256` to `preview_paste` with `evidence_kind="customer"`.
When `reviewed_sft_only` is true, use prompts and approved answers only.
On an [AWS profile approved for pairs](customer-compute.md#use-reviewed-preference-pairs-on-aws),
`reviewed_dpo` supports SFT and DPO. Include a distinct `rejected` reply per
row for DPO. Use `clean=true` and take `profile_sha256` from
`training_catalog.compute`.
The preview checks the catalog and keeps the rows local to MCP.
Review `save_destination`, the split and every page of rows. On approval,
call `save_data` on the same target with the exact project, preview ID and
`expected_preview_sha256`. If the project, account or profile changes,
repeat the preview and review. A local preview without a destination cannot
be saved to a reviewed-only company profile. To inspect the recommendation
after saving, pass the dataset ID and the same digest as
`expected_profile_sha256` to `next_step` with `goal="train"`. Check the
method on the resulting quote before requesting a run.

When `customer_setup_only` is true, `available` stays false. You can use
`verify_compute_connection` to inspect the account and files. A verified
receipt with this marker still means training and serving are off.
After the operator enables jobs, reload `training_catalog`, match the workspace
and profile and verify again before requesting any quote.

On a new synthetic-only customer profile, `next_step` with `goal="train"`
can suggest `preview_record_practice` with the same 60 cases as **Use synthetic
orders** in Studio. Keep the suggested `profile_sha256` and `compute_target`.
The preview reports `save_destination` with the masked account, project and
profile digest. Inspect every page with `review_data`. Use the exact project
and preview digest in `save_data` only after approval for the examples and any
retained evaluation copy. If the profile changes, the save fails. Inspect the
workspace and start a fresh preview before considering another save.

Pass the optional `model` name from `training_catalog.models` to check its files
on the operator. Continue only with `status: "verified"` and
`model_files.status: "present"` when a model was requested. If the files are
unavailable, have the operator [install the approved snapshot](customer-compute.md#check-or-install-a-model)
and check again. Do not send file paths or credentials through MCP. The check
reads file metadata and shard indexes. Staging verifies all model bytes.

| Operator profile | Where the work runs | Placement |
| --- | --- | --- |
| `local-qualification` | Local CPU, synthetic data only | `auto` |
| `kubernetes` | The operator's verified GPU cluster and storage | Operator's configured training and inference pools |
| `aws-sagemaker` | SageMaker in the configured AWS account | `auto` or a choice returned in `instance_choices` |

One operator works with the original configuration. Its target name is `default`
and callers can omit `compute_target`. To add operators, set
`FARADAY_MCP_TARGETS_FILE` to the absolute path of a private JSON file on the MCP
host and restart the process. Use a different trusted operator origin per entry,
with a dedicated credential file. Replace the sample tenant with the exact tenant
from `workspace` on the default operator.

```json
{
  "tenant": "demo",
  "targets": {
    "cluster": {
      "url": "https://operator.example.org",
      "token_file": "/run/secrets/cluster-operator",
      "max_hold_usd": "0.50"
    }
  }
}
```

- Configure up to seven additional operators belonging to the same tenant.
  A named workspace must have the same ID on each operator. For `home`, each
  operator must report the configured tenant. Check ownership separately before
  connecting installations that happen to share a tenant name.
- With multiple targets, pass e.g. `{"compute_target":"cluster"}` to
  `training_catalog` and include that field in **every** call except discovery.
  A missing, wrong or unavailable target stops that call. No automatic failover.
- Choose a target **before** importing data. Datasets, approvals, budgets, run IDs
  and endpoint registries stay on their original operator. A second operator
  needs its own approved dataset. A comparison uses endpoints registered together
  on one operator. Review each reference destination before sharing prompts.
- For additional targets, both the global and target hold limits must be present
  to start quoted work. The lower limit applies. This is a per-action check.
  Simultaneous jobs on distinct installations do not share a billing ledger.
- A new operator returns `compute.profile_sha256`. At training submission MCP
  rechecks the quote and sends this digest to the operator for a final check
  before admission. An older operator can only support the client-side recheck.

Try discovery and a synthetic preview from the same environment.

```sh
uv run --locked --extra mcp python examples/mcp_inventory.py --list-targets
uv run --locked --extra mcp python examples/mcp_inventory.py --compute-target cluster
```

The [managed-run guide](managed-runs.md) covers Kubernetes setup and data policy.
The MCP client connects to approved operators. It does not provision a cloud
account or take arbitrary provider keys, cluster credentials or URLs from prompts.
Only select methods in the target's catalog. Packed requests and Harbor
workflow training require compatible SageMaker profiles. For a
[customer cluster](customer-compute.md#stop-and-reuse-a-checkpoint), check
`compute.serve_saved` and `evaluation_only.checkpoint` in `training_catalog`.
Use the original training run ID and the same compute target for
`quote_serving` or `quote_recheck` with `target="checkpoint"`. The cluster
selects its approved inference pool. Omit `ready_at` and `l4_only`. A stopped
checkpoint needs a new approval and a passing evaluation to serve again.

## Transfer a LoRA checkpoint

Update both the MCP server and source operator. The transfer uses the operator's
`/v1/managed-runs/{run_id}/adapter` and `/adapter/{filename}` routes. These verify
the bound manifest and adapter files without reading the merged model weights.
The full artifact export still verifies the entire model.

Use a private SFTP directory or S3 prefix to move an adapter to another GPU host. The source
operator stays in charge of the run. The GPU host needs the exact base model.
One transfer copies only `adapter_config.json` and `adapter_model.safetensors`.
The dataset, base weights, optimizer state, training logs and README stay behind.
The destination receives an independent copy. Plan for its retention, revocation
and network charges. A source withdrawal blocks further transfers and checks but
cannot erase a copy already exported.

In the same host-only `FARADAY_MCP_TARGETS_FILE`, add a named destination under
`checkpoint_stores`. The example uses a single operator. Replace the sample
digest with the approved base snapshot SHA-256. Provision the dedicated private
directory (0700), restricted SFTP account, private key and pinned SSH host key
out of band. The MCP client supplies none of these.

```json
{
  "tenant": "demo",
  "targets": {},
  "checkpoint_stores": {
    "gpu-west": {
      "source": "default",
      "host": "gpu.example.org",
      "port": 22,
      "user": "checkpoint",
      "key_file": "/run/secrets/checkpoint-key",
      "known_hosts": "/run/secrets/known_hosts",
      "root": "/checkpoints",
      "bases": ["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"],
      "max_bytes": 268435456
    }
  }
}
```

Only an accessible synthetic causal language model run that passed evaluation is
eligible. Start with `list_compute_targets` to find the source operator's
`checkpoint_destinations`. Use this command for an existing run.

```sh
uv run --locked --extra mcp python examples/mcp_inventory.py \
  --compute-target default --transfer-run "$RUN_ID" --checkpoint-destination gpu-west
```

Alternatively, add `--checkpoint-destination gpu-west` when training in the
inventory example. The client shows a preview and asks for `COPY` after each
eligible run. Each copy needs its own approval. No new GPU or endpoint starts
during the transfer. Activating a model on the receiving host is a separate step.

To check where the adapter can go, open **Models → Export LoRA → Check
transfer destinations** and choose **Copy MCP check**. Paste into your MCP
client. You can also call `quote_checkpoint_transfer` with the source
`compute_target` and `run_id`, leaving out `destination`. This rechecks access,
the evaluation and both adapter files. It checks the base digest and byte
limit against local policy. It never contacts a destination, starts compute or
issues a transfer approval. Compatibility does not establish remote access.

Keep the `expected_workspace`, `expected_tenant`, `expected_artifact_sha256`
and `expected_checkpoint_sha256` values from Studio when requesting a quote.
If no destination is listed, use `setup_requirements` to configure the source,
approved base and minimum size in the operator’s `faraday-mcp` configuration
above. Restart that server. The account connector (`faraday-studio-mcp`) does
not read host configuration.

1. Call `quote_checkpoint_transfer` with `compute_target`, `run_id` and
   `destination`. Review the workspace, base, artifact, size and destination.
2. Call `transfer_checkpoint` on the same source with the returned `preview_id`,
   `approval_digest` and `approved: true`. The preview expires after 20 minutes
   or earlier on eviction. Faraday checks the source and destination hashes,
   then rechecks access. SFTP renames the temporary directory to `root/<checkpoint_sha256>`.
   The directory name binds both files and the base digest. A complete matching
   copy returns `verified`. A different or corrupt copy fails closed.
3. Call `checkpoint_status` with just the source `compute_target`, `run_id` and
   `destination` on the same workspace. It reads back the
   files and returns `verified` or `missing`. A failed verification is an error.
   After a disconnect, check status before requesting another preview. Clean up
   abandoned `.partial-*` directories on the host only after confirming the
   corresponding transfer has ended. A loader should use the verified directory
   with the matching base and ignore temporary directories.

A new transfer checks the PEFT config and both LoRA matrices for every targeted
base layer. The quote includes rank, layer count, allowed use, destination,
base digest, per-file sizes and SHA-256 hashes. The source operator needs
the original base snapshot for this check. Existing copies can still be checked
by digest with `checkpoint_status` after the base is retired.
[Check the destination base and import](model-inventory.md#check-the-receiving-machine)
using the approved `checkpoint_sha256`. The receiving operator controls publication
on that host. Import and evaluation are separate actions.

### Stage the adapter in Amazon S3

Add an S3 entry to the same `checkpoint_stores` object to return a checkpoint
to AWS. The MCP host uses its own AWS identity. Keep the bucket, prefix and
identity configuration off the client. Set a prefix dedicated to one workspace.
The example account, bucket and base digest are placeholders.

```json
{
  "aws-private": {
    "source": "default",
    "kind": "s3",
    "bucket": "example-private-adapters",
    "region": "us-east-1",
    "owner": "123456789012",
    "prefix": "demo/adapters",
    "bases": ["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"],
    "max_bytes": 268435456
  }
}
```

Configure a private general purpose bucket with all four bucket-level public
access blocks, SSE-S3, and an IAM role scoped to the prefix. The role needs
`s3:GetBucketPublicAccessBlock`, `s3:ListBucket` for missing-object checks,
and `s3:GetObject` and `s3:PutObject` for that prefix. No delete permission is
needed. Allow local temporary storage for the largest individual file. The
total adapter size limit for this transport is 4 GiB.

Use the same three MCP tools with `destination` set to `aws-private`.
Faraday checks the configured owner, uploads each file with a checksum and
a [conditional write](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html),
then reads it back. The files appear under
`<prefix>/<checkpoint_sha256>/adapter/`. Only `ready.json` next to this
directory publishes a checkpoint. An interrupted upload can leave partial
objects. Status returns `missing` until publication. A newly approved retry
can reuse matching bytes and never replaces existing objects.

Before loading, pin the digest from the approved receipt and verify that it
matches the SHA-256 of the raw `ready.json`. Verify the base digest, exact two
file names, byte counts and SHA-256 values against that manifest. Reject
partial or unexpected contents. The MCP transfer does not create a SageMaker
job. Set retention on the entire dedicated prefix, including partial uploads.

## Try the inventory example

Ask your client to call `capabilities` to see tools grouped by workflow, the connected
workspace and the configured maximum hold. The catalog lists what the bridge can
request. Use `training_catalog`, `list_budgets` and `list_endpoints` to find out
what the workspace can actually run. The `workspace` field in `list_budgets`
shows the [monthly balance and project limits](workspace-budgets.md) separately
from the endpoint allowances. Revision zero means no monthly limit is configured.
Admins can opt into `list_budgets(measure_storage=true)` for retained data and
private checkpoint sizes. For a one-month estimate, pass a decimal USD rate
with `list_budgets(storage_usd_per_gib_month="0.08")`. Review `retained_storage`
separately from the model archive reserve. This reads file sizes only and
leaves the fixed monthly reserve unchanged. See [storage coverage](workspace-budgets.md#measure-uploads-and-private-checkpoints).

Use `faraday-budgets` or call `next_step` with `goal="budgets"` to review
commitments. The returned `studio_path` opens Budgets in the connected
workspace. Sign in there as an admin to edit a limit. The MCP task is read-only.
The `workspace.usage` breakdown shows amounts held and recorded for each
activity. These are already included in the workspace totals. `reset_day`
is the configured day of the month. `next_reset` is the actual date in UTC.
When one enabled endpoint is blocked by a monthly cap, the inference guide
identifies the project or workspace constraint and opens the same budget view.

For admins, `workspace.project_usage` lists per-project commitments, including
uncapped projects. Its `items` and `next_offset` use the same `limit` and
`offset` arguments as the top-level page. Follow the nested cursor to read
more projects even when there are no more inference budgets. Finished compute
holds are still reserved. Only an operator can settle them with billing evidence.

Call `list_compute_holds` for a [stage breakdown](workspace-budgets.md#find-the-runs-holding-funds).
Use `profile` from `workspace.compute_profile.name` to see the Training allowance
or omit the filter to include prior profiles. Narrow the rows with
`status="needs_cleanup"` or `status="needs_evidence"`. Pass `next_after` as
`after` for the next page. Inspect a `run_id` with `training_status` unless
the row has `operator="go"`. Review those orders with the originating Go
operator. Their reservations count toward the balance but stay out of
`billing_holds` until reconciled and removed from the list.

For the current and earlier profiles, call `list_compute_holds` with
`aws_billing=true`, `group_by_profile=true` and optionally a `project`.
Each entry in `billing_groups` includes the project, profile, stage count,
eligible reservations (`eligible_held_usd`) and ready stage IDs (`billing_holds`)
on this page. A group may have no eligible stages. Repeat with `next_after`
as `after`. Keep groups separate. The amounts are still reserved.

For one profile, send `profile` instead of `group_by_profile` to get the
original top-level `billing_holds` list. This also works on operators that
support AWS review but predate grouping. Give the stage IDs to the operator for a
[private preview](managed-runs.md#record-approved-aws-charges). Keep payer
files and approval on the operator host. MCP cannot record charges.

If an older operator returns 404 for the stage report, admins can request the
current `profile` by name without a cursor or status. MCP can show
`finished_stages` when the complete list fits in the catalog (at most ten runs),
all holds are finished, and the run amounts match both budget snapshots.
An incomplete or changing ledger stops the review. A response with
`billing_available=false` contains reservations only. It cannot establish
cleanup, confirm a charge or provide inputs for a settlement batch.

Call `list_request_holds` for a read-only [request breakdown](workspace-budgets.md#find-the-requests-holding-funds).
For example, pass `project="orders"`, `status="failed"` and `limit=10`.
The outcome filter narrows the rows while totals still include every outcome.
Pass `next_after` as `after` to continue. Check one returned `request_id` with
`inference_status`. No request text or provider credentials are returned.

The [example client](../examples/mcp_inventory.py) starts a real stdio server and
uses the same environment variables as the configuration above. It checks 200
synthetic stock decisions, including equality and one-unit differences. The default
command previews the data without writing it, calling a model or starting compute.

```sh
uv run --locked --extra mcp python examples/mcp_inventory.py
```

To continue, substitute your reviewer ID, two compatible SFT model names and an
optional registered reference endpoint from your workspace. Omit `--reference`
to keep the comparison on the trained endpoint alone. Omit `--instance` for
automatic placement.

```sh
uv run --locked --extra mcp python examples/mcp_inventory.py \
  --reviewer "$REVIEWER" --model "$SMALL_MODEL" --model "$LARGE_MODEL" \
  --instance auto --reference "$REFERENCE_ENDPOINT"
```

Review all examples before typing `SAVE`. The client trains one model at a time on
the same dataset. It asks separately before starting each job, comparison and
inference call. It requests 90 SFT steps, LoRA rank 8 and a short serving session.
For a passing model that reaches serving, it offers ten development cases and one
standalone prediction. Check the deadline, available budget and endpoint lease.
A reference request sends synthetic examples to the destination shown in the plan.
The client offers to stop the session. If interrupted, check the printed run ID in
Studio and stop it there. Quitting the client leaves the operator in control of the lease.
Use a single frozen test comparison to report quality on unseen cases.

Check the original training runs in `list_models` or `model_status` before
interpreting a score difference. Use `method`, `metadata.lora_rank` and
`training.steps`. The optional `training.max_length` limits tokens per
training example. `training.sample_every_steps` is the requested sampling
interval. A missing limit is unknown. Use `compare_base` to check improvement
over the untuned model.

When `compare_models` reports `different_settings`, check `baseline.settings`
and each candidate's `settings`. Compare the requested grading rule, minimum
score, output token limit, evaluation limit and request timeout. For raw orders,
`raw_order_minimum` includes the workspace policy. For Harbor, `max_samples`
limits model requests across the workflow. A recheck preserves the original request. The serving worker, batching and execution contract
can also prevent a match. Only a returned `difference` supports a ranking.
REST clients can request the same fields with `include_settings=true` on
the pair, multi-model and base comparison routes.

For two eligible text checkpoints, call `compare_models` with the two training
IDs and `matched=true` to inspect a [shared test](model-inventory.md#use-the-same-test-settings-for-two-checkpoints).
Wait for active checks to finish. A `retry` with `refresh_reason` keeps the
previous evaluation ID. Explain whether the grader (`grader_changed`) or
worker and batch settings (`execution_changed`) prevent reusing that score.
When the training input limits differ, show the smaller `max_input_tokens`
from the review and verify it is the same in the quote.

For exactly two synthetic checkpoints on managed AWS, add `plan_checks=true`
to `compare_models` with `matched=true`. Omit `latest` and `additional_candidates`.
This prices a shared test even when the training input limits differ. Show
`remaining_checks`, the per-check `hold_usd` and `host_limit`, the combined
`remaining_hold_usd` and any `shortfall_usd` for `standard` and, if available,
`shorter`. Warn that a shorter deadline can time out. With no checks left,
both prices are null. Planning never reserves funds. To check progress while
an evaluation is running, omit `plan_checks`.

When using a plan, pass its `profile_sha256` as `expected_profile_sha256`
and the chosen limit's `seconds` as `serving_seconds` in the quote.
For each side marked `ready` or `retry`, call `quote_recheck` with that
`run_id`, `target="checkpoint"` and the other training ID in `match_with`.
Show the settings, full case count, individual `total_hold_usd` and combined
`remaining_hold_usd` at that duration. Check `pair_fits_budget` before starting.
Each `start_recheck` needs separate approval of the current quote. Reopen
`compare_models` with `matched=true` after cleanup. `comparison` is empty until
both scores are verified. Use `comparison.difference` only when present.

On managed AWS, use `compare_models` with `plan_checks=true`, `baseline`,
`candidate` and optionally `additional_candidates` to price two to ten
distinct synthetic checkpoints on one full test with identical settings.
This reads latest ordinary grades automatically. Omit `matched`.
The plan's `settings_sha256` includes the worker and batching configuration.
A complete set of matching grades needs no new checks after a worker upgrade.
Show the standard and optional shorter maximum holds, budget shortfall
and timeout risk. No funds are reserved. Skip `graded` rows, including
failed gates. For a chosen `needs_check` row, call `quote_recheck` with
its `run_id`, `target="checkpoint"`, the selected limit's `seconds` as
`serving_seconds` and the plan's `profile_sha256` as `expected_profile_sha256`.
The host ceiling still applies to each start. Review each current quote
separately and ask for approval before `start_recheck`. Refresh after cleanup.

For a group using the same full test and settings, omit `match_with` to
[reuse one ordinary check per checkpoint](model-inventory.md#reuse-a-check-across-several-pairs).
Compare with `latest=true`. A `source_profile_sha256` in a private quote means
the saved training profile differs from the current AWS `profile_sha256`.
Show both and the new hold before asking for approval. When available,
`evaluation_floor_seconds` includes previous startup and grading time.
Allow extra time for variability. To change `serving_seconds`, quote again.
A timeout can incur charges without producing a grade.

For a saved model, call `compare_base` with its training `run_id`. Use
`latest=true` to include a newer checkpoint score. If evidence is missing,
`quote_recheck` takes that training ID, `target` (`base` or `checkpoint`) and
a time limit in `serving_seconds`. Pass `expected_profile_sha256` from the
selected operator to pin the review. Show the exact hold and test digest. A quote
over the host cap is for inspection only.

After AWS runs out of capacity before the first private evaluation,
`model_status.first_evaluation` identifies the original synthetic SFT test.
Request a checkpoint quote. If `next_action` is `review_in_studio`, open
`studio_path` on the same operator. **Review evaluation** checks the live
quote against the link. Only **Start evaluation** reserves compute. The
link expires when the terms change or another operator finishes grading.
Use `model_status.evaluation_run_id` with `training_status` to see that
separate result. Inference stays off.

For a synthetic exact-match test interrupted before grading, use
`next_step` with `goal="infer"` and the original training ID. It points to
a private checkpoint quote or the independent evaluation already in progress
or completed. The guide never launches compute.

On the evaluation run, pass `case_start=1` to `training_status` for up to 50
rows at a time. Continue with `evaluation_cases.next_case` until null.
`available=false` means row details are unavailable. Every row in a batch
shows its full latency and an equal share of the timed call's estimated
cost in `estimated_call_usd`. Missing rates return null. Use the session
receipt for startup, idle time and total costs.

If `inspect_only` is true, show the operator and host limits separately.
When `evaluation_budget.serving_seconds` is present, offer a fresh
`quote_recheck` with the shorter duration, the same training ID, profile and
target. Startup and grading share the deadline. A timeout can cost money
without returning a score. Never turn a suggestion into an approval.

With approval of the new quote and its full hold,
call `start_recheck` with the new quote's `run_id`, `approval_digest`,
`approved=true` and `max_hold_usd`. Follow that ID with `training_status`.
Keep the same compute target throughout. The check stops after grading.
Call `compare_base` again with the original training ID. Report a change only
when `comparison.difference` is present.

For a completed SageMaker training job with a hold, an administrator can
call `training_status` with `verify_aws_usage=true`. This requests a fresh
provider check using Studio's workload role. `training_meter` reports the
matched run and revision, GPU instance, billable seconds and check time
after confirming cleanup. No charge is recorded or hold released. Omit
the flag for ordinary polling without extra AWS reads.


## Prepare an export with an agent

For a reproducible exercise, use the [stock export](../examples/datasets/stock-cleanup.csv)
as `content` with `evidence_kind="synthetic"`. In the workspace client, run
`list_workspaces` first and keep the workspace and compute target fixed.

1. Inspect, then preview with `clean=true`. Review `mapping.automatic_fields`,
   `review_fields`, `quality`, exclusions and split warnings. Complete typed
   business quantities and QA grades can be included automatically. An explicit
   `extra_columns` list replaces those choices. Use an empty list to opt out.
   Optional `context_content` accepts a second approved export with the same
   group header and one `context` per group. A partial or ambiguous match fails.
   Use `quarantine_sensitive=true` on both calls to exclude flagged selected
   records by number. Sanitize before sending anything to an MCP client.
2. On a configured company target, pass `use_workspace_policy=true` on
   `preview_paste` and the verified profile digest for customer-owned compute.
   SFT-only policy drops implicitly detected rejected replies and reports that
   choice. Explicit pair requests still require compatible compute.
3. Review all pages. After approval call `save_data` with the original preview
   digest, the usual approval fields and `prepare_training=true`. For customer
   data, add `include_customer_examples=true` only on an approved client that
   may receive suggested examples. The receipt includes the development check
   and arguments for `next_step`. If a check fails, use the saved ID to recheck.
   Never repeat the save.
4. Inspect `gap_preview` when present. The same operation is available via
   `preview_training_variants(recipe="gaps")`. After approval for selected IDs,
   call `save_training_variants` with `prepare_training=true` to get the new
   evaluation and handoff. Continue with the selected version's `next_step`
   arguments. Review the quote separately before authorizing a paid run.
5. After use, `monitor_inference(preview_practice=true)` can return a fresh
   synthetic preview for the most frequent supported, reviewed error. It
   reuses no customer text. An empty preview means no supported errors were found.
   A preview neither changes the live model nor schedules retraining.

In Private Studio, `next_step` can suggest a synthetic preview in an empty
workspace even when local training is disabled. With one saved dataset it
suggests `check_dataset` to inspect the split. Neither action starts a GPU
or transfers the dataset. Training still needs a connected compute profile.

Try this request with a sanitized sample in a trusted client.

> Inspect the export. Group related records, identify the input and reviewed
> answer, and show me excluded rows and the training method. Stop if there is
> no reliable answer. Wait for approval before saving. Then preview ten
> training examples and show me what changed.

Call `inspect_data` with the following synthetic sample. The MCP client receives
the paste. The tool returns column names and counts, a proposed mapping where
possible, and no cell values. The operator receives no rows during this step.

```json
{
  "evidence_kind": "synthetic",
  "content": "Case ID;Question;Approved Answer\nA;Route a broken unit;repair\nB;Request a quote;sales\nC;Check delivery;support\nC;Check delivery;support"
}
```

Pass the same arguments with `clean: true` to `preview_paste`. This sample
keeps three answers, reports duplicate record 4 and suggests SFT. Review the
mapping and excluded records. For unfamiliar fields, set `group_column`,
`prompt_column`, `answer_column` and any `extra_columns` known at prediction
time. Use `independent_questions: true` only for unrelated examples without a
group identifier. Never use a unique row ID to split related conversations.

- One answer per input suggests SFT. Omitting `rejected_column` in cleanup
  mode detects preference pairs. DPO needs three usable groups and is suggested
  when at least half the usable answers have pairs. Set `rejected_column` to a
  specific field to require pairs, or to `null` to use answers only.
- Text chat exports can use `messages`, or paired `chosen` and `rejected`
  conversations with identical context. The final assistant message is the
  answer. Review tool calls as traces. Use transcripts, captions or OCR text
  for media. This workflow trains on text.
- Check `training_catalog` before `quote_training` with `method: "auto"`.
  Human review of pairs for reward training requires separate confirmation.
  A recommendation never launches a job.

In the full workspace MCP, after [review and save](#preview-review-and-save),
call `preview_training_variants` with the saved SFT `dataset_id`, `recipe: "auto"`
and `limit: 10` (1–20). On customer compute, include the reviewed
`profile_sha256` from `training_catalog`. Allow `include_customer_examples: true` only on a client
approved to see those inputs and labels. Inspect each original and proposed
answer. After approval, pass the returned `preview_id`, `selected` candidate
IDs, `approved_by` and `approved_for_training: true` to `save_training_variants`.
This creates a new dataset and verifies both development and test file hashes.
Use the new ID when quoting training. Keep the original for comparison.

### Review new situations for open-ended replies

For a reviewed free-text SFT upload, use `preview_follow_ups` in the full
workspace MCP. Pass `dataset_id`, the original `evidence_kind` and a `situation`.
Try `mixed`, `deadline`, `no-phone`, `missing-id`, `delegate`, `retry` or
`custom` with a `change` of up to 320 characters. The default limit is 10
training cases and the maximum is 20. For company data, allow
`include_customer_examples: true` only on an approved client. Pass the
reviewed `profile_sha256` from `training_catalog` on customer compute.

Show the prompts to the reviewer. Skip any that do not fit. After approval,
call `save_follow_ups` once with `preview_id`, `approved_by`,
`approved_for_training: true` and a list of `replies`. Each reply needs a
case `id`, an `answer` and `model_assisted: true` if a model helped. For a
custom message, repeat `change` exactly. The preview expires after 20 minutes.
Both tools use zero model calls. Run `check_dataset` on the returned child ID
before requesting a new training quote. See the
[training guide](training-loop.md#add-follow-ups-to-free-text-replies) for
the holdout rules and API example.

## Preview, review and save

For a first run, ask the client to call `preview_synthetic` with this input.

```json
{
  "task": "compare", "left": "Stock", "right": "Demand",
  "yes": "ship", "no": "hold", "count": 30, "seed": 42, "edge_percent": 20
}
```

This calls the [numeric generator](synthetic-data.md) without invoking a model.
Choose `pairs: true` to add rejected answers. Each generator `offset` starts a
separate preview. For pasted input, call `preview_paste` with a table or JSON.

To check whether a model can answer the same question in different words,
add a `wording_test` to the MCP preview. The following recipe keeps 201 training
pairs and 57 development cases unchanged. It appends 120 new questions after
the 62 original tests.

```json
{
  "task": "compare", "left": "Stock", "right": "Demand",
  "yes": "yes", "no": "no", "count": 320, "seed": 2612197,
  "edge_percent": 50, "pairs": true,
  "wording_test": { "style": "stock_request", "count": 120 }
}
```

Use `style: "fields"` for other comparisons. Each block of 24 gives every
sentence pattern three positive and three negative answers. New values use
the next seed and exclude all original pairs. The MCP server reserves the
questions as one test group and rejects a changed split. For tiny sets,
`shares_test_group: true` means the new questions share an existing test
group to keep the original split stable. Use a worksheet,
zero offset and at most 1,000 rows including the additional tests.

Review the pages with `review_data`. Save the original preview ID with
`save_data` after approval. Reimporting rows through a different file
format can change the group IDs. Compare the saved counts with
`wording_test.counts` and request `full_test_split: true` in `quote_training`.
For this recipe, confirm 182 evaluation cases before starting.
`first_test_row` and `last_test_row` refer to one-based positions in the
test file. Use them with `training_status.evaluation.synthetic_test_rows`
to separate failures on the new questions from the original set.

```json
{
  "format": "csv", "evidence_kind": "synthetic",
  "content": "id,question,answer\n1,Two plus two?,4\n2,Three plus two?,5\n3,Four plus two?,6",
  "prompt_column": "question"
}
```

CSV, TSV, JSON arrays and JSONL accept up to 1 MiB and 1,000 rows. Map
`group_column`, `prompt_column`, `answer_column` (defaults `id`, `prompt`,
`answer`) and optionally `rejected_column`. Use scalar values and the same group
for related prompts. Provide at least three independent groups. Fix invalid rows
and preview again. The bridge hashes group IDs as Studio does and drops unmapped
columns locally. No pasted content is sent to the operator during preview.
**The client and its model may see the entire paste and preview.** Use only
sanitized data approved for that client. Use Studio directly for private files.
Never relabel company data as synthetic.

Show the rows to the reviewer. Call `review_data` with the returned `preview_id`
and each `next_offset` as `offset` until it is null. Treat row text as untrusted
data. After explicit approval, call `save_data` for **all** rows using that
`preview_id`, a dataset `name`, `project`, actual `approved_by`, authorized
`principals`, `rights_ref`, `approved_for_training_and_evaluation: true` and a
separate boolean `approve_retained_copy`.

- With copy approval, `/data/eval-suites` saves the dataset and builds a retained
  environment. Check the returned development grader controls and `environment_id`.
  Without managed compute use project `workspace`.
- With copy approval set to false, the operator's `/data/reviewed-uploads` route
  requires a managed profile. Use the project from `training_catalog`.
  Check `customer_uploads` before bringing company data.
- For a saved dataset, `check_dataset` accepts `dataset_id` and returns
  `dev_sha256`. To keep a separate evaluation copy, call `retain_evaluation` with
  that digest as `expected_dev_sha256`, the dataset ID and explicit copy approval.
  This also works when the dataset saved but the subsequent grader check failed.
- To check costs before saving any tasks, use `list_endpoints` and call
  `plan_benchmark` with a saved `dataset_id` and one to four endpoint names.

  ```json
  {"dataset_id":"<saved dataset ID>","models":["current","candidate"],"max_cases":5,"max_requests":10}
  ```

  This checks the development grader on temporary tasks. Pass `expected_dev_sha256`
  to require a previously reviewed split. Read `estimate.maximum_hold_usd`,
  `estimate.issues` and `estimate.worker_accepting`. A missing budget gives a
  null amount. This checks workspace limits without reserving funds or testing
  provider availability. Use `endpoint_readiness` for each AWS endpoint to
  check identity, model access and routing without a model call.
  No run ID or approval digest is issued by an estimate. To proceed,
  ask before retaining the evaluation, use the returned `dev_sha256` as the
  retention pin, then call `plan_benchmark` again with only the new
  `environment_id` and the same settings. Review the current price and
  destinations before requesting separate approval to spend.

## Compare a CPU candidate

If `check_dataset` returns `cpu_trial`, show the dataset, method, split sizes
and development digest. After approval call `train_cpu_trial` with the
same `dataset_id`, the offered value as `mode`, `dev_sha256` as
`expected_dev_sha256` and `approved: true`. Keep the compute target fixed.
This fits temporary CPU models using only the training split, then reports
aggregate development scores, timing, fixes and regressions. For word classifiers,
`new_wording` reports the scores on unfamiliar text patterns separately. No GPU or provider
hold is needed. Example bodies and manual inputs stay out of this tool.
Open the [Studio trial](cpu-trials.md) to inspect individual cases.

### Review additions and check fresh cases

Use `preview_cpu_revision` on an eligible supervised dataset after reviewing
the additions. Keep the same workspace, compute target, `dataset_id`, `mode`,
`expected_dev_sha256` and `evidence_kind`. Supply the reviewer as `approved_by`,
`approved_for_training: true` and 1–64 independent `rows`. Each row needs
`prompt` and `answer`. For company data, also include a `group` alias computed
as SHA-256 of the UTF-8 bytes of `faraday-upload-v1`, a NUL byte and the
original group ID, in that order. Keep raw group IDs out of MCP.

Optionally supply up to 64 labeled `checks` in the same format, with
`approved_for_evaluation: true`. These temporary cases must be separate from
the existing dataset and the training additions. Check `validation` for fresh
scores and `comparison` for development scores. Show any new errors alongside
the fixes. `practice_before` and `practice_after` measure the additions themselves.

Show the exact preview, including the proposed dataset ID. After separate
storage approval, call `save_cpu_revision` with the returned `review_id`,
`preview_id` and `approve_storage: true` in the same session. A review is
single-use and expires after 20 minutes or earlier if evicted. Only training
additions persist in the new version. Use its ID with `check_dataset` and
`train_cpu_trial` to compare with the previous version again.

## Quote training or plan a comparison

1. Choose a compatible method and model from `training_catalog`. Call
   `quote_training` with a short lowercase job `name`, `dataset` ID, `method`
   and optionally the model, LoRA settings, metric and `serving_requests`.
   Set `full_test_split: true` on new SFT, DPO or GRPO text runs to check the
   whole test split in one evaluation. The usual short form checks up to 100
   cases, with separate full coverage rules for raw orders. The full option
   checks that `request.evaluation.max_samples` matches `counts.test` and
   refuses more than 1,000 cases. Verify that count and the time and spend
   limits before approval. For evaluation without hosting, set
   `serving_requests: 0`.
   For `sft_env` or `grpo_env` pass the environment ID as `dataset`.
   When present, show `training_pricing.lowest_compute_usd` through
   `highest_compute_usd` alongside the hold. The [stage estimates](customer-compute.md#compare-compute-costs-before-approval)
   list training and serving options independently, including cleanup.
   `full_stage_usd` uses the full time window before credits. A zero
   serving request count still includes evaluation for policy training.
   If the field is absent, show the limits and leave the estimate unknown.
   Method `auto` delegates selection to the operator. Choose an `instance_type`
   only from `instance_choices`. Without `compute_rate.instance_types` the
   only option is `auto`, which omits the field. GPU rates alone imply no
   placement choice. Review the expanded request, time limits, compute hold
   and inference hold. A quote reserves nothing.
   For a read-only plan, add `inspect_only: true`. This works even if all
   slots are busy or a budget is short. It returns no approval digest.
   Review each entry in `launch_blockers` or use `launch_blocked` for older
   operators. If a run hits a funding limit, open the returned `studio_path`
   in Studio to review that workspace’s budget. A slot shortage or a limit
   on the MCP host alone does not produce a budget link. A money check's `shortfall_usd` includes existing commitments
   over the cap. Never sum overlapping limits. Check the separate `host_limit`
   and `next_action`, then request a fresh quote before approving.
   On SageMaker, `request_fit` can suggest a smaller `serving_requests` count
   that fits both the operator limits and the host cap. It preserves training,
   evaluation and GPU time. Zero means save the model after evaluation with no
   serving session. Confirm the count with the user, then call `quote_training`
   with that count and the original settings, omitting `inspect_only`. Only
   the new quote can provide an approval digest.
   If skipping serving still exceeds a spending limit, compact quotes for new
   SageMaker text runs can return `stage_budget`. Show `minimum_compute_usd`
   including cleanup and `minimum_shortfall_usd` across the applicable caps.
   When `stage_limit_seconds` is present, it gives the longest equal time
   limit that fits both stages with `serving_requests` set to zero. Shorter
   deadlines can interrupt training or evaluation. Keep the same data and
   steps. Confirm the change and quote again with those two fields. If no
   time fits, do not propose a smaller test set or a lower cleanup allowance.
   Supply an earlier managed run ID in `compare_to` on `quote_training` or
   `training_status` to see changed stages and profile changes.
   `workflow.limits_usd` counts the shared evaluation and serving GPU once.
   If `saved_model` is present, you can skip training. For `saved`, inspect
   `model_status` with its `run_id`. For `reuse` or `wait`, use
   `training_status` with its `session_id` as the run ID. For `start`, call
   `quote_serving` with the suggested `run_id`, `serving_seconds` and
   `serving_requests`. Check the artifact digest and show the current quote.
   Starting a session needs its own approval. A training approval always
   launches a separate training run. A change in the suggested session alone
   does not invalidate training approval. Capacity and cost are checked again.
2. Follow the start procedure below. Use `training_status` with the run ID to
   check the phase, evaluation gate and compute holds. A benchmark requires a
   serving endpoint. If a job passes and serves, use its `endpoint.model`
   while the lease is active. Saving weights alone creates no endpoint.
3. Use `list_endpoints` to select the exact names of the candidate and any
   configured frontier references. Call `plan_benchmark` with `environment_id`,
   `models` (one to four names), `max_cases`, `max_requests` and `protocol`.
   For a rate-limited provider, include `"requests_per_minute": {"my-endpoint": 9}`
   with an integer rate for each endpoint you want to pace. Choose a rate
   below the available provider quota. All concurrent cases, batches and tool
   steps for that endpoint in this run share the rate. Other runs, endpoint
   aliases and external traffic can still consume the provider quota. The
   approval covers these settings. No calls are retried.

   Pacing is included in task latency. The case report records
   `pacing_wait_ms` separately. At 10 calls per minute, 74 calls need at
   least 438 seconds between the first and last starts. Leave time for other
   models, inference and verification. The plan blocks comparisons where
   pacing across all batches alone would exhaust the run deadline.

   For an uploaded dataset with multiple acceptable answers, set
   `blind_review: true`, `split: "dev"`, `protocol: "direct_answer"` and two
   endpoints with output capture for evaluation. Allow two requests per
   question. After the run, [review the pairs in Studio](paired-workflow-comparisons.md#review-replies-without-a-single-right-answer).
   Use `max_cases: "all"` to include every task in the selected split. A
   37-order test with two direct-answer endpoints and one trial needs
   `max_requests: 74`. Check `partition_size`, `unique_tasks_per_model`,
   `maximum_model_requests` and `total_hold_usd` before approving. The
   maximum is 256 requests across the run, including warm-ups, repeats and
   tool steps. A full split that cannot fit is rejected before dispatch.
   Use `direct_answer` for datasets and `json_actions` for recorded tool tasks
   with [frontier endpoints](frontier-task-benchmarks.md). Only registered,
   workspace-funded endpoints are supported. There is no personal-key input.
4. Review the destinations, capture settings, budgets, worker availability and
   maximum requests. Resolve blockers before starting. Stay on `split: "dev"`
   while iterating. For a final test, freeze [evaluation rules](workflow-evaluation-rules.md)
   in Studio and pass the matching `evaluation_policy_id`. The operator allows
   one admitted test per environment even without rules, including failed or
   stopped runs. Previewing does not consume that opportunity.

## Approve, start and track

Only after human approval, call `start_training` or `start_benchmark` with
the preview's `run_id` and `approval_digest`, `approved: true`, and the human's
`max_hold_usd` as a decimal amount. The lower of this amount and the host
limit applies to the **total** quoted hold. This is a per-run admission check.
It does not cap the final invoice, storage, shared infrastructure or cumulative
spend. Operator permissions and budgets still apply.

The bridge rechecks the training quote before submitting its unchanged request.
The comparison worker checks the saved spec and approval digest at admission.
Starting a benchmark can send approved task data to external providers.
The run ID doubles as the idempotency key. Each process keeps up to eight pending
previews in memory for 20 minutes. Submitting consumes the preview. Restarting
clears it. No write retries automatically.

Use `list_runs` with `kind` set to `training` or `benchmark` for recent IDs.
Use `list_runs(kind="recorded")` to read up to the latest 100 external training
records in this workspace. The response includes baseline and trained scores,
the training estimate and the hosting outcome. The baseline may be a prior
adapter. Use `next_offset` to page through these records. If `truncated` is true,
open **Training → Recorded** in Studio for older records. Recorded IDs cannot
start training or serving.

For a recorded run, `evaluation.benchmarks` contains the original comparisons.
`measurements` lists subsequent full passes on that same test split, including
references. Check `benchmark.scope` before comparing latency. Worker timing
excludes the network round trip, endpoint timing includes it. A measurement's
`compute_estimate_usd` includes its timed pass. Use the window in `cost_basis`
and do not add the two costs. When present, `worker_http` indicates a private
HTTP test inside one worker. `earlier_placements` lists unsuccessful capacity
requests separately. Their upper bounds are conservative estimates and carry
no accuracy score. A true `measurement_error` means a linked receipt
failed its integrity check and is omitted. To attach evidence as an operator,
POST a `BenchmarkReceipt` to `/v1/training-records/{id}/measurements`. Replaying
the same resource and scope is idempotent. This changes neither the original
training result nor the budget.

For a saved dataset pass `kind="benchmark"` and `dataset_id` to see model
scores across runs. Follow `next_offset` until it is null. This read-only
view is also in **Evaluations → Datasets → View results**. Compare rows
across runs only when their `comparison_group` values match and are non-null.
Training evaluations are stored separately. When there are no benchmark runs,
the first page includes `checkpoint_lookup`. Use its `list_models` arguments
to look for checkpoints trained on this dataset. The lookup does not imply
any exist. For two checkpoints, use `compare_models` with `latest=true` to
include rechecks. In Studio choose **Compare checkpoints** on the same page.

`benchmark_status` reports aggregate coverage, pass rates, latency, token
estimates, holds and recorded charges. Missing charges remain unknown.
Use `compare_results` with `run_id` and a `baseline` endpoint name for paired
differences. Inspect or stop runs in the same Studio workspace. On any timeout
or unclear response, look up the original ID or saved dataset before retrying.

To see which trials changed, call `compare_results` with the same `run_id`
and `baseline` plus `dataset_id`, `candidate_run_id` and `candidate`. Use the
endpoint names from `list_runs(kind="benchmark", dataset_id=...)`. Choose
complete results with matching `comparison_group` values. The response includes
fixes, regressions, shared misses and shared passes. There is no provider call.

The same response includes `metrics` for `pass_rate`, `p50_ms`, `p95_ms`,
`tokens`, `recorded_usd` and `usd_per_correct`. Each metric gives the
baseline, candidate and signed delta (candidate minus baseline). Multiply
the pass-rate delta by 100 for percentage points. USD values are decimal
strings. A null delta means at least one value is unavailable. Zero passes
leave cost per correct answer undefined. Charges include warm-up requests
and retries. They exclude estimates, holds and other operating costs.
For runs with warm-ups, look for `warmup_usd`, `measured_usd` and
`measured_usd_per_correct` on the saved rows and paired metrics. The
measured values cover scored requests, including retries. Each phase can
be unknown independently. Never subtract an estimate from the total to
fill a missing price.
Latency includes time waiting for request limits. Check
`baseline_requests_per_minute` and `candidate_requests_per_minute` for
differences. A null limit means Studio did not pace that endpoint.

For multiple saved results in that group, call `compare_results` with
`dataset_id`, `run_id`, `baseline` and a `candidates` list of one to twelve
pairs. Use the run IDs and endpoint names returned by `list_runs`.

```json
{
  "dataset_id": "<dataset digest>",
  "run_id": "<reference run UUID>",
  "baseline": "reference",
  "candidates": [
    { "run_id": "<reference run UUID>", "endpoint": "small" },
    { "run_id": "<second run UUID>", "endpoint": "small" }
  ]
}
```

Each entry in `rows` has paired counts and the same metrics as a single
comparison. Rows follow the request order. An incomplete or incompatible
selection fails as a group. Use the single-pair form for individual task IDs.
Earlier operators can return task outcomes alone. See
[saved model comparisons](paired-workflow-comparisons.md#check-what-changed-between-two-saved-models).

### Compare saved blind reviews

For tasks where several replies could be right, open **Reviews → Replies** in
Studio and finish a blind comparison. Use `list_prompt_reviews` to find recent
IDs and follow `next_offset` to see more. Each completed comparison has
`completed` equal to twice `prompt_count`. Call `compare_saved_reviews` with
two to five distinct `run_ids` sharing a `comparison_key`. Read each run
separately. The same baseline can earn different preferences against
different opponents. Only `ready` rows have scores.

These two tools are read-only. Company sign-in shows your own judgments.
An installation token uses the shared operator's judgments. Viewers cannot
read either. Prompts, answers, edits, free-text revision names and reviewer
emails stay in Studio. Use `endpoint_digest` to identify an endpoint version.
Check [saved comparisons](paired-workflow-comparisons.md#compare-saved-runs-on-the-same-requests)
for retention and cost rules.

### Continue a comparison after an operator restart

`benchmark_status` reports `continuation_available` for an eligible interrupted
full-split direct-answer run. To review it, call `plan_benchmark` with the same
environment, endpoints, split and settings plus `resume_run_id` set to its ID.
Review `resume.remaining_by_model`, unresolved cases and the new maximum hold.
Use a new explicit approval with `start_benchmark`. The original approval will
be rejected. This continues the existing run and preserves its test claim.
A manual stop, changed model or altered policy cannot qualify. An attempted
request with an unknown outcome will never be replayed.

### Change the grader without paying for new answers

Open a completed development report in Studio and expand **Regrade saved answers**.
Choose a grader, preview the changes, then save a separate scorecard. Each changed
trial links to the original request. Changing a grader measures the same answers
under another rule. It cannot establish a model improvement.

| Grader | What counts as a match |
| --- | --- |
| `text-v1` | Exact text after trimming leading and trailing whitespace |
| `label-v1` | Same label after folding case and collapsing whitespace |
| `json-v1` | Same JSON structure and types, independent of object field order. Duplicate keys and nonfinite values fail. The references must all be valid JSON. |

For runs with several models, compare `matched_rows`. Every model is scored on the
same task IDs and repetitions with eligible answers from all models. Zero matched
trials means there is no comparison. The per-model `rows` and `changes` still
cover all eligible answers so a missing response cannot hide a reviewable change.

For MCP, call `preview_regrade` with the `run_id` and `grader`. Review the
per-model counts, exclusions and changed trials. After approval call
`save_regrade` with the returned `preview_id`, `approval_digest` and
`approved: true`. Preview again to retrieve saved scorecards. The API also supports
`GET /v1/environments/reports/{run_id}/regrades?grader=label-v1` and
`POST /v1/environments/reports/{run_id}/regrades` with the grader, approval digest
and explicit approval. On the operator host, use `faraday env regrade RUN_ID --grader label-v1`
and add `--approve-digest DIGEST` to save that preview.

Before starting a development comparison, check the per-model `regrade_capture`
field in `plan_benchmark` or the API plan. With `capture_off`, `metadata_only` or
`output_excluded`, the original scores remain available. A new grader would
require a new run. With `output_requested`, reuse depends on the saved output
and current permissions. The preview never turns recording on. Only enable output
capture for approved data. Final tests and prompt searches have no regrade plan.

When answers are unavailable, `preview_regrade` breaks down that count in
`unavailable_by_reason`. Unusable answers from endpoints that requested output
share one `not_available` count. This keeps the reason a particular trace was
removed private. Changing settings cannot recover an old answer.

Use fixed-prompt, direct-answer or JSON-action development comparisons. The
operator checks the final answer captured by the host against the original
grade and task. Output capture needs evaluation rights. Unavailable, expired,
withdrawn, rejected or redacted answers are excluded. Saved scorecards contain
scores and identifiers only and are hidden if any included answer becomes
unavailable. No regrade writes a training label, calls a model or opens a final test.

### Retry confirmed timeouts

A direct-answer development run can finish with missing scores if a provider
reports HTTP 408 or 504. It continues the other approved measured tasks without
retrying the failed request. Other failures still stop dispatch. If
`benchmark_status` includes `retryable_timeouts`, choose **Review timeouts**
in Studio or call `plan_benchmark` with the exact original options,
`resume_run_id` set to the same run and `retry_timeouts: true`. The API uses
the same fields on the plan and run routes. Check the failed request IDs,
counts per model and additional hold, then obtain fresh approval before
`start_benchmark`. A prior timeout might still be billed.

One retry pass is allowed within the 256-request cumulative limit. It preserves
all original receipts, holds and answered trials. The report keeps the replaced
timeout cases in `original_timeouts`. Task latency sums both attempts, excluding
the approval wait. Resumed batch throughput stays unavailable. Wrong answers,
unconfirmed deliveries, local disconnects, stopped runs and final tests never
qualify. The operator rechecks the journal, source, budget and endpoints
before dispatch.

## Run the complete local check

From the repository root, with uv and Python 3.12 installed, run

```bash
uv run --frozen --python 3.12 --extra training --extra mcp --group dev \
  python -m pytest -q -s tests/test_mcp_posttraining.py
```

The first environment setup can download Python packages. The test uses a tiny
model built on disk, a temporary workspace, a real stdio client and local HTTP
servers. It needs no cloud account, downloaded weights or provider keys.

1. The client generates 196 synthetic CSV rows. It checks all 192 retained
   rows against the expected projection, including their lot grouping.
2. It saves the approved data, reviews a draft, trains LoRA adapters and tests
   a confirmed checkpoint once on 32 reserved cases.
3. The test host verifies the recorded checkpoint, starts its model server
   on loopback and registers the private route. In a regular workspace this is
   an operator step. A passing evaluation never deploys a model.
4. The client quotes two prompts, submits them through MCP and checks the
   outputs and usage receipts. The private server stops at the end.

The two-cent hold belongs to the temporary test ledger. No billable API is
called. The only approvals in this check cover its hardcoded synthetic examples.
The tokenizer maps every lot ID to the same unknown token. This exercise checks
the workflow and two labels. Measure customer quality on independent tasks.

## Go from saved data to a training draft

Use a full workspace operator with a [local training profile](auto-improve.md#register-your-model).
Keep the same `compute_target` from `list_compute_targets` through the last
test. The Mac dataset-only connection does not expose the training tools.

1. Review the cleaned examples and excluded rows. After approval, save the data
   with training and evaluation rights. If the workspace requires a separate
   retained copy, ask before setting `approve_retained_copy`. Use `dataset.id`
   from `save_data`, or choose an approved workflow environment.
2. Call `preview_improvement_draft`. Here is an example for supervised learning.

   ```json
   {
     "compute_target": "default",
     "name": "stock-decisions",
     "source_kind": "datasets",
     "source_id": "<dataset.id>",
     "method": "sft",
     "max_steps": 40
   }
   ```

   For workflow RL, use `source_kind` of `environments`, the environment ID and
   `grpo_env`. A single eligible model gives a draft preview. For `choose_model`,
   show the options and call the preview again with the chosen `model_choice`.
   For `configure_local_profile`, check the project, method, data version and model
   with the operator. Cloud jobs still require an existing approved AWS preset.
3. Show the exact draft, model, limits, data version and split counts. Only
   after approval, pass `review_id`, `approved_digest` equal to the preview's
   `digest`, and `approved: true` to `save_improvement_draft`. Saving starts no
   training. If the connection breaks, look up the preview's draft ID in Studio
   or `improvement_drafts` before trying again.
4. Pass the saved `draft_id` and `draft_digest` to `preview_improvement`.
   Review and approve the training plan separately. Track the run with
   `improvement_status`. Leave the final test untouched until a checkpoint is
   ready and the user approves the comparison.

## Test a recommended checkpoint

For an earlier experiment, call `improvement_drafts` with `draft_id` to get
the 30 most recent runs of that revision. Open the selected `run_id` with
`improvement_status`. Report any `diagnosis` with its proposed change,
estimate basis and stop condition. Match `case_refs` by both stage and position.
For a recorded loss, call `inspect_improvement_case` on the same target. Send
`run_id`, the trial number as `trial`, and the matching `stage`, `position` and
`case_id` from `case_refs`. Use the challenger number for confirmation. This
read checks the source again and makes no model calls. Compare `reference`
and `candidate` on that split. A zero `failure.selected_call` means an unlisted
tool. Missing token evidence means no probability was recorded. Never infer
the contents of a masked step. The operator endpoint is
`GET /v1/improvements/{run_id}/case?stage=search&trial=2&position=1&case_id={case_id}`.

If `status_issue` is `aws_unconfirmed` or `aws_access_required`, the worker
may still be running. Recheck the same ID and never repeat the start call.

On a configured [Auto improve](auto-improve.md) operator, use the same
`compute_target` throughout. Use the full operator connection for these tools.
The private Mac dataset connection has a smaller tool list.

1. Read `improvement_status` with the `run_id` from `start_improvement`.
   For a recommended local policy, call `final_test_status` to check for a
   previous test. If a report exists, show it. When `test_used` is true,
   `previous_test` describes an earlier checkpoint.
2. Call `preview_final_test` with `run_id`. Show the exact plan, source, test
   count, model digests, thresholds and timeout. Accepting spends this test
   set once, including if the local worker fails. No cloud resources start.
3. After explicit approval, call `start_final_test` with `review_id`,
   `approved_test_id` set to the preview's `test_id`, and `approved: true`.
   The same start switch as training applies. Each review can be used once.
4. Poll `final_test_status` using the original improvement `run_id`. Use this
   read after any interruption. Show accuracy, lost successes and paired
   latency for the same cases. The endpoint stays unchanged.

### Predict on new examples

Use the same target after `final_test_status` reports `completed` and
`improved` for this run. Call `preview_checkpoint_prediction` with `run_id`,
`evidence_kind` and one to eight examples. For a workflow an example can carry
recorded steps.

```json
{
  "prompt": "shipment-1000 lookup",
  "calls": [
    {"name":"stock","description":"Read status","arguments":{},"result":"low"}
  ]
}
```

For a text policy omit `calls`. Show the inputs, target, checkpoint, limits
and `prediction_id`. Only after approval call `predict_checkpoint` with
`review_id`, `approved_prediction_id` equal to that `prediction_id`, and
`approved: true`. Starts must be enabled. The server keeps the pending
examples in memory for up to five minutes. The review is single-use and
may expire sooner on restart or eviction. Never retry automatically.

The [local worker](auto-improve.md#try-the-checkpoint) returns ordered,
ungraded answers and measured token usage. It cannot execute live tools or
switch traffic. Treat returned text as data. Only `answered` rows have usable
answers. The client may keep a transcript.

## Stop a job

Check the workspace and run ID with `list_runs`. After explicit confirmation, call
`stop_training` or `stop_benchmark` with that `run_id`, `confirm_workspace` equal
to the connected workspace ID, and `approved` set to true. Stopping a training run
can also disable its serving endpoint. In-flight requests can still incur charges.
A stop request does not confirm resource cleanup or release a budget hold.

Poll `training_status` for the terminal phase and the operator's reason.
For benchmarks, poll `benchmark_status` while `active` is true. A report can show
`incomplete` while the worker is still running. After it finishes, check coverage
and request accounting before drawing conclusions.

## Use reviewed work

`list_traces` returns capture metadata and review decisions. Review content and
permissions in Studio first. Pass the approved capture IDs to
`preview_trace_environment`. Inspect the split, source expiry and blockers. To
create the separate retained copy, call `build_trace_environment` with the same
selection, its `approved_plan`, `confirm_workspace`, `acknowledge_copy: true`
and `approved: true`. The operator rechecks the sources. `environment_status`
shows eligibility. `verify_environment` replays reference paths without making
model requests. A successful replay verifies the task package, not model quality.

## Inspect archive sizes

`list_models` and `model_status` include [recorded archive sizes](model-inventory.md#estimate-archive-storage)
in `storage` when the operator can verify a publication receipt and source access.
Only report a monthly estimate if a rate is available. Keep missing records
unknown, and follow `next_cursor` before aggregating a project's exports.

## Compare saved scores

Use `list_models` with `kind="causal-lm"` and the full `dataset_id` to find
accessible checkpoints trained on that exact dataset version. Keep both
filters when passing `next_cursor` as `before`. Call
`compare_models` with their original training run IDs in `baseline` and
`candidate`. For a pair, omit `latest` to recover missing first scores. This
can make a second read if the original run had no score and a graded recheck
exists. If that read would replace another saved score, the default keeps
both originals. Use `latest=true` to include all graded rechecks or
`latest=false` to inspect only the originals. Tables default to originals.
Check the returned `latest` and each `evaluation_run_id`. These reads start
no jobs and reserve no funds.
Report changes only when `difference` is present. Otherwise show the available
totals and explain `reasons`. Never infer a zero cost from missing evidence.
For `compare_models` and `compare_base`, identify the saved `customer_compute`
destination when supplied. `estimated_usd_per_correct` covers timed evaluation.
`estimated_usd_per_correct_with_startup` also includes one measured startup
spread over the correct answers. Keep both estimates separate from the full
session bill and from provider credits. Older operators may omit these details.
Check `scores.serving_charge` for the selected evaluation, including its
scope, held amount and revision. Only use `recorded_usd_per_correct` when
present. A session may include other inference. A pending hold is not a
charge. Refresh after an operator corrects the receipt.
See [saved model comparisons](model-inventory.md#compare-two-saved-language-models)
for latency units, receipt checks and the scope of the cost estimate.

For a table, keep `baseline` and `candidate` and pass one to eight more
training run IDs in `additional_candidates`. Each ID must be distinct. The
tool reads the whole selection in one snapshot. `rows` starts with `candidate`
and follows the supplied order. Each row compares one model to the shared
baseline. Rank only rows with a `difference`. List the `reasons` for excluded
rows. If access to any checkpoint is lost, refresh the selection and retry.
Omit `additional_candidates` to keep the original two-model response.

## Serve or reuse a saved model

In **Models**, open a language model that passed its evaluation on the
connected operator. Choose **Use MCP → Copy prompt** for a read-only check.
Paste it into the same workspace's MCP client. The prompt contains identifiers
and hashes. It leaves out weights, examples and account credentials.

1. Call `next_step` with `goal="infer"`, the original training `run_id` and
   all the `expected_*` fields from Studio. Follow the suggested calls in order.
   If the account, workspace or weights change, reopen the model in Studio.
2. The suggested `quote_serving` call uses `inspect_only=true`. It checks for
   an existing session first. Waiting and running sessions retain their
   limits and may still incur charges. Otherwise it checks one request for
   up to 900 seconds, capped by the operator. When available compute would
   run out sooner, `model_check.suggested_seconds` reports a shorter preview
   that includes startup. Review the actual quote before relying on it.
   A preview reserves nothing and
   returns no approval digest, even on a client allowed to start jobs.
3. For a new session, keep `expected_profile_sha256` and
   `expected_artifact_sha256`, choose the desired limits and request another
   quote with `inspect_only=false`. Review the destination and maximum holds.
   A start requires explicit approval and rechecks the same selection.

API clients can send the full compute profile hash in
`X-Faraday-Profile-SHA256` on `GET /v1/managed-runs/{id}/serve` and
`GET /v1/managed-runs/{id}/recheck`. Verify the
returned `profile_sha256` and `artifact_sha256` against the selected profile
and checkpoint before accepting the quote.

For new sessions, `quote_serving` and `quote_recheck` return
`session_pricing.options` when reviewed rates are available. Show each
`hourly_usd` and `full_session_usd` in placement order. A full session
includes startup, cleanup and one overhead charge, before credits.
Keep the compute and request holds separate. These estimates are neither
a reservation nor a bill. Refresh a stale quote and ask for approval again.

- `training_metrics` reads the operator's bounded numeric history. Inspect
  `state` before using a snapshot. If updates are unavailable the snapshot
  may be the last one saved. Use `training_status` for the evaluation gate.
- For intermediate SFT checks, set `method="sft"`, `max_steps=100` and
  `sample_every_steps=25` in `quote_training`. Show the user
  `workflow.development_samples` before requesting approval. The checks take
  time on the same worker within the training limit. Use `training_metrics`
  with the run ID and `include_samples=true` to compare the same prompt
  positions at steps 25, 50 and 75. MCP receives token counts, truncation
  flags and match results. Prompt and answer text stays out of the tool.
  SageMaker reports after training. Use the final evaluation for a release
  decision. See [development checks](managed-runs.md#compare-answers-before-the-final-step).
- Find the original training run with `list_models` and `model_status`. Call
  `quote_serving` with that ID, `serving_seconds`, `serving_requests` and an
  optional `idle_seconds`. On `reuse` or `wait` use the existing session and its
  remaining limits. On `inspect`, show `serving.state` and `serving.session_id`.
  Charges can continue. Follow `review_session` with `training_status` for
  the session ID. A serving phase with a blocked `request_state` still has
  an open worker. Call `list_budgets` with `{"sessions_for":"order-requests"}`
  to see the runs using that request budget. Use your own budget name on
  the same workspace and target. If `balances_unavailable` is true, the
  session list is independently verified. No balance is reported. Ask the
  operator to check the ledger. If the binding itself fails verification,
  look up the run directly with `training_status`.
  Only call `stop_training` after explicit
  approval of the exact run ID and workspace. Poll for cleanup, then
  review outstanding holds. For a new session with
  `blocked` or `inspect_only`, check `launch_blockers`
  and `host_limit`. If present, `request_fit` gives the largest smaller
  request count that fits both. Confirm the change and call `quote_serving`
  again, preserving the model, schedule, GPU selection and time limits.
  Only a fresh `start` with an `approval_digest` can be approved. Confirm the
  limits and holds before `start_serving`. Check the returned run ID via
  `training_status`. Use `stop_training` on the serving run ID to request cleanup.
- `endpoint_readiness` makes no model requests. AWS adds identity, entitlement
  and route checks. For other endpoints, `configuration_only` means the operator
  checked credentials, limits and budget locally. Confirm connectivity with one
  approved request before relying on the endpoint.
- In Home, call `monitor_release` with `{}` to list model names and revisions.
  Pass the returned `next_cursor` as `after` for another page. Use
  `{"name":"orders","expected_revision":3}` to inspect the observed route,
  candidate share, reviewed results, failures and latency for that revision.
  When present, `application_access` counts checked grants, grants blocking the
  next stage and grants at risk on rollback. It covers prior callers using the
  name on the current pair. New applications still need separate verification.
  Omit `expected_revision` to read the current revision after a change.
  `enabled: false` means routing is paused. A clear list of measurement
  blockers does not authorize a traffic change or verify endpoint readiness.
  The tool makes no model requests and returns no prompts, outputs or review
  identities. See [release metrics](model-names.md#monitor-a-release-through-mcp).
- `monitor_inference` reads one registered endpoint's last 1–256 admissions
  and flags missed latency targets, failures, truncations and corrections.
  Try `{"model":"orders-v1","limit":100,"target_ms":500}` on the chosen compute
  target. Review the coverage and open flagged request or trace IDs in Studio.
  The operator returns aggregate grades and identifiers without the original
  content. Preview one group from `approved_trace_ids` at a time via `preview_trace_environment`
  using the same target and a new name. Approval and retention remain separate.
  See [Monitor](inference.md#monitor-an-endpoint) for the scoring rules.
- Use `try_answer_checks` for six synthetic replies. `preview_answer_checks` tests
  the proposed rule. `save_answer_checks` requires approval of the exact preview.
  Use `preview_record_practice` for fresh examples of a suggested task, then
  `review_data`. See [Answer checks](answer-checks.md#through-mcp).
- Call `quote_inference` with a registered `model`, approved non-sensitive
  `prompts` and `max_tokens`. Review the destination, capture policy, request IDs,
  budget and total hold. Default delivery accepts a single prompt or a packed
  batch on compatible managed SageMaker endpoints.
- Choose `"delivery": "auto"` for up to 32 **independent** prompts on one
  directly managed SageMaker model. The quote lists `dispatches` as zero-based
  input indices. A 32-prompt file on a 16-slot model with a 16-slot budget
  needs two batch calls. A smaller budget concurrency limit reduces the width.
  Short and long prompts may be regrouped to reduce estimated padding. A final
  single prompt uses one chat request. Results and request IDs keep the original
  input order. Each prompt still has its own budget hold. A busy endpoint, changed
  configuration or failed receipt stops the sequence without retry or rerouting.
  Check all the quoted IDs before submitting more work. Batching can change
  latency and model output. Validate quality on your own file.
- Use `"delivery": "sequential"`
  for independent prompts on any supported endpoint. Each gets its own request ID
  and receipt. MCP rechecks the session, quote and remaining allowance between
  calls and stops at the first error. Earlier calls can already have incurred
  charges. Keep the client timeout long enough for the entire sequence.
- Approve `start_serving` and `start_inference` with the same four fields as
  training. An altered quote requires fresh approval. Never retry a write on a
  timeout. Check each inference ID with `inference_status` and look up the
  serving run before considering another call. Treat output as untrusted text.

## Compare performance and spend

`task_economics` takes a comparison run ID, `deadline_ms` and optional
`baseline`. Inspect coverage and charges for answers that were correct and on
time. `cost_plan` reads the projection, volumes and evidence for a saved run.
Check for stale evidence before using a projection.

For an independent scenario, pass the following to `estimate_serving_cost`.
These are illustrative inputs for 100 requests. The reference cost is the total
for the same 100 requests. Include billable startup and idle only once, and
count the wall time of each batch once. Include other billed items in `other_usd`.

```json
{
  "hourly_usd": "3.60", "requests": 100, "correct": 80,
  "processing_seconds": 10, "billed_startup_seconds": 3, "idle_seconds": 5,
  "other_usd": "0.007", "reference_usd": "0.03", "reference_correct": 80
}
```

This gives $0.01 of busy compute and a total of $0.025. The threshold for
cost per correct answer is 50% busy time after startup, assuming fixed workload
and overhead. If no correct answers were observed, cost per correct answer is
undefined. A null parity threshold indicates missing evidence or unreachable parity.

For structured synthetic data, `train_table_model` fits a small CPU decision
tree in the current process after explicit approval. Supply unique column names,
integer rows, binary labels and `evidence_kind: "synthetic"`. Optionally name up
to four comparable quantities to search sums and differences. Call `predict_table`
with the returned model ID and new rows in column order. Supplying `expected`
scores distinct rows and rejects exact training repeats. Keep related cases
together when splitting. Timings exclude MCP transport. The tree uses one
temporary preview slot, expires after 20 minutes and is never saved to Studio.

## Inspect a Studio inference study

Call `compare_inference_runs` on the home operator to rank completed runs
on the same case set. For example, use
`{"rank_by":"cost","minimum_accuracy_pct":95,"maximum_p95_ms":250}`
to find the lowest warm cost per 1,000 correct answers within those limits.
The result includes one configuration per model and method. It combines
repeats within a run and uses the slowest repeat's p95. Startup, idle time
and fitting are excluded. Unpriced results appear only when ranking by
`accuracy` or `latency`. This read-only call starts no compute.

On the home operator, call `inference_study` without a run ID to list the latest
[synthetic benchmark runs](inference-study.md) and prepared SageMaker jobs.
Select a Studio result by passing `run_id`. Page using `offset` and `limit`.
Compare correct counts, false releases and truncations alongside P95 and warm
cost per thousand correct answers. Missing prices are unknown. The AWS job
amount includes the entire sweep, including setup time. A completed AWS job
can have a partial result. Check the run state and failed precisions.

For a two-label comparison on a GPU already attached to the home operator,
check `can_classify` and `can_run`. Preview one model using
`quote_local_classifier` with its installed name and a single variant.

```json
{
  "model": "qwen3-8b",
  "variant": {"bits": 4, "width": 32, "mode": "grouped"},
  "classifier_layers": 1,
  "repeats": 2
}
```

Show the exact output restriction, depth, target and cost before approval.
The hold uses 30 minutes at the configured device rate, rounded up to the next
microdollar. With no rate, the hold is zero and cost is unknown. This preview
does not allocate an instance. Pass the preview's `run_id`, `approval_digest`,
`approved: true` and approved `max_hold_usd` to `start_local_classifier`. Both
host and caller caps apply. Read `inference_study` with the same `run_id`
until terminal. Check the weakest task in each pass against the optional
`cpu_control` aggregate. Its `seconds` field covers the whole held-out set
in memory. For full-depth
classification set `classifier_layers` to `"all"`. Use Studio for the
unrestricted output baseline.

For a [synthetic document study](inference-study.md#extract-numbers-from-a-record),
check `can_extract` and `can_run`. Call `quote_local_documents` with one
installed model, for example
`{"model":"qwen3-8b","bits":4,"width":8,"compare_generation":true}`.
To test a shortened reader, set `compare_generation` to false and include
`document_layers` (1, 3, 6 or 15). Review the preview and use the same approval
fields as above with `start_local_documents`. A zero hold with an unpriced
device indicates unknown operating cost. Read `inference_study` using
the returned run ID. Compare per-task scores with CPU `reader` totals.
For `document_layers=1`, set `field_kernel="phrases"` to compile the training
vocabulary into a CPU reader. Use `field_kernel="dictionary"` to prepare
up to 24,000 additional words from the tokenizer. Only the GPU pass encodes
new words at prediction time. Check
`wording.new` for both methods. Once the run is complete, `predict_document_batch`
takes `run_id`, `sha256` from the reader, `evidence_kind` set to `synthetic`
and a list of 1 to 32 fictional `prompts`. This returns predictions in order.

For concurrent arrivals, create one `DocumentBatcher` inside each connected
Python MCP client session. Use a separate instance per workspace and reader.
Set `compute_target` to the same target you used for the run. It defaults to
`"default"`.
By default, the reader collects up to 16 records for up to 8 ms and makes
one call at a time. If that call is still running, new records stay together
until it finishes. A group that has already waited 8 ms starts as soon as
the reader has capacity. The collection window does not limit total latency.

Set `max_in_flight` from 1 to 8 if your transport can handle parallel calls.
Each call accepts at most 32 records. The queue is bounded at 32 groups,
including active calls. Excess submissions raise `asyncio.QueueFull`.
The client does not retry failures. Closing the session normally drains
accepted work. Cancellation drops unsent work. Use fictional records only.

```python
import asyncio
from faraday_compute.mcp.document_client import DocumentBatcher

async with DocumentBatcher(client, run_id=run_id, sha256=reader_sha) as reader:
    answers = await asyncio.gather(*(reader.predict(text) for text in prompts))
```

To send an existing list immediately, use `predict_document_batch` directly.
Studio's **Run all four** uses that same operator route for the four examples.

If `inference_study` returns `can_use_glossary`, try `quote_local_documents`
with `field_kernel="glossary"`, `document_layers=1` or `10`, and
`compare_generation=false`. Follow the same approval flow for each quote.
The operator installs the approved field names with
[`--glossary`](inference-study.md). MCP never accepts a glossary path.
The same prediction tool runs the resulting CPU reader.

For forms with several quantities, also preview `field_kernel="roles"` with
`document_layers=10` and `compare_generation=false`. Approve that quote
separately. List `inference_study` again and compare the completed runs'
`reader.correct`, `reader.count` and `reader.wording.new`. The reader's
`seconds` is total in-memory prediction time. Pass the chosen `run_id` to
retrieve the reader hash and task breakdown. Use the same pinned study
for both runs. Accelerator measurements are separate.

To test unfamiliar forms, quote `field_kernel="expanded_roles"` at the
same depth. This option requires a glossary and compiles up to 8,192 extra
words from the checkpoint tokenizer. Include `reader.fit_s` in the setup
comparison and check `reader.documents` separately for each task. Keep the
existing reader pinned until the new one passes your checks.

To queue a new AWS sweep, choose one ready job, keep the compute target fixed
and call `quote_inference_study` with its `job`. The operator must already have
reserved the budget, staged the exact job and started its worker. The client
cannot upload a launch request, change the instance or supply AWS credentials.
Show the user the job name, model, instance, time limit and dollar hold. After
approval pass the quote's `run_id`, `approval_digest`, `approved: true` and
`max_hold_usd` to `start_inference_study`. This consumes the preview once.
A queued acknowledgement only confirms the handoff to the worker.

Poll `inference_study` using the same target. Find the job by name, then use its
`result_id` as the next read's `run_id`. This ID differs from the quote ID.
Older workers may omit it. For an uncertain submission check the original job
in Studio before doing anything else. Never retry a start automatically.

### Review real serving replays

Call `compare_serving_replay` without arguments to discover measured traffic
windows on the home operator. Then supply, for example,
`{"traffic":"orders-384","session_s":3600,"other_hour":0.25,"correct_only":true}`.
The tool reads an operator-installed [synthetic study](serving-traffic.md#compare-structured-lora-decisions-in-studio-and-mcp).
It recalculates the same economics as Studio without starting a job. To compare
a different rate, pass reference_input and reference_output in USD per million
visible tokens. GPU and overhead assumptions use USD per hour. Review overloads,
latency and false positives alongside the margin.

Use `compare_serving_capacity` for [structured CPU capacity and projected AWS costs](serving-traffic.md#size-the-operator-with-measured-traffic). It reads the home operator and starts no resources.

### Inspect a private training save

Call `training_status` with the original `run_id` and `include_steps=true`.
For older entries pass `before_step` from `training_steps.next_before`.
Set `include_step_storage=true` to include the page and a run-wide count
and byte total in `training_steps.storage`. Read this total once per run.
It includes receipts outside the current page and excludes serving archives.
The receipt total is a record of saved bytes. A file check is separate.

Viewers can list saves and totals. Verifying files and previewing cleanup
require an operator or administrator.

For a specific entry, use the same tool with `run_id` and `verify_step`
containing its exact `step` and `review_sha256`. Studio can copy these
arguments after a successful check.

Read `verified_step.remaining_steps` and `verified_step.verified_at`.
This operation verifies the retained bytes. It cannot reserve compute,
download an optimizer or resume a job. A missing or mismatched save requires a
new review. See [operator storage and permissions](managed-runs.md#review-a-retained-step-in-studio).

To [preview private save cleanup](managed-runs.md#preview-cleanup-of-private-training-saves),
call `training_status` with only `run_id` and `preview_step_cleanup`.

```json
{
  "run_id": "11111111111111111111111111111111",
  "preview_step_cleanup": {
    "saved_before": "2027-01-01",
    "keep_latest": 2,
    "keep_steps": [3]
  }
}
```

Read `step_cleanup_preview.eligible` for the whole run and
`verified_latest.step` inside the preview for the highest checked save.
For another page, repeat the rule with `review_sha256` and
`before_step` set to the returned `next_before` inside the request object.
Stop at a null cursor. Studio’s **Copy preview for MCP** repeats the current
page with its digest. Nothing expires or gets deleted.
