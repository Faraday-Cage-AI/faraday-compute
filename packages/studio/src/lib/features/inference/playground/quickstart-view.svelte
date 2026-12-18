<!--
    @component
    "Use API": copyable Python and cURL clients for the chosen model, with optional
    company access headers. The examples hold no secret; copying or downloading them
    sends no model request.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { onMount, untrack } from "svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { inferenceClientExamples } from "#lib/codegen/inference-client.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { openInferenceApplications } from "../open.ts";
    import { selectedInferenceEndpoint } from "../selection.ts";
    import { startInferenceSetup } from "./playground.ts";

    let { detail }: DetailViewProps = $props();

    type Step = "check" | "body" | "call" | "status";

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const key = untrack(() => detail.key);
    const model = untrack(() => studio.inference.model);
    const endpoint = untrack(() => selectedInferenceEndpoint(studio, model));
    const outputLimit = endpoint?.config.limits?.max_output_tokens || 128;
    const origin = location.origin;
    const languages = [
        ["python", "Python"],
        ["curl", "cURL"],
    ] as const;
    const steps = [
        ["check", "1. Check access"],
        ["body", "2. Request JSON"],
        ["call", "3. Send"],
        ["status", "Check outcome"],
    ] as const;

    let language = $state<"python" | "curl">("python");
    let step = $state<Step>("check");
    let access = $state(false);

    const examples = $derived.by(() => {
        if (!endpoint || !model) return null;
        try {
            return {
                code: inferenceClientExamples(
                    origin,
                    model,
                    access,
                    outputLimit,
                ),
                error: "",
            };
        } catch (error) {
            return {
                code: null,
                error: error instanceof Error ? error.message : String(error),
            };
        }
    });
    const selected = $derived(
        examples?.code
            ? language === "python"
                ? examples.code.python
                : examples.code[step]
            : "",
    );

    onMount(() => {
        if (endpoint && model)
            studio.retitleDetail(key, `Use ${modelLabel(model)}`, "API");
        else studio.retitleDetail(key, "Choose a model", "API");
    });

    function toggleAccess() {
        try {
            inferenceClientExamples(origin, model, !access, outputLimit);
            access = !access;
        } catch (error) {
            studio.notify(
                error instanceof Error ? error.message : String(error),
                true,
            );
        }
    }

    function download() {
        const file =
            language === "python"
                ? "faraday_inference.py"
                : step === "body"
                  ? "request.json"
                  : `faraday-${step}.sh`;
        const type =
            language === "curl" && step === "body"
                ? "application/json"
                : "text/plain";
        studio.saveBlob(new Blob([selected + "\n"], { type }), file);
    }
</script>

{#if !endpoint || !model}
    <div class="flex flex-col gap-3 text-sm">
        <p>Add an endpoint or train a model, then open its API example.</p>
        <div>
            <ActionButton action={() => startInferenceSetup(studio)}>
                Add endpoint
            </ActionButton>
        </div>
    </div>
{:else}
    <section aria-label="API example" class="flex flex-col gap-3 text-sm">
        <div class="flex flex-wrap items-center justify-between gap-2">
            <div role="group" aria-label="Example language" class="flex gap-1">
                {#each languages as [value, label] (value)}
                    <Button
                        variant={language === value ? "secondary" : "ghost"}
                        size="sm"
                        aria-pressed={language === value}
                        onclick={() => (language = value)}
                    >
                        {label}
                    </Button>
                {/each}
            </div>
            <Button
                variant="link"
                size="sm"
                onclick={() => openInferenceApplications(studio)}
            >
                Application access
            </Button>
        </div>
        <p class="text-xs text-muted-foreground">
            Use a scoped <code class="font-mono">FARADAY_INFERENCE_TOKEN</code> from
            your backend. The example contains no secret.
        </p>
        <Collapsible.Root>
            <Collapsible.Trigger
                class={cn(
                    buttonVariants({ variant: "ghost", size: "sm" }),
                    "group/access -ml-2.5",
                )}
            >
                <ChevronRightIcon
                    data-icon="inline-start"
                    class="transition-transform group-data-[state=open]/access:rotate-90"
                />
                Company access
            </Collapsible.Trigger>
            <Collapsible.Content class="flex flex-col gap-2 pt-2">
                <p class="text-xs text-muted-foreground">
                    Browser sign-in does not connect a backend. Use these
                    headers only with an approved machine-access route.
                </p>
                <div>
                    <Button
                        variant="outline"
                        size="sm"
                        aria-pressed={access}
                        onclick={toggleAccess}
                    >
                        Access headers: {access ? "on" : "off"}
                    </Button>
                </div>
                <p class="text-xs text-muted-foreground">
                    {#if access}
                        Set <code class="font-mono">CF_ACCESS_CLIENT_ID</code>
                        and
                        <code class="font-mono">CF_ACCESS_CLIENT_SECRET</code> in
                        the backend environment.
                    {:else}
                        No company access headers included.
                    {/if}
                </p>
            </Collapsible.Content>
        </Collapsible.Root>
        {#if language === "curl"}
            <nav aria-label="Request steps" class="flex flex-wrap gap-1">
                {#each steps as [value, label] (value)}
                    <Button
                        variant={step === value ? "secondary" : "ghost"}
                        size="sm"
                        aria-pressed={step === value}
                        onclick={() => (step = value)}
                    >
                        {label}
                    </Button>
                {/each}
            </nav>
            {#if step === "body"}
                <p class="text-xs text-muted-foreground">
                    Replace the input. Set <code class="font-mono">
                        max_tokens
                    </code>
                    no higher than your access check allows.
                </p>
            {/if}
        {:else}
            <p class="text-xs text-muted-foreground">
                Running the file checks access. Only <code class="font-mono">
                    --send
                </code>
                calls the model. Keep <code class="font-mono">REQUEST_ID</code> to
                check an interrupted attempt.
            </p>
        {/if}
        {#if examples?.error}
            <Alert.Root variant="destructive">
                <Alert.Title>{examples.error}</Alert.Title>
            </Alert.Root>
        {:else}
            <CodeBlock class="max-h-56" code={selected} />
            <div class="flex flex-wrap gap-2">
                <ActionButton
                    requiresConnection={false}
                    action={() =>
                        copyText(
                            studio,
                            selected,
                            "Example copied. No credential secret included.",
                        )}
                >
                    Copy example
                </ActionButton>
                <Button variant="outline" onclick={download}>
                    {language === "python"
                        ? "Download Python file"
                        : step === "body"
                          ? "Download request.json"
                          : "Download command"}
                </Button>
            </div>
        {/if}
        <p class="text-xs text-muted-foreground">
            Sending can incur charges. Automatic retries are off. An existing
            request ID cannot replay a lost reply.
        </p>
        <Collapsible.Root>
            <Collapsible.Trigger
                class={cn(
                    buttonVariants({ variant: "ghost", size: "sm" }),
                    "group/cli -ml-2.5",
                )}
            >
                <ChevronRightIcon
                    data-icon="inline-start"
                    class="transition-transform group-data-[state=open]/cli:rotate-90"
                />
                Operator CLI
            </Collapsible.Trigger>
            <Collapsible.Content class="pt-2">
                <CodeBlock
                    code={`uv run faraday inference ask ${model} --input-file prompt.txt --dry-run\nuv run faraday inference ask ${model} --input-file prompt.txt`}
                />
            </Collapsible.Content>
        </Collapsible.Root>
    </section>
{/if}
