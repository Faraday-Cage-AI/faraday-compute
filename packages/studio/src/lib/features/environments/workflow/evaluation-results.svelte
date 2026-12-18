<!--
    @component
    A comparison report's results against its frozen evaluation rules. Rendered inside the
    report. Shows nothing for a report without rules, and says so when the saved rules
    could not be verified.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import DraftDisclosure from "#lib/features/training/draft-disclosure.svelte";
    import { labelStatus } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { EnvironmentReport } from "../types.ts";
    import { downloadWorkflowRules } from "./actions.ts";
    import {
        criterionLabel,
        criterionValue,
        evaluationRowState,
        reportEvaluation,
    } from "./results.ts";

    let { report }: { report: EnvironmentReport } = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const result = $derived(reportEvaluation(report));
</script>

{#if result}
    <section class="flex flex-col gap-2">
        {#if result.state !== "assessed"}
            <h3 class="text-sm font-medium">Final-test criteria</h3>
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Description>
                    The saved criteria could not be verified. Assessment is
                    unavailable.
                </Alert.Description>
            </Alert.Root>
        {:else}
            {@const policyId = result.policy?.id ?? ""}
            <div class="flex items-center justify-between gap-2">
                <h3 class="text-sm font-medium">Final-test criteria</h3>
                <ActionButton
                    variant="ghost"
                    size="sm"
                    disabled={!policyId}
                    action={() => downloadWorkflowRules(studio, policyId)}
                >
                    Download criteria
                </ActionButton>
            </div>
            <p class="text-xs text-muted-foreground">
                {result.name} · Recorded tasks · {result.evidence_kind}{result.exploratory
                    ? " · Exploratory"
                    : ""}
            </p>
            {#each result.rows ?? [] as row, index (index)}
                <DraftDisclosure
                    title="{modelLabel(row.endpoint)} · {evaluationRowState(
                        row.state,
                    )}"
                >
                    <Table.Root>
                        <Table.Header>
                            <Table.Row>
                                <Table.Head>Criterion</Table.Head>
                                <Table.Head>Measured</Table.Head>
                                <Table.Head>Threshold</Table.Head>
                                <Table.Head>Result</Table.Head>
                            </Table.Row>
                        </Table.Header>
                        <Table.Body>
                            {#each row.checks as check, checkIndex (checkIndex)}
                                <Table.Row>
                                    <Table.Cell class="whitespace-normal">
                                        {criterionLabel(check.key)}
                                    </Table.Cell>
                                    <Table.Cell>
                                        {criterionValue(
                                            check.key,
                                            check.actual,
                                        )}
                                    </Table.Cell>
                                    <Table.Cell>
                                        {criterionValue(check.key, check.limit)}
                                    </Table.Cell>
                                    <Table.Cell>
                                        {labelStatus(check.state)}
                                    </Table.Cell>
                                </Table.Row>
                            {/each}
                        </Table.Body>
                    </Table.Root>
                </DraftDisclosure>
            {/each}
            <DraftDisclosure title="Scope and independence review">
                <div class="flex flex-col gap-2 text-sm">
                    <p>{result.independence_ref}</p>
                    <p>
                        Independence is declared by the reviewer. Faraday
                        records test use on this instance. Imported copies and
                        external access are not tracked. Group confidence uses a
                        95% Wilson lower bound; every measured trial in a group
                        must pass. Cost estimates use the frozen assumptions at
                        expected monthly volume and current reviewed charges.
                        Recorded rollout timing excludes live tool work.
                    </p>
                    <p>
                        These criteria do not deploy or select a model.
                        Production is unchanged.
                    </p>
                </div>
            </DraftDisclosure>
        {/if}
    </section>
{/if}
