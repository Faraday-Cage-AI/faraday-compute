# Compare a custom model with frontier models

Per Datta, Compute build chat, 10 December 2026: compare models on completed
tasks using the same evaluations, including cost. A provider's token price is
not the cost of getting a task done.

## Use your own key

### Workflow benchmarks

Select **Inference → Models → Benchmark**, choose the models and preview the
request limit. For direct OpenAI or Anthropic endpoints without a workspace key,
Studio asks for a masked key per provider on the review screen. Choose JSON
actions. Each key pays for all selected models from that provider in this run.
Check the destinations, data and cost limits before submitting.

For the API, include `"personal_providers": ["openai", "anthropic"]` in the
normal `POST /v1/environments/{id}/benchmark-plan` payload. Include only
providers whose calls you want to pay for. Use approved direct endpoints.
Never send credentials with the preview. After reviewing the plan, submit
its unchanged spec with `approved: true`, `approved_plan` set to the returned
`approval_digest` and a new `Idempotency-Key` UUID to
`POST /v1/environments/{id}/runs`. Pass only the selected headers
`X-Faraday-OpenAI-Key` and/or `X-Faraday-Anthropic-Key`. Use a trusted HTTPS
workspace and exclude request headers from access logs and telemetry.

The worker keeps these keys in process memory while queued and running.
They are excluded from reports, plans and the queue database. Cancelling
stops new work. Calls already authorized may finish. A restart interrupts
unfinished comparisons without replay. Inspect the run ID before retrying.
Workspace permissions, model limits, trace rules and budget holds still apply.

### One reply

For an approved direct OpenAI or Anthropic endpoint, open **Inference →
Playground**, select the model and turn streaming off. Enter your provider key
in the masked field. A key supplied there pays for one reply. The workspace
still checks its own permissions, request limits and budget. Without a personal
key, a configured endpoint uses the operator credential.

The key passes through the workspace to the named provider. Use a trusted HTTPS
workspace and suppress request headers in proxy logs and telemetry. The input
clears on submission. Faraday omits the key from endpoint records, receipts,
saved messages, traces and exports. Do not enter it in a prompt or endpoint
setup field. Streaming and aliases cannot use this header. For workflow benchmarks, use the separate per-run headers below.

For a benchmark, use an authenticated `httpx.Client` named `client` with the
approved workspace origin, redirects disabled and no automatic retries. Supply
each key through the calling process's secret manager. Keep the workspace
authorization header. Send the provider and key together on each request.

```python
import os
from uuid import uuid4


def benchmark_case(client, provider, endpoint, prompt):
    variable = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}[provider]
    request_id = str(uuid4())
    print("Receipt", request_id)
    reply = client.post(
        "/v1/chat/completions",
        headers={
            "Idempotency-Key": request_id,
            "X-Faraday-Provider": provider,
            "X-Faraday-Provider-Key": os.environ[variable],
        },
        json={
            "model": endpoint,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "max_tokens": 96,
        },
    )
    reply.raise_for_status()
    return reply.json()
```

Use the same approved inputs for each endpoint. Save each request ID before
the next attempt. Look up interrupted requests at
`GET /v1/inference/requests/{id}` before deciding whether to spend again.
A shared scheduled comparison still requires operator credentials.

## Set up once

In **Inference → Add endpoint**, choose OpenAI, Anthropic, Google Gemini,
Bedrock, Together, Fireworks, Baseten or a private endpoint. Enter the exact
model and revision, data permission and shared budget. For shared credentials, use the
host's secret manager. Endpoint settings take a variable name only. Saving a setup
does not send requests, open network access or register the destination.
Approve the saved version on the operator host when ready.

For frontier presets, sampling defaults to the model's default. OpenAI and
Gemini optionally accept an explicit reasoning effort. Check the exact model's
supported values before selecting one. Anthropic's compatibility API ignores
that setting, so Faraday rejects it rather than recording a setting it cannot
enforce. The token ceiling includes reasoning where the provider reports it
as completion usage.

Add reviewed input/output prices and a dated source if you want token estimates.
Cached-input pricing is optional. With a cache rate configured, missing cached
usage makes the estimate unknown. Without it, all input is priced at the
standard rate and the report says so. Reasoning tokens are already part of
completion tokens and are not billed a second time by the estimator. These
estimates never become reconciled invoice charges or release budget holds.

## Run the same tasks

1. Open a reviewed workflow and choose **Compare models**.
2. Select your model and up to three reference endpoints.
3. Choose **JSON actions** for these frontier presets. Every selected model
   receives the same tasks, instructions, recorded tool results and grader.
4. Use development tasks while iterating. Freeze evaluation rules, quality
   requirements, cost assumptions and limits before the final held-out test.
5. Preview destinations, generation settings, request allowance and budget
   reservations, then start the reviewed comparison.

The equivalent CLI preview makes no model requests:

