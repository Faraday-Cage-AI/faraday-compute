# Workspace billing

Open **Billing** with a company admin sign-in. Pick an active admin and select
**Save contact**. The contact is visible to admins of this workspace. Saving
references the existing membership, sends no email and shares nothing with a
payment provider. Removing or demoting the person clears the assignment.

Select **Set monthly budget** on the same page to limit spending, even when
online billing is off. Enter the workspace cap, reset day and any project or
storage limits. Review the amount left, then select **Save budget**. Use
**View budgets** for the [usage breakdown and change history](workspace-budgets.md).
Compute costs, pending holds and storage reserves affect availability. None
creates an invoice or requests a payment.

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
   Stripe. After a [payment method update](https://docs.stripe.com/customer-management/portal-deep-links)
   Stripe returns you to Billing automatically. Leaving the portal early also
   opens the originating workspace. Check the name below **Billing**. Studio
   checks your access and reads the current default method, invoice email,
   outstanding amounts, credits, authorizations and refunds. Use **Refresh**
   if Stripe is still processing a change.
   Select **Invoice PDF** or **Receipt** on a recent entry to open it on
   Stripe. These actions appear when Stripe provides a supported link for
   a finalized invoice or successful charge. For older entries or missing
   links, open **Invoice details and receipts** for hosted history.

### Review a balance after a decline

In **Recent invoices**, choose **Show open**. Stripe filters by status before
returning up to ten invoices, so recent paid invoices cannot hide an older
open one. **Show recent** restores the original list. For more than ten open
invoices, use **Invoice details and receipts**.

Check the invoice number and amount due. An open invoice can show its due
date or next scheduled payment attempt when [Stripe supplies that
information](https://docs.stripe.com/api/invoices/object). Payment attempts
are listed separately. A declined card can belong to a different invoice.

Choose **Review on Stripe** to open the
[hosted invoice page](https://docs.stripe.com/invoicing/hosted-invoice-page)
in the sandbox. The button appears for open invoices with a positive balance
and a supported test link. Opening the page does not submit a payment. If
the balance, currency, schedule or invoice changes, Studio refreshes the
list once. Review the updated invoice before opening it again. Return to
Studio and use **Refresh** to check the result.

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
| `GET /v1/billing?invoice_status=open` | Up to ten open invoices for the linked workspace. Payments keep their original order. |
| `POST /v1/billing/document` | Pass `{"kind":"invoice","reference":"…"}` or use `receipt`. Take the reference from the row’s `document` field. Returns the requested Stripe link. |
| `POST /v1/billing/document` for review | Use `{"kind":"hosted_invoice","reference":"…"}` with the row’s `review` reference. For the open list, include `"invoice_status":"open"` for both reviews and PDFs. |
| `GET /v1/billing/revision` | Admin-only local change count for linked accounts with event updates enabled |
| `POST /v1/billing/portal` | Pass `{"action":"manage"}` or `{"action":"payment_method"}` to request a hosted test session. |

The return URL contains only the configured Studio address and workspace ID.
It does not grant access or report success. **Card declined** appears only
when a payment still needs a method and Stripe reports
[`card_declined`](https://docs.stripe.com/error-codes#card-declined) for that
attempt. Updating the default method does not retry the payment in Studio.

The summary omits document links and Stripe IDs. A document request rechecks
the account, retrieves the latest ten entries for the chosen category and
checks admin access again before returning one link. A replaced charge or an
entry outside that window returns HTTP 409. Refresh before trying again.
[Receipt links](https://docs.stripe.com/receipts) and
[invoice links](https://docs.stripe.com/invoicing/hosted-invoice-page) can
expire. Keep them private. Studio neither downloads nor stores the files.

The directory commits a unique reference before the first remote write. A retry
uses the same [Stripe idempotency key](https://docs.stripe.com/api/idempotent_requests).
After 23 hours an unresolved attempt requires exactly one matching customer from
Stripe search. If no unique match exists, stop and reconcile the stored reference
with the sandbox before retrying. Preserve the directory in backups. Do not reset
references, switch Stripe accounts or move the directory to a different sign-in
realm during enrollment.

Refresh reads Stripe directly. Payments and invoices can describe the same sale,
so the page never sums them. Studio has no payment creation, capture, refund
or subscription endpoint. No local transactions are generated from a browser
return or replayed events.

## Optional local updates from Stripe test events

In a development installation with the billing extra, enable the hosted test
setup above. Use a single Stripe sandbox throughout. Keep the receiver on the
same machine as Studio. Never forward Stripe events to the operator API.

1. Start Studio with `FARADAY_STRIPE_TEST_EVENTS=1`. Link a test account in
   **Billing** and leave that page open.
2. Follow [Stripe’s local webhook instructions](https://docs.stripe.com/webhooks)
   using the same sandbox. Run
   `stripe listen --all-snapshot --forward-to 127.0.0.1:8045/stripe`. Save the
   listener signing secret in a private file outside the repository.
3. In a separate terminal, use the same database (`FARADAY_DATABASE_URL`),
   Access team, Access audience and Studio origin as Studio. Set
   `FARADAY_STRIPE_TEST_WEBHOOK_SECRET_FILE` to the private file path and run
   `faraday billing-events`. This loopback process needs no Stripe API key.
   Only the Studio process reads Stripe customer data. If the CLI changes
   its signing secret, restart the listener with the updated file.
4. Make a test payment method or invoice change in the sandbox. A visible
   Billing page checks the local revision every 20 seconds and when the tab
   becomes visible. A new revision triggers a fresh Stripe read. Use **Refresh**
   if the listener is off or a change was missed.

The listener [checks signatures](https://docs.stripe.com/webhooks/signature)
on the raw body, accepts test snapshot deliveries within five minutes of
signing, and ignores unlinked customers and unrelated events. It records
only a digest of the event ID and the local account reference. A retry cannot
increment the revision twice. An old delivery can prompt a fresh read, but
its amounts and status are never applied. The signing time is checked
independently of the event creation time. Delivery is limited to 512 KiB.
A database error returns HTTP 503 so the delivery can be retried. The listener
does not handle live payments or connected accounts.

## Checks before enabling live billing

Run `uv run --locked pytest tests/test_billing.py tests/test_billing_events.py` and the Studio billing component
tests for offline coverage. These use a local HTTP transport. Separately qualify
the following against an actual Stripe sandbox.

- Cancel enrollment and retry from two admin sessions. Confirm one customer.
- Exercise a declined test method, recovery and a successful replacement using
  [Stripe test methods](https://docs.stripe.com/testing). Check the invoice email.
- Use the sandbox dashboard to create test invoices, preauthorize, settle and
  refund a payment. Verify current amounts, PDF and receipt downloads.
- Put a test invoice behind ten newer paid invoices. Verify **Show open**
  finds it. Change the amount due and confirm the stale selection refreshes
  without navigating. Check that Stripe opens the correct invoice after
  another explicit selection. Verify the scheduled attempt or due date.
- Switch workspaces and revoke an admin during setup. Confirm access is denied.

Live payments and a production event destination require a separate release.
Never infer a customer price from the provider cost ledger.
