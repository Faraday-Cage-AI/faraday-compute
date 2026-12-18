# Private AWS Studio pilot

Run Studio for one trusted operator workspace with synthetic data. The launcher signs
Lambda invocations with your AWS profile and serves the pinned UI on loopback. The API,
workspace and reviewed SageMaker dispatchers live in AWS. Closing the browser stops
the local relay. AWS SSO can still ask you to sign in when your session expires.

This is a limited pilot. Anyone with Invoke access to this function is a workspace
operator. Do not add a Function URL, public policy or untrusted event source.
Restrict Invoke access to trusted operators. Use a dedicated, private S3 prefix
in the same account and region. Keep releases, workspace archives, profiles and
reports out of source control. Use only trusted Studio builds and reports. The browser
will execute their scripts.

## Prepare a release

1. Use the [Auto improve instructions](../../../docs/auto-improve.md) to prepare
   a source-bound synthetic SFT draft and its single-job dispatcher. Review the
   training budget and pinned job name before provisioning. Reusing a completed
   job reads its history. A new job requires a new reviewed preset.
2. Set a private umask and build Studio from a clean checkout using the repository
   lockfiles. Populate a clean dependency directory with the locked Linux x86-64
   Python 3.12 runtime dependencies, including botocore. Exclude development,
   training and MCP extras. The build copies this directory into the Lambda zip.
3. Create a private JSON file matching `Release` in `build.py`. Supply the AWS
   account, region, bucket, a unique prefix with a trailing slash, the release's
   40-character commit ID, the tenant slug and a list of operator profiles. Use
   fully qualified dispatcher versions in the same account. Never include keys.
4. Run the offline builder from the repo root. The optional report goes in the
   same private package. Omit that flag if there is no report.

```sh
umask 077
uv run python deploy/aws/studio/build.py "$CONFIG" src/faraday_compute \
  "$LINUX_DEPENDENCIES" "$OUTPUT" --report "$REVIEWED_REPORT"
```

5. Records live in Postgres. Give the pilot its own database (or Neon branch),
   run `faraday db migrate --runtime-role ...` with the owner URL, and pass the
   runtime role's direct connection string as the stack's `DatabaseUrl` parameter.
   It is a NoEcho parameter, but anyone who can read the function's configuration
   can see it. `database_schema` in the release config selects the workspace
   schema (default `home`).
   On first installation, create a workspace archive of the files from a stopped and
   reviewed synthetic workspace. Use `runtime.freeze(Path(workspace))` with the root
   containing the tenant directory. Include only this tenant's synthetic sources,
   drafts and improvement files. Never use a general operator data directory. An
   archive containing a SQLite database is refused: import its records with
   `faraday db import-sqlite` first. Store the archive at the plan's `key` with
   AES256 encryption and `If-None-Match: *`. Keep the existing workspace on upgrades.
6. Verify S3 public access blocking and bucket ownership. Upload `function.zip` to
   the plan's `code_key` with the same protections. Verify the checksum and review
   `template.json` before creating a CloudFormation stack named by `fn` using
   CAPABILITY_IAM. Check the output version ARN against `arn`, the published code
   SHA-256 against `digest`, and confirm there is no public URL or resource policy.
   Grant the operator only the required Invoke access on the published version.
7. With the right AWS profile selected, install Studio's locked Playwright dependency
   and Chromium. Verify the browser path before opening it interactively. Add
   `--draft NAME` to open a completed trial with recorded billing time.

```sh
uv run python deploy/aws/studio/bridge.py "$OUTPUT/plan.json" packages/studio --verify
uv run python deploy/aws/studio/bridge.py "$OUTPUT/plan.json" packages/studio
```

The client verifies the AWS account, release and UI digest. One initial read loads
the workspace and API schema from a consistent snapshot. Each response can be
consumed once. Writes and repeated reads discard the remaining snapshot. Requests
carry no provider credentials. Use the [direct benchmark CLI](../../../docs/frontier-task-benchmarks.md)
for calls to other model providers.

## Limits and recovery

The archive is limited to 24 MiB and 4,000 files. Writes and progress polls hold a
database lock for the whole request, so a second one at the same time gets a 409.
Records commit to Postgres before the conditional S3 replacement of the files. If
that replacement fails, the new records remain while their files are lost; review
the draft or dataset before continuing. Edits require the current draft digest. Before a new submission,
Studio saves the approved intent and recovery route. Polls persist changes in
progress and billing. If a concurrent change wins, refresh. Check SageMaker by the fixed
job name before retrying any ambiguous submission. No automatic job retries run.
Only the synthetic demo, reviewed dataset and draft workflows and bound improvement
actions are enabled for writes. This deployment has no general worker, live serving
fleet or multi-user authentication. It does not replace an existing Studio domain.

For upgrades, stop the old relay and verify the replacement against the same
workspace. Remove the superseded stack after readback. Deleting the stack leaves
the encrypted objects in the external bucket. Manage their retention separately.
