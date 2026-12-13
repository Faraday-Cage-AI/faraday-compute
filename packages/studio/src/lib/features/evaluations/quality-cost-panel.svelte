<!--
    @component
    Saved scorecards and cost assumptions. A scorecard opens its results; assumptions
    open their CLI binding. "Set cost assumptions" opens the assumptions form.
-->
<script lang="ts">
    import Panel from "#lib/components/studio/panel.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { labelStatus, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { originLabel } from "./logic.ts";
    import { openPolicy, openScorecard } from "./open.ts";
    import { openNewPolicy } from "./policy-form.ts";

    const studio = useStudio();
</script>

{#snippet action()}
    <Button variant="outline" size="sm" onclick={() => openNewPolicy(studio)}>
        Set cost assumptions
    </Button>
{/snippet}

<Panel title="Quality & cost" level={3} {action}>
    <div class="flex flex-col gap-3">
        <p class="text-sm">
            Compare cost per successful task, including training, idle compute
            and human review.
        </p>
        {#if studio.scorecards.length}
            <ul class="flex flex-col divide-y">
                {#each studio.scorecards as card, index (card.id ?? index)}
                    {@const c = card.content ?? {}}
                    <li class="flex items-center justify-between gap-3 py-2">
                        <div class="flex min-w-0 flex-col items-start">
                            <Button
                                variant="link"
                                class="h-auto p-0 whitespace-normal"
                                onclick={() =>
                                    openScorecard(studio, {
                                        id: String(card.id ?? ""),
                                        name: c.name,
                                    })}
                            >
                                {c.name ?? short(card.id)}
                            </Button>
                            <small class="text-xs text-muted-foreground">
                                {labelStatus(c.recommendation?.action)}
                            </small>
                        </div>
                        <StatusBadge
                            status={originLabel(c.transport, c.evidence_kind)}
                        />
                    </li>
                {/each}
            </ul>
        {:else}
            <p class="text-sm text-muted-foreground">
                Set assumptions before testing, then open a report to create a
                scorecard.
            </p>
        {/if}
        {#if studio.policies.length}
            <div class="flex flex-wrap gap-2">
                {#each studio.policies as policy, index (policy.id ?? index)}
                    <Button
                        variant="ghost"
                        size="sm"
                        onclick={() =>
                            openPolicy(studio, {
                                id: String(policy.id ?? ""),
                                name: policy.content?.name,
                            })}
                    >
                        {policy.content?.name ?? ""} · {short(policy.id)}
                    </Button>
                {/each}
            </div>
        {/if}
    </div>
</Panel>
