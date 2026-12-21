<script lang="ts">
    import CustomerCompute from "#lib/features/training/customer-compute.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValue from "#lib/components/studio/key-value.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import Panel from "#lib/components/studio/panel.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import { openNewProfile } from "#lib/features/deployment/new-profile.ts";
    import type { ClusterCheck } from "#lib/features/deployment/types.ts";
    import PlanTable from "#lib/features/plans/plan-table.svelte";
    import { labelStatus } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { resolve } from "$app/paths";

    const studio = useStudio();
    let check = $state<ClusterCheck | null>(null);

    const workspace = $derived(studio.workspace);
    const readiness = $derived<[string, string][]>([
        [
            "Cluster context",
            !workspace
                ? "unknown"
                : workspace.cluster_configured
                  ? "Configured"
                  : "Not configured",
        ],
        [
            "Cluster writes",
            !workspace
                ? "unknown"
                : workspace.apply_enabled
                  ? "Enabled"
                  : "Disabled",
        ],
        [
            "Network policy",
            !workspace
                ? "unknown"
                : workspace.network_policy_verified
                  ? "Operator attested"
                  : "Not attested",
        ],
    ]);

    async function checkCluster() {
        const epoch = studio.epoch;
        const result = await studio.api<ClusterCheck>("/v1/cluster/check");
        if (studio.epoch === epoch) check = result;
    }
</script>

<div class="flex flex-col gap-4">
    <PageHeading
        title="Deployment"
        description="Review cluster configuration, workload state and release gates."
    >
        {#snippet actions()}
            <ActionButton variant="outline" action={checkCluster}>
                Check cluster
            </ActionButton>
            <ActionButton action={() => openNewProfile(studio)}>
                Add compute setup
            </ActionButton>
        {/snippet}
    </PageHeading>

    {#if studio.connected && workspace && !studio.managed.catalog?.local_lora}
        {#key [studio.epoch, studio.workspaceId].join("/")}
            <CustomerCompute />
        {/key}
    {/if}

    <Panel title="Compute setups">
        <div class="flex flex-col gap-3 text-sm">
            <p>
                Configure images and storage once. Reuse them when creating a
                training, evaluation or serving plan.
            </p>
            {#if studio.profiles.length}
                <ul class="flex flex-col divide-y">
                    {#each studio.profiles as profile (profile.id)}
                        <li
                            class="flex items-center justify-between gap-3 py-2"
                        >
                            <div class="flex min-w-0 flex-col">
                                <strong class="font-medium break-words">
                                    {profile.content.name}
                                </strong>
                                <small class="text-xs text-muted-foreground">
                                    {profile.content.context} · {profile.content
                                        .storage_class}
                                </small>
                            </div>
                            <StatusBadge status="not verified" />
                        </li>
                    {/each}
                </ul>
            {:else}
                <p class="text-muted-foreground">
                    Set FARADAY_KUBE_CONTEXT on your operator host, then add a
                    setup. Credentials stay on that host.
                </p>
            {/if}
            <div aria-live="polite" class="flex flex-col gap-2">
                {#if check}
                    <ul class="flex flex-col divide-y">
                        {#each check.checks as item, index (index)}
                            <li
                                class="flex items-center justify-between gap-3 py-2"
                            >
                                <div class="flex min-w-0 flex-col">
                                    <strong class="font-medium">
                                        {labelStatus(item.name)}
                                    </strong>
                                    <small
                                        class="text-xs break-words text-muted-foreground"
                                    >
                                        {item.detail}
                                    </small>
                                </div>
                                <StatusBadge status={item.status} />
                            </li>
                        {/each}
                    </ul>
                    <RawDetails
                        value={check}
                        title="Inventory and remaining checks"
                    />
                {/if}
            </div>
        </div>
    </Panel>

    <div class="grid gap-4 lg:grid-cols-2">
        <Panel title="Instance configuration">
            <div class="flex flex-col gap-3">
                <KeyValues>
                    {#each readiness as [label, status] (label)}
                        <KeyValue {label}><StatusBadge {status} /></KeyValue>
                    {/each}
                </KeyValues>
                <p class="text-xs text-muted-foreground">
                    These settings do not verify GPU availability, storage, TLS
                    or network isolation.
                </p>
            </div>
        </Panel>
        <Panel title="Workload controls">
            <div class="flex flex-col items-start gap-2 text-sm">
                <h3 class="font-medium">Review → approve → submit</h3>
                <p class="text-muted-foreground">
                    Open a plan to inspect its manifest, approve its digest and
                    submit it to the configured cluster. Status and results are
                    fetched on request.
                </p>
                <p class="text-muted-foreground">
                    Release checks report eligibility. They do not switch
                    production traffic.
                </p>
                <a
                    href={resolve("/(app)/developer")}
                    class={buttonVariants({ variant: "link", size: "sm" })}
                >
                    Setup commands
                </a>
            </div>
        </Panel>
    </div>

    <Panel title="All plans" count={studio.plans.length}>
        <PlanTable plans={studio.plans} showKind createKind="model" />
    </Panel>
</div>
