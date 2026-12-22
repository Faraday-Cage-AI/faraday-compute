<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        displayAccount,
        type CustomerCompute,
    } from "../training/customer-compute.ts";

    let {
        account,
        pin,
        disabled,
    }: { account: CustomerCompute; pin: string; disabled: boolean } = $props();
    const studio = useStudio();
    let manual = $state(false);
    const command = $derived(
        "faraday managed workspace-budget --workspace " +
            account.workspace +
            " --profile-sha256 " +
            pin,
    );
    async function copy() {
        if (disabled || account.workspace !== studio.workspaceId) return;
        try {
            await copyText(studio, command, "Budget check copied");
            manual = false;
        } catch {
            manual = true;
        }
    }
</script>

<div class="my-1 flex flex-wrap items-center justify-between gap-2">
    <p class="text-balance">{displayAccount(account)}</p>
    <Button
        type="button"
        variant="outline"
        size="sm"
        title="Check this workspace and profile on your operator without changing limits"
        {disabled}
        onclick={copy}
    >
        Copy budget check
    </Button>
</div>
{#if manual && !disabled}
    <p role="status">Copy this read-only command to your operator.</p>
    <code class="block rounded bg-muted p-2 text-xs select-all">{command}</code>
{/if}
