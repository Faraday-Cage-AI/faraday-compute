# Monthly workspace budgets

Open **Studio → Budgets**. Members can review current usage. A workspace admin
can select **Set monthly budget** or **Edit budget**, enter a USD limit, review
the effect on the balance and save. Choose **Refresh** to check for new holds
and charges. Admins can review the last ten revisions in **Budget history**.

A workspace starts without a monthly cap. Existing operator allowances, endpoint
limits and application permissions continue to apply. Setting the cap to zero
blocks new paid reservations. Lowering the cap preserves charges, holds and
active jobs. Stopping a job still requires the normal stop action.

## What the balance covers

- Faraday subtracts recorded charges, outstanding holds and the storage reserve
  from the monthly limit. A $20 limit with $4 recorded, $3 held and $2 reserved
  for storage leaves $11. The storage reserve is a manual allowance for expected
  costs. Studio does not meter storage bytes or collect payments.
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
- Studio warns at 80% committed or when exhausted on workspace load or refresh.
  If a request is blocked, review the workspace and project balances, then
  check **Inference → Manage → Budgets** for the endpoint allowance.
  Ask a workspace admin about monthly limits and an operator about provider
  holds. An outstanding hold can only be settled using verified cost evidence.

Provider invoices may include usage outside Faraday or charges above the
original holds. Use provider controls for account-wide spend.

## API, CLI and MCP

Read `GET /v1/workspace-budget` in the intended workspace. Admins can preview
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

Use up to six decimal places. A stale edit returns HTTP 409. Reload the current
revision and review the intervening changes before trying again. Application
keys cannot read or change workspace budgets. A monthly refusal during inference
returns HTTP 429 with code `monthly_budget` before the request is sent.

Local operators can inspect the configured data directory with
`faraday managed workspace-budget` and apply a reviewed policy file with
`faraday managed workspace-budget --set-from policy.json`. The
[workspace MCP server](workspace-mcp.md) includes a read-only monthly summary in
`list_budgets`. Use Studio or the admin API to change a limit.
