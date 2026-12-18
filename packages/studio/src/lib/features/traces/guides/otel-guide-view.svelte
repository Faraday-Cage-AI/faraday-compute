<!--
    @component
    How to export selected OpenTelemetry spans, timing only or with two approved text
    attributes, in Python or Node.js. The example updates as the fields change.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import CopyIcon from "@lucide/svelte/icons/copy";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { Label } from "#lib/components/ui/label/index.js";
    import { Textarea } from "#lib/components/ui/textarea/index.js";
    import { Toggle } from "#lib/components/ui/toggle/index.js";
    import * as ToggleGroup from "#lib/components/ui/toggle-group/index.js";
    import { traceOtelExample } from "#lib/codegen/trace-otel.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { newTraceCredential } from "../credentials/open.ts";
    import { otelGuideLabel } from "./index.ts";
    import SetupSteps from "./setup-steps.svelte";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const uid = $props.id();

    let language = $state("python");
    let mode = $state("metadata");
    let access = $state(false);
    let scope = $state("synthetic.orders");
    let operations = $state("orders.review\ninventory.read");
    let input = $state("approved.input");
    let output = $state("approved.output");

    const node = $derived(language === "node");
    const text = $derived(mode === "text");
    const result = $derived.by(() => {
        try {
            return {
                code: traceOtelExample({
                    language,
                    mode,
                    access,
                    scope,
                    operations,
                    input,
                    output,
                }),
                error: "",
            };
        } catch (error) {
            return {
                code: "Choose valid operation and attribute names to prepare the example.",
                error: error instanceof Error ? error.message : String(error),
            };
        }
    });

    const steps = [
        {
            title: "Use your instrumentation",
            description:
                "Attach an exporter to your existing OpenTelemetry provider.",
        },
        {
            title: "Select what can leave",
            description:
                "Match exact operation names. Add text only with approved fields.",
        },
        {
            title: "Check delivery",
            description:
                "Inspect exporter counts, then open the captures in the inbox.",
        },
    ];

    function chooseLanguage(value: string) {
        if (!value) return;
        language = value;
        studio.retitleDetail(detail.key, detail.title, otelGuideLabel(value));
    }

    function applicationAccess() {
        if (studio.detail?.key === detail.key) studio.closeDetail();
        newTraceCredential(studio);
    }
</script>

