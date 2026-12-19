# Compare providers through a private MCP server

Use one versioned Lambda function for a reviewed comparison. The MCP client
connects over stdio with AWS credentials on the client machine. The MCP SDK
runs inside Lambda. There is no public URL or function access key.

This mode exposes only four tools. Keep a separate connection to the
[Studio workspace](workspace-mcp.md) for dataset preparation and deployment.

| Tool | Result |
| --- | --- |
| `quote_comparison` | Run ID, model and compute per provider, training and test counts, dataset and plan digests, gross cents and expiry |
| `start_comparison` | A single conditional request for the approved plan |
| `comparison_status` | Progress, correct answers, latency percentiles, active inference cost and total cost for each completed provider |
| `comparison_health` | Heartbeats, missing reports, partial results and suggested polling interval |

## Operator setup

Freeze the worker code, base model revision, training split, blind test inputs,
scorer, limits and rates in a local manifest. Store the answer key separately.
Use the SHA-256 of the exact manifest bytes and of the ordered blind input file.
The example below shows the plan format. Replace the sample hashes, rates and
expiry before provisioning. Expiry is Unix time in seconds.

```json
{
  "workspace": "demo",
  "run": "orders-01",
  "manifest_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "test_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "train_rows": 287,
  "test_rows": 128,
  "expires_at": 1800000000,
  "ceiling_cents": 200,
  "arms": {
    "train": {"provider":"aws","model":"Qwen/Qwen3-14B","compute":"ml.g6e.2xlarge","ceiling_cents":130},
    "reference": {"provider":"bedrock","model":"openai.gpt-oss-120b-1:0","compute":"us-east-1","ceiling_cents":70}
  }
}
```

Use a private bucket in the function region. Keep the request and claim
objects through the full authorization window. Removing them early would
remove replay protection. Use a distinct prefix and execution role for each
workspace. The generated template gives the function access only to the
request object and aggregate results under the quote digest. It cannot run
GPUs, submit prompts, overwrite requests or read checkpoints.

From a checkout with the MCP extra installed, build the artifact and inspect
the template before deploying. Use a new build directory each time.

```sh
build=$(mktemp -d)
uv pip install --target "$build/deps" --python-version 3.12 \
  --python-platform x86_64-manylinux_2_28 --only-binary :all: \
  'mcp==2.3.0' 'httpx>=0.28,<1'
uv run --locked --extra mcp python deploy/aws/comparison.py \
  plan.json "$build/deps" "$BUCKET" comparisons/ "$FUNCTION" \
  "$build/server.zip" > "$build/stack.json"
key=$(jq -r '.Resources.Server.Properties.Code.S3Key' "$build/stack.json")
aws s3api put-object --bucket "$BUCKET" --key "$key" \
  --body "$build/server.zip" --server-side-encryption AES256 --if-none-match '*'
aws cloudformation deploy --stack-name "$FUNCTION" \
  --template-file "$build/stack.json" --capabilities CAPABILITY_IAM
aws cloudformation describe-stacks --stack-name "$FUNCTION" \
  --query 'Stacks[0].Outputs[?OutputKey==`McpVersion`].OutputValue' --output text
```

Grant the client identity only Lambda InvokeFunction on that numbered ARN.
Set `FARADAY_MCP_LAMBDA_ARN` to the output and start `faraday-mcp` in the client.
The process uses the AWS credential chain. Keep profile names and credentials
out of MCP arguments. An invalid ARN or expired session fails closed.

## Provider workers

This is a queue. The deployment needs a trusted worker for each provider.
A successful start means the request was recorded. A worker must verify the
local manifest against the approved digest, verify available funds and identity,
and configure a provider-side cutoff before launching. Claims and results use
a different identity from the MCP server. Give it read access to the request,
conditional creation on its own claim and write access to its own result.
For the request, claim and progress objects it checks before creation, grant
`s3:ListBucket` on the bucket restricted by `s3:prefix` to those exact object keys.
S3 can otherwise report a missing object as access denied.

```python
from faraday_compute.mcp.lambda_transport import deployed
from faraday_compute.mcp.comparison import Receipt

# Supply the same trusted plan, prefix and bucket environment as the stack.
job = deployed()
if job.claim("train"):
    receipt = Receipt(
        arm="train",
        phase="starting",
        quote_sha256=job.plan.digest,
        test_sha256=job.plan.test_sha256,
    )
    job.s3.put_object(
        Bucket=job.bucket,
        Key=job.prefix + "results/train.json",
        Body=receipt.model_dump_json().encode(),
        ServerSideEncryption="AES256",
    )
    # Submit the provider job once. Persist its ID before monitoring.
```

Do not reclaim a job after an uncertain provider response. Retrieve its state
from the provider using its original ID. Reconcile the previous spend before
authorizing a replacement plan. The quote validates allocations and receipts.
The worker enforces real spend, verifies the ordered case IDs and scores outputs.

For a completed receipt, include correct, total, p50_ms, p95_ms, inference_usd,
total_usd, basis and evidence_sha256 in metrics. Use gpu_active for measured
inference time multiplied by the hourly rate or api_tokens for token charges.
Include provisioning, training and shutdown in the GPU total. Use the same
scoring and percentile definitions for every provider. Keep record-level
outputs private. Investigate failed or missing receipts before making a claim
about model quality or cost.

## Recover a monitoring session

If the client reports an expired AWS sign-in, refresh the configured profile
outside MCP. For IAM Identity Center, use `aws sso login --profile <profile>`,
then reconnect the client. A permissions error requires checking access to the
pinned Lambda version. Never put access keys or sign-in codes in a tool call.

The relay retries a transient read once. It never automatically repeats a start.
For an unconfirmed start, check the existing claim before considering any retry.

Run `comparison_health` after reconnecting. A worker that stops reporting for
120 seconds is stale. An unclaimed provider with no report after that time is
flagged for inspection. Neither condition releases a claim. A malformed provider
result stays out of the health response, and other valid results remain visible.
The strict `comparison_status` tool rejects mismatched receipts.

Workers can publish observations with `job.heartbeat(Heartbeat(...))`. Give the
worker read access to its own claim and read and conditional write access to
`results/progress/<arm>.json`. Use the same SHA-256 of the provider job ID on
every observation. Newer observations replace older ones using the S3 ETag.
A stale monitor cannot replace a newer observation or a terminal failure. A
complete result always requires a scored receipt.

For one network-isolated SageMaker training job named after the run, attach the
observer with the same trusted plan environment and its approved instance types.

```sh
uv run --locked --extra mcp python examples/mcp_training_watch.py train ml.g6e.2xlarge
```

The observer needs DescribeTrainingJob and the worker S3 permissions. It only
reads SageMaker. Restarting it resumes observation of the same provider job.
The client retries transient transport failures once on reads. If a write reply
is lost, look up the original request before taking further action.

## Client flow

1. Run `quote_comparison` with an empty object. Review the exact models, totals and expiry.
2. After approval, send run, quote_sha256, ceiling_cents and a boolean approve
   set to true to `start_comparison`. Repeated matching requests share one ticket.
3. Call `comparison_status` with an empty object. Confirm each arm completed,
   then check resource shutdown and reconcile charges independently.
4. Archive results before the bucket lifecycle expires. Remove the stack and
   the client connection when the comparison is retired.

