<!--
    @component
    How to capture traces from application code with the Python SDK: timing only,
    selected requests and tool calls, or later outcomes, delivered from memory or from a
    local outbox. The example follows the choices.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import CopyIcon from "@lucide/svelte/icons/copy";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import * as ToggleGroup from "#lib/components/ui/toggle-group/index.js";
    import { traceSdkExample } from "#lib/codegen/trace-sdk.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import DeliveryChoice from "../credentials/delivery-choice.svelte";
    import SetupSteps from "./setup-steps.svelte";

    type Mode = "metadata" | "tools" | "outcomes";

    // Every detail view receives the open detail; this one has nothing to read from it.
    // eslint-disable-next-line no-empty-pattern
    let {}: DetailViewProps = $props();

    const studio = useStudio();

    let mode = $state<Mode>("metadata");
    let recover = $state(false);

    const code = $derived(traceSdkExample(mode, null, recover));
    const cli = [
        "faraday trace record trace.json",
        "faraday trace list",
        "faraday trace show TRACE_ID",
        "faraday trace outcome outcome.json",
        "faraday trace review TRACE_ID review.json",
        "faraday trace export selection.json examples.zip",
        "faraday trace purge",
    ].join("\n");

    const steps = [
        {
            title: "Choose a workflow",
            description:
                "Create application access and download its approved policy.",
        },
        {
            title: "Wrap your code",
            description: "Sync and async functions use the same decorators.",
        },
        {
            title: "Review the evidence",
            description:
                "Check delivery, then review examples in the trace inbox.",
        },
    ];
</script>

<div class="flex flex-col gap-4">
    <SetupSteps {steps} />
    <ToggleGroup.Root
        type="single"
        variant="outline"
        aria-label="Capture example"
        class="flex-wrap"
        bind:value={
            () => mode,
            (value) => {
                if (value) mode = value as Mode;
            }
        }
    >
        <ToggleGroup.Item value="metadata">Timing only</ToggleGroup.Item>
        <ToggleGroup.Item value="tools">
            Requests and tool calls
        </ToggleGroup.Item>
        <ToggleGroup.Item value="outcomes">Later outcomes</ToggleGroup.Item>
    </ToggleGroup.Root>
    <p class="text-sm">
        {mode === "outcomes"
            ? "Keep a request UUID with your business record, then attach the later result. The original capture must permit Later outcomes. This fixture makes no ERP or model request."
            : mode === "tools"
              ? "Choose the input, answer, tool arguments and result fields you need. Selectors run only for fields allowed by the capture policy. This example uses a synthetic order; it makes no ERP or model request."
              : "Start with timing and outcome. Arguments, replies and exception messages are not inspected."}
    </p>
    <DeliveryChoice bind:recover />
    <CodeBlock class="max-h-96" {code} />
    <div>
        <ActionButton
            variant="outline"
            requiresConnection={false}
            action={() => copyText(studio, code, "Python example copied")}
        >
            <CopyIcon data-icon="inline-start" />
            Copy Python example
        </ActionButton>
    </div>
    <p class="text-xs text-muted-foreground">
        Install from your Faraday Compute checkout with <code>
            uv pip install .
        </code>. Set FARADAY_TRACE_ORIGIN and FARADAY_TRACE_TOKEN in your
        service. Applications behind company sign-in need a separately approved
        machine-access route. Keep credentials out of frontend code.
    </p>
    {#if mode === "outcomes"}
        <p class="rounded-md border p-3 text-sm">
            Use a stable event UUID and observation time for retries. Delivery
            is best-effort: the original capture must reach the inbox before its
            outcome. New evidence does not rewrite an approved answer or its
            exports. No outcome note is automatically used as a training target.
        </p>
    {/if}
    {#if mode === "tools"}
        <p class="rounded-md border p-3 text-sm">
            Tool decorators attach to an active <code>orders.observe()</code> call
            on the same workload. Keep each tool step sequential and await it before
            returning. Failed, unfinished, nested or overlapping tool captures omit
            all content; application calls continue normally. Capturing a result does
            not approve it for training.
        </p>
    {/if}
    <Collapsible.Root>
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/more -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/more:rotate-90"
            />
            Streams, delivery and local CLI
        </Collapsible.Trigger>
        <Collapsible.Content class="flex flex-col gap-2 pt-2">
            <p class="text-sm">
                For streams use <code>orders.stream(iterator)</code> or
                <code>orders.astream(async_iterator)</code>; close interrupted
                streams. Decorator content selectors do not apply to streams.
                Use one client per process and close it at shutdown. Delivery is
                bounded and best-effort; inspect its counters.
            </p>
            <CodeBlock code={cli} />
            <p class="text-xs text-muted-foreground">
                CLI commands use the configured local operator store. The
                running operator checks expiry automatically.
            </p>
        </Collapsible.Content>
    </Collapsible.Root>
</div>
