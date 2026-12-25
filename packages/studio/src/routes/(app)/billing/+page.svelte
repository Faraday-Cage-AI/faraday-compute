<script lang="ts">
    import { ApiError } from "#lib/api/errors.ts";
    import { tick, untrack } from "svelte";
    import {
        type BillingPages,
        type BillingList,
        firstPages,
        historyPath,
        checkPage,
        documentSelection,
    } from "#lib/features/billing/history.ts";
    import { resolve } from "$app/paths";
    import RefreshIcon from "@lucide/svelte/icons/refresh-cw";
    import Panel from "#lib/components/studio/panel.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import WorkspaceLimit from "#lib/features/billing/workspace-limit.svelte";
    import Contact from "#lib/features/billing/contact.svelte";
    import {
        amount,
        date,
        documentUrl,
        type DocumentKind,
        paymentLabel,
        refundLines,
        portalUrl,
        type Summary,
    } from "#lib/features/billing/billing.ts";

    const studio = useStudio();
    let limit = $state<ReturnType<typeof WorkspaceLimit>>();
    const admin = $derived(studio.workspace?.workspace_role === "admin");
    const company = $derived(
        studio.session?.method === "cloudflare_access" && !studio.token,
    );
    const scope = $derived(
        admin && company && studio.connected
            ? [studio.epoch, studio.workspaceId, studio.session?.email].join(
                  "/",
              )
            : "",
    );
    let summary = $state.raw<Summary>();
    type Action =
        | "refresh"
        | "manage"
        | "payment_method"
        | { kind: DocumentKind; reference: string };
    let busy = $state.raw<Action | null>(null);
    let error = $state("");
    let ticket = 0;
    let pages = $state.raw<BillingPages>(firstPages);
    const messages = $state<Partial<Record<BillingList, HTMLParagraphElement>>>(
        {},
    );
    let notice = $state.raw<Partial<Record<BillingList, string>>>({});
    const attemptTime = new Intl.DateTimeFormat(undefined, {
        month: "short",
        day: "numeric",
        year: "numeric",
        hour: "numeric",
        minute: "2-digit",
        timeZoneName: "short",
    });
    const openOnly = $derived(
        summary?.state === "linked" && summary.invoice_status === "open",
    );

    async function run(action: Action, target = pages) {
        if (!scope || busy) return;
        const id = ++ticket;
        const requestScope = scope;
        const current = () => id === ticket && scope === requestScope;
        busy = action;
        error = "";
        notice = {};

        async function refresh() {
            let view = target;
            let result: Summary;
            try {
                result = await studio.api<Summary>(historyPath(view));
            } catch (e) {
                if (
                    !current() ||
                    !(e instanceof ApiError) ||
                    e.status !== 409 ||
                    !(view.invoices.length || view.payments.length)
                )
                    throw e;
                // A page can expire or lose its last entry. Only retry a read.
                view = { ...firstPages, open: target.open };
                result = await studio.api<Summary>(historyPath(view));
                if (current()) {
                    const message =
                        "This list changed or expired. Showing the newest entries.";
                    notice = {
                        invoices: target.invoices.length ? message : undefined,
                        payments: target.payments.length ? message : undefined,
                    };
                }
            }
            if (!current()) return;
            checkPage(result, view);
            pages = result.state === "linked" ? view : firstPages;
            summary = result;
        }

        try {
            if (action === "refresh") {
                await refresh();
            } else if (typeof action === "object") {
                const result = await studio.post<{ url: string }>(
                    "/v1/billing/document",
                    documentSelection(action, target),
                );
                if (current())
                    studio.env.assign(documentUrl(action.kind, result.url));
            } else {
                const result = await studio.post<{ url: string }>(
                    "/v1/billing/portal",
                    { action },
                );
                if (current()) studio.env.assign(portalUrl(result.url));
            }
        } catch (e) {
            if (!current()) return;
            if (
                typeof action === "object" &&
                e instanceof ApiError &&
                e.status === 409
            ) {
                // Leave the lists mounted but disabled until the fresh read finishes.
                const receipt = action.kind === "receipt";
                const list = receipt ? "payments" : "invoices";
                try {
                    await refresh();
                    if (!current()) return;
                    if (!notice[list]) {
                        notice = {
                            [list]: receipt
                                ? "The receipt changed or left this list. Review the latest payments."
                                : "The invoice changed or left this list. Review the latest details.",
                        };
                    }
                    await tick();
                    if (current()) {
                        const message = messages[list];
                        message?.focus({ preventScroll: true });
                        message?.scrollIntoView({ block: "center" });
                    }
                } catch {
                    if (!current()) return;
                    summary = undefined;
                    error =
                        "Couldn’t verify the document. Refresh to try again.";
                }
            } else {
                summary = undefined;
                error =
                    action === "refresh"
                        ? "Couldn’t load billing. Refresh to try again."
                        : typeof action === "object"
                          ? "Couldn’t open this document. Refresh to check the latest entries."
                          : "Couldn’t open Stripe. Refresh and try again.";
            }
        } finally {
            if (id === ticket) busy = null;
        }
    }

    $effect(() => {
        const active = scope;
        untrack(() => {
            summary = undefined;
            busy = null;
            error = "";
            notice = {};
            pages = firstPages;
            if (active) void run("refresh");
        });
        return () => {
            ticket++;
        };
    });

    // Only linked test accounts with event updates enabled poll the local
    // directory. A changed revision triggers one fresh read from Stripe.
    $effect(() => {
        const current = scope;
        const seen =
            summary?.state === "linked" ? summary.event_revision : undefined;
        if (!current || seen === undefined || busy) return;
        const controller = new AbortController();
        let checking = false;
        async function checkRevision() {
            if (checking || document.hidden || controller.signal.aborted)
                return;
            checking = true;
            try {
                const result = await studio.api<{ revision: number }>(
                    "/v1/billing/revision",
                    { signal: controller.signal },
                );
                if (controller.signal.aborted || scope !== current) return;
                if (result.revision !== seen) await run("refresh");
            } catch {
                if (controller.signal.aborted || scope !== current) return;
                summary = undefined;
                error = "Couldn’t check billing updates. Refresh to try again.";
            } finally {
                checking = false;
            }
        }
        const timer = window.setInterval(checkRevision, 20000);
        document.addEventListener("visibilitychange", checkRevision);
        return () => {
            controller.abort();
            window.clearInterval(timer);
            document.removeEventListener("visibilitychange", checkRevision);
        };
    });
