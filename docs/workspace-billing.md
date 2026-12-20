# Workspace billing

Open **Billing** with a company admin sign-in. Pick an active admin and select
**Save contact**. The contact is visible to admins of this workspace. Saving
references the existing membership, sends no email and shares nothing with a
payment provider. Removing or demoting the person clears the assignment.

**[Budgets](workspace-budgets.md)** controls compute limits. An infrastructure cost,
an inference hold and a manual storage reserve can affect availability. None creates
an invoice or requests a payment.

## Hosted payments in test mode

By default online billing is off. The optional Stripe integration only accepts
test credentials. Use an isolated installation, Stripe sandbox and synthetic
details. The operator image includes the billing extra. For a source installation
add `--extra billing` to the usual `uv sync --locked` command.

1. Configure [company sign-in](studio.md) with a trusted HTTPS Studio origin.
2. In the [Stripe customer portal](https://docs.stripe.com/customer-management/integrate-customer-portal)
   create a test configuration for payment method updates, email changes and
   invoice history. Disable the public login link and subscription changes.
   Use the default `billing.stripe.com` domain.
3. Set `FARADAY_STRIPE_PORTAL_CONFIG` to the test portal configuration ID.
   Mount the test key read-only for the Studio operator process and set
   `FARADAY_STRIPE_TEST_KEY_FILE` to its file path. Prefer a restricted test key
   scoped to customer creation and retrieval, including search, portal configuration
   reads, portal sessions, invoice reads, PaymentIntent reads and expanded charge
   reads. Keep the key out of source control, browser settings and compute jobs.
4. Open Billing. Select **Add payment method** or **Set up invoice details**.
   These actions create or reuse the workspace test customer. Enter test data on
   Stripe. Return to Studio and use **Refresh** to check the default method,
   invoice email, outstanding amounts, credits, authorizations and refunds.
   Open **Invoice details and receipts** for hosted history and downloads.

The internal workspace contact and Stripe invoice email have separate purposes.
Use a synthetic address for the latter. Studio sends only a random reference to
create a customer. The browser receives a short-lived portal URL. Treat it as
sensitive and never share it. Removing workspace access prevents a new link.
An already-issued portal session can remain usable until Stripe expires it.

## API and recovery

Use the same signed-in company session and write protections as other Studio pages.
Prefix these routes with `/w/{workspace_id}` for a named workspace. A machine token
cannot manage payment methods. The server selects the authorized workspace and
return address. Responses are marked `no-store`.

| Request | Result |
| --- | --- |
| `GET /v1/billing/contact` | Admin choices, selected member ID and revision |
| `POST /v1/billing/contact` | Pass `member` and `expected_revision`. A null member clears it. Refresh after a conflict. |
| `GET /v1/billing` | Disabled, unlinked or linked. Linked accounts show up to ten invoices and ten payment attempts. |
| `POST /v1/billing/portal` | Pass `{"action":"manage"}` or `{"action":"payment_method"}` to request a hosted test session. |

The directory commits a unique reference before the first remote write. A retry
uses the same [Stripe idempotency key](https://docs.stripe.com/api/idempotent_requests).
After 23 hours an unresolved attempt requires exactly one matching customer from
Stripe search. If no unique match exists, stop and reconcile the stored reference
with the sandbox before retrying. Preserve the directory in backups. Do not reset
references, switch Stripe accounts or move the directory to a different sign-in
realm during enrollment.

Refresh reads Stripe directly. Payments and invoices can describe the same sale,
so the page never sums them. It accepts no webhook deliveries and has no payment
creation, capture, refund or subscription endpoint. No local transactions are
generated from a browser return or replayed events.

## Checks before enabling live billing

Run `uv run --locked pytest tests/test_billing.py` and the Studio billing component
tests for offline coverage. These use a local HTTP transport. Separately qualify
the following against an actual Stripe sandbox.

- Cancel enrollment and retry from two admin sessions. Confirm one customer.
- Exercise a declined test method, recovery and a successful replacement using
  [Stripe test methods](https://docs.stripe.com/testing). Check the invoice email.
- Use the sandbox dashboard to create test invoices, preauthorize, settle and
  refund a payment. Verify current amounts, PDF and receipt downloads.
- Switch workspaces and revoke an admin during setup. Confirm access is denied.

Live payments require a separate release. Before using push events, implement
[signature verification](https://docs.stripe.com/webhooks/signature), deduplication
and reconciliation against provider state. Never infer a customer price from the
provider cost ledger.
