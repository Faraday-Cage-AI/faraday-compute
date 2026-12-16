# Use a Studio workspace from an MCP client

The `faraday-mcp` process speaks MCP over stdio and calls the same authenticated
operator REST routes as [Studio](studio.md). It opens no listening port. Use one
process per workspace. Select the same workspace in Studio to see saved datasets,
environments, training jobs and comparisons by ID. Switching browser tabs or
changing the Studio selection leaves the MCP process pinned to its original workspace.

## Connect

Use Python 3.11+ and a trusted computer. From a checkout, install the optional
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
- **Starts are disabled by default.** To enable them, set
  `FARADAY_MCP_MAX_HOLD_USD` in the process environment to a reviewed per-run
  limit in USD, then restart the process. A value of `0` admits only zero holds.
  Previewing, saving approved data and reading results do not require this setting.
- Require human confirmation in your client for `save_data`, `retain_evaluation`,
  `start_training`, `start_benchmark`, `stop_training` and `stop_benchmark`. Approval fields record the caller's
  assertion. The MCP server cannot authenticate a person sitting at the client.

Call `workspace` to check the ID, tenant, name, available datasets and environments.
Use `training_catalog` and `list_endpoints` to inspect compute and inference separately.
New workspaces start without managed compute or registered endpoints.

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
  requires a matching AWS project. Use the project from `training_catalog`.
- For a saved dataset, `check_dataset` accepts `dataset_id` and returns
  `dev_sha256`. To keep a separate evaluation copy, call `retain_evaluation` with
  that digest as `expected_dev_sha256`, the dataset ID and explicit copy approval.
  This also works when the dataset saved but the subsequent grader check failed.

## Quote training or plan a comparison

1. Choose a compatible method and model from `training_catalog`. Call
   `quote_training` with a short lowercase job `name`, `dataset` ID, `method`
   and optionally the model, LoRA settings, metric and `serving_requests`.
   For `sft_env` or `grpo_env` pass the environment ID as `dataset`.
   Method `auto` delegates selection to the operator. Choose an `instance_type`
   only from `instance_choices`. Without `compute_rate.instance_types` the
   only option is `auto`, which omits the field. GPU rates alone imply no
   placement choice. Review the expanded request, time limits, compute hold
   and inference hold. A quote reserves nothing.
2. Follow the start procedure below. Use `training_status` with the run ID to
   check the phase, evaluation gate and compute holds. A benchmark requires a
   serving endpoint. If a job passes and serves, use its `endpoint.model`
   while the lease is active. Saving weights alone creates no endpoint.
3. Use `list_endpoints` to select the exact names of the candidate and any
   configured frontier references. Call `plan_benchmark` with `environment_id`,
   `models` (one to four names), `max_cases`, `max_requests` and `protocol`.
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
`benchmark_status` reports aggregate coverage, pass rates, latency, token
estimates, holds and recorded charges. Missing charges remain unknown.
Use `compare_results` with `run_id` and a `baseline` endpoint name for paired
differences. Inspect or stop runs in the same Studio workspace. On any timeout
or unclear response, look up the original ID or saved dataset before retrying.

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
