<!--
    @component
    The chosen AWS endpoint's connection check: identity, model access and network route.
    Checking sends no prompt and reserves no budget. Renders nothing for other endpoints.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { json } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { openInferenceAwsPlan } from "../open.ts";
    import type { InferenceEndpoint } from "../types.ts";
    import { checkAwsReadiness, readinessOf } from "./playground.ts";

    let { endpoint }: { endpoint: InferenceEndpoint | undefined } = $props();

    const studio = useStudio();
    const labels: Record<string, string> = {
        configured: "Configured",
        reachable: "Runtime reachable",
        privately_verified: "Private route verified",
    };

    const aws = $derived(endpoint?.config.aws);
    const name = $derived(endpoint?.config.name ?? "");
    const result = $derived(readinessOf(studio.inference, name));
    const checking = $derived(studio.inference.checkingAws === name);
    const steps = $derived(
        result
            ? (
                  [
                      ["Identity", result.identity],
                      ["Model access", result.model_access],
                      ["Network route", result.route],
                  ] as const
              ).filter(([, step]) => step)
            : [],
    );
</script>

{#if aws && endpoint}
    <section
        aria-label="AWS connection"
        class="flex flex-col gap-3 rounded-lg border p-3 text-sm"
    >
        <div class="flex flex-wrap items-start justify-between gap-3">
            <div class="flex flex-col gap-1">
                <h3 class="flex flex-wrap items-center gap-2 font-medium">
                    AWS connection
                    <Badge
                        variant={result?.state === "privately_verified"
                            ? "success"
                            : "secondary"}
                    >
                        {result
                            ? (labels[result.state ?? ""] ??
                              String(result.state ?? "Checked"))
                            : "Not checked"}
                    </Badge>
                </h3>
                <p class="text-xs text-muted-foreground">
                    {name} · {aws.account_id} · {aws.region} · {aws.private_route
                        ? "Private VPC endpoint required"
                        : "Regional endpoint; private route not required"}
                </p>
            </div>
            <div class="flex flex-wrap gap-2">
                <ActionButton
                    variant="outline"
                    disabled={Boolean(studio.inference.checkingAws)}
                    action={() => checkAwsReadiness(studio)}
                >
                    {checking ? "Checking AWS…" : "Check AWS connection"}
                </ActionButton>
                <Button
                    variant="link"
                    onclick={() => openInferenceAwsPlan(studio, name)}
                >
                    Access plan
                </Button>
            </div>
        </div>
        {#if steps.length}
            <ul class="flex flex-col gap-2">
                {#each steps as [label, step] (label)}
                    <li class="flex flex-col gap-1">
                        <div class="flex flex-wrap items-center gap-2">
                            <strong class="font-medium">{label}</strong>
                            <Badge
                                variant={step?.status === "blocked"
                                    ? "warning"
                                    : "secondary"}
                            >
                                {String(step?.status ?? "").replaceAll(
                                    "_",
                                    " ",
                                )}
                            </Badge>
                        </div>
                        {#if step?.message}
                            <p class="text-muted-foreground">{step.message}</p>
                        {/if}
                    </li>
                {/each}
            </ul>
        {:else}
            <p class="text-xs text-muted-foreground">
                Check identity, model access and the network route. No prompt is
                sent.
            </p>
        {/if}
        {#if result}
            <Collapsible.Root>
                <Collapsible.Trigger
                    class={cn(
                        buttonVariants({ variant: "ghost", size: "sm" }),
                        "group/aws -ml-2.5",
                    )}
                >
                    <ChevronRightIcon
                        data-icon="inline-start"
                        class="transition-transform group-data-[state=open]/aws:rotate-90"
                    />
                    Connection details · {result.checked_at
                        ? new Date(result.checked_at).toLocaleTimeString()
                        : "time unknown"}
                </Collapsible.Trigger>
                <Collapsible.Content class="flex flex-col gap-2 pt-2">
                    <p class="text-xs text-muted-foreground">
                        A point-in-time check from this server. No prompt sent.
                        Effective invoke permission and model API support still
                        need a bounded smoke test. {aws.service === "sagemaker"
                            ? "This connection uses your reviewed hosted model. GPU hosting charges are separate."
                            : "PrivateLink keeps the network route private; Bedrock still manages the weights."}
                    </p>
                    <CodeBlock class="max-h-72" code={json(result)} />
                </Collapsible.Content>
            </Collapsible.Root>
        {/if}
    </section>
{/if}
