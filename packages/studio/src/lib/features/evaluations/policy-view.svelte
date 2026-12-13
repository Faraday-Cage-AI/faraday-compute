<!--
    @component
    Saved cost assumptions and the CLI commands that bind them to a final comparison.
    Uses the loaded policy list, and reads the policy when it is not loaded.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { policyCommand } from "./logic.ts";
    import type { DecisionPolicy } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let fetched = $state<DecisionPolicy | null>(null);
    let failure = $state("");

    const policy = $derived(
        studio.policies.find((p) => p.id === id) ?? fetched,
    );

    onMount(() => {
        const name = policy?.content?.name;
        if (policy) {
            if (name) studio.retitleDetail(detail.key, name);
            return;
        }
        void load();
    });

    async function load() {
        const generation = studio.viewGeneration;
        try {
            const loaded = await studio.api<DecisionPolicy>(
                `/v1/decisions/policies/${encodeURIComponent(id)}`,
            );
            if (
                studio.epoch !== epoch ||
                studio.viewGeneration !== generation ||
                studio.detail?.key !== detail.key
            )
                return;
            fetched = loaded;
            const name = loaded.content?.name;
            if (name) studio.retitleDetail(detail.key, name);
        } catch (error) {
            if (studio.epoch === epoch && studio.detail?.key === detail.key)
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }
</script>

{#if policy}
    <div class="flex flex-col gap-3">
        <p class="text-sm">
            Use this policy before running the final comparison. Set <code
                class="font-mono text-xs"
            >
                evaluation_split: test
            </code> in an independently held-out suite and match each model revision.
        </p>
        <CodeBlock code={policyCommand(id)} />
        <p class="text-sm text-muted-foreground">
            The dry run makes no provider requests. Only the approved command
            calls your configured model endpoints.
        </p>
        <RawDetails value={policy} title="Policy and model costs" />
    </div>
{:else if failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>These cost assumptions could not be loaded.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-16 w-full" />
    </div>
{/if}
