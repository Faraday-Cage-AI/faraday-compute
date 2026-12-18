<!--
    @component
    "Compare with baseline": a finished run's saved trials paired against one baseline
    model, with uncertainty ranges and the method's limits. Changing the baseline reads
    the saved results again; nothing is sent to a model. Results that arrive after the
    view closed, another view opened or the connection changed are dropped.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { onMount, untrack } from "svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Label } from "#lib/components/ui/label/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { openEnvironmentReport, openWorkflowCosts } from "../open.ts";
    import {
        loadPaired,
        pairedCostNote,
        pairedMetricRow,
        pairedUnavailable,
    } from "./paired.ts";
    import type { PairedComparison } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const runId = untrack(() => detail.params?.id ?? "");
    const key = untrack(() => detail.key);
    const epoch = untrack(() => studio.epoch);

    let data = $state.raw<PairedComparison | null>(null);
    let failure = $state("");
    let loading = $state(true);
    let baseline = $state(untrack(() => detail.params?.baseline ?? ""));
    let loads = 0;

    const current = (ticket: number) =>
        ticket === loads &&
        epoch === studio.epoch &&
        studio.connected &&
        studio.detail?.key === key;

    async function load(choice: string) {
        const ticket = ++loads;
        loading = true;
        failure = "";
        try {
            const result = await loadPaired(studio, runId, choice);
            if (!current(ticket)) return;
            data = result;
            baseline = result.baseline ?? choice;
        } catch (error) {
            if (!current(ticket)) return;
            data = null;
            failure = error instanceof Error ? error.message : String(error);
        } finally {
            if (current(ticket)) loading = false;
        }
    }

    onMount(() => {
        void load(baseline);
    });

    function submit(event: SubmitEvent) {
        event.preventDefault();
        void load(baseline);
    }

    function download() {
        const shown = data;
        if (shown && current(loads) && !loading)
            studio.saveJson(shown, `paired-comparison-${runId}.json`);
    }
</script>

