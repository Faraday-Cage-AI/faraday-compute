<!--
    @component
    How to follow one request across services by forwarding `traceparent`, with a local
    two-service example.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import CopyIcon from "@lucide/svelte/icons/copy";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { traceLinkedExample } from "#lib/codegen/trace-links.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { newTraceCredential } from "../credentials/open.ts";
    import SetupSteps from "./setup-steps.svelte";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const example = traceLinkedExample();
    const receiver = [
        "parent = TraceContext.from_headers(request.headers)",
        "with inventory.trace(parent=parent):",
        "    ...  # Your existing work",
    ].join("\n");

    const steps = [
        {
            title: "Approve each service",
            description:
                "Create separate application credentials and capture policies in the same project.",
        },
        {
            title: "Pass one header",
            description:
                "Send the active traceparent to an approved destination. Read it at the receiving service.",
        },
        {
            title: "Open related work",
            description:
                "Choose a capture in the inbox and follow its parent links.",
        },
    ];

    function applicationAccess() {
        if (studio.detail?.key === detail.key) studio.closeDetail();
        newTraceCredential(studio);
    }
</script>

<div class="flex flex-col gap-4">
    <SetupSteps {steps} />
    <div class="grid items-center gap-3 md:grid-cols-[1fr_auto_1fr]">
        <section class="flex flex-col gap-2 rounded-md border p-3">
            <span
                class="text-xs font-medium tracking-wide text-muted-foreground uppercase"
            >
                Sender
            </span>
            <CodeBlock code="headers = orders.propagation_headers()" />
            <p class="text-sm text-muted-foreground">
                Use these headers on your existing request. They contain no
                credentials or application content.
            </p>
        </section>
        <span aria-hidden="true" class="text-center text-muted-foreground">
            →
        </span>
        <section class="flex flex-col gap-2 rounded-md border p-3">
            <span
                class="text-xs font-medium tracking-wide text-muted-foreground uppercase"
            >
                Receiver
            </span>
            <CodeBlock code={receiver} />
            <p class="text-sm text-muted-foreground">
                The receiving service uses its own capture policy.
            </p>
        </section>
    </div>
    <section class="flex flex-col gap-2">
        <h3 class="text-sm font-medium">Try two services locally</h3>
        <p class="text-sm">
            This example starts a temporary HTTP service on loopback and sends
            two metadata captures to your configured operator. It makes no ERP
            or model request.
        </p>
        <ol class="flex list-decimal flex-col gap-1 pl-5 text-sm">
            <li>Install the checkout with <code>uv pip install .</code>.</li>
            <li>
                Download two synthetic capture policies as <code>
                    sender-capture.json
                </code>
                and <code>receiver-capture.json</code>.
            </li>
            <li>
                Set <code>FARADAY_TRACE_ORIGIN</code>,
                <code>FARADAY_SENDER_TOKEN</code> and
                <code>FARADAY_RECEIVER_TOKEN</code> in your environment. Use the separate
                credential for each policy.
            </li>
        </ol>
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
            Python example
        </Collapsible.Trigger>
        <Collapsible.Content>
            <CodeBlock class="mt-2 max-h-96" code={example} />
        </Collapsible.Content>
    </Collapsible.Root>
    <div class="flex flex-wrap gap-2">
        <ActionButton
            requiresConnection={false}
            action={() => copyText(studio, example, "Linked example copied")}
        >
            <CopyIcon data-icon="inline-start" />
            Copy linked example
        </ActionButton>
        <Button variant="outline" onclick={applicationAccess}>
            Application access
        </Button>
    </div>
    <p class="text-xs text-muted-foreground">
        Browser company sign-in does not authenticate these clients.
        Cloudflare-protected origins need a separately approved machine route.
        Use the SDK's explicit service-access credential options when that route
        is ready.
    </p>
    <p class="text-xs text-muted-foreground">
        Nested work on one client links automatically within the same project
        and evidence kind. Across services, forwarding is explicit. Only
        traceparent is supported; baggage and tracestate are not forwarded.
        Untrusted headers never grant data access or permission to capture
        content.
    </p>
</div>
