<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { quotaLabel, type GPUQuotas } from "./gpu-quotas.ts";

    const studio = useStudio();
    let { report, policy }: { report: GPUQuotas; policy: string } = $props();
    const limits = $derived(
        report.instances.flatMap((row) => [row.training, row.serving]),
    );
</script>

<div class="grid w-full min-w-0 gap-2 border-t pt-2 text-xs" aria-live="polite">
    <table class="w-full table-fixed text-right tabular-nums">
        <caption class="pb-1 text-left font-medium">
            SageMaker quotas · {report.region}
        </caption>
        <thead class="text-muted-foreground">
            <tr>
                <th class="w-2/5 py-1 text-left font-normal" scope="col">
                    Instance
                </th>
                <th class="font-normal" scope="col">Training</th>
                <th class="font-normal" scope="col">Endpoints</th>
            </tr>
        </thead>
        <tbody>
            {#each report.instances as row (row.instance_type)}
                <tr class="border-t">
                    <th
                        class="py-1.5 text-left font-mono font-normal break-all"
                        scope="row"
                    >
                        {row.instance_type}
                    </th>
                    {#each ["training", "serving"] as stage (stage)}
                        {@const value =
                            stage === "training" ? row.training : row.serving}
                        <td
                            class={value === 0
                                ? "font-semibold text-destructive"
                                : ""}
                        >
                            {quotaLabel(value)}
                        </td>
                    {/each}
                </tr>
            {/each}
        </tbody>
    </table>
    <p class="text-muted-foreground">
        Regional limits include instances already in use.
    </p>
    {#if limits.includes(0)}
        <p>
            A zero blocks that use. Choose another approved instance or ask your
            AWS admin to raise the quota.
        </p>
    {/if}
    {#if limits.includes("access_denied")}
        <p class="[overflow-wrap:anywhere]">
            For “No access”, ask your AWS admin to review <code>
                servicequotas:GetServiceQuota
            </code> on the workload role.
        </p>
        {#if policy}
            <div>
                <ActionButton
                    size="sm"
                    variant="outline"
                    action={() => copyText(studio, policy, "Command copied.")}
                >
                    Copy policy command
                </ActionButton>
            </div>
        {/if}
    {/if}
    {#if limits.includes("unavailable")}
        <p>
            AWS didn’t return every limit. Check unknown values in Service
            Quotas.
        </p>
    {/if}
</div>
