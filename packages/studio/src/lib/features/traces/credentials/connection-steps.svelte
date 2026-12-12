<!--
    @component
    How a service connects with an application credential: the setup steps, the
    connection check and the SDK setup that matches the credential's capture policy.
-->
<script lang="ts">
    import CopyIcon from "@lucide/svelte/icons/copy";
    import DownloadIcon from "@lucide/svelte/icons/download";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { credentialSdkExample } from "#lib/codegen/trace-credentials.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { TraceCredential } from "../types.ts";
    import DeliveryChoice from "./delivery-choice.svelte";
    import { captureFilename, traceFieldLabels } from "./logic.ts";
    import { openTraceConnection } from "./open.ts";

    let { record }: { record: TraceCredential } = $props();

    const studio = useStudio();
    let recover = $state(false);
    const code = $derived(credentialSdkExample(record, recover));
</script>

<section class="flex flex-col gap-3">
    <h3 class="text-sm font-medium">Connect your service</h3>
    <ol class="flex list-decimal flex-col gap-2 pl-5 text-sm">
        <li>
            Install from your Faraday Compute checkout with <code>
                uv pip install .
            </code>. Store the credential as <code>FARADAY_TRACE_TOKEN</code> in your
            service's secret manager.
        </li>
        <li>
            Set <code>FARADAY_TRACE_ORIGIN</code> to an approved private HTTPS operator
            origin. Company browser sign-in does not authenticate an application.
            Cloudflare-protected origins also need an approved service-access policy
            and its separate client ID and secret.
        </li>
        <li>
            Check the connection from your service before capturing work. The
            check sends no trace content.
        </li>
        <li>
            Wrap application code with the SDK. Check delivery counters before
            relying on coverage.
        </li>
    </ol>
    <div>
        <Button onclick={() => openTraceConnection(studio, record)}>
            Check connection
        </Button>
    </div>
    <p class="text-xs text-muted-foreground">
        {record.capture.consent
            ? `This policy allows ${traceFieldLabels(record.capture.consent.fields)}. Other selectors are skipped. The example uses a synthetic order; replace the fixture with your approved application code.`
            : "This policy records timing and outcome only. No application content is selected."}
    </p>
    <DeliveryChoice bind:recover />
    <CodeBlock class="max-h-96" {code} />
    <div class="flex flex-wrap gap-2">
        <ActionButton
            variant="outline"
            requiresConnection={false}
            action={() =>
                copyText(
                    studio,
                    code,
                    "Setup code copied. It contains no credential secret.",
                )}
        >
            <CopyIcon data-icon="inline-start" />
            Copy setup code
        </ActionButton>
        <Button
            variant="outline"
            onclick={() =>
                studio.saveJson(record.capture, captureFilename(record))}
        >
            <DownloadIcon data-icon="inline-start" />
            Download capture policy
        </Button>
    </div>
    <p class="text-xs text-muted-foreground">
        Tool decorators attach to the same workload's active observed function.
        Keep calls sequential and await them before returning; incomplete or
        overlapping tool captures omit content. Use one client per process and
        close it at shutdown. Examples still require human review before
        training.
    </p>
</section>
