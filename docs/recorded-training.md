# Recorded cloud training

Studio shows completed jobs imported from external training receipts under
**Training → Recorded** and on Overview. Each record includes the model revision,
dataset hashes and counts, optimizer steps, compute, timing, training cost
estimate, weights location, evaluation and hosting outcome.

Per Datta's Compute build chat, 11 December 2026: completed pilot training must be
discoverable in the platform, with an honest inference status.

Operators can import a validated JSON receipt with
`POST /v1/training-records`, using the normal operator authentication. The full
`TrainingRecord` schema is in `/openapi.json`. `GET /v1/training-records` returns
bounded pages; follow `next_cursor` with `?before=CURSOR`. `GET
/v1/training-records/ID` returns the immutable receipt and digest. On the operator
host, `faraday train import-record receipt.json` and `faraday train records`
provide the same local-store workflow.

The tenant, cloud provider, region and job name determine the identity. Retrying
the same import returns the existing record; changing its contents returns 409.
Imported time and actor are retained. Reads validate the receipt's digest and
schema; damaged records are reported without exposing their contents.

An import records evidence only. It does not start compute, adopt a managed job,
download or reverify weights, reconcile billing, register an endpoint, or approve
a release. The artifact hash identifies the Faraday artifact manifest, not the
outer S3 archive. `serving_available`, `release_eligible`, `controller_managed`
and `files_verified_now` are always false for these records and cannot be
provided by callers. Successful-job estimates exclude failed hosting, storage
and shared infrastructure. Actual endpoints remain under **Inference**.

Managed training continues to use its controller and its own release checks.
Importing historical receipts does not qualify the managed cloud backend.
