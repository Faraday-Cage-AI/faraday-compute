<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { searchModelInventory } from "./inventory.ts";
    import { modelMethodLabel } from "./session.ts";
    import type { ModelFilters } from "./types.ts";

    const studio = useStudio();
    const inventory = $derived(studio.modelInventory);
    let { expanded, id }: { expanded: boolean; id: string } = $props();
    // Keep free entry for weights from an older or disconnected profile.
    const names = $derived(
        Array.from(
            new Set(
                (studio.managed.catalog?.models ?? []).flatMap((model) =>
                    model &&
                    typeof model === "object" &&
                    "name" in model &&
                    typeof model.name === "string"
                        ? [model.name]
                        : [],
                ),
            ),
        ).sort(),
    );
    const projects = $derived(
        Array.from(
            new Set(
                inventory.items.flatMap((m) =>
                    m.access.allowed && m.metadata ? [m.metadata.project] : [],
                ),
            ),
        ).sort(),
    );
    const fields = $derived([
        {
            key: "owner",
            label: "Owner",
            all: "All owners",
            options: [
                ...(studio.session ? [["mine", "My checkpoints"]] : []),
                ["operator", "Operator key"],
                ["unknown", "Unknown owner"],
            ],
        },
        {
            key: "evidence_kind",
            label: "Data origin",
            all: "All data",
            options: [
                ["customer", "Customer data"],
                ["synthetic", "Synthetic data"],
            ],
        },
        {
            key: "kind",
            label: "Model type",
            all: "All types",
            options: [
                ["causal-lm", "Language model"],
                ["reward-model", "Reward model"],
            ],
        },
        {
            key: "method",
            label: "Training method",
            all: "All methods",
            options: [
                "sft",
                "sft_env",
                "dpo",
                "reward",
                "grpo",
                "grpo_env",
            ].map((method) => [method, modelMethodLabel({ method })]),
        },
        {
            key: "evaluation",
            label: "Evaluation result",
            all: "All results",
            options: [
                ["passed", "Passed"],
                ["failed", "Failed"],
                ["unscored", "Not scored"],
            ],
        },
        {
            key: "starting_point",
            label: "Starting weights",
            all: "All starting weights",
            options: [
                ["base", "Base model"],
                ["checkpoint", "Saved checkpoint"],
            ],
        },
    ] as const);

    function summary(key: string, value: string) {
        if (key === "project") return "Project · " + value;
        if (key === "lora_rank") return "Rank " + value;
        const field = fields.find((f) => f.key === key);
        return field?.options.find(([v]) => v === value)?.[1] ?? value;
    }

    function change(key: keyof ModelFilters, value: string) {
        searchModelInventory(studio, inventory.query, {
            ...inventory.filters,
            [key]: value,
        });
    }
</script>

<div {id} hidden={!expanded}>
    {#if expanded}
        <div class="grid min-w-0 gap-3 min-[380px]:grid-cols-2 lg:grid-cols-3">
            <div class="grid min-w-0 gap-1.5">
                <label class="text-sm font-medium" for="{id}-project">
                    Project
                </label>
                <Input
                    id="{id}-project"
                    list="{id}-projects"
                    placeholder="Exact project name"
                    spellcheck={false}
                    autocapitalize="none"
                    maxlength={63}
                    value={inventory.filters.project ?? ""}
                    oninput={(e) =>
                        change(
                            "project",
                            e.currentTarget.value.trim().toLowerCase(),
                        )}
                />
                <datalist id="{id}-projects">
                    {#each projects as project (project)}
                        <option value={project}></option>
                    {/each}
                </datalist>
            </div>
            <div class="grid min-w-0 gap-1.5">
                <label class="text-sm font-medium" for="{id}-model">
                    Base model
                </label>
                <Input
                    id="{id}-model"
                    placeholder="Exact model name"
                    list="{id}-names"
                    autocapitalize="none"
                    spellcheck={false}
                    maxlength={63}
                    value={inventory.filters.base_model ?? ""}
                    oninput={(e) =>
                        change(
                            "base_model",
                            e.currentTarget.value.trim().toLowerCase(),
                        )}
                />
                <datalist id="{id}-names">
                    {#each names as name (name)}
                        <option value={name}></option>
                    {/each}
                </datalist>
            </div>
            <div class="grid min-w-0 gap-1.5">
                <label class="text-sm font-medium" for="{id}-rank">
                    LoRA rank
                </label>
                <Input
                    id="{id}-rank"
                    inputmode="numeric"
                    maxlength={3}
                    placeholder="Any rank"
                    value={inventory.filters.lora_rank ?? ""}
                    oninput={(e) =>
                        change("lora_rank", e.currentTarget.value.trim())}
                />
            </div>
            {#each fields as field (field.key)}
                <div class="grid min-w-0 gap-1.5">
                    <label class="text-sm font-medium" for="{id}-{field.key}">
                        {field.label}
                    </label>
                    <NativeSelect.Root
                        id="{id}-{field.key}"
                        class="w-full"
                        value={inventory.filters[field.key] ?? ""}
                        onchange={(e) =>
                            change(field.key, e.currentTarget.value)}
                    >
                        <NativeSelect.Option value="">
                            {field.all}
                        </NativeSelect.Option>
                        {#each field.options as [value, label] (value)}
                            <NativeSelect.Option {value}>
                                {label}
                            </NativeSelect.Option>
                        {/each}
                    </NativeSelect.Root>
                </div>
            {/each}
        </div>
    {/if}
</div>
{#if inventory.query || Object.keys(inventory.filters).length}
    <div class="flex flex-wrap items-center gap-2 text-sm">
        {#if !expanded}
            {#each Object.entries(inventory.filters) as [key, value] (key)}
                <span
                    class="max-w-full truncate rounded bg-muted px-2 py-1 text-xs"
                >
                    {summary(key, value)}
                </span>
            {/each}
        {/if}
        <Button
            variant="link"
            class="h-auto p-0"
            onclick={() => searchModelInventory(studio, "", {})}
        >
            Clear search and filters
        </Button>
    </div>
{/if}
