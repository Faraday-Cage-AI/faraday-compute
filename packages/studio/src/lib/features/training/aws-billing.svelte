<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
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

    async function copy(command: string) {
        try {
            await copyText(studio, command, "Billing command copied");
        } catch {
            studio.notify("Select the command to copy it manually.");
        }
    }
</script>

{#if stages.length}
    <details class="min-w-0 text-xs">
        <summary class="cursor-pointer py-1.5 font-medium">
            Check AWS billing
        </summary>
        <p class="text-muted-foreground">
            Run on this workspace’s operator host to print a private query for
            each hold. AWS may charge for running the query. These commands
            leave the balance unchanged.
        </p>
        {#each stages as stage (stage)}
            {@const command = `faraday managed aws-billing ${run.id} ${stage}`}
            <div class="mt-2 flex min-w-0 flex-wrap items-center gap-2">
                <code
                    class="min-w-0 flex-auto rounded bg-muted p-2 break-all select-all"
                >
                    {command}
                </code>
                <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onclick={() => copy(command)}
                >
                    Copy {stage} command
                </Button>
            </div>
        {/each}
        <p class="mt-2 text-muted-foreground">
            To check a saved AWS response, add <code>
                --response response.json
            </code>.
        </p>
    </details>
{/if}
