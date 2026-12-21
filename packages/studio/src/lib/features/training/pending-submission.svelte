<script lang="ts">
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        managedPendingNotice,
        recoverManagedRun,
        retryPendingManagedRun,
    } from "./managed.ts";

    let { confirmed }: { confirmed?: () => void } = $props();
    const studio = useStudio();
    const notice = $derived(managedPendingNotice(studio.managed));
    const pending = $derived(studio.managed.pending);
    const busy = $derived(!!pending?.operation);

    async function resolve(retry: boolean) {
        const current = pending;
        const onConfirmed = confirmed;
        if (!current || busy || current.epoch !== studio.epoch) return;
        const run = retry
            ? await retryPendingManagedRun(studio)
            : await recoverManagedRun(studio);
        if (run && current.epoch === studio.epoch && studio.connected)
            onConfirmed?.();
    }
</script>

{#if pending && notice}
    {@const id = pending.id}
    <Alert.Root>
        <TriangleAlertIcon />
        <Alert.Title>{notice.title}</Alert.Title>
        <Alert.Description>
            <p>{notice.message}</p>
            <p class="max-w-full min-w-0">
                Run ID <code class="break-all select-all">{id}</code>
            </p>
            <div class="my-2 flex flex-wrap gap-2">
                <ActionButton
                    size="sm"
                    disabled={busy}
                    action={() => resolve(false)}
                >
                    {pending.operation === "checking"
                        ? "Checking…"
                        : "Check status"}
                </ActionButton>
                <ActionButton
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    action={() => resolve(true)}
                >
                    {pending.operation === "retrying"
                        ? "Retrying…"
                        : "Retry same request"}
                </ActionButton>
                <ActionButton
                    variant="ghost"
                    size="sm"
                    requiresConnection={false}
                    action={() =>
                        copyText(
                            studio,
                            id,
                            "Run ID copied. Paste it in Search runs.",
                        )}
                >
                    Copy run ID
                </ActionButton>
            </div>
            <small class="text-xs">{notice.hint}</small>
        </Alert.Description>
    </Alert.Root>
{/if}
