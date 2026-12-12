<!--
    @component
    How to stage a training plan's inputs on a private host: download the training
    partition, copy it and the model into the mounted volumes, and verify them.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import InfoIcon from "@lucide/svelte/icons/info";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import CodeCard from "#lib/components/studio/code-card.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { labelStatus } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { openPlan } from "./open.ts";
    import { trainingInputCommands } from "./training-inputs.ts";
    import type { Plan, TrainingInputs } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;

    let plan = $state<Plan | null>(null);
    let inputs = $state<TrainingInputs | null>(null);
    let failure = $state("");

    const id = $derived(detail.params?.id ?? "");
    const path = $derived(`/v1/plans/${encodeURIComponent(id)}`);
    const commands = $derived(inputs ? trainingInputCommands(inputs) : null);

    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    onMount(() => {
        Promise.all([
            studio.api<Plan>(path),
            studio.api<TrainingInputs>(`${path}/training-inputs`),
        ]).then(
            ([record, description]) => {
                if (!current()) return;
                plan = record;
                inputs = description;
                studio.retitleDetail(
                    detail.key,
                    "Prepare training inputs",
                    record.spec.name,
                );
            },
            (error: unknown) => {
                if (current())
                    failure =
                        error instanceof Error ? error.message : String(error);
            },
        );
    });

    async function download() {
        const blob = await studio.api<Blob>(
            `${path}/training-inputs/download`,
            { blob: true },
        );
        if (current()) studio.saveBlob(blob, `${id}-inputs.zip`);
    }
</script>

{#if failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>Training inputs could not be loaded.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else if !inputs || !commands}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-5 w-24" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    <div class="flex flex-col gap-4">
        <div class="flex flex-wrap items-center gap-2">
            <Badge variant="secondary">local staging</Badge>
            <Button
                variant="link"
                size="sm"
                onclick={() => openPlan(studio, plan ?? { id })}
            >
                Back to job plan
            </Button>
        </div>
        <p class="text-sm text-muted-foreground">
            Use mounted volumes on your private staging host. Faraday copies the
            selected model and training partition into the paths this job
            expects.
        </p>
        <ol class="grid gap-3 sm:grid-cols-3">
            <li>
                <Card.Root size="sm" class="h-full">
                    <Card.Header>
                        <p class="text-xs font-medium text-muted-foreground">
                            01 · Download
                        </p>
                        <Card.Title><h3>Training data only</h3></Card.Title>
                        <Card.Description>
                            {inputs.source.counts.train.toLocaleString()} examples
                            · {inputs.source.evidence_kind}
                        </Card.Description>
                    </Card.Header>
                    <Card.Content class="text-xs text-muted-foreground">
                        Development and test examples stay out of this package.
                    </Card.Content>
                </Card.Root>
            </li>
            <li>
                <Card.Root size="sm" class="h-full">
                    <Card.Header>
                        <p class="text-xs font-medium text-muted-foreground">
                            02 · Copy
                        </p>
                        <Card.Title>
                            <h3>
                                {inputs.model_sha256
                                    ? "Model hash pinned"
                                    : "Pin your model first"}
                            </h3>
                        </Card.Title>
                        <Card.Description>
                            {inputs.model_sha256
                                ? "Every file must match the snapshot in this plan."
                                : "Inspect the model locally, then add its hash to a new job plan."}
                        </Card.Description>
                    </Card.Header>
                    <Card.Content class="text-xs text-muted-foreground">
                        Existing matching files are reused. Different files are
                        never overwritten.
                    </Card.Content>
                </Card.Root>
            </li>
            <li>
                <Card.Root size="sm" class="h-full">
                    <Card.Header>
                        <p class="text-xs font-medium text-muted-foreground">
                            03 · Verify
                        </p>
                        <Card.Title><h3>Check mounted inputs</h3></Card.Title>
                        <Card.Description>
                            Recheck the files before submitting.
                        </Card.Description>
                    </Card.Header>
                    <Card.Content class="text-xs text-muted-foreground">
                        Local verification does not establish cluster readiness.
                    </Card.Content>
                </Card.Root>
            </li>
        </ol>
        <div>
            <ActionButton action={download}>
                Download training inputs
            </ActionButton>
        </div>
        {#if !inputs.model_sha256}
            <Alert.Root role="note">
                <InfoIcon />
                <Alert.Title>
                    This plan does not pin a model snapshot.
                </Alert.Title>
                <Alert.Description>
                    Run <code class="font-mono">
                        faraday train inspect-model /approved/model
                    </code>. Add the returned hash as
                    <code class="font-mono">base_model_sha256</code> in a new
                    job plan for runtime verification. For local staging with
                    this plan, replace
                    <code class="font-mono">MODEL_SHA256</code> below.
                </Alert.Description>
            </Alert.Root>
        {/if}
        <section class="flex flex-col gap-2">
            <h3 class="text-sm font-medium">Mount these volumes</h3>
            <Table.Root>
                <Table.Header>
                    <Table.Row>
                        <Table.Head>Input</Table.Head>
                        <Table.Head>Volume</Table.Head>
                        <Table.Head>Path inside the job</Table.Head>
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {#each inputs.volumes as volume (volume.role)}
                        <Table.Row>
                            <Table.Cell>{labelStatus(volume.role)}</Table.Cell>
                            <Table.Cell>
                                <code class="font-mono text-xs">
                                    {volume.pvc}
                                </code>
                            </Table.Cell>
                            <Table.Cell>
                                <code class="font-mono text-xs">
                                    {volume.path}
                                </code>
                            </Table.Cell>
                        </Table.Row>
                    {/each}
                </Table.Body>
            </Table.Root>
            <p class="text-xs text-muted-foreground">
                Replace /mnt/model and /mnt/data with the volume roots on your
                staging host{commands.reward
                    ? ", and /mnt/reward with the reward volume"
                    : ""}. Run as the workload user or grant UID/GID 10000 read
                access. Keep the separate output volume writable.
            </p>
        </section>
        <CodeCard title="Copy and verify" code={commands.stage} />
        <Collapsible.Root>
            <Collapsible.Trigger
                class={cn(
                    buttonVariants({ variant: "ghost", size: "sm" }),
                    "group/verify -ml-2.5",
                )}
            >
                <ChevronRightIcon
                    data-icon="inline-start"
                    class="transition-transform group-data-[state=open]/verify:rotate-90"
                />
                Recheck without copying
            </Collapsible.Trigger>
            <Collapsible.Content>
                <CodeBlock class="mt-2" code={commands.verify} />
            </Collapsible.Content>
        </Collapsible.Root>
        <p class="text-sm text-muted-foreground">
            The package contains private training data. Apply its source
            retention policy to downloaded and staged copies. No volume is
            created and no job is started by downloading it.
        </p>
    </div>
{/if}
