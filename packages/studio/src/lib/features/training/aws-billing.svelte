<script lang="ts">
    import AwsChargeCommands from "#lib/features/budgets/aws-charge-commands.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { managedActive } from "./managed.ts";
    import type { ManagedRun } from "./types.ts";

    let { run }: { run: ManagedRun } = $props();
    const studio = useStudio();
    // Only fixed CLI arguments and a canonical run ID may reach the clipboard.
    // The operator host rechecks the scoped ledger, cleanup and AWS receipt.
    const stages = $derived(
        studio.workspace?.workspace_role === "admin" &&
            !managedActive(run) &&
            /^[0-9a-f]{32}$/.test(run.id)
            ? ["training", "serving"].filter((stage) => {
                  const usage = run.compute_estimates?.[stage];
                  return (
                      typeof usage?.instance === "string" &&
                      usage.instance.startsWith("ml.") &&
                      typeof usage.seconds === "number" &&
                      Number.isFinite(usage.seconds) &&
                      usage.seconds > 0 &&
                      run.compute?.some(
                          (item) =>
                              item.stage === stage &&
                              Number(item.held_usd) > 0 &&
                              item.recorded_charge_usd == null,
                      )
                  );
              })
            : [],
    );
</script>

{#if stages.length}
    <details class="min-w-0 text-xs">
        <summary class="cursor-pointer py-1.5 font-medium">
            Check AWS billing
        </summary>
        <p class="mb-2 text-muted-foreground">
            Keep both files on the operator host. Previewing charges leaves
            holds in place.
        </p>
        {#if stages.length === 2}
            <p class="mt-3 font-medium">Training and serving in one query</p>
            <AwsChargeCommands
                entries={stages.map((stage) => run.id + ":" + stage)}
                runView
            />
            <details class="mt-2">
                <summary class="cursor-pointer py-1.5">Check one stage</summary>
                {#each stages as stage (stage)}
                    <AwsChargeCommands
                        entries={[run.id + ":" + stage]}
                        runView
                    />
                {/each}
            </details>
        {:else}
            <AwsChargeCommands entries={[run.id + ":" + stages[0]]} runView />
        {/if}
    </details>
{/if}
