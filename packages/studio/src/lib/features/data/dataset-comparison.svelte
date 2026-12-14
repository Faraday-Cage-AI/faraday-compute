<script lang="ts">
    import { onDestroy } from "svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import { compareEnvironment } from "../environments/comparisons/actions.ts";
    import { openEnvironment } from "../environments/open.ts";

    let {
        dataset,
        model,
        disabled = false,
    }: { dataset: string; model?: string; disabled?: boolean } = $props();
    const studio = useStudio();
    let pending = $state(false);
    let problem = $state("");
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    async function build(compare: boolean) {
        if (disabled || pending || !studio.requireConnection()) return;
        const epoch = studio.epoch;
        const source = dataset;
        const current = () =>
            alive &&
            epoch === studio.epoch &&
            source === dataset &&
            studio.connected;
        problem = "";
        pending = true;
        try {
            const env = await studio.post<{
                id: string;
                name: string;
                dataset_id: string;
            }>("/v1/environments/from-dataset", {
                dataset: source,
                approve_retained_copy: true,
            });
            if (!current()) return;
            if (env.dataset_id !== source || !env.id)
                throw new Error("Check the saved environment in Environments.");
            await studio.refresh();
            if (!current()) return;
            if (!compare) {
                openEnvironment(studio, env);
                return;
            }
            const models =
                model &&
                studio.endpoints.some(
                    (e) => e.config?.name === model && e.enabled,
                )
                    ? [model]
                    : [];
            compareEnvironment(studio, env.id, {
                protocol: "direct_answer",
                split: "dev",
                models,
            });
        } catch (err) {
            if (current())
                problem =
                    err instanceof Error
                        ? err.message
                        : "Check this dataset and try again.";
        } finally {
            pending = false;
        }
    }
</script>

<section
    class="mt-3 flex flex-col gap-2 border-t pt-3 text-sm"
    aria-label="Use the same examples"
>
    <h3 class="font-medium">Benchmark on the same split</h3>
    <p class="text-muted-foreground">
        Both actions save a separate copy of the approved tasks. Model calls
        require a budget review.
    </p>
    <div class="flex flex-wrap gap-2">
        <Button
            size="sm"
            variant="outline"
            disabled={disabled || pending}
            onclick={() => build(true)}
        >
            {pending ? "Preparing…" : "Compare models"}
        </Button>
        <Button
            size="sm"
            variant="ghost"
            disabled={disabled || pending}
            onclick={() => build(false)}
        >
            Build environment
        </Button>
    </div>
    {#if problem}<p class="text-destructive" role="alert">{problem}</p>{/if}
</section>
