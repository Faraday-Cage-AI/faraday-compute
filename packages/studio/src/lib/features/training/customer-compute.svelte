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
    import TrainingMinimum from "./training-minimum.svelte";
    import { refreshComputeProfile } from "./managed.ts";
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
        mode = "local";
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
    const modes = [
        { id: "create", label: "Create profile" },
        { id: "local", label: "Check file" },
        { id: "connect", label: "Connect operator" },
    ] as const;
    let mode = $state<(typeof modes)[number]["id"]>("create");
    let approval = $state<{ scope: string; method: "sft" | "dpo" }>();
    const scope = $derived(
        JSON.stringify([
            studio.epoch,
            studio.workspaceId,
            studio.workspace?.tenant,
            provider,
            project,
        ]),
    );
    const policy = $derived(
        approval?.scope === scope ? approval.method : "synthetic",
    );
    function resetSetup() {
        mode = "create";
        approval = undefined;
    }
    const cmd = $derived(
        connectCommand(
            provider,
            studio.workspaceId,
            studio.workspace?.tenant ?? "",
            mode,
            project,
            policy,
        ),
    );
    const choices = Object.keys(destinations) as CloudName[];
    let checked = $state(false);
    let refreshId = $state(0);
    const pin = $derived(catalog?.compute?.profile_sha256);

    async function check() {
        checked = false;
        refreshId++;
        const { managed } = studio;
        managed.refreshingProfile = true;
        try {
            checked = await refreshComputeProfile(studio);
        } finally {
            managed.refreshingProfile = false;
        }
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
                    Profile {catalog?.profile} · Project {catalog?.project} · {catalog?.reviewed_sft_only ||
                    catalog?.reviewed_dpo
                        ? catalog.customer_uploads &&
                          !catalog.synthetic_only &&
                          !studio.workspace?.synthetic_only
                            ? catalog.reviewed_dpo
                                ? "Reviewed company examples · SFT and DPO"
                                : "Reviewed company examples · SFT"
                            : setupOnly && catalog.execution === "kubernetes"
                              ? "Synthetic examples only during setup"
                              : catalog.customer_uploads &&
                                  !catalog.synthetic_only
                                ? "Refresh profile to check upload access"
                                : "Company uploads disabled"
                        : catalog?.synthetic_only
                          ? "Synthetic data only"
                          : catalog?.customer_uploads
                            ? "Customer uploads allowed"
                            : "Check data permissions"}
                </p>
                <TrainingMinimum {catalog} inProfile />
                {#if canSetUp && studio.connected && !studio.managed.error && (catalog?.available || setupOnly) && catalog?.project && pin && /^[a-f0-9]{64}$/.test(pin)}
                    {#key JSON.stringify( [studio.epoch, studio.workspaceId, bound.provider, bound.reference_suffix, catalog.project, pin, setupOnly, refreshId, catalog.compute_rate?.instance_types, catalog.compute_rate?.gpu_rates?.region, models.map((m) => m.name), catalog.session_defaults?.sft_model] )}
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
                                        onchange={resetSetup}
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
                            onchange={resetSetup}
                        >
                            <option value="">Choose on the operator</option>
                            {#each projects as p (p)}
                                <option value={p}>{p}</option>
                            {/each}
                        </select>
                    </label>
                    <p class="text-xs text-muted-foreground">
                        {#if project}
                            All setup commands use <strong>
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
                    <div class="space-y-1">
                        <label
                            class="flex cursor-pointer items-center gap-2 font-medium"
                        >
                            <input
                                type="checkbox"
                                checked={policy !== "synthetic"}
                                onchange={(event) => {
                                    approval = event.currentTarget.checked
                                        ? { scope, method: "sft" }
                                        : undefined;
                                    mode = "create";
                                }}
                            />
                            Allow reviewed company examples
                        </label>
                        {#if policy !== "synthetic"}
                            {#if provider === "aws"}
                                <label
                                    class="ml-5 flex cursor-pointer items-center gap-2"
                                >
                                    <input
                                        type="checkbox"
                                        checked={policy === "dpo"}
                                        onchange={(event) => {
                                            approval = {
                                                scope,
                                                method: event.currentTarget
                                                    .checked
                                                    ? "dpo"
                                                    : "sft",
                                            };
                                            mode = "create";
                                        }}
                                    />
                                    Include rejected replies for DPO
                                </label>
                            {/if}
                            <p class="text-xs text-muted-foreground">
                                {#if policy === "dpo"}
                                    Ask the operator to approve both replies for
                                    this project. Pairs use DPO. Single answers
                                    use SFT.
                                {:else}
                                    Your operator must approve this project for
                                    LoRA SFT. Upload prompts and approved
                                    answers only.
                                    {#if provider !== "aws"}Enable jobs before
                                        uploading company data.{/if}
                                {/if}
                            </p>
                        {/if}
                    </div>
                    <section class="min-w-0 space-y-3">
                        <fieldset
                            class="grid grid-cols-3 gap-1 rounded-lg bg-muted p-1 text-xs sm:max-w-lg sm:text-sm"
                        >
                            <legend class="sr-only">Setup command</legend>
                            {#each modes as item (item.id)}
                                <label
                                    class="relative flex min-h-9 min-w-0 cursor-pointer items-center justify-center rounded-md px-1 text-center text-muted-foreground has-checked:bg-background has-checked:font-medium has-checked:text-foreground has-checked:shadow-sm has-focus-visible:ring-2 has-focus-visible:ring-ring"
                                >
                                    <input
                                        class="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                                        type="radio"
                                        name="setup-command"
                                        value={item.id}
                                        bind:group={mode}
                                    />
                                    {item.label}
                                </label>
                            {/each}
                        </fieldset>
                        <p aria-live="polite" class="text-sm">
                            {#if mode === "create"}
                                Run this on your operator. Choose a local model
                                and review the cost before saving <code>
                                    profile.json
                                </code>. Then choose
                                <strong>Connect operator</strong>.
                            {:else if mode === "local"}
                                Run beside <code>profile.json</code> to check
                                the settings offline. Choose
                                <strong>Connect operator</strong> when the check passes.
                            {:else}
                                Run on your operator to verify cloud access and
                                save <code>customer.json</code>. This leaves the
                                GPU off.
                            {/if}
                        </p>
                        <div
                            class="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-center"
                        >
                            <CodeBlock
                                class="min-w-0 flex-1 [overflow-wrap:anywhere] whitespace-pre-wrap"
                                code={cmd}
                            />
                            <ActionButton
                                size="sm"
                                aria-label={mode === "create"
                                    ? "Copy command to create profile"
                                    : mode === "local"
                                      ? "Copy command to check file"
                                      : "Copy command to connect operator"}
                                action={() =>
                                    copyText(studio, cmd, "Command copied.")}
                            >
                                Copy command
                            </ActionButton>
                        </div>
                        {#if mode === "create"}
                            <p class="text-xs text-muted-foreground">
                                {policy === "dpo"
                                    ? "Reviewed uploads · SFT and DPO"
                                    : policy === "sft"
                                      ? "Reviewed uploads · SFT"
                                      : "Synthetic data"} · One GPU per run · No cloud
                                access yet
                            </p>
                        {/if}
                    </section>
                    {#if mode !== "connect" && policy === "synthetic"}
                        <details class="rounded-lg border p-2">
                            <summary class="cursor-pointer font-medium">
                                Set up manually
                            </summary>
                            <div class="mt-2 flex flex-wrap items-center gap-2">
                                <ActionButton
                                    size="sm"
                                    variant="outline"
                                    action={download}
                                >
                                    Download profile.json
                                </ActionButton>
                                <span class="text-xs text-muted-foreground">
                                    Fill in the template on the operator. Keep
                                    credentials out of the file.
                                </span>
                            </div>
                        </details>
                    {/if}
                    {#if provider === "aws"}<AwsPrices />{/if}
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
{/if}
{#if !invalid}
    <CustomerBudget />
{/if}
