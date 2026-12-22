<script lang="ts">
    import Cloud from "@lucide/svelte/icons/cloud";
    import ChevronDown from "@lucide/svelte/icons/chevron-down";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import AwsPrices from "./aws-prices.svelte";
    import CustomerBudget from "./customer-budget.svelte";
    import { refreshManagedRuns } from "./managed.ts";
    import {
        type CloudName,
        connectCommand,
        profileTemplate,
        destinations,
        displayAccount,
        sameOwner,
    } from "./customer-compute.ts";

    const studio = useStudio();
    function download() {
        if (!cmd || !studio.workspace) return;
        const json = profileTemplate(provider, studio.workspace.tenant);
        studio.saveBlob(
            new Blob([json], { type: "application/json" }),
            "profile.json",
        );
    }
    const catalog = $derived(studio.managed.catalog);
    const bound = $derived(catalog?.customer_compute);
    const invalid = $derived(
        !sameOwner(catalog) ||
            (bound && bound.workspace !== studio.workspaceId),
    );
    const canSetUp = $derived(studio.workspace?.workspace_role !== "viewer");
    let provider = $state<CloudName>("aws");
    const cmd = $derived(
        connectCommand(
            provider,
            studio.workspaceId,
            studio.workspace?.tenant ?? "",
        ),
    );
    const choices = Object.keys(destinations) as CloudName[];
    let checked = $state(false);

    async function check() {
        checked = false;
        await refreshManagedRuns(studio);
        checked = true;
    }
</script>

{#if invalid}
    <p class="text-sm text-destructive" role="alert">
        Compute identity changed. Refresh the workspace before training.
    </p>
{:else if bound || canSetUp}
    <details
        class="group min-w-0 overflow-hidden rounded-lg border bg-card text-sm"
    >
        <summary
            class="flex cursor-pointer list-none flex-wrap items-center gap-x-2 gap-y-1 px-4 py-3 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
        >
            <Cloud
                class="size-4 shrink-0 text-muted-foreground"
                aria-hidden="true"
            />
            <span class="font-medium">
                {bound ? displayAccount(bound) : "Bring your own compute"}
            </span>
            <span class="text-xs text-muted-foreground">
                {bound
                    ? catalog?.available
                        ? "Connected"
                        : "Unavailable"
                    : "Use your cloud account"}
            </span>
            <ChevronDown
                class="ml-auto size-4 shrink-0 group-open:rotate-180"
                aria-hidden="true"
            />
        </summary>
        <div
            class="flex min-w-0 flex-col gap-3 border-t p-4 [overflow-wrap:anywhere]"
        >
            {#if bound}
                <p>
                    Training and serving use your account. {bound.provider ===
                    "kubernetes"
                        ? "Your cluster operator manages costs."
                        : "Your provider determines which credits apply."} Limits
                    use the full estimated cost.
                </p>
                <p class="text-xs break-words text-muted-foreground">
                    Profile {catalog?.profile} · Project {catalog?.project} · {catalog?.synthetic_only
                        ? "Synthetic data only"
                        : catalog?.customer_uploads
                          ? "Customer uploads allowed"
                          : "Check data permissions"}
                </p>
                {#if bound.provider === "aws" && (canSetUp || catalog?.compute_rate?.gpu_rates)}
                    <AwsPrices connected rate={catalog?.compute_rate} />
                {/if}
                {#if !catalog?.available}<p role="status">
                        This connection is unavailable. Jobs stay on this
                        account. Check the operator before trying again.
                    </p>{/if}
            {:else}
                <fieldset class="min-w-0">
                    <legend class="mb-2 font-medium">
                        Where should training run?
                    </legend>
                    <div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
                        {#each choices as key (key)}
                            <label
                                class="flex min-w-0 cursor-pointer flex-col gap-1 rounded-md border px-3 py-2 has-checked:border-primary has-checked:bg-primary/5 has-focus-visible:ring-2 has-focus-visible:ring-ring"
                            >
                                <span
                                    class="flex flex-wrap items-center gap-2 font-medium"
                                >
                                    <input
                                        type="radio"
                                        class="size-3.5 accent-primary"
                                        name="cloud-choice"
                                        bind:group={provider}
                                        value={key}
                                    />
                                    {destinations[key].name}
                                </span>
                                <span class="text-xs text-muted-foreground">
                                    {destinations[key].service}
                                </span>
                            </label>
                        {/each}
                    </div>
                </fieldset>
                <p>{destinations[provider].setup}</p>
                {#if provider !== "aws"}<p class="text-muted-foreground">
                        Set FARADAY_KUBE_CONTEXT on the operator. Verify network
                        isolation and mount the shared volume first.
                    </p>{/if}
                {#if cmd}
                    <div class="flex flex-wrap items-center gap-2">
                        <ActionButton
                            size="sm"
                            variant="outline"
                            action={download}
                        >
                            Download profile.json
                        </ActionButton>
                        <span class="text-xs text-muted-foreground">
                            Fill in the model, infrastructure and spend limit.
                            Keep credentials out of this file.
                        </span>
                    </div>
                    {#if provider === "aws"}<AwsPrices />{/if}
                    <section class="min-w-0 space-y-2">
                        <div
                            class="flex flex-wrap items-center justify-between gap-2"
                        >
                            <h3 class="font-medium">Check the connection</h3>
                            <ActionButton
                                size="sm"
                                variant="outline"
                                aria-label="Copy command Check the connection"
                                action={() =>
                                    copyText(studio, cmd, "Command copied.")}
                            >
                                Copy command
                            </ActionButton>
                        </div>
                        <p class="text-xs text-muted-foreground">
                            Run on your dedicated operator. This checks the
                            profile without starting a GPU.
                        </p>
                        <CodeBlock
                            class="break-all whitespace-pre-wrap"
                            code={cmd}
                        />
                    </section>
                    <p>
                        Mount <code>customer.json</code> read-only, point
                        <code>FARADAY_MANAGED_PROFILE</code> to it and restart the
                        operator. Refresh here to confirm the account.
                    </p>
                {:else}
                    <p role="status">
                        Reconnect to confirm this workspace before setting up
                        compute.
                    </p>
                {/if}
                <p class="text-xs text-muted-foreground">
                    Setup leaves your current destination unchanged. Your
                    provider determines which credits apply.
                </p>
                {#if studio.managed.error}
                    <p role="alert">
                        Could not check this workspace. Refresh the connection
                        to try again.
                    </p>
                {:else if checked}<p role="status">
                        No customer account connected to this workspace yet.
                    </p>{/if}
            {/if}
            <div>
                <ActionButton variant="outline" size="sm" action={check}>
                    Refresh connection
                </ActionButton>
            </div>
        </div>
    </details>
    <CustomerBudget />
{/if}
