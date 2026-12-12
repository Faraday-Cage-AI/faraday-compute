<!--
    @component
    The connection check a service runs beside its downloaded capture policy, in Python
    or Node.js, with or without company service-access headers.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import CopyIcon from "@lucide/svelte/icons/copy";
    import DownloadIcon from "@lucide/svelte/icons/download";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { Toggle } from "#lib/components/ui/toggle/index.js";
    import * as ToggleGroup from "#lib/components/ui/toggle-group/index.js";
    import { traceConnectionExample } from "#lib/codegen/trace-credentials.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import SetupSteps from "../guides/setup-steps.svelte";
    import type { TraceCredential } from "../types.ts";
    import { captureFilename } from "./logic.ts";
    import { openTraceCredential } from "./open.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let record = $state<TraceCredential | null>(null);
    let error = $state("");
    let language = $state("python");
    // Company sign-in usually means a protected origin that needs service headers too.
    let access = $state(Boolean(studio.session));

    const node = $derived(language === "node");
    const code = $derived(
        record ? traceConnectionExample(record, { language, access }) : "",
    );

    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    const steps = [
        {
            title: "Save the policy",
            description: "Download this application's approved capture policy.",
        },
        {
            title: "Set the environment",
            description: "Use the service's origin and scoped credential.",
        },
        {
            title: "Run the check",
            description:
                "Run beside your application, using its network and secrets.",
        },
    ];

    onMount(() => {
        studio
            .api<TraceCredential>(
                `/v1/trace-credentials/${encodeURIComponent(id)}`,
            )
            .then((loaded) => {
                if (current()) record = loaded;
            })
            .catch((reason: unknown) => {
                if (current())
                    error =
                        reason instanceof Error
                            ? reason.message
                            : String(reason);
            });
    });
</script>

{#if error}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This credential could not be loaded.</Alert.Title>
        <Alert.Description>{error}</Alert.Description>
    </Alert.Root>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const credential = record}
    <div class="flex flex-col gap-4">
        <p class="text-sm">
            Check the network route, application credential, capture policy and
            available allowance before sending traces.
        </p>
        <SetupSteps {steps} />
        <div class="flex flex-wrap items-center gap-2">
            <ToggleGroup.Root
                type="single"
                variant="outline"
                aria-label="Connection check language"
                bind:value={
                    () => language,
                    (value) => {
                        if (value) language = value;
                    }
                }
            >
                <ToggleGroup.Item value="python">Python CLI</ToggleGroup.Item>
                <ToggleGroup.Item value="node">Node.js</ToggleGroup.Item>
            </ToggleGroup.Root>
            <Toggle variant="outline" bind:pressed={access}>
                Company access headers: {access ? "on" : "off"}
            </Toggle>
        </div>
        <p class="text-xs text-muted-foreground">
            Set <code>FARADAY_TRACE_ORIGIN</code> and
            <code>FARADAY_TRACE_TOKEN</code> in the service environment.
            {#if access}
                Also set <code>CF_ACCESS_CLIENT_ID</code> and
                <code>CF_ACCESS_CLIENT_SECRET</code> for an already approved machine-access
                policy.
            {:else}
                Turn on company access headers if the operator requires separate
                service credentials.
            {/if}
            Keep secrets out of browser code.
        </p>
        <p class="text-xs text-muted-foreground">
            {#if node}
                Install <code>
                    npm install /path/to/faraday-compute/packages/telemetry-node
                </code>. Save the code as <code>check-connection.mjs</code>,
                then run
                <code>node check-connection.mjs</code>.
            {:else}
                Install from the checkout with <code>uv pip install .</code>,
                then run the command below.
            {/if}
            Upgrade the operator first if it lacks the check route.
        </p>
        <CodeBlock class="max-h-96" {code} />
        <div class="flex flex-wrap gap-2">
            <Button
                variant="outline"
                onclick={() =>
                    studio.saveJson(
                        credential.capture,
                        captureFilename(credential),
                    )}
            >
                <DownloadIcon data-icon="inline-start" />
                Download capture policy
            </Button>
            <ActionButton
                requiresConnection={false}
                action={() =>
                    copyText(
                        studio,
                        code,
                        "Connection check copied. Run it from your service environment.",
                    )}
            >
                <CopyIcon data-icon="inline-start" />
                {node ? "Copy Node check" : "Copy check command"}
            </ActionButton>
            <Button
                variant="link"
                onclick={() => openTraceCredential(studio, credential)}
            >
                Back to application
            </Button>
        </div>
        <section class="flex flex-col gap-2">
            <h3 class="text-sm font-medium">Read the result</h3>
            <p class="text-sm">
                <code>ready: true</code> means the connection and exact policy matched,
                with capacity at the check time. The receipt includes expiry and remaining
                captures. Other results explain what to fix. An unsuccessful check
                exits with code 1.
            </p>
        </section>
        <p class="text-xs text-muted-foreground">
            One read only. No trace, model call, permission grant or capacity
            reservation. This does not prove future delivery, source permissions
            or full instrumentation coverage. Check delivery counters and the
            inbox after enabling capture.
        </p>
    </div>
{/if}