```sh
faraday env benchmark ENVIRONMENT_ID \
  --model custom-model --model frontier-reference \
  --protocol json_actions --split dev --max-cases 3 --max-requests 24
```

Use `--run` only after reviewing that configuration. For final tests use
`--split test --rules RULE_ID`; the existing frozen-rule checks apply. Both
models share the same protocol, partition, repetition and task ordering plan.
There are no automatic retries or fallbacks. Failed and interrupted attempts
retain their request evidence and budget holds.

## Read results

The saved workflow report records task pass rate, failures and coverage gaps,
rollout latency, throughput, all attempted requests and their cost evidence.
It also retains the provider's request/model identifiers, finish reasons,
reported cached and reasoning usage, and the exact pricing/generation
configuration reviewed before the run. Keys and model reasoning content are
not copied into reports.

**Compare with baseline** calculates paired differences in task success,
p95 rollout time and estimated all-in cost per passing task. The cost plan
includes training/data preparation amortization, hosting/idle capacity,
storage, platform, review, tool, network, scoring and fallback assumptions.
The report shows an early token estimate per passing task separately. It includes
all attempts and warm-up and stays unknown when any needed usage is missing.
Actual request charges must be reconciled with evidence. Unknown charges are
not zero; zero passing tasks produce an undefined cost per success.

```sh
faraday env report RUN_ID > report.json
faraday env compare-results RUN_ID --baseline frontier-reference > comparison.json
faraday env costs RUN_ID --template > cost-plan.json
```

See [evaluation rules](workflow-evaluation-rules.md),
[cost plans](workflow-costs.md) and
[paired comparisons](paired-workflow-comparisons.md). Paired intervals are
exploratory, require independent groups, and do not establish superiority by
themselves. Repeats do not add independent groups.

## What this qualifies

These presets use documented Chat Completions compatibility endpoints. The
workflow harness tests sequential text actions against reviewed recorded tool
results. This is not a measurement of live ERP writes, arbitrary tool execution
or provider-hosted agent products. Rollout latency excludes live tools and
Harbor verification. Review data destinations separately from a private VPC
deployment: a public frontier API receives the approved evaluation inputs.

Native tool continuation for these three presets is not implemented. OpenAI's
latest reasoning models use Responses for native tool calls, and Gemini can
require thought-signature continuation. The Anthropic compatibility preset
also does not provide native prompt caching or configurable thinking. Faraday
blocks native-tool registration for these presets before spending. Use the
same JSON-action harness for all participants; do not silently switch protocols
between a reference model and a custom model.

Official contracts checked 10 December 2026:
[OpenAI reasoning](https://developers.openai.com/api/docs/guides/reasoning),
[Anthropic compatibility](https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk),
[Gemini compatibility](https://ai.google.dev/gemini-api/docs/openai).
Model availability and prices are not discovered or asserted by a preset.
Local wire tests establish integration behavior, not live provider performance.

## Run a direct text benchmark from JSONL

Use this command for short, single-turn text with an approved reference answer.
It calls OpenAI Responses and Anthropic Messages directly. It requires no AWS
session. Only use prompts approved for the selected external providers. Each
line of the input file contains exactly two strings.

```json
{"input":"Does 6 exceed 5? Reply yes or no.","expected":"yes"}
```

Preview the prompt count, model order, rates, effort settings and total budget
before setting any credentials. The preview makes no provider requests.

```sh
faraday providers benchmark cases.jsonl --max-usd 0.06 \
  --model gpt-6-luna --model gpt-6.2-sol \
  --model claude-haiku-5-5 --model claude-sonnet-5-5
```

For a paid run, supply `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` from a secret
manager to the process. Repeat the command with
`--approve DIGEST --receipts run.jsonl` using the preview digest.
Each provider uses its own fixed HTTPS destination. No key goes into the plan,
receipt, workspace database or model input. Keep the receipts private. Case
hashes can identify short inputs. The Python entry points are
`faraday_compute.provider_benchmarks.preview` and `run`. For a single run a
caller can pass a mapping from provider to Pydantic `SecretStr` in `keys`.

Each round sends one identical prompt to each model. The client writes a hold
before each call and requires room for a whole round before starting it.
It reserves one input token per UTF-8 byte plus 256 tokens of overhead, and
the full output allowance. The limit bounds planned usage at the published
standard rates, subject to provider accounting. See
[OpenAI pricing](https://developers.openai.com/api/docs/pricing/) and
[Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing).
Check rates before large runs. Prices in the receipt are billionths of a dollar.
This command does not debit a hosted workspace budget.

The client stops on unknown usage and never retries. Keep a hold for any
unconfirmed call. An existing receipts file cannot be overwritten. Check
completed rows before starting another run. Exact accuracy requires a finished
response matching the expected text after whitespace trimming. A first-word
match for a lowercase word label is a separate diagnostic. Latency includes
network time. Receipts include recognized provider request IDs when available,
including HTTP errors. They omit prompts, answers, raw replies and error bodies.
