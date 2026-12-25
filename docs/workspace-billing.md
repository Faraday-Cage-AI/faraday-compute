# Workspace billing

Open **Billing** with a company admin sign-in. Pick an active admin and select
**Save contact**. The contact is visible to admins of this workspace. Saving
references the existing membership, sends no email and shares nothing with a
payment provider. Removing or demoting the person clears the assignment.

Select **Set monthly budget** on the same page to limit spending, even when
online billing is off. Enter the workspace cap, reset day and any project or
storage limits. Use **Calculate limit** to start with the amount you want
available after commitments. Review the amount left, then select **Save budget**. Use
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
   and refund reads. Keep the key out of source control, browser settings and compute jobs.
4. Open Billing. Select **Add payment method** or **Set up invoice details**.
   These actions create or reuse the workspace test customer. Enter test data on
   Stripe. After a [payment method update](https://docs.stripe.com/customer-management/portal-deep-links)
   Stripe returns you to Billing automatically. Leaving the portal early also
   opens the originating workspace. Check the name below **Billing**. Studio
   checks your access and reads the current default method, invoice email,
   outstanding amounts, credits, authorizations and refunds. Use **Refresh**
   if Stripe is still processing a change.
   Select **Older** or **Newer** above invoices or payments. You can move
   through one list while keeping your place in the other. Each page shows
   up to ten entries. **Invoice PDF** and **Receipt** appear when Stripe
   provides a supported link for a finalized invoice or successful charge.
   **Invoice details and receipts** opens the hosted portal.

### Read a balance or refund

**Credit for next invoice** reduces the next finalized invoice in that currency.
**Added to next invoice** increases it. Neither changes an already open invoice.
The API reports positive minor-unit amounts in separate `credits` and
`next_invoice_debits` maps. Stripe's
[invoice_credit_balance](https://docs.stripe.com/api/customers/object#customer_object-invoice_credit_balance)
uses positive values for credits and negative values for amounts owed. Its
single-currency `balance` field uses the opposite signs.

**Collected** shows the original payment. Only successful
[refunds](https://docs.stripe.com/api/refunds/object) count toward
`amount_refunded`. A payment can also show `refund_activity` grouped by pending,
action required, failed or canceled status. Do not subtract these attempts
from the collected amount. If Stripe returns a partial list or the amounts
do not reconcile, Studio shows **Refund total unavailable** and returns
`amount_refunded: null`. Refresh or check the full payment in the test dashboard.

### Review a balance after a decline

Choose **Show open** above the invoices. Stripe filters by status before
pagination, so paid invoices cannot hide an older open one. Choose **Older**
to continue through outstanding invoices. **Show recent** returns to the
newest invoices across all statuses. Both filters preserve your payment page.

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
| `GET /v1/billing` | Disabled, unlinked or linked. Linked accounts return up to ten invoices and ten payment attempts per page. |
| `GET /v1/billing?invoice_status=open` | Up to ten open invoices for the linked workspace. Payments keep their original order. |
| `GET /v1/billing?invoice_after=…&payment_after=…` | Send either or both cursors. Keep the same invoice filter when using its cursor. |
| `POST /v1/billing/document` | Pass `{"kind":"invoice","reference":"…"}` or use `receipt`. Take the reference from the row’s `document` field. Returns the requested Stripe link. |
| `POST /v1/billing/document` for review | Use `{"kind":"hosted_invoice","reference":"…"}` with the row’s `review` reference. For the open list, include `"invoice_status":"open"` for both reviews and PDFs. |
| `GET /v1/billing/revision` | Admin-only local change count for linked accounts with event updates enabled |
| `POST /v1/billing/portal` | Pass `{"action":"manage"}` or `{"action":"payment_method"}` to request a hosted test session. |

The return URL contains only the configured Studio address and workspace ID.
It does not grant access or report success. **Card declined** appears only
when a payment still needs a method and Stripe reports
[`card_declined`](https://docs.stripe.com/error-codes#card-declined) for that
attempt. Updating the default method does not retry the payment in Studio.

Use `next_invoice_after` as the next `invoice_after` and `next_payment_after`
as the next `payment_after`. URL-encode each value. Omit a cursor for the
first page. A missing next cursor means the list has ended. The server uses
[Stripe pagination](https://docs.stripe.com/api/pagination) separately for
[invoices](https://docs.stripe.com/api/invoices/list) and
[payments](https://docs.stripe.com/api/payment_intents/list).

For a document on an older page, pass the **current** page's echoed
`invoice_after` or `payment_after` as `after` in the JSON body. For example,
`{"kind":"receipt","reference":"…","after":"…"}` opens a receipt.
The summary omits document links and Stripe IDs. The server checks the
workspace, reads the selected page again and checks admin access before
returning one link. If a document changes, HTTP 409 triggers a fresh read.
Cursors expire after one hour. An expired or empty page also returns HTTP
409. Studio returns to the newest entries with the same invoice filter.
Review the refreshed records and choose a document again.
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
4. Make a test payment method, refund or invoice change in the sandbox. A visible
   Billing page checks the local revision every 20 seconds and when the tab
   becomes visible. A new revision triggers a fresh Stripe read. Use **Refresh**
   if the listener is off, a change was missed or the signed refund event
   lacks a customer reference.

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
- Compare a credit in one currency and a debit in another against Stripe.
  Verify an open invoice stays unchanged. Exercise an
  [asynchronous refund](https://docs.stripe.com/testing#refunds) and a partial
  refund. Check each amount after the final event and again after a refresh.
- Page through more than ten open invoices and ten payments. Check a PDF
  and a receipt on the second pages against the test dashboard. Add a new
  invoice and verify the older page still opens the selected document.
- Put a test invoice behind ten newer paid invoices. Verify **Show open**
  finds it. Change the amount due and confirm the stale selection refreshes
  without navigating. Check that Stripe opens the correct invoice after
  another explicit selection. Verify the scheduled attempt or due date.
- Switch workspaces and revoke an admin during setup. Confirm access is denied.

Live payments and a production event destination require a separate release.
Never infer a customer price from the provider cost ledger.
