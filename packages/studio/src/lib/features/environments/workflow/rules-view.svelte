<!--
    @component
    An environment's frozen final-test rules: each saved rule set with its models and
    whether a run used it, and "Prepare final test" while the test partition is unused.
    Opening a rule set shows the report of the run that used it, or a new comparison
    preview that applies it.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { date } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { compareEnvironment, openEnvironment } from "../open.ts";
    import {
        loadWorkflowRules,
        reviewWorkflowRule,
        workflowRuleState,
    } from "./rules.ts";
    import type { EvaluationPolicies } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let data = $state<EvaluationPolicies | null>(null);
    let failure = $state("");
    let reads = 0;
    let disposed = false;

    const open = () =>
        !disposed &&
        studio.connected &&
        studio.epoch === epoch &&
        studio.detail?.key === detail.key;

    /** `open`, and no other view or form opened since `generation`. */
    const unchanged = (generation: number) => () =>
        open() && studio.viewGeneration === generation;

    async function load() {
        const read = ++reads;
        const current = unchanged(studio.viewGeneration);
        failure = "";
        data = null;
        try {
            const result = await loadWorkflowRules(studio, id);
            if (read === reads && current()) data = result;
        } catch (error) {
            if (read === reads && current())
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }

    function review(policyId: string) {
        return reviewWorkflowRule(
            studio,
            policyId,
            unchanged(studio.viewGeneration),
        );
    }

    onMount(() => {
        void load();
        return () => {
            disposed = true;
            reads++;
        };
    });
</script>

{#if failure}
    <div class="flex flex-col items-start gap-3">
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Description>{failure}</Alert.Description>
        </Alert.Root>
        <ActionButton variant="outline" action={load}>Try again</ActionButton>
    </div>
{:else if !data}
    <div class="flex flex-col gap-2" aria-busy="true">
        <p class="text-sm text-muted-foreground" role="status">
            Loading rules…
        </p>
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const rules = data}
    <div class="flex flex-col gap-4">
        <div class="flex flex-wrap gap-2">
            <Button
                variant="ghost"
                size="sm"
                onclick={() => openEnvironment(studio, { id })}
            >
                Back to workflow
            </Button>
            {#if !rules.test_used}
                <ActionButton
                    variant="outline"
                    size="sm"
                    action={() =>
                        compareEnvironment(studio, id, { split: "test" })}
                >
                    Prepare final test
                </ActionButton>
            {/if}
        </div>
        <p class="text-sm text-muted-foreground">
            {rules.test_used
                ? "This test partition has already been used. Open its saved report."
                : "Freeze the model choices, test tasks and thresholds before the final comparison."}
        </p>
        {#if rules.policies.length}
            <Table.Root data-stacked>
                <Table.Header>
                    <Table.Row>
                        <Table.Head>Rules</Table.Head>
                        <Table.Head>Models</Table.Head>
                        <Table.Head>State</Table.Head>
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {#each rules.policies as rule (rule.id)}
                        <Table.Row>
                            <Table.Cell data-wide>
                                <div class="flex flex-col items-start">
                                    <ActionButton
                                        variant="link"
                                        class="h-auto p-0"
                                        action={() => review(rule.id)}
                                    >
                                        {rule.name}
                                    </ActionButton>
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {date(rule.created_at)}
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell
                                data-label="Models"
                                class="whitespace-normal"
                            >
                                {rule.comparison.models.join(" · ")}
                            </Table.Cell>
                            <Table.Cell data-label="State">
                                {workflowRuleState(rule, rules.test_used)}
                            </Table.Cell>
                        </Table.Row>
                    {/each}
                </Table.Body>
            </Table.Root>
        {:else}
            <p class="text-sm text-muted-foreground">No rules saved yet.</p>
        {/if}
        {#if rules.truncated}
            <p class="text-xs text-muted-foreground">
                Showing the 50 most recent rule sets.
            </p>
        {/if}
    </div>
{/if}
