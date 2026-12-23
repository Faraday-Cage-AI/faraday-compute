<script lang="ts">
    import PromptComparisons from "#lib/features/reviews/prompt-comparison-list.svelte";
    import { startModelComparison } from "#lib/features/environments/comparisons/actions.ts";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import FilterInput from "#lib/components/studio/filter-input.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import * as Tabs from "#lib/components/ui/tabs/index.js";
    import {
        buildCapability,
        newCorrection,
    } from "#lib/features/reviews/forms.ts";
    import {
        capabilityFilterText,
        correctionFilterText,
    } from "#lib/features/reviews/logic.ts";
    import {
        openCapability,
        openCorrection,
    } from "#lib/features/reviews/open.ts";
    import { date, filtered, short, timestamp } from "#lib/format/index.ts";
    import {
        openReplyReview,
        reviewModels,
    } from "#lib/features/environments/comparisons/reply-review.ts";
    import type { ComparisonReport } from "#lib/features/environments/comparisons/types.ts";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const readingReplies = $derived(studio.reviewTab === "replies");
    const viewer = $derived(studio.workspace?.workspace_role === "viewer");
    const reports = $derived(
        filtered(
            (studio.environmentReports as ComparisonReport[]).filter(
                (r) => reviewModels(r).length >= 2,
            ),
            (r) =>
                [
                    r.id,
                    r.plan?.environment_id,
                    ...reviewModels(r).map((name) => modelLabel(name)),
                ].join(" "),
            studio.filter,
        ),
    );

    const corrections = $derived(
        filtered(studio.corrections, correctionFilterText, studio.filter),
    );
    const capabilities = $derived(
        filtered(studio.capabilities, capabilityFilterText, studio.filter),
    );
</script>

