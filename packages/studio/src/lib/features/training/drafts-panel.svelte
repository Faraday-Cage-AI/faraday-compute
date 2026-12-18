<!--
    @component
    The drafts table of Training's Drafts tab: saved learning drafts matching
    `studio.filter`, with their method, model and next step. Each row opens its draft.
-->
<script lang="ts">
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { date, filtered } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        draftFilterText,
        draftMethodName,
        draftNextStep,
        type DraftRecord,
    } from "./drafts.ts";
    import { openLearningDraft, openNewLearningDraft } from "./open.ts";

    const studio = useStudio();

    const drafts = $derived(
        filtered(
            studio.trainingDrafts.items as unknown as DraftRecord[],
            draftFilterText,
            studio.filter,
        ),
    );

    const open = (d: DraftRecord) =>
        openLearningDraft(studio, { id: d.id, name: d.spec.name });
</script>

<div class="flex flex-col gap-3">
    {#if studio.trainingDrafts.errors.length}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>
                Some learning drafts failed integrity checks. Ask the operator
                to inspect the store.
            </Alert.Title>
        </Alert.Root>
    {/if}
    {#if studio.trainingDrafts.truncated}
        <p class="text-sm text-muted-foreground">
            Showing the latest 200 drafts. Open older drafts by ID with the CLI.
        </p>
    {/if}
    {#if drafts.length}
        <Table.Root data-stacked>
            <Table.Header>
                <Table.Row>
                    <Table.Head>Learning draft</Table.Head>
                    <Table.Head>Method & model</Table.Head>
                    <Table.Head>Next step</Table.Head>
                    <Table.Head>
                        <span class="sr-only">Actions</span>
                    </Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each drafts as d (d.id)}
                    <Table.Row>
                        <Table.Cell data-wide>
                            <div class="flex flex-col items-start">
                                <Button
                                    variant="link"
                                    class="h-auto px-0 whitespace-normal"
                                    onclick={() => open(d)}
                                >
                                    {d.spec.name}
                                </Button>
                                <small class="text-xs text-muted-foreground">
                                    Revision {d.revision} · saved {date(
                                        d.updated_at,
                                    )}
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell data-label="Method & model">
                            <div class="flex flex-col">
                                <span>{draftMethodName(d.spec.method)}</span>
                                <small
                                    class="text-xs break-all text-muted-foreground"
                                >
                                    {d.spec.model_choice ||
                                        "Model can be chosen later"}
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell
                            data-label="Next step"
                            class="whitespace-normal"
                        >
                            {draftNextStep(d, studio.managed.catalog)}
                        </Table.Cell>
                        <Table.Cell data-wide class="text-right">
                            <Button
                                variant="ghost"
                                size="sm"
                                aria-label="Resume {d.spec.name}"
                                onclick={() => open(d)}
                            >
                                Resume
                            </Button>
                        </Table.Cell>
                    </Table.Row>
                {/each}
            </Table.Body>
        </Table.Root>
    {:else}
        <EmptyState
            title={studio.filter
                ? "No matching drafts"
                : "No learning drafts yet"}
            description={studio.filter
                ? "Try another name, method or model."
                : "Save learning choices now and add compute later."}
        >
            {#snippet action()}
                <Button
                    variant="outline"
                    onclick={() => openNewLearningDraft(studio)}
                >
                    New learning draft
                </Button>
            {/snippet}
        </EmptyState>
    {/if}
</div>
