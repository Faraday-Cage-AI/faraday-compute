<!--
    @component
    One environment preview: the split by business group, any blockers, the permissions
    carried forward and the separate-copy acknowledgment that enables building.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Checkbox } from "#lib/components/ui/checkbox/index.js";
    import { Label } from "#lib/components/ui/label/index.js";
    import { openEnvironment } from "#lib/features/environments/open.ts";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { TraceEnvironmentPreview } from "../types.ts";
    import {
        buildTraceEnvironment,
        planTraceEnvironment,
    } from "./environment-plan.ts";
    import { errorMessage } from "./trace.ts";
    import type { TraceEnvironmentPlan } from "./types.ts";

    let { preview }: { preview: TraceEnvironmentPreview } = $props();

    const studio = useStudio();
    const plan = $derived(preview.plan as unknown as TraceEnvironmentPlan);
    const splits = [
        ["train", "Training"],
        ["dev", "Development"],
        ["test", "Test"],
    ] as const;

    let acknowledged = $state(false);
    let building = $state(false);
    let failure = $state<string | null>(null);
    let mounted = true;

    const badge = $derived(
        failure !== null
            ? (["Check build status", "warn"] as const)
            : building
              ? (["Building", "warn"] as const)
              : plan.ready
                ? (["Ready to build", "good"] as const)
                : (["More groups needed", "warn"] as const),
    );

    function edit() {
        planTraceEnvironment(studio, plan.selection);
    }

    async function build() {
        building = true;
        try {
            await buildTraceEnvironment(studio, acknowledged);
        } catch (reason) {
            if (
                mounted &&
                preview.started &&
                studio.traceEnvironmentPreview === preview
            )
                failure = errorMessage(reason);
            throw reason;
        } finally {
            building = false;
        }
    }

    onMount(() => () => {
        mounted = false;
    });
</script>

<div class="flex flex-col gap-5">
    <div class="flex flex-wrap gap-1">
        <StatusBadge status={plan.evidence_kind} />
        <StatusBadge status={badge[0]} tone={badge[1]} />
    </div>
    <p class="text-sm">
        {plan.task_count} reviewed example{plan.task_count === 1 ? "" : "s"}.
        Examples from the same business group stay together. This preview
        creates no files and makes no model calls.
    </p>
    <dl class="grid grid-cols-3 gap-2 text-sm">
        {#each splits as [split, label] (split)}
            <div class="flex flex-col rounded-md border p-2">
                <dt class="text-xs text-muted-foreground">{label}</dt>
                <dd class="text-lg font-medium">{plan.counts[split]}</dd>
                <dd class="text-xs text-muted-foreground">
                    {plan.group_counts[split]} business group{plan.group_counts[
                        split
                    ] === 1
                        ? ""
                        : "s"}
                </dd>
            </div>
        {/each}
    </dl>
    <p class="text-xs text-muted-foreground">
        Review sample size and workflow coverage before trusting a score. Keep
        the same business groups across versions.
    </p>
    {#if plan.blockers.length}
        <Alert.Root role="status">
            <TriangleAlertIcon />
            <Alert.Description class="flex flex-col gap-1">
                {#each plan.blockers as message, index (index)}
                    <p>{message}</p>
                {/each}
                <p>
                    Add more reviewed work. Repeating a group or moving test
                    cases into training does not fix coverage.
                </p>
            </Alert.Description>
        </Alert.Root>
    {/if}
    <section class="flex flex-col gap-2">
        <h3 class="text-sm font-medium">Permissions carried forward</h3>
        <KeyValues
            entries={[
                ["Project", plan.policy.project],
                ["Approved by", plan.policy.approved_by],
                ["Approval reference", plan.policy.rights_ref],
                [
                    "Permitted people or services",
                    plan.policy.principals.join(", "),
                ],
                ["Source eligibility ends", timestamp(plan.source_expires_at)],
                [
                    "Recorded tools",
                    plan.tool_names.join(", ") || "Answer-only examples",
                ],
            ]}
        />
        <p class="text-xs text-muted-foreground">
            These are recorded data-use approvals, not per-person access
            controls.
        </p>
    </section>
    <section class="flex flex-col gap-3">
        <h3 class="text-sm font-medium">A separate copy in this workspace</h3>
        <p class="text-sm">
            The environment contains reviewed inputs, tool results, answers and
            source history. Withdrawing or expiring a trace stops new builds; it
            does not remove existing environments, exports or trained models.
        </p>
        {#if plan.ready}
            <div class="flex items-center gap-2">
                <Checkbox
                    id="trace-env-copy"
                    bind:checked={acknowledged}
                    disabled={building || failure !== null}
                />
                <Label for="trace-env-copy">
                    I will manage retention for this environment and its
                    exports.
                </Label>
            </div>
        {/if}
        <div class="flex flex-wrap gap-2">
            {#if failure === null}
                <Button variant="outline" disabled={building} onclick={edit}>
                    Edit selection
                </Button>
                {#if plan.ready}
                    <ActionButton
                        disabled={!acknowledged || building || preview.started}
                        action={build}
                    >
                        Build environment
                    </ActionButton>
                {/if}
            {:else}
                <Button onclick={edit}>Preview again</Button>
            {/if}
        </div>
        <div aria-live="polite" class="flex flex-col gap-2">
            {#if building}
                <p class="text-sm">Building the reviewed environment…</p>
            {:else if failure !== null}
                <Alert.Root variant="destructive">
                    <TriangleAlertIcon />
                    <Alert.Description>{failure}</Alert.Description>
                </Alert.Root>
                <div>
                    <Button
                        variant="outline"
                        onclick={() =>
                            openEnvironment(studio, {
                                id: plan.environment_id,
                            })}
                    >
                        Check for built environment
                    </Button>
                </div>
                <p class="text-xs text-muted-foreground">
                    A response can fail after a package is saved. Check first;
                    previewing and building the same selection again reuses the
                    same package.
                </p>
            {/if}
        </div>
        <p class="text-xs text-muted-foreground">
            No cloud connection is needed. Compare models or draft SFT/RL
            training after the package is ready.
        </p>
    </section>
</div>
