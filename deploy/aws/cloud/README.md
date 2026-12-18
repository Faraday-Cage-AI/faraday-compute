# Hosted Studio on AWS

Use this release for a single synthetic workspace. Open the HTTPS URL from the stack output.
Studio uses an invitation-only Cognito pool. A company code starts the session. The browser
can renew access for up to 30 days. Revocation, expiry or changes to the approved operator list
can require another sign-in. There is no desktop relay, stored IAM user key or public Lambda URL.

## Deployment and recovery

1. Use a trusted cloud runner in the account and region of a reviewed, versioned
   [private Studio](../studio/README.md). Use its private plan and encrypted workspace.
   Keep its single-job dispatchers scoped to approved job names. The gateway blocks new
   launches. There is no switch in a browser request to change that.
2. Deploy `identity.yml` using CloudFormation. Provision the named operators via
   Cognito AdminCreateUser with a verified business email and suppressed invitations.
   Record each confirmed subject ID and its approved address. No self-registration.
3. Get the `cloud-release` artifact from the **Cloud Studio bundle** workflow for the
   reviewed commit. Verify the GitHub run owner, event and commit, then record the SHA-256 of
   the enclosed `cloud.zip`. Never use an artifact from a contributor fork.
4. In AWS CloudShell with boto3, run `python3 deploy/aws/cloud_stack.py private.json cloud.zip`.
   Keep the input outside source control. It contains `stack`, the private Studio `plan`,
   `identity` (Pool and Client stack outputs), `operators` (subject to email), `tenant`,
   `role` (IAM role name allowed to sign MCP requests), `sha256` and optional `study`.
   Store no provider tokens in the configuration. The Lambda versions verify the ZIP digest.
5. Test an anonymous workspace read (401), an unsigned MCP request (403), a signed
   `list_compute_targets` and a verified browser session. Invoke the private Recheck
   version with `{"action":"recheck"}` to test the service role with no administrator session.
   The role signs requests to just this API's POST /mcp and writes one private versioned
   routing receipt. An EventBridge rule repeats this check on terminal SageMaker events
   for the benchmark job prefixes. No timed GPU keepalive or automatic rental.
6. For rollback redeploy a known good digest with its matching private configuration.
   Before each allowed edit, the backup role writes and reads back the exact new S3 version
   and verifies its SHA-256. Noncurrent copies expire after seven days. To recover, pause
   writes, restore the selected version into an isolated copy, verify the archive and
   SQLite integrity, then switch only after operator review. Never restore a stale budget
   over active reservations. The recovery bucket and identity pool survive stack removal.

## Connections

Use the AWS console in the deployment region to create Standard SecureString parameters
with the default SSM key. Only the provider-check function has GetParameter access for
these two names. Checks read catalogs and never return keys or forward redirects.

| Parameter | Value fields | Read check |
| --- | --- | --- |
| `/faraday/studio/modal` | JSON object with `region` (us-west or eu-west), `key` (Proxy Token ID) and `secret` | [Model API catalog](https://modal.com/docs/guide/endpoint-integrations) |
| `/faraday/studio/shadeform` | JSON object with `key` | [On-demand GPU catalog](https://docs.shadeform.ai/api-reference/instances/instances-types) |

Alternatively deploy `deploy/modal/probe.py` on a trusted Modal cloud runner and use
`host` in place of `region`. The check requires a private proxy-protected CPU function.
Catalog access alone does not qualify a GPU, worker, checkpoint, price or customer data path.

## Routing

`deploy.aws.study_import.extract` accepts reviewed aggregate continuous-batching and
training reports plus their ISO measurement dates. Supply the returned collection as
`study`. Keep source records private. Update the release after accepting new evidence.
A completion event rechecks the approved study. It cannot make arbitrary job output trusted.

Studio and signed MCP `recommend_compute` use the same selector. Optional `windows` and
`idle_seconds` model repeated inference windows on a single cold allocation. Each window has
the workload's recorded sample count. Cost includes billing granularity, setup, idle,
transfer and other supplied charges. The AWS pilot receipts cover GPU compute alone.
A cold quote charges all billed time outside the measured windows once. It is a conservative
estimate and includes setup, warmup and teardown. Warm cost covers the timed window alone.
Pick the lowest cost per correct answer meeting the fixed baseline's accuracy, false-release
and p95 bounds. Repeats use the most conservative observed figures. This is a development
comparison. Passing a relative benchmark does not establish adequate absolute accuracy.
Training uses total job cost within one exact recipe. Its evaluation gate is independent.

No approved match, no selection. Data older than seven days, a missing provider, a different
model or traffic shape, or unqualified evidence cannot win. A quote neither reserves funds
nor starts a job. Review data handling, live prices, capacity, independent quality, job
limits and shutdown evidence before enabling paid execution in a separate deployment.
