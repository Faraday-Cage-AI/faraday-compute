# Train Qwen3-4B on a Mac

In **Studio → Training → Runs**, open **View training examples**, then **Train and compare**.
The operator uses its own Apple GPU. You can leave the page and return without starting over.
A stop discards the partial run. No endpoint stays running.

## What the comparison tells you

The exercise fits a rank-8 adapter on 150 synthetic order decisions. It then reloads the
base, scores 48 separate orders, applies the saved adapter, and checks the same 48 orders
again. Both passes use the same greedy choice of `hold` or `release`. Neither receives
the expected answer. The operator computes the scores after the worker exits.

- **False releases** shows orders that should have been held.
- **Regressions** shows decisions the base got right that the adapter got wrong.
- **Fixed** shows the reverse. **All** includes unchanged decisions.
- **Save report** exports the recipe, digests, predictions, expected labels and timings.
  **Download adapter** saves the matching MLX safetensors file. Keep both before rerunning.
  The operator retains the last verified pair when a run fails or is stopped. A successful
  run replaces it. The adapter needs the same revision, quantization and LoRA layers
  described in the report. It does not contain the base weights.

This is a repeatable exercise with a known test set. Keep independent acceptance data for a
release decision. Latency measures one local generation at a time after loading, including
tokenization. The median and nearest-rank p95 exclude startup, training and HTTP.
Provider charges are zero. Local hardware and electricity still have costs.

## Operator setup

This feature is off by default. It runs only in the home workspace of an operator configured
for [local qualification](managed-runs.md). The standard managed CPU profile is unchanged.
Use an Apple silicon Mac with Metal and sufficient free memory. The exercise was checked on a
32 GB M1 Pro. Keep a trusted local copy of `Qwen/Qwen3-4B` at revision
`1cfa9a7208912126459214e8b04321603b3df60c` in the operator user's default Hugging Face cache.
The worker runs offline. It never fetches missing files or changes providers.

Install the same Faraday wheel in the operator and in a separate Python environment with MLX.
For a source checkout with the operator already installed, the following creates the worker.

```sh
uv venv --python 3.12 .venv-local-lora
uv pip install --python .venv-local-lora/bin/python -e . \
  'mlx==0.32.5' 'mlx-lm==0.32.2' 'transformers==5.27.1' 'tokenizers==0.23.3'
export FARADAY_LOCAL_LORA_PYTHON="$PWD/.venv-local-lora/bin/python"
faraday serve --host 127.0.0.1
```

Use a trusted absolute interpreter path. The operator strips inherited credentials, starts one
worker, and enforces a 10-minute deadline. Only the two packaged synthetic order files are
accepted. Customer uploads, model paths, shell commands and cloud targets are outside this API.
Removing the environment variable and restarting disables the feature.

## API and MCP

1. Check `local_lora` on `GET /v1/managed-runs/catalog`. Use authenticated
   `GET /v1/local-lora` to read readiness, the recipe, the latest attempt and the last
   verified comparison. Reading starts no work.
2. To start, post a new UUID as `run_id`, the last attempt's UUID as `previous_id` (null
   initially), `recipe_sha256` from the preview and explicit `approved: true` to
   `POST /v1/local-lora`. On a conflict or uncertain response read status before proceeding.
3. Poll the same GET. Stop an active attempt with `POST /v1/local-lora/{run_id}/stop`.
   Download the verified file with `GET /v1/local-lora/{result_id}/adapter`.
4. With [workspace MCP](workspace-mcp.md), call `list_compute_targets` first. Keep the same
   target throughout. Check `training_catalog`, then call `quote_local_lora`. Show the
   preview and replacement notice. After approval, call `start_local_lora` with the quoted
   run ID and approval digest, `approved: true` and `max_hold_usd: "0.00"`. The MCP host
   must allow zero holds. Use `local_lora_status` for progress and scores. A confirmed
   `stop_local_lora` requires the run ID, `confirm_workspace` and approval. The status
   summary keeps individual orders and weights in Studio.