</script>

<svelte:window
    onpageshow={(event) => {
        if (event.persisted) void run("refresh");
    }}
/>

{#snippet documentButton(kind: DocumentKind, reference: string, label: string)}
    <Button
        variant="link"
        class="h-auto px-0 py-1"
        disabled={!!busy}
        aria-label={label}
        onclick={() => run({ kind, reference })}
    >
        {typeof busy === "object" && busy?.reference === reference
            ? "Opening…"
            : kind === "invoice"
              ? "Invoice PDF"
              : kind === "hosted_invoice"
                ? "Review on Stripe"
                : "Receipt"}
    </Button>
{/snippet}

{#snippet pager(list: BillingList, after?: string)}
    {@const previous = pages[list]}
    {#if after || previous.length}
        <nav
            aria-label={list === "invoices" ? "Invoice pages" : "Payment pages"}
            class="flex flex-wrap items-center justify-between gap-2 text-sm"
        >
            <Button
                variant="outline"
                size="sm"
                aria-label={"Newer " + list}
                disabled={!!busy || !previous.length}
                onclick={() =>
                    run("refresh", { ...pages, [list]: previous.slice(0, -1) })}
            >
                Newer
            </Button>
            <span role="status" class="text-muted-foreground tabular-nums">
                Page {previous.length + 1}
            </span>
            <Button
                variant="outline"
                size="sm"
                aria-label={"Older " + list}
                disabled={!!busy || !after}
                onclick={() =>
                    after &&
                    run("refresh", { ...pages, [list]: [...previous, after] })}
            >
                Older
            </Button>
        </nav>
    {/if}
    {#if notice[list]}
        <p
            bind:this={messages[list]}
            tabindex="-1"
            role="status"
            class="text-sm text-muted-foreground"
        >
            {notice[list]}
        </p>
    {/if}
{/snippet}

{#snippet actions()}
    <Button variant="outline" href={resolve("/(app)/budgets")}>
        View budgets
    </Button>
    {#if scope}
        <Button
            variant="outline"
            disabled={!!busy}
            onclick={() => {
                void limit?.refresh();
                void run("refresh");
            }}
        >
            <RefreshIcon data-icon="inline-start" />Refresh
        </Button>
    {/if}
{/snippet}

<div class="grid min-w-0 gap-5">
    <PageHeading
        title="Billing"
        description={studio.workspace?.workspace_name}
        {actions}
    />
    {#if !admin}
        <p>Ask a workspace admin to manage billing.</p>
    {:else if !company}
        <p>Billing requires a company sign-in with workspace admin access.</p>
    {:else}
        {#key scope}
            <WorkspaceLimit bind:this={limit} />
            <Contact />
        {/key}
        {#if error}
            <p role="alert">{error}</p>
        {:else if !summary}
            <p role="status">Loading billing…</p>
        {:else if summary.state === "disabled"}
            <Panel title="Payments">
                <p class="text-sm text-muted-foreground">
                    Online billing is off. You can manage spending without a
                    payment method.
                </p>
            </Panel>
        {:else}
            {@const linked = summary.state === "linked"}
            <section
                class="grid min-w-0 gap-4 rounded-xl border bg-card p-5 shadow-xs sm:p-6"
                aria-label="Payment methods"
            >
                <div class="flex flex-wrap items-center justify-between gap-3">
                    <h2 class="font-semibold">Payment methods</h2>
                    <span class="rounded-full bg-muted px-2.5 py-1 text-xs">
                        Stripe test mode
                    </span>
                </div>
                <p class="text-sm text-muted-foreground">
                    Use test details only. No real payments are taken.
                </p>
                {#if summary.state === "linked"}
                    {@const debits = Object.entries(
                        summary.next_invoice_debits ?? {},
                    )}
                    <dl
                        class="grid gap-3 sm:grid-cols-2 lg:auto-cols-fr lg:grid-flow-col lg:grid-cols-none"
                    >
                        <div>
                            <dt class="text-sm text-muted-foreground">
                                Default method
                            </dt>
                            <dd class="font-medium">
                                {summary.has_payment_method
                                    ? "On file"
                                    : "No payment method on file"}
                            </dd>
                        </div>
                        <div>
                            <dt class="text-sm text-muted-foreground">
                                Invoice email
                            </dt>
                            <dd class="font-medium">
                                {summary.has_contact ? "On file" : "Unset"}
                            </dd>
                        </div>
                        <div>
                            <dt class="text-sm text-muted-foreground">
                                Credit for next invoice
                            </dt>
                            <dd class="font-medium tabular-nums">
                                {Object.entries(summary.credits)
                                    .map(([code, value]) => amount(value, code))
                                    .join(" · ") || "None"}
                            </dd>
                        </div>
                        {#if debits.length}
                            <div>
                                <dt class="text-sm text-muted-foreground">
                                    Added to next invoice
                                </dt>
                                <dd class="font-medium tabular-nums">
                                    {debits
                                        .map(([code, value]) =>
                                            amount(value, code),
                                        )
                                        .join(" · ")}
                                </dd>
                            </div>
                        {/if}
                    </dl>
                {/if}
                <div class="flex flex-wrap gap-2">
                    <Button
                        disabled={!!busy}
                        onclick={() => run("payment_method")}
                    >
                        {busy === "payment_method"
                            ? "Opening Stripe…"
                            : summary.state === "linked" &&
                                summary.has_payment_method
                              ? "Replace payment method"
                              : "Add payment method"}
                    </Button>
                    <Button
                        variant="outline"
                        disabled={!!busy}
                        onclick={() => run("manage")}
                    >
                        {busy === "manage"
                            ? "Opening Stripe…"
                            : linked
                              ? "Invoice details and receipts"
                              : "Set up invoice details"}
                    </Button>
                </div>
            </section>
            {#if summary.state === "linked"}
                <div class="grid min-w-0 items-start gap-5 lg:grid-cols-2">
                    <Panel
                        title={openOnly
                            ? "Open invoices"
                            : pages.invoices.length
                              ? "Invoice history"
                              : "Recent invoices"}
                    >
                        {#snippet action()}
                            {#if openOnly || (summary?.state === "linked" && (summary.more_invoices || summary.invoices.length))}
                                <Button
                                    size="sm"
                                    variant="outline"
                                    disabled={!!busy}
                                    onclick={() =>
                                        run("refresh", {
                                            ...pages,
                                            open: !openOnly,
                                            invoices: [],
                                        })}
                                >
                                    {openOnly ? "Show recent" : "Show open"}
                                </Button>
                            {/if}
                        {/snippet}
                        {@render pager("invoices", summary.next_invoice_after)}
                        <ul class="divide-y text-sm">
                            {#each summary.invoices as invoice (invoice)}
                                {@const open = invoice.status === "open"}
                                {@const review =
                                    open &&
                                    invoice.amount_remaining > 0 &&
                                    invoice.review}
                                {@const name =
                                    invoice.number || date(invoice.created)}
                                <li class="grid min-w-0 gap-1 py-3">
                                    <div
                                        class="flex flex-wrap justify-between gap-2"
                                    >
                                        <div class="min-w-0">
                                            <p class="font-medium break-all">
                                                {invoice.number ||
                                                    (invoice.status === "draft"
                                                        ? "Draft"
                                                        : "Invoice")}
                                            </p>
                                            <p class="text-muted-foreground">
                                                {date(invoice.created)} · {invoice.status}
                                            </p>
                                        </div>
                                        <div
                                            class="ml-auto text-end tabular-nums"
                                        >
                                            {#if open}
                                                <p class="font-medium">
                                                    {amount(
                                                        invoice.amount_remaining,
                                                        invoice.currency,
                                                    )} due
                                                </p>
                                                {#if invoice.total !== invoice.amount_remaining}
                                                    <p
                                                        class="text-muted-foreground"
                                                    >
                                                        {amount(
                                                            invoice.total,
                                                            invoice.currency,
                                                        )} total
                                                    </p>
                                                {/if}
                                            {:else}
                                                <p>
                                                    {amount(
                                                        invoice.total,
                                                        invoice.currency,
                                                    )}
                                                </p>
                                            {/if}
                                        </div>
                                    </div>
                                    {#if open && invoice.amount_remaining > 0}
                                        {#if invoice.next_payment_attempt}
                                            <p class="text-muted-foreground">
                                                Next attempt {attemptTime.format(
                                                    invoice.next_payment_attempt *
                                                        1000,
                                                )}
                                            </p>
                                        {:else if invoice.due_date}
                                            <p class="text-muted-foreground">
                                                Due {date(invoice.due_date)}
                                            </p>
                                        {/if}
                                    {/if}
                                    {#if invoice.document || review}
                                        <div
                                            class="flex flex-wrap items-center justify-between gap-x-3"
                                        >
                                            {#if invoice.document}
                                                {@render documentButton(
                                                    "invoice",
                                                    invoice.document,
                                                    "Invoice PDF for " + name,
                                                )}
                                            {/if}
                                            {#if review}
                                                {@render documentButton(
                                                    "hosted_invoice",
                                                    review,
                                                    "Review on Stripe for " +
                                                        name +
                                                        ", " +
                                                        amount(
                                                            invoice.amount_remaining,
                                                            invoice.currency,
                                                        ) +
                                                        " due",
                                                )}
                                            {/if}
                                        </div>
                                    {/if}
                                </li>
                            {:else}
                                <li class="text-muted-foreground">
                                    {openOnly
                                        ? "No open invoices."
                                        : "No invoices yet."}
                                </li>
                            {/each}
                        </ul>
                        {#if summary.more_invoices && !summary.next_invoice_after}<p
                                class="text-sm text-muted-foreground"
                            >
                                {openOnly
                                    ? "Showing the latest 10 open invoices. Open Stripe for older invoices."
                                    : "Open Stripe for older invoices."}
                            </p>{/if}
                    </Panel>
                    <Panel
                        title={pages.payments.length
                            ? "Payment history"
                            : "Recent payments"}
                    >
                        {@render pager("payments", summary.next_payment_after)}
                        <ul class="divide-y text-sm">
                            {#each summary.payments as payment (payment)}
                                <li
                                    class="flex flex-wrap justify-between gap-2 py-3"
                                >
                                    <div>
                                        <p class="font-medium">
                                            {paymentLabel(payment)}
                                        </p>
                                        <p class="text-muted-foreground">
                                            {date(payment.created)}
                                        </p>
                                        {#if payment.document}
                                            {@render documentButton(
                                                "receipt",
                                                payment.document,
                                                "Receipt for " +
                                                    amount(
                                                        payment.amount_received,
                                                        payment.currency,
                                                    ) +
                                                    " on " +
                                                    date(payment.created),
                                            )}
                                        {/if}
                                    </div>
                                    <div class="text-end tabular-nums">
                                        {#if payment.amount_received}<p>
                                                {amount(
                                                    payment.amount_received,
                                                    payment.currency,
                                                )} collected
                                            </p>{/if}
                                        {#if payment.amount_capturable}<p>
                                                {amount(
                                                    payment.amount_capturable,
                                                    payment.currency,
                                                )} on hold
                                            </p>{/if}
                                        {#each refundLines(payment) as line (line)}
                                            <p class="text-muted-foreground">
                                                {line}
                                            </p>
                                        {/each}
                                    </div>
                                </li>
                            {:else}
                                <li class="text-muted-foreground">
                                    No payments yet.
                                </li>
                            {/each}
                        </ul>
                        {#if summary.more_payments && !summary.next_payment_after}<p
                                class="text-sm text-muted-foreground"
                            >
                                Showing the latest 10 payments.
                            </p>{/if}
                    </Panel>
                </div>
            {/if}
        {/if}
    {/if}
</div>