<div class="flex flex-col gap-4">
    <p class="text-base text-muted-foreground">
        Choose the operations you need. Keep their parent links. Review the
        useful examples in Faraday.
    </p>
    <SetupSteps {steps} />
    <section class="flex flex-col gap-4">
        <div class="flex flex-wrap items-center gap-2 border-b pb-4">
            <ToggleGroup.Root
                type="single"
                variant="outline"
                aria-label="Application language"
                bind:value={() => language, chooseLanguage}
            >
                <ToggleGroup.Item value="python">Python</ToggleGroup.Item>
                <ToggleGroup.Item value="node">Node.js</ToggleGroup.Item>
            </ToggleGroup.Root>
            <span class="ml-auto text-xs text-muted-foreground">
                {node ? "Node 22.15+ · SDK 3.1.2" : "Python 3.11+ · SDK 1.46.1"}
            </span>
        </div>
        <ToggleGroup.Root
            type="single"
            variant="outline"
            aria-label="OpenTelemetry capture"
            bind:value={
                () => mode,
                (value) => {
                    if (value) mode = value;
                }
            }
        >
            <ToggleGroup.Item value="metadata">Timing only</ToggleGroup.Item>
            <ToggleGroup.Item value="text">Approved text</ToggleGroup.Item>
        </ToggleGroup.Root>
        <p class="text-sm">
            {text
                ? "The capture policy must allow Requests and Replies. Only these two named text attributes are selected; other attributes, events and resource data are not sent."
                : "Record the operation, parent links, duration and span status. The exporter does not inspect attributes, events, resource data or exception messages."}
        </p>
        <div class="grid gap-4 md:grid-cols-2">
            <div class="flex min-w-0 flex-col gap-2">
                <Label for="{uid}-scope">Instrumentation scope</Label>
                <Input
                    id="{uid}-scope"
                    maxlength={160}
                    class="font-mono"
                    aria-describedby="{uid}-scope-hint"
                    bind:value={scope}
                />
                <small
                    id="{uid}-scope-hint"
                    class="text-xs text-muted-foreground"
                >
                    The tracer's name, not the service name.
                </small>
            </div>
            <div class="flex min-w-0 flex-col gap-2">
                <Label for="{uid}-operations">Operation names</Label>
                <Textarea
                    id="{uid}-operations"
                    rows={3}
                    class="font-mono"
                    aria-describedby="{uid}-operations-hint"
                    bind:value={operations}
                />
                <small
                    id="{uid}-operations-hint"
                    class="text-xs text-muted-foreground"
                >
                    One exact span name per line. No wildcard matching.
                </small>
            </div>
            {#if text}
                <div class="flex min-w-0 flex-col gap-2">
                    <Label for="{uid}-input">Request attribute</Label>
                    <Input
                        id="{uid}-input"
                        maxlength={160}
                        class="font-mono"
                        aria-describedby="{uid}-input-hint"
                        bind:value={input}
                    />
                    <small
                        id="{uid}-input-hint"
                        class="text-xs text-muted-foreground"
                    >
                        Approved text only.
                    </small>
                </div>
                <div class="flex min-w-0 flex-col gap-2">
                    <Label for="{uid}-output">Reply attribute</Label>
                    <Input
                        id="{uid}-output"
                        maxlength={160}
                        class="font-mono"
                        aria-describedby="{uid}-output-hint"
                        bind:value={output}
                    />
                    <small
                        id="{uid}-output-hint"
                        class="text-xs text-muted-foreground"
                    >
                        Missing or invalid selections omit all content for that
                        span.
                    </small>
                </div>
            {/if}
        </div>
    </section>
    <p class="text-sm text-destructive" role="status">{result.error}</p>
    <section class="flex flex-col gap-2">
        <h3 class="text-sm font-medium">Try the selected operations</h3>
        <p class="text-sm">
            Download a synthetic application's policy as <code>
                application-capture.json
            </code>. Set <code>FARADAY_TRACE_ORIGIN</code> and its scoped
            <code>FARADAY_TRACE_TOKEN</code> in your environment, then run the example.
            Upgrade the operator before installing this adapter.
        </p>
    </section>
    <Collapsible.Root>
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/example -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/example:rotate-90"
            />
            {node ? "Node.js" : "Python"} setup · updates as you type
        </Collapsible.Trigger>
        <Collapsible.Content>
            <CodeBlock class="mt-2 max-h-96" code={result.code} />
        </Collapsible.Content>
    </Collapsible.Root>
    <div class="flex flex-wrap gap-2">
        <ActionButton
            requiresConnection={false}
            disabled={Boolean(result.error)}
            action={() =>
                copyText(studio, result.code, "OpenTelemetry example copied")}
        >
            <CopyIcon data-icon="inline-start" />
            Copy OpenTelemetry example
        </ActionButton>
        <Button variant="outline" onclick={applicationAccess}>
            Add application
        </Button>
        <Toggle variant="outline" bind:pressed={access}>
            Cloudflare service headers: {access ? "on" : "off"}
        </Toggle>
    </div>
    {#if access}
        <p class="text-xs text-muted-foreground">
            Set <code>CF_ACCESS_CLIENT_ID</code> and
            <code>CF_ACCESS_CLIENT_SECRET</code> for an already approved Service Auth
            policy. Headers are sent only to the selected HTTPS operator. This does
            not grant access.
        </p>
    {/if}
    <p class="text-xs text-muted-foreground">
        {#if node}
            Install the adapter in your Node project: <code>
                npm install /path/to/faraday-compute/packages/telemetry-node
            </code>. Save the copied example as
            <code>capture-example.mjs</code>. Its comments include the SDK
            dependencies and run command.
        {:else}
            Install from your checkout with <code>
                uv pip install '.[telemetry]'
            </code>.
        {/if}
        This example creates synthetic spans only. In your application, keep its existing
        provider and instrumentation; attach the exporter instead of running the fixture.
    </p>
    <details class="border-t pt-3">
        <summary class="cursor-pointer text-sm font-medium">
            Delivery, access and coverage
        </summary>
        <div class="mt-3 grid gap-4 md:grid-cols-3">
            <p class="text-xs text-muted-foreground">
                <strong class="block text-foreground">Bounded delivery.</strong>
                The example keeps up to 128 spans in the application's memory and
                exports batches of 16. Original span attributes can remain in that
                queue; selection and redaction happen before sending.
                {node
                    ? "The Node exporter additionally caps concurrent delivery at eight batches, 128 prepared captures and 1 MiB."
                    : ""}
                No local payload files are created.
            </p>
            <p class="text-xs text-muted-foreground">
                <strong class="block text-foreground">Separate access.</strong>
                Company browser sign-in does not authenticate an application. A protected
                operator URL also needs an approved machine route and explicit service-access
                credentials.
            </p>
            <p class="text-xs text-muted-foreground">
                <strong class="block text-foreground">Honest coverage.</strong>
                Unselected or unsampled operations stay out of Faraday. Span status
                is reported execution metadata, not a verified business outcome. Tool
                events are not converted into training actions.
            </p>
        </div>
    </details>
</div>
