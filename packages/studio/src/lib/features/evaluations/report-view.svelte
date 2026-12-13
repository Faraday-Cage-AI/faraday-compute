<!--
    @component
    A saved paired comparison report: each model's score with and without the lessons,
    its gate, and the complete report with per-case results. A simulated report says it
    measures no real model.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { short, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openAssessReport } from "./assess-form.ts";
    import { minimumScore, originLabel, reportTargets } from "./logic.ts";
    import type { EvaluationReport } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let report = $state<EvaluationReport | null>(null);
    let failure = $state("");

    const targets = $derived(report ? reportTargets(report) : []);

    onMount(() => {
        void load();
    });

    async function load() {
        const generation = studio.viewGeneration;
        const current = () =>
            studio.epoch === epoch &&
            studio.viewGeneration === generation &&
            studio.detail?.key === detail.key;
        try {
            const loaded = await studio.api<EvaluationReport>(
                `/v1/learning/reports/${encodeURIComponent(id)}`,
            );
            if (!current()) return;
            report = loaded;
            failure = "";
            studio.selected = { type: "report", id };
            studio.retitleDetail(
                detail.key,
                `Comparison ${short(id)}`,
                "Evaluation report",
            );
        } catch (error) {
            if (current())
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }
</script>

{#if failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This report could not be loaded.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else if !report}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-5 w-40" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const r = report}
    <div class="flex flex-col gap-4">
        <div class="flex flex-wrap gap-2">
            <StatusBadge status={r.gate_passed ? "passed" : "blocked"} />
            <StatusBadge status={r.evidence_kind} />
            <StatusBadge status={originLabel(r.transport, r.transport)} />
        </div>
        {#if r.transport === "fixture"}
            <Alert.Root>
                <TriangleAlertIcon />
                <Alert.Title>
                    This report uses simulated answers. It does not measure a
                    real model and cannot activate guidance.
                </Alert.Title>
            </Alert.Root>
        {/if}
        <KeyValues
            entries={[
                ["Report ID", id],
                ["Created", timestamp(r.created_at)],
                ["Minimum score", minimumScore(r)],
                ["Activation eligible", r.activation_eligible ? "Yes" : "No"],
            ]}
        />
        <Table.Root data-stacked>
            <Table.Header>
                <Table.Row>
                    <Table.Head>Model</Table.Head>
                    <Table.Head>Baseline</Table.Head>
                    <Table.Head>With lessons</Table.Head>
                    <Table.Head>Change</Table.Head>
                    <Table.Head>Gate</Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each targets as target (target.name)}
                    <Table.Row>
                        <Table.Cell data-wide>
                            <div class="flex flex-col">
                                <span>{target.name}</span>
                                <small class="text-xs text-muted-foreground">
                                    {target.model}
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell data-label="Baseline">
                            {target.baseline}
                        </Table.Cell>
                        <Table.Cell data-label="With lessons">
                            {target.withLessons}
                        </Table.Cell>
                        <Table.Cell data-label="Change">
                            {target.change}
                        </Table.Cell>
                        <Table.Cell data-label="Gate">
                            <StatusBadge
                                status={target.passed ? "passed" : "blocked"}
                            />
                        </Table.Cell>
                    </Table.Row>
                {/each}
            </Table.Body>
        </Table.Root>
        {#each targets as target (target.name)}
            <section class="flex flex-col gap-1">
                <h3 class="text-sm font-medium">{target.name}</h3>
                <p class="text-sm text-muted-foreground">{target.reasons}</p>
                <p class="text-xs text-muted-foreground">{target.summary}</p>
            </section>
        {/each}
        {#if r.coverage?.gate_reasons?.length}
            <p class="text-xs text-muted-foreground">
                {r.coverage.gate_reasons.join(", ")}
            </p>
        {/if}
        <div class="flex flex-wrap gap-2">
            <ActionButton action={() => openAssessReport(studio, r)}>
                Compare quality & cost
            </ActionButton>
            <Button
                variant="outline"
                onclick={() => studio.saveJson(r, `${id}.json`)}
            >
                Download report
            </Button>
        </div>
        <RawDetails value={r} title="Complete report and per-case results" />
    </div>
{/if}