{#snippet actions()}
    {#if readingReplies}
        {#if !viewer}<Button
                variant="outline"
                onclick={() => startModelComparison(studio)}
            >
                <PlusIcon data-icon="inline-start" />Benchmark dataset
            </Button>{/if}
    {:else}
        <Button variant="outline" onclick={() => buildCapability(studio)}>
            Build lesson set
        </Button>
        <Button onclick={() => newCorrection(studio)}>
            <PlusIcon data-icon="inline-start" />
            Record correction
        </Button>
    {/if}
{/snippet}

<div class="flex flex-col gap-4">
    <PageHeading
        title="Reviews"
        description={readingReplies
            ? "Choose the better reply without seeing which model wrote it."
            : "Review corrections and manage versioned lesson sets."}
        {actions}
    />
    <Tabs.Root bind:value={studio.reviewTab} class="gap-3">
        <div
            class="flex flex-wrap items-center justify-between gap-3 border-b max-sm:pb-2"
        >
            <Tabs.List variant="line" aria-label="Review view">
                <Tabs.Trigger value="corrections">
                    Corrections
                    <Badge variant="secondary" class="max-[380px]:sr-only">
                        {studio.corrections.length}
                    </Badge>
                </Tabs.Trigger>
                <Tabs.Trigger value="capabilities">
                    Lesson sets
                    <Badge variant="secondary" class="max-[380px]:sr-only">
                        {studio.capabilities.length}
                    </Badge>
                </Tabs.Trigger>
                <Tabs.Trigger value="replies">Replies</Tabs.Trigger>
            </Tabs.List>
            <div class="w-full sm:w-72">
                <FilterInput
                    placeholder={readingReplies
                        ? "Filter by model, set or run ID"
                        : "Filter by name, workflow or ID"}
                />
            </div>
        </div>
        <Tabs.Content value="replies" class="space-y-4">
            {#if viewer}
                <EmptyState
                    title="Operator access required"
                    description="Ask a workspace administrator for review access."
                />
            {:else}
                {#key studio.workspaceId + ":" + studio.epoch}
                    <PromptComparisons />
                {/key}
                <Card.Root size="sm">
                    <Card.Content>
                        <h3 class="text-sm font-medium">
                            Development benchmarks
                        </h3>
                        {#if reports.length}
                            <ul class="divide-y">
                                {#each reports as report (report.id)}
                                    <li
                                        class="flex flex-wrap items-center justify-between gap-3 py-3"
                                    >
                                        <div
                                            class="flex min-w-0 flex-1 basis-48 flex-col items-start gap-1"
                                        >
                                            <p
                                                class="font-medium [overflow-wrap:anywhere]"
                                            >
                                                {reviewModels(report)
                                                    .map((name) =>
                                                        modelLabel(name),
                                                    )
                                                    .join(" · ")}
                                            </p>
                                            <p
                                                class="text-xs text-muted-foreground"
                                            >
                                                {timestamp(report.created_at)} · Run
                                                {short(report.id)} · {report
                                                    .plan?.evidence_kind ??
                                                    "Development"}
                                            </p>
                                        </div>
                                        <Button
                                            size="sm"
                                            variant="outline"
                                            onclick={() =>
                                                openReplyReview(studio, report)}
                                        >
                                            Review replies
                                        </Button>
                                    </li>
                                {/each}
                            </ul>
                        {:else}
                            <p class="mt-1 text-xs text-muted-foreground">
                                {studio.filter
                                    ? "No matching development benchmarks."
                                    : "Benchmark a dataset with output capture enabled to review saved replies here."}
                            </p>
                        {/if}
                    </Card.Content>
                </Card.Root>
            {/if}
        </Tabs.Content>
        <Tabs.Content value="corrections">
            <Card.Root size="sm">
                <Card.Content>
                    {#if corrections.length}
                        <Table.Root data-stacked>
                            <Table.Header>
                                <Table.Row>
                                    <Table.Head>Correction</Table.Head>
                                    <Table.Head>Submitted by</Table.Head>
                                    <Table.Head>State</Table.Head>
                                    <Table.Head>Created</Table.Head>
                                    <Table.Head>
                                        <span class="sr-only">Actions</span>
                                    </Table.Head>
                                </Table.Row>
                            </Table.Header>
                            <Table.Body>
                                {#each corrections as correction, index (correction.id ?? index)}
                                    {@const key =
                                        correction.content?.lesson_key ?? ""}
                                    <Table.Row>
                                        <Table.Cell data-wide>
                                            <div
                                                class="flex flex-col items-start"
                                            >
                                                <Button
                                                    variant="link"
                                                    class="h-auto p-0"
                                                    onclick={() =>
                                                        openCorrection(
                                                            studio,
                                                            correction,
                                                        )}
                                                >
                                                    {key}
                                                </Button>
                                                <small
                                                    class="text-xs text-muted-foreground"
                                                >
                                                    {correction.content
                                                        ?.workflow ?? ""} · {short(
                                                        correction.id,
                                                    )}
                                                </small>
                                            </div>
                                        </Table.Cell>
                                        <Table.Cell data-label="Submitted by">
                                            {correction.content?.submitted_by ??
                                                ""}
                                        </Table.Cell>
                                        <Table.Cell data-label="State">
                                            <StatusBadge
                                                status={correction.status}
                                            />
                                        </Table.Cell>
                                        <Table.Cell data-label="Created">
                                            {date(correction.created_at)}
                                        </Table.Cell>
                                        <Table.Cell class="text-right">
                                            {@const label =
                                                correction.status === "pending"
                                                    ? "Review"
                                                    : "Open"}
                                            <Button
                                                variant="ghost"
                                                size="sm"
                                                aria-label="{label} {key}"
                                                onclick={() =>
                                                    openCorrection(
                                                        studio,
                                                        correction,
                                                    )}
                                            >
                                                {label}
                                            </Button>
                                        </Table.Cell>
                                    </Table.Row>
                                {/each}
                            </Table.Body>
                        </Table.Root>
                    {:else}
                        <EmptyState
                            title={studio.filter
                                ? "No matching corrections"
                                : "No corrections yet"}
                            description="Record an incorrect answer, the corrected answer and when the correction applies."
                        />
                    {/if}
                </Card.Content>
            </Card.Root>
        </Tabs.Content>
        <Tabs.Content value="capabilities">
            <Card.Root size="sm">
                <Card.Content>
                    {#if capabilities.length}
                        <Table.Root data-stacked>
                            <Table.Header>
                                <Table.Row>
                                    <Table.Head>Lesson set</Table.Head>
                                    <Table.Head>Version</Table.Head>
                                    <Table.Head>Lessons</Table.Head>
                                    <Table.Head>State</Table.Head>
                                    <Table.Head>
                                        <span class="sr-only">Actions</span>
                                    </Table.Head>
                                </Table.Row>
                            </Table.Header>
                            <Table.Body>
                                {#each capabilities as capability, index (capability.id ?? index)}
                                    {@const name =
                                        capability.content?.name ?? ""}
                                    <Table.Row>
                                        <Table.Cell data-wide>
                                            <div
                                                class="flex flex-col items-start"
                                            >
                                                <Button
                                                    variant="link"
                                                    class="h-auto p-0"
                                                    onclick={() =>
                                                        openCapability(
                                                            studio,
                                                            capability,
                                                        )}
                                                >
                                                    {name}
                                                </Button>
                                                <small
                                                    class="text-xs text-muted-foreground"
                                                >
                                                    {capability.content
                                                        ?.workflow ?? ""}
                                                </small>
                                            </div>
                                        </Table.Cell>
                                        <Table.Cell data-label="Version">
                                            v{capability.content?.version ?? ""}
                                        </Table.Cell>
                                        <Table.Cell data-label="Lessons">
                                            {capability.content?.lessons
                                                ?.length ?? 0}
                                        </Table.Cell>
                                        <Table.Cell data-label="State">
                                            <StatusBadge
                                                status={capability.status}
                                            />
                                        </Table.Cell>
                                        <Table.Cell class="text-right">
                                            <Button
                                                variant="ghost"
                                                size="sm"
                                                aria-label="Open {name}"
                                                onclick={() =>
                                                    openCapability(
                                                        studio,
                                                        capability,
                                                    )}
                                            >
                                                Open
                                            </Button>
                                        </Table.Cell>
                                    </Table.Row>
                                {/each}
                            </Table.Body>
                        </Table.Root>
                    {:else}
                        <EmptyState
                            title={studio.filter
                                ? "No matching lesson sets"
                                : "No lesson sets yet"}
                            description="Build a version from approved corrections."
                        />
                    {/if}
                </Card.Content>
            </Card.Root>
        </Tabs.Content>
    </Tabs.Root>
    <p class="text-xs text-muted-foreground">
        {#if readingReplies}
            From the latest 100 runs. Each signed-in account votes once per
            pair. A shared operator token counts as one reviewer.
        {:else}
            Showing up to 200 corrections and 200 lesson sets. Reviewer
            identities are operator declarations.
        {/if}
    </p>
</div>
