# Set up a model comparison

Choose two to five models, download a configuration and preview exactly where the evaluation
will run. Configuration and previews make no provider requests. Model execution stays on the
CLI host; provider API keys never need to enter Studio.

In Studio, open **Evaluations → Compare models → Set up model providers**. The first model is
the reference. Enter explicit model IDs and revisions, then download `targets.json`. Named
presets use documented shared endpoints. Choose **Private or custom endpoint** for your own
vLLM server or a different region/deployment URL. Setup does not create accounts or compute.

Use **Edit choices** from the configuration review to revise a model without re-entering the
others. Closing and reopening setup also keeps your draft in the current tab, including hidden
candidate/provider fields. Reloading or disconnecting clears it. Drafts are not saved to browser
storage or the server. Only currently selected providers and models enter the validated download.

## Configure with the CLI

`faraday providers list` lists endpoint contracts and credential-variable names. To generate the
same configuration as Studio, save a selection file with your actual model IDs and revisions:

```yaml
source_target: reference
targets:
  - name: reference
    provider: together
    model: REPLACE_WITH_PROVIDER_MODEL_ID
    model_revision: REPLACE_WITH_MODEL_REVISION
  - name: candidate
    provider: custom
    model: REPLACE_WITH_SERVED_MODEL_NAME
    model_revision: REPLACE_WITH_ARTIFACT_SHA256
    base_url: https://model.example.com/v1
    api_key_env: PRIVATE_MODEL_API_KEY
max_tokens: 512
timeout_seconds: 30
min_score: 0.9
max_regression: 0
```

```bash
uv run faraday providers configure selection.yaml > targets.json
```

Other preset IDs are `openai`, `anthropic`, `gemini`, `river`, `fireworks`, `baseten` and `bedrock`.

For [River](https://docs.river.ai/guides/inference/), use `provider: river` and
set `RIVER_API_KEY` only in the process making approved calls. Pick a
[served model](https://docs.river.ai/guides/inference-models/) and record its
revision. The preset uses `max_tokens`. For short structured answers on
Qwen3.8-27B-FP8, choose `reasoning_effort: none` if appropriate. Check
[the supported controls](https://docs.river.ai/guides/inference-controls/)
for other models. River request IDs are retained with measured attempts.

In Studio, add River under **Inference**, review its pricing and data policy,
and attach a bounded budget. Compare endpoints on identical approved tasks in
**Environments** using JSON actions. Compare the score, missing responses,
latency and cost per passed task. Keep model and revision visible if they
differ. Include startup and idle time for a dedicated GPU. Request holds
are reservations, and token prices alone cannot establish a cost advantage.
For task completion, budgets and cost per passing task, use [frontier task benchmarks](frontier-task-benchmarks.md). Bedrock requires `region`, such as
`us-east-1`. This preset uses a Bedrock API key with Bearer authentication, not AWS access keys,
SigV4 or Converse. Baseten's preset is for Model APIs, not its deployment management API.
Presets reject endpoint overrides and lookalike hostnames. Custom targets require an explicit
URL and credential variable; they use the same Bearer Chat Completions protocol.

Set keys using the host's protected environment or secret manager. Do not put values in a
configuration file, browser form or source control. `api_key_env` contains only a variable name.
Model revisions are operator declarations, not independently verified provider attestations.
Record an actual revision or deployment version; an alias alone does not pin a model.

## Preview, review, execute

Prepare an independently reviewed suite and lesson set using the [learning guide](company-learning.md).
For a cost decision, save a [decision policy](model-decisions.md) before the test and pass
`--decision-policy POLICY_ID` to **both** commands below.

```bash
uv run faraday learn compare CAPABILITY_ID suite.yaml targets.json \
  --dry-run --max-requests 200

# Read the preview and use its exact plan_digest after approving the destinations and limits.
uv run faraday learn compare CAPABILITY_ID suite.yaml targets.json \
  --max-requests 200 --approved-plan PLAN_DIGEST
```

The preview validates lesson integrity and exact holdout separation, shows each destination,
credential-variable name, missing credential checks, data categories, token/timeout limits and
planned request count. It omits raw inputs, answers and secret values. Review the source suite
and lessons for sensitive data yourself; previewing does not classify data or authorize egress.
It checks local key presence, not whether the provider accepts the key.

Requests are `2 × cases × models`, with no retries. The default ceiling is 2,000 requests and
the maximum is 5,000. The CLI requires the exact preview digest and refuses changed inputs,
model/revision, destination, policy or limits. Missing credentials or exceeding the ceiling
blocks execution before any provider calls. Adding a missing credential does not invalidate
the preview. A request ceiling and output token limit are **not a currency billing cap**;
input lengths, reasoning charges and provider prices still affect cost.

## Request and evidence limits

These adapters support text-only, non-streaming Chat Completions. Temperature defaults to zero
except for the OpenAI, Anthropic and Gemini presets, which omit it;
set `temperature: null` for models that require their own default. Override
`completion_limit_parameter` with `max_tokens` or `max_completion_tokens` when required by the
specific model. The default is `max_completion_tokens` on OpenAI, Gemini and Bedrock, and `max_tokens` elsewhere.
Fireworks requests fail on a context-length conflict instead of silently reducing the output limit.

Reports retain bounded provider request IDs, reported model identity, completion finish reason
and cache/reasoning token details when supplied. Missing token usage remains unknown. Truncated,
tool-call and content-filter completions cannot pass the text grader. Errors retain exception
categories, not provider response bodies. No streaming, tools, multimodal input, discovery,
currency enforcement or invoice reconciliation is implemented here.

Provider requests do not follow redirects or use environment proxies. An HTTP custom URL has no
transport encryption; the preview labels that. Confirm destination access, model availability,
region and data-use permissions before approval. This serial runner does not establish throughput,
time to first token or end-to-end latency under load. Contract tests use local responses; live
provider qualification and a competitive result remain pending. For bounded concurrent endpoint
measurements, use the separate [load-test runner](load-tests.md); its repeated cases cannot
qualify a release or cost decision.

Endpoint contracts checked 7 December 2026 against primary documentation:
[Together](https://docs.together.ai/docs/inference/openai-compatibility),
[Fireworks](https://docs.fireworks.ai/tools-sdks/openai-compatibility),
[Baseten Model APIs](https://docs.baseten.co/inference/model-apis/overview),
[Bedrock Chat Completions](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-chat-completions.html).
