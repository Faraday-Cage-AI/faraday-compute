<!--
    @component
    The results reported after a trace's response, newest corrections marking what they
    replace, with the actions to add or correct an outcome while the trace is available.
-->
<script lang="ts">
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import {
        outcomeBasis,
        recordTraceOutcome,
        traceOutcomeSummary,
    } from "./outcome-form.ts";
    import type { Reopen } from "./trace.ts";
    import type { TraceDetail } from "./types.ts";

    let { record, reopen }: { record: TraceDetail; reopen: Reopen } = $props();

    const studio = useStudio();
    const summary = $derived(traceOutcomeSummary(record));
    const tone = (value: string) =>
        value === "failure" ? "bad" : value === "success" ? "good" : "warn";
</script>

<section class="flex flex-col gap-3" aria-labelledby="trace-outcomes-heading">
    <div class="flex flex-wrap items-end justify-between gap-2">
        <div class="flex flex-col gap-1">
            <span
                class="text-xs font-medium tracking-wide text-muted-foreground uppercase"
            >
                After the response
            </span>
            <h3 id="trace-outcomes-heading" class="text-sm font-medium">
                Later outcomes
                <span class="text-muted-foreground">
                    · {summary.items.length}
                </span>
            </h3>
        </div>
        {#if summary.canAdd}
            <Button
                variant="outline"
                size="sm"
                onclick={() =>
                    recordTraceOutcome(studio, record, undefined, reopen)}
            >
                Add outcome
            </Button>
        {/if}
    </div>
    <p class="text-sm text-muted-foreground">
        Reported results from systems, people or models. Check the evidence
        before deciding what to train on.
    </p>
    {#if summary.changed}
        <Alert.Root role="status">
            <TriangleAlertIcon />
            <Alert.Description>
                New evidence arrived after approval. The approved answer and its
                exports are unchanged. Review the results below; withdraw this
                trace if the answer should no longer be used.
            </Alert.Description>
        </Alert.Root>
    {/if}
    {#if summary.items.length}
        <ul class="flex flex-col gap-2">
            {#each summary.items as item (item.id)}
                {@const old = summary.replaced.has(item.id)}
                <li
                    class={cn(
                        "flex flex-col gap-1 rounded-md border p-3",
                        old && "opacity-70",
                    )}
                    data-replaced={old || undefined}
                >
                    <div class="flex flex-wrap items-center gap-2">
                        <strong class="text-sm">{item.body.signal}</strong>
                        <StatusBadge
                            status={item.body.value}
                            tone={tone(item.body.value)}
                        />
                        {#if old}
                            <StatusBadge status="Replaced" tone="" />
                        {/if}
                    </div>
                    <p class="text-xs text-muted-foreground">
                        {outcomeBasis[item.body.basis] ?? item.body.basis} · Observed
                        {timestamp(item.body.observed_at)}
                    </p>
                    {#if item.body.note}
                        <p class="text-sm whitespace-pre-wrap">
                            {item.body.note}
                        </p>
                    {/if}
                    <p class="text-sm">
                        <span class="text-muted-foreground">Evidence</span>
                        {item.body.evidence_ref}
                    </p>
                    {#if item.redactions}
                        <Alert.Root variant="destructive">
                            <TriangleAlertIcon />
                            <Alert.Description>
                                {item.redactions} common-secret matches removed from
                                this note. Check the source before using this evidence.
                            </Alert.Description>
                        </Alert.Root>
                    {/if}
                    <Collapsible.Root>
                        <Collapsible.Trigger
                            class={cn(
                                buttonVariants({
                                    variant: "ghost",
                                    size: "sm",
                                }),
                                "-ml-2.5",
                            )}
                        >
                            Record details
                        </Collapsible.Trigger>
                        <Collapsible.Content>
                            <KeyValues
                                entries={[
                                    ["Received", timestamp(item.created_at)],
                                    ["Submitted by", item.actor],
                                    ["Outcome ID", item.id],
                                    [
                                        "Replaces",
                                        item.supersedes || "No earlier outcome",
                                    ],
                                ]}
                            />
                        </Collapsible.Content>
                    </Collapsible.Root>
                    {#if summary.available && !old}
                        <div>
                            <Button
                                variant="link"
                                size="sm"
                                class="h-auto px-0"
                                onclick={() =>
                                    recordTraceOutcome(
                                        studio,
                                        record,
                                        item.id,
                                        reopen,
                                    )}
                            >
                                Correct outcome
                            </Button>
                        </div>
                    {/if}
                </li>
            {/each}
        </ul>
    {:else}
        <p class="rounded-md bg-muted p-3 text-sm">
            {!summary.available
                ? "Outcome content was removed with this trace."
                : summary.permitted
                  ? "No later results yet. Add a result here or send it from your application using this request’s trace ID."
                  : "This trace was captured without permission for later outcomes. Enable Later outcomes for new captures in Add application."}
        </p>
    {/if}
    {#if summary.full}
        <p class="text-sm text-muted-foreground">
            This trace has reached its 16-outcome history limit.
        </p>
    {/if}
    <p class="text-xs text-muted-foreground">
        Outcomes share this trace’s expiry. Corrections keep earlier records.
        Notes do not become training answers automatically.
    </p>
</section>