{#if loading && !data && !failure}
    <p role="status" class="text-sm text-muted-foreground">
        Comparing saved trials…
    </p>
{:else if failure}
    <div class="flex flex-col gap-3 text-sm">
        <Alert.Root variant="destructive">
            <Alert.Title>{failure}</Alert.Title>
        </Alert.Root>
        <div>
            <Button variant="outline" onclick={() => load(baseline)}>
                Try again
            </Button>
        </div>
    </div>
{:else if data}
    {@const d = data}
    <div class="flex flex-col gap-4 text-sm" aria-busy={loading || undefined}>
        <div class="flex flex-wrap gap-2">
            <Button
                variant="link"
                size="sm"
                class="h-auto px-0"
                onclick={() => openEnvironmentReport(studio, runId)}
            >
                Back to report
            </Button>
            <Button
                variant="link"
                size="sm"
                class="h-auto px-0"
                onclick={download}
            >
                Download comparison
            </Button>
        </div>
        <form
            aria-label="Choose baseline"
            class="flex flex-col gap-1"
            onsubmit={submit}
        >
            <Label for="paired-baseline">Baseline</Label>
            <div class="flex flex-wrap gap-2">
                <NativeSelect.Root
                    id="paired-baseline"
                    name="baseline"
                    bind:value={baseline}
                >
                    {#each d.models ?? [] as model (model)}
                        <NativeSelect.Option value={model}>
                            {modelLabel(model)}
                        </NativeSelect.Option>
                    {/each}
                </NativeSelect.Root>
                <Button type="submit" variant="outline" disabled={loading}>
                    Update comparison
                </Button>
            </div>
        </form>

        {#if d.state !== "analysed"}
            <Alert.Root variant="destructive">
                <Alert.Title>{pairedUnavailable(d)}</Alert.Title>
            </Alert.Root>
        {:else}
            {@const cost = pairedCostNote(d)}
            <p class="text-xs text-muted-foreground">
                {d.groups} independent groups · {d.trials_per_model} measured trials
                / model · {d.evidence_kind} · Exploratory
            </p>
            {#if (d.groups ?? 0) < (d.method?.minimum_groups ?? 0)}
                <p class="text-xs text-muted-foreground">
                    Uncertainty needs at least {d.method?.minimum_groups} groups.
                    Repeats do not add groups.
                </p>
            {/if}
            {#each d.rows ?? [] as row, index (index)}
                <section
                    aria-label="{modelLabel(row.candidate)} vs {modelLabel(
                        d.baseline,
                    )}"
                    class="flex flex-col gap-2"
                >
                    <h3 class="font-medium">
                        {modelLabel(row.candidate)} vs {modelLabel(d.baseline)}
                    </h3>
                    <Table.Root data-stacked>
                        <Table.Header>
                            <Table.Row>
                                <Table.Head>Measure</Table.Head>
                                <Table.Head>Change</Table.Head>
                                <Table.Head>Uncertainty range</Table.Head>
                            </Table.Row>
                        </Table.Header>
                        <Table.Body>
                            {#each row.metrics.map(pairedMetricRow) as metric, m (m)}
                                <Table.Row>
                                    <Table.Cell data-wide>
                                        <strong class="block">
                                            {metric.label}
                                        </strong>
                                        <small
                                            class="text-xs text-muted-foreground"
                                        >
                                            {metric.values}
                                        </small>
                                    </Table.Cell>
                                    <Table.Cell data-label="Change">
                                        {metric.change}
                                    </Table.Cell>
                                    <Table.Cell data-label="Uncertainty range">
                                        {metric.range}
                                        <small
                                            class="block text-xs text-muted-foreground"
                                        >
                                            {metric.note}
                                        </small>
                                    </Table.Cell>
                                </Table.Row>
                            {/each}
                        </Table.Body>
                    </Table.Root>
                </section>
            {/each}
            <p class="text-xs text-muted-foreground">{cost.text}</p>
            {#if cost.review}
                <div>
                    <Button
                        variant="link"
                        size="sm"
                        class="h-auto px-0"
                        onclick={() =>
                            openWorkflowCosts(studio, d.run_id || runId)}
                    >
                        Review cost plan
                    </Button>
                </div>
            {/if}
            <Collapsible.Root>
                <Collapsible.Trigger
                    class={cn(
                        buttonVariants({ variant: "ghost", size: "sm" }),
                        "group/method -ml-2.5",
                    )}
                >
                    <ChevronRightIcon
                        data-icon="inline-start"
                        class="transition-transform group-data-[state=open]/method:rotate-90"
                    />
                    Method and limits
                </Collapsible.Trigger>
                <Collapsible.Content
                    class="flex flex-col gap-2 pt-2 text-muted-foreground"
                >
                    <p>
                        Changes are candidate minus baseline. Positive pass-rate
                        change is higher quality; negative time or cost is
                        lower. pp means percentage points. A range crossing zero
                        is inconclusive.
                    </p>
                    <p>
                        Approximate 95% family intervals use paired group
                        resampling and a Bonferroni adjustment across all model
                        pairs and these three measures. Every task and repeat in
                        a business group moves together. The 20-group minimum is
                        a product floor, not a guarantee of accuracy. Identical
                        or undefined resamples do not produce an interval.
                    </p>
                    <p>
                        Independent, representative groups are assumed. This is
                        exploratory analysis after observing results, not a
                        pre-agreed relative test or release recommendation. It
                        does not adjust for comparisons across runs or changing
                        the sample.
                    </p>
                    <p>
                        Warm-up is excluded. Rollout time excludes live tools
                        and Harbor verification. Cost uses fixed reviewed
                        assumptions at expected volume and measured request
                        charges, including failed trials. Uncertainty covers
                        sampled tasks, not prices, invoices, capacity or future
                        traffic. Source approval and charge corrections are
                        checked when refreshed.
                    </p>
                </Collapsible.Content>
            </Collapsible.Root>
            <p class="text-xs text-muted-foreground">
                Checked {timestamp(d.checked_at)}
            </p>
        {/if}
    </div>
{/if}
