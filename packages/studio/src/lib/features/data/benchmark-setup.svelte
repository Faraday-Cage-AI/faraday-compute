<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import BoxesIcon from "@lucide/svelte/icons/boxes";
    import { Switch } from "#lib/components/ui/switch/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { NativeSelect } from "#lib/components/ui/native-select/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { validTarget, type BenchmarkSetup } from "./eval-check.ts";

    let {
        setup = $bindable(),
        disabled = false,
        preview = false,
    }: {
        setup: BenchmarkSetup | null;
        disabled?: boolean;
        preview?: boolean;
    } = $props();
    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const options = $derived(
        studio.endpoints.filter((e) => e.enabled && e.config?.name),
    );
    const uid = $props.id();
</script>

<section aria-label="Benchmark setup" class="my-3 rounded-lg border text-sm">
    <div class="flex items-center gap-3 p-3">
        <BoxesIcon class="size-4 shrink-0 text-muted-foreground" />
        <div class="min-w-0 flex-1">
            <label class="cursor-pointer font-medium" for={uid}>
                {preview && options.length
                    ? "Compare models and costs"
                    : "Build a reusable evaluation environment"}
            </label>
            <p class="text-xs text-muted-foreground">
                {preview && options.length
                    ? "Pick a model to check the budget before you save."
                    : "Keep a separate copy of the approved tasks and their splits."}
            </p>
        </div>
        <Switch
            id={uid}
            checked={!!setup}
            {disabled}
            onCheckedChange={(v) =>
                (setup = v
                    ? {
                          model:
                              options.length === 1
                                  ? (options[0].config?.name ?? "")
                                  : "",
                          improve: false,
                      }
                    : null)}
        />
    </div>
    {#if setup}
        <div class="space-y-3 border-t bg-muted/20 p-3">
            {#if options.length}
                <label class="flex flex-wrap items-center gap-2">
                    <span class="mr-auto">
                        {options.length > 1
                            ? "Current model"
                            : "Benchmark model"}
                    </span>
                    <NativeSelect
                        class="max-w-full min-w-0"
                        value={setup.model}
                        {disabled}
                        onchange={(e) =>
                            (setup = {
                                model: e.currentTarget.value,
                                improve: false,
                            })}
                    >
                        <option value="">Choose later</option>
                        {#each options as e (e.config?.name)}
                            <option value={e.config?.name}>
                                {modelLabel(e.config?.name, e.config?.model)}
                            </option>
                        {/each}
                    </NativeSelect>
                </label>
            {:else}
                <p>Connect a model later to run the benchmark.</p>
            {/if}
            {#if setup.model}
                {#if options.length > 1}
                    <label class="flex flex-wrap items-center gap-2">
                        <span class="mr-auto">Compare against</span>
                        <NativeSelect
                            class="max-w-full min-w-0"
                            value={setup.candidate ?? ""}
                            {disabled}
                            onchange={(e) => {
                                if (setup)
                                    setup = {
                                        model: setup.model,
                                        candidate: e.currentTarget.value,
                                        deadline: setup.deadline ?? 2000,
                                        improve: false,
                                    };
                            }}
                        >
                            <option value="">No second model</option>
                            {#each options as e (e.config?.name)}
                                {#if e.config?.name !== setup.model}
                                    <option value={e.config?.name}>
                                        {modelLabel(
                                            e.config?.name,
                                            e.config?.model,
                                        )}
                                    </option>
                                {/if}
                            {/each}
                        </NativeSelect>
                    </label>
                {/if}
                {#if setup.candidate}
                    <div
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        <label for={uid + "-limit"}>Time per task (ms)</label>
                        <Input
                            id={uid + "-limit"}
                            class="w-28"
                            type="number"
                            min={1}
                            max={600000}
                            step={1}
                            bind:value={setup.deadline}
                            aria-invalid={!validTarget(setup)}
                            {disabled}
                            required
                        />
                    </div>
                    {#if validTarget(setup)}
                        <p class="text-xs text-muted-foreground">
                            Compare up to 5 shared tasks. Only correct, on-time
                            results count. Review the budget before running.
                        </p>
                    {:else}
                        <p role="alert" class="text-xs text-destructive">
                            Enter a whole number from 1 to 600,000 ms.
                        </p>
                    {/if}
                {:else}
                    <div class="flex items-center justify-between gap-2">
                        <label class="cursor-pointer" for={uid + "-improve"}>
                            Try to improve the prompt
                        </label>
                        <Switch
                            id={uid + "-improve"}
                            checked={setup.improve}
                            {disabled}
                            onCheckedChange={(v) => {
                                if (setup) setup.improve = v;
                            }}
                        />
                    </div>
                    <p class="text-xs text-muted-foreground">
                        Up to 5 development tasks{setup.improve
                            ? " with the original prompt and two alternatives"
                            : ""}. Review the budget before running.
                    </p>
                {/if}
            {/if}
        </div>
    {/if}
</section>
