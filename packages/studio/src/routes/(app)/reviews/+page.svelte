<script lang="ts">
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
    import { date, filtered, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();

    const corrections = $derived(
        filtered(studio.corrections, correctionFilterText, studio.filter),
    );
    const capabilities = $derived(
        filtered(studio.capabilities, capabilityFilterText, studio.filter),
    );
</script>

{#snippet actions()}
    <Button variant="outline" onclick={() => buildCapability(studio)}>
        Build lesson set
    </Button>
    <Button onclick={() => newCorrection(studio)}>
        <PlusIcon data-icon="inline-start" />
        Record correction
    </Button>
{/snippet}

<div class="flex flex-col gap-4">
    <PageHeading
        title="Reviews"
        description="Review corrections and manage versioned lesson sets."
        {actions}
    />
    <Tabs.Root bind:value={studio.reviewTab} class="gap-3">
        <div
            class="flex flex-wrap items-center justify-between gap-3 border-b max-sm:pb-2"
        >
            <Tabs.List variant="line" aria-label="Review view">
                <Tabs.Trigger value="corrections">
                    Corrections
                    <Badge variant="secondary">
                        {studio.corrections.length}
                    </Badge>
                </Tabs.Trigger>
                <Tabs.Trigger value="capabilities">
                    Lesson sets
                    <Badge variant="secondary">
                        {studio.capabilities.length}
                    </Badge>
                </Tabs.Trigger>
            </Tabs.List>
            <div class="w-full sm:w-72">
                <FilterInput placeholder="Filter by name, workflow or ID" />
            </div>
        </div>
        <Tabs.Content value="corrections">
            <Card.Root size="sm">
                <Card.Content>
                    {#if corrections.length}
                        <Table.Root>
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
                                        <Table.Cell>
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
                                        <Table.Cell>
                                            {correction.content?.submitted_by ??
                                                ""}
                                        </Table.Cell>
                                        <Table.Cell>
                                            <StatusBadge
                                                status={correction.status}
                                            />
                                        </Table.Cell>
                                        <Table.Cell>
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
                        >
                            {#snippet action()}
                                <Button
                                    variant="outline"
                                    onclick={() => newCorrection(studio)}
                                >
                                    Record correction
                                </Button>
                            {/snippet}
                        </EmptyState>
                    {/if}
                </Card.Content>
            </Card.Root>
        </Tabs.Content>
        <Tabs.Content value="capabilities">
            <Card.Root size="sm">
                <Card.Content>
                    {#if capabilities.length}
                        <Table.Root>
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
                                        <Table.Cell>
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
                                        <Table.Cell>
                                            v{capability.content?.version ?? ""}
                                        </Table.Cell>
                                        <Table.Cell>
                                            {capability.content?.lessons
                                                ?.length ?? 0}
                                        </Table.Cell>
                                        <Table.Cell>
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
                        >
                            {#snippet action()}
                                <Button
                                    variant="outline"
                                    onclick={() => buildCapability(studio)}
                                >
                                    Build lesson set
                                </Button>
                            {/snippet}
                        </EmptyState>
                    {/if}
                </Card.Content>
            </Card.Root>
        </Tabs.Content>
    </Tabs.Root>
    <p class="text-xs text-muted-foreground">
        Showing up to 200 corrections and 200 lesson sets. Reviewer identities
        are operator declarations.
    </p>
</div>
