<!--
    @component
    How a service uses an application grant: the steps, an access check that calls no
    model, and the request and status commands. The examples contain no secret.
-->
<script lang="ts">
    import CopyIcon from "@lucide/svelte/icons/copy";
    import DownloadIcon from "@lucide/svelte/icons/download";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { applicationCode } from "./access.ts";
    import Disclosure from "./disclosure.svelte";
    import type { InferenceGrant } from "./types.ts";

    let {
        record,
        access = $bindable(false),
    }: { record: InferenceGrant; access?: boolean } = $props();

    const studio = useStudio();

    const generated = $derived.by(() => {
        try {
            return {
                code: applicationCode(studio.endpoints, record, access),
                error: "",
            };
        } catch (error) {
            return {
                code: null,
                error: error instanceof Error ? error.message : String(error),
            };
        }
    });

    const copied = "Example copied. It contains no credential secret.";

    function copy(name: "check" | "call" | "status") {
        const code = generated.code?.[name];
        if (!code) throw new Error(generated.error);
        return copyText(studio, code, copied);
    }

    function downloadPython() {
        if (!generated.code) throw new Error(generated.error);
        studio.saveBlob(
            new Blob([generated.code.python], { type: "text/plain" }),
            "faraday_inference.py",
        );
    }

    function downloadBody() {
        const body = applicationCode(studio.endpoints, record).body;
        studio.saveBlob(
            new Blob([body + "\n"], { type: "application/json" }),
            "request.json",
        );
    }
</script>

<section class="flex flex-col gap-3">
    <h3 class="text-sm font-medium">Use it from your service</h3>
    <ol class="flex list-decimal flex-col gap-2 pl-5 text-sm">
        <li>
            Save the credential in your secret manager as <code>
                FARADAY_INFERENCE_TOKEN
            </code>.
        </li>
        <li>
            Check access from the service’s network. This does not call a model.
        </li>
        <li>
            Send an approved request with a fresh UUID. Keep that ID if the
            connection is interrupted.
        </li>
    </ol>
    <div>
        <Button
            variant="outline"
            aria-pressed={access}
            onclick={() => (access = !access)}
        >
            Company access headers: {access ? "on" : "off"}
        </Button>
    </div>
    <p class="text-xs text-muted-foreground">
        {#if access}
            Use only an already approved machine-access policy. Set <code>
                CF_ACCESS_CLIENT_ID
            </code>
            and <code>CF_ACCESS_CLIENT_SECRET</code> in the service environment.
        {:else}
            Company browser sign-in does not authenticate a service. Enable
            these headers only for an approved machine-access route.
        {/if}
        Keep credentials out of frontend code.
    </p>
    {#if generated.error}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>{generated.error}</Alert.Title>
        </Alert.Root>
    {/if}
    {#if generated.code}
        {@const code = generated.code}
        <h4 class="text-sm font-medium">Check access</h4>
        <CodeBlock code={code.check} />
        <div class="flex flex-wrap gap-2">
            <ActionButton
                variant="outline"
                requiresConnection={false}
                action={() => copy("check")}
            >
                <CopyIcon data-icon="inline-start" />
                Copy access check
            </ActionButton>
            <Button variant="outline" onclick={downloadPython}>
                <DownloadIcon data-icon="inline-start" />
                Download Python example
            </Button>
        </div>
        <Disclosure title="Call a model and check its outcome">
            <p class="text-sm">
                Each admitted call can incur provider charges. The example caps
                output at 128 tokens or the lower application limit. Save the
                JSON as <code>request.json</code> and replace the example text before
                sending.
            </p>
            <CodeBlock code={code.body} />
            <div>
                <Button variant="outline" onclick={downloadBody}>
                    <DownloadIcon data-icon="inline-start" />
                    Download request.json
                </Button>
            </div>
            <CodeBlock code={code.call} />
            <div>
                <ActionButton
                    variant="outline"
                    requiresConnection={false}
                    action={() => copy("call")}
                >
                    <CopyIcon data-icon="inline-start" />
                    Copy request command
                </ActionButton>
            </div>
            <p class="text-sm">
                After a timeout, check the original request. Reusing its ID
                cannot replay an answer; an existing ID returns 409. A new ID
                can incur another charge. Ask the operator to review a pending
                or unknown outcome.
            </p>
            <CodeBlock code={code.status} />
            <div>
                <ActionButton
                    variant="outline"
                    requiresConnection={false}
                    action={() => copy("status")}
                >
                    <CopyIcon data-icon="inline-start" />
                    Copy status check
                </ActionButton>
            </div>
        </Disclosure>
    {/if}
</section>
