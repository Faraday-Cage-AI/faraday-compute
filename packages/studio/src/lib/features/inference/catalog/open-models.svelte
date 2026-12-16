<script lang="ts">
    import SearchIcon from "@lucide/svelte/icons/search";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { startInferenceSetup } from "../setup/setup.ts";
    import { openCatalogModel } from "./catalog.ts";

    interface Route {
        provider: "custom" | "fireworks" | "bedrock";
        model: string;
    }
    interface Results {
        items: {
            repository: string;
            source: "unlisted" | "workspace" | "preset";
            routes: Route[];
            endpoints: {
                name: string;
                state: string;
                model_revision: string;
            }[];
            training: { name: string; methods: string[]; sha256: string }[];
        }[];
        training_available: boolean;
        next_offset: number | null;
    }
    const studio = useStudio();
    const labels = {
        custom: "Connect server",
        bedrock: "Set up Bedrock",
        fireworks: "Set up Fireworks",
    };
    let query = $state("");
    let offset = $state(0);
    let retry = $state(0);
    let error = $state("");
    let result = $state<Results | null>(null);
    const limit = 20;

    $effect(() => {
        const text = query.trim(),
            page = offset,
            epoch = studio.epoch;
        void retry;
        result = null;
        error = "";
        if (!studio.connected) return;
        if (text.includes("/") && !/^[\w.-]+\/[\w.-]+$/.test(text)) {
            error = "Enter the full model ID in owner/model format.";
            return;
        }
        let current = true;
        const timer = setTimeout(
            async () => {
                try {
                    const data = await studio.post<Results>(
                        "/v1/inference/open-models/search",
                        { query: text, offset: page, limit },
                    );
                    if (current && studio.epoch === epoch) result = data;
                } catch {
                    if (current && studio.epoch === epoch)
                        error =
                            "Couldn’t load models. Check the model ID and connection.";
                }
            },
            text ? 180 : 0,
        );
        return () => {
            current = false;
            clearTimeout(timer);
        };
    });

    function configure(repo: string, route: Route) {
        const slug = repo
            .split("/")[1]
            .toLowerCase()
            .replace(/[^a-z0-9]+/g, "-");
        const name = /^[a-z]/.test(slug) ? slug : "model-" + slug;
        return startInferenceSetup(studio, {
            name:
                name.slice(0, 50) +
                "-" +
                (route.provider === "custom" ? "private" : route.provider),
            model: route.model,
            provider: route.provider,
            sampling: "default",
            ...(route.provider === "bedrock"
                ? { auth_mode: "iam", "aws.bedrock_api": "converse" }
                : {}),
        });
    }
</script>

<div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
            <h2 class="font-semibold">Open models</h2>
            <p class="text-sm text-muted-foreground">
                Search by family or enter an exact owner/model ID. Training
                options appear for approved snapshots.
            </p>
        </div>
        <div class="relative w-full sm:w-80">
            <SearchIcon
                class="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground"
            />
            <Input
                type="search"
                placeholder="Inkling, Qwen or owner/model"
                aria-label="Find open models"
                class="pl-9"
                maxlength={193}
                value={query}
                oninput={(event) => {
                    offset = 0;
                    query = event.currentTarget.value;
                }}
            />
        </div>
    </div>
    {#if !studio.connected}
        <Button
            variant="outline"
            class="self-start"
            onclick={() => studio.requireConnection()}
        >
            Connect workspace
        </Button>
    {:else if error}
        <div role="alert" class="flex flex-wrap items-center gap-2 text-sm">
            {error}<Button variant="outline" onclick={() => retry++}>
                Retry
            </Button>
        </div>
    {:else if result}
        <div class="divide-y rounded-lg border bg-card text-card-foreground">
            {#each result.items as item (item.repository)}
                <article
                    class="flex flex-col justify-between gap-3 p-4 md:flex-row md:items-center"
                    aria-label={item.repository}
                >
                    <div class="min-w-0 space-y-1">
                        <h3 class="font-medium break-all">{item.repository}</h3>
                        {#if item.source === "unlisted"}
                            <p class="text-sm text-muted-foreground">
                                Unverified ID. Your server must already serve
                                this exact model.
                            </p>
                        {/if}
                        {#each item.training as target (target.name)}
                            <p
                                class="text-sm break-words text-muted-foreground"
                                title={target.sha256}
                            >
                                {result.training_available
                                    ? "Training"
                                    : "Training offline"} · {target.name} · {target.methods
                                    .join(", ")
                                    .toUpperCase()}
                            </p>
                        {/each}
                        {#each item.endpoints as endpoint (endpoint.name)}
                            <div
                                class="flex flex-wrap items-center gap-2 text-sm break-all"
                            >
                                <Badge variant="secondary">
                                    {endpoint.state.replaceAll("_", " ")}
                                </Badge>
                                {endpoint.name} · {endpoint.model_revision}
                                {#if endpoint.state === "configured"}
                                    <ActionButton
                                        size="sm"
                                        variant="link"
                                        action={() =>
                                            openCatalogModel(
                                                studio,
                                                endpoint.name,
                                                "chat",
                                            )}
                                    >
                                        Try model
                                    </ActionButton>
                                {/if}
                            </div>
                        {/each}
                    </div>
                    <div
                        class="flex flex-wrap items-center gap-2 md:justify-end"
                    >
                        {#each item.routes as route (route.provider)}
                            <ActionButton
                                variant="outline"
                                size="sm"
                                title={route.model}
                                action={async () => {
                                    await configure(item.repository, route);
                                }}
                            >
                                {labels[route.provider]}
                            </ActionButton>
                        {/each}
                    </div>
                </article>
            {:else}
                <p class="p-5 text-sm text-muted-foreground">
                    No matches. Enter the full owner/model ID to connect a
                    compatible server.
                </p>
            {/each}
        </div>
        <div class="flex flex-wrap items-center gap-2">
            <p class="mr-auto text-xs text-muted-foreground">
                Setup options depend on provider access. Availability is checked
                separately.
            </p>
            {#if offset > 0}<Button
                    variant="outline"
                    size="sm"
                    onclick={() => (offset = Math.max(0, offset - limit))}
                >
                    Previous
                </Button>{/if}
            {#if result.next_offset !== null}<Button
                    variant="outline"
                    size="sm"
                    onclick={() => (offset = result?.next_offset ?? 0)}
                >
                    Next
                </Button>{/if}
        </div>
    {:else}
        <p role="status" class="text-sm text-muted-foreground">
            Checking workspace…
        </p>
    {/if}
</div>
