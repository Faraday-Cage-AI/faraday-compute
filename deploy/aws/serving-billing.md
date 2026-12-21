# Match serving costs to managed runs

Use the [private billing query](../../docs/managed-runs.md#check-aws-billing-for-a-run)
to check a run’s endpoint, training job or both against resource-level charges.
The workflow below uses activated tags for a group of endpoints.

Studio already tags managed SageMaker endpoints with `faraday.compute/managed-run`.
Before relying on the tag, compare the **full** run ID with the original
CreateEndpoint event. The payer must activate that key for cost allocation.
For older endpoints, check the scope of [AWS tag backfill](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/cost-allocation-backfill.html)
first. The request applies all current tag statuses to the selected months.
Billing reports refresh separately. Missing costs must stay reserved.

Use `deploy.aws.serving_billing.workflow` in a trusted deployment to prepare
a private Standard Step Functions definition. Supply the linked AWS account,
up to ten distinct full run IDs and a UTC date range covering each endpoint
from creation through confirmed deletion. The end date is exclusive. This
collector covers us-east-1 SageMaker on-demand RunInstance usage only.

- Validate the definition with AWS before deployment. Bind the execution
  role to this account and state machine ARN. Grant only
  `ce:GetCostAndUsage`, with an expiry after the final recheck. Cost Explorer
  access covers account billing, so restrict changes to the definition and access
  to execution history. Do not give this role to the Studio worker.
- Start once with empty input. The queries are fixed in the definition. Plan
  up to three UTC rechecks within 28 days. Each collection makes one billable
  query with at most one retry. Keep execution data out of logs and public CI.
- Verify the deployed definition, execution and requested scope. Pass each
  successful Cost Explorer task's JSON output to `review` with the same run IDs
  and dates. Pagination, duplicate groups and unexpected units or shapes stop
  the review. Reduce the scope if necessary. A failed check leaves holds intact.

`missing` means no tagged hosting amount was found. `estimated` means AWS
still marks at least one day preliminary. Neither releases a reservation.
`review` is a candidate for operator review. Confirm the instance type, hours,
gross USD amount, ownership, cleanup and current ledger revision before using
`faraday managed reconcile-charge`. Retain the private AWS receipt with the
decision. This workflow has no permission to write charges or launch compute.
