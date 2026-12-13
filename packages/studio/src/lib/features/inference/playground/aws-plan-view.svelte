<!--
    @component
    "Review AWS access": the proposed IAM policies and review steps for an AWS endpoint,
    scoped to its registered account, region and model. Reading or downloading the plan
    changes nothing in AWS.
-->
<script lang="ts">
    import { onMount, untrack } from "svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const name = untrack(() => detail.params?.name ?? "");
    const key = untrack(() => detail.key);
    const epoch = untrack(() => studio.epoch);

    let plan = $state.raw<unknown>(null);
    let failure = $state("");

    const current = () =>
        epoch === studio.epoch &&
        studio.connected &&
        studio.detail?.key === key;

    onMount(async () => {
        try {
            const read = await studio.api(
                `/v1/inference/endpoints/${encodeURIComponent(name)}/access-plan`,
            );
            if (current()) plan = read;
        } catch (error) {
            if (current())
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    });
</script>

<div class="flex flex-col gap-4 text-sm">
    <p>
        This proposal is scoped to the registered account, region and model.
        Review the workload role and its existing permissions before applying
        anything in AWS.
    </p>
    {#if failure}
        <Alert.Root variant="destructive">
            <Alert.Title>{failure}</Alert.Title>
        </Alert.Root>
    {:else if plan === null}
        <div class="flex flex-col gap-2" aria-busy="true">
            <span class="sr-only">Loading access plan…</span>
            <Skeleton class="h-9 w-48" />
        </div>
    {:else}
        <div>
            <Button
                onclick={() =>
                    studio.saveJson(plan, "aws-access-plan.json", {
                        newline: true,
                    })}
            >
                Download access plan
            </Button>
        </div>
        <RawDetails value={plan} title="Proposed policies and review steps" />
    {/if}
</div>
