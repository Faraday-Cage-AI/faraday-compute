# Check GPU cleanup from GitHub

Run **GPU inventory** on `main` from Actions or use `gh workflow run gpu-audit.yml --ref main`.
No personal AWS session is involved. **Release Studio** remains the separate release workflow.

The check lists EC2 G/P instances that are pending, running or stopping and all SageMaker
endpoints and active or stopping training, processing and transform jobs across enabled regions.
It checks containers in the configured Modal workspace's default environment and instances
visible to the configured Shadeform account. Inventory includes unrelated work in these scopes.
A busy result calls for inspection. It never triggers deletion. The check also verifies the
base model inventory and checks that the qualification ledger has a positive balance after
holds. Studio customer allowances, quota and final provider invoices are separate checks.

Only an idle, complete result with positive pilot headroom passes. A missing model, wrong
workspace, provider timeout or incomplete scan blocks a passing result. Inspect the private
Lambda result for the failing stage. Public logs omit amounts, resource names and counts.
A green result is a point-in-time observation. Each launch still needs its own price, policy,
reservation and shutdown timer.

## Operator setup

* Package `gpu_audit.py` alone as a Python 3.12 Lambda with the pinned Modal SDK layer.
  Set the handler to `gpu_audit.handler`. Use an execution role trusted by Lambda, with
  EC2 DescribeRegions and DescribeInstances, SageMaker ListEndpoints, ListTrainingJobs,
  ListProcessingJobs and ListTransformJobs, SSM GetParameter for just the two provider
  SecureStrings, S3 GetObject for the one pilot ledger, and ListBucket restricted to the
  exact model prefix. Provider tokens stay in AWS. The function only calls inventory APIs.
* Set OWNER, BUDGET_BUCKET, BUDGET_KEY, PILOT_LIMIT_CENTS, WORKSPACE, MODEL_PREFIX and
  MODEL_MANIFEST in Lambda. After verifying object SHA-256 checksums, pin MODEL_MANIFEST to
  the SHA-256 of Python's default JSON encoding of the sorted list of
  `[full_key, size, quoted_etag]` rows. Use a model prefix outside scratch expiration rules.
  Publish and test a numbered version. Verify a malformed request returns unverified.
* Use a dedicated GitHub OIDC role with only lambda:InvokeFunction on that numbered version.
  Bind trust to the exact repository and owner IDs, permitted actor ID, audience, subject,
  production environment, main branch, workflow name and workflow file at main.
  Store the role ARN and version-qualified function ARN in environment secrets GPU_AUDIT_ROLE
  and GPU_AUDIT_FUNCTION under studio-production. Re-pin both the role policy and the function
  secret on each release. Revoke InvokeFunction to disable the workflow.
