<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { requestAwsReadiness } from "#lib/features/inference/playground/playground.ts";

    let { models, disabled }: { models: string[]; disabled: boolean } =
        $props();
    const studio = useStudio();
    const label = $derived(modelLabels(studio));
    const aws = $derived(
        studio.endpoints.filter(
            (e) => e.enabled && e.config?.aws && models.includes(e.config.name),
        ),
    );
    const key = $derived(
        JSON.stringify([
            studio.epoch,
            aws.map((e) => [e.config.name, e.config.model, e.digest]),
        ]),
    );
    let checking = $state(false);
    let result = $state.raw<{ key: string; messages: string[] } | null>(null);

    async function probe(name: string, model?: string) {
        const unknown = "Access unverified. Try again.";
        try {
            const r = await requestAwsReadiness(studio, name);
            if (
                r.endpoint !== name ||
                !model ||
                r.model !== model ||
                r.model_requests_made !== 0
            )
                return unknown;
            if (r.identity?.status === "blocked")
                return "AWS identity blocked. Check the workspace role.";
            if (r.model_access?.status === "blocked")
                return "Model access blocked. Choose another model or request access in AWS.";
            if (r.route?.status === "blocked")
                return "Network route blocked. Check the AWS connection.";
            if (
                r.ready_for_smoke_test === true &&
                r.identity?.status === "verified" &&
                r.model_access?.status === "available" &&
                ["reachable", "privately_verified"].includes(
                    r.route?.status ?? "",
                )
            )
                return "AWS checks passed.";
        } catch {
            // A failed check must never be shown as a successful or billable call.
        }
        return unknown;
    }

    async function check() {
        if (
            checking ||
            disabled ||
            !studio.requireConnection() ||
            studio.workspace?.workspace_role === "viewer"
        )
            return;
        const selection = key;
        checking = true;
        result = null;
        try {
            const messages = await Promise.all(
                aws.map((e) => probe(e.config.name, e.config.model)),
            );
            if (selection === key && studio.connected)
                result = { key, messages };
        } finally {
            checking = false;
        }
    }
</script>

{#if aws.length}
    <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs text-muted-foreground">
            Check AWS permissions and routing without sending task data.
        </span>
        <Button
            size="sm"
            variant="outline"
            disabled={disabled || checking}
            onclick={check}
        >
            {checking ? "Checking AWS…" : "Check AWS access"}
        </Button>
    </div>
    {#if result?.key === key}
        <ul
            aria-label="AWS access"
            class="space-y-1 text-sm break-words"
            aria-live="polite"
        >
            {#each aws as endpoint, i (endpoint.config.name)}
                <li>
                    <span class="font-medium">
                        {label(endpoint.config.name, endpoint.config.model)}
                    </span>
                    · {result.messages[i]}
                </li>
            {/each}
        </ul>
    {/if}
{/if}
{#if aws.length !== models.length}
    <p class="text-xs text-muted-foreground">
        Only AWS endpoints support access checks here.
    </p>
{/if}
