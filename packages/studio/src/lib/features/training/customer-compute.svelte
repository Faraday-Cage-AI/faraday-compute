<script lang="ts">
    import Cloud from "@lucide/svelte/icons/cloud";
    import ChevronDown from "@lucide/svelte/icons/chevron-down";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { savedUploads } from "../data/saved-uploads.ts";
    import { useStudio } from "#lib/state/context.ts";
    import AwsPrices from "./aws-prices.svelte";
    import CustomerBudget from "./customer-budget.svelte";
    import VerifyCustomer from "./verify-customer.svelte";
    import { refreshManagedRuns } from "./managed.ts";
    import { isCatalogModel } from "./run-request.ts";
    import {
        type CloudName,
        connectCommand,
        profileTemplate,
        destinations,
        displayAccount,
        sameOwner,
    } from "./customer-compute.ts";

    const studio = useStudio();
    const projects = $derived(
        [
            ...new Set(savedUploads(studio.workspace).map((d) => d.project)),
        ].sort(),
    );
    let project = $state("");
    const stale = $derived(!!project && !projects.includes(project));
    function download() {
        if (!cmd || !studio.workspace || stale) return;
        const json = profileTemplate(
            provider,
            studio.workspace.tenant,
            project,
        );
        studio.saveBlob(
            new Blob([json], { type: "application/json" }),
            "profile.json",
        );
    }
    const catalog = $derived(studio.managed.catalog);
    const bound = $derived(catalog?.customer_compute);
    const setupOnly = $derived(
        catalog?.customer_setup_only === true && catalog.available === false,
    );
    let panel = $state<HTMLDetailsElement>();
    $effect(() => {
        if (panel && setupOnly) panel.open = true;
    });
    const models = $derived((catalog?.models ?? []).filter(isCatalogModel));
    const invalid = $derived(
        (catalog?.customer_setup_only !== undefined &&
            (!bound || !setupOnly)) ||
            !sameOwner(catalog) ||
            (bound && bound.workspace !== studio.workspaceId),
    );
    const canSetUp = $derived(studio.workspace?.workspace_role !== "viewer");
    let provider = $state<CloudName>("aws");
    let mode = $state<"local" | "connect">("local");
    const cmd = $derived(
        connectCommand(
            provider,
            studio.workspaceId,
            studio.workspace?.tenant ?? "",
            mode,
            project,
        ),
    );
    const choices = Object.keys(destinations) as CloudName[];
    let checked = $state(false);
    let refreshId = $state(0);
    const pin = $derived(catalog?.compute?.profile_sha256);

    async function check() {
        checked = false;
        refreshId++;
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
        bind:this={panel}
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
                    ? setupOnly
                        ? "Setup only"
                        : catalog?.available
                          ? "Configured"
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
                {#if setupOnly}
                    <p role="status">
                        Training and serving are off. {canSetUp
                            ? "Check the account and model files before enabling jobs."
                            : "Your operator can verify the connection."}
                    </p>
                {:else}
                    <p>
                        Training and serving use your account. {bound.provider ===
                        "kubernetes"
                            ? "Your cluster operator manages costs."
                            : "Your provider determines which credits apply."} Limits
                        use the full estimated cost.
                    </p>
                {/if}
                <p class="text-xs break-words text-muted-foreground">
                    Profile {catalog?.profile} · Project {catalog?.project} · {catalog?.synthetic_only
                        ? "Synthetic data only"
                        : catalog?.customer_uploads
                          ? "Customer uploads allowed"
                          : "Check data permissions"}
                </p>
                {#if canSetUp && studio.connected && !studio.managed.error && (catalog?.available || setupOnly) && catalog?.project && pin && /^[a-f0-9]{64}$/.test(pin)}
                    {#key JSON.stringify( [studio.epoch, studio.workspaceId, bound.provider, bound.reference_suffix, catalog.project, pin, setupOnly, refreshId, models.map((m) => m.name), catalog.session_defaults?.sft_model] )}
                        <VerifyCustomer
                            owner={bound}
                            {models}
                            profile={pin}
                            project={catalog.project}
                        />
                    {/key}
                {/if}
                {#if bound.provider === "aws" && (canSetUp || catalog?.compute_rate?.gpu_rates)}
                    <AwsPrices connected rate={catalog?.compute_rate} />
                {/if}
                {#if !catalog?.available && !setupOnly}<p role="status">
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
                                        onchange={() => (mode = "local")}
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
                        Match <code>FARADAY_KUBE_CONTEXT</code> and mount the
                        shared volume. Verify isolation before confirming
                        <code>network_policy_verified</code>
                        in the profile and
                        <code>FARADAY_NETWORK_POLICY_VERIFIED</code> on the operator.
                    </p>{/if}
                {#if projects.length || project}
                    <label class="grid max-w-md gap-1">
                        <span class="font-medium">Project for training</span>
                        <select
                            aria-label="Project for training"
                            class="h-9 min-w-0 rounded-md border bg-background px-2"
                            bind:value={project}
                        >
                            <option value="">Set in profile.json</option>
                            {#each projects as p (p)}
                                <option value={p}>{p}</option>
                            {/each}
                        </select>
                    </label>
                    <p class="text-xs text-muted-foreground">
                        {#if project}
                            The profile and both commands use <strong>
                                {project}
                            </strong>. Your examples stay in this workspace.
                        {:else}
                            To use saved examples, choose their project.
                            Evaluations saved before setup use <strong>
                                workspace
                            </strong>.
                        {/if}
                    </p>
                {/if}
                {#if stale}
                    <p role="alert">
                        Saved projects changed. Choose the project again.
                    </p>
                {:else if cmd}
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
                            <fieldset class="flex flex-wrap gap-3">
                                <legend class="sr-only">Setup command</legend>
                                <label
                                    class="flex cursor-pointer items-center gap-1.5"
                                >
                                    <input
                                        class="accent-primary"
                                        type="radio"
                                        name="setup-command"
                                        value="local"
                                        bind:group={mode}
                                    />
                                    Check file
                                </label>
                                <label
                                    class="flex cursor-pointer items-center gap-1.5"
                                >
                                    <input
                                        class="accent-primary"
                                        type="radio"
                                        name="setup-command"
                                        value="connect"
                                        bind:group={mode}
                                    />
                                    Connect operator
                                </label>
                            </fieldset>
                            <ActionButton
                                size="sm"
                                variant="outline"
                                aria-label={mode === "local"
                                    ? "Copy command to check file"
                                    : "Copy command to connect operator"}
                                action={() =>
                                    copyText(studio, cmd, "Command copied.")}
                            >
                                Copy command
                            </ActionButton>
                        </div>
                        <p class="text-xs text-muted-foreground">
                            {#if mode === "local"}
                                Run beside <code>profile.json</code>. This
                                checks the file offline. Choose
                                <strong>Connect operator</strong> when it passes.
                            {:else}
                                Run on your dedicated operator. This checks
                                cloud access and saves <code>
                                    customer.json
                                </code> without starting a GPU.
                            {/if}
                        </p>
                        <CodeBlock
                            class="[overflow-wrap:anywhere] whitespace-pre-wrap"
                            code={cmd}
                        />
                    </section>
                    {#if mode === "connect"}
                        <p>
                            Mount <code>customer.json</code> read-only, point
                            <code>FARADAY_MANAGED_PROFILE</code> to it and
                            restart the operator. For a new setup, keep
                            <code>FARADAY_APPLY_ENABLED=false</code>. Refresh
                            here to check the account and model before enabling
                            jobs.
                        </p>
                    {/if}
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
                    {bound ? "Refresh profile" : "Refresh connection"}
                </ActionButton>
            </div>
        </div>
    </details>
    <CustomerBudget />
{/if}
