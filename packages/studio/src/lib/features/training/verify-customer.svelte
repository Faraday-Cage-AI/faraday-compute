<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import type { ManagedCatalogModel } from "./types.ts";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import GPUQuotaTable from "./gpu-quotas.svelte";
    import { readQuotas, type GPUQuotas } from "./gpu-quotas.ts";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { sameOwner, type CustomerCompute } from "./customer-compute.ts";

    let {
        owner,
        models,
        profile,
        project,
    }: {
        owner: CustomerCompute;
        models: ManagedCatalogModel[];
        profile: string;
        project: string;
    } = $props();
    const studio = useStudio();
    const defaultModel = $derived(
        studio.managed.catalog?.session_defaults?.sft_model,
    );
    let choice = $state("");
    const model = $derived(
        choice ||
            models.find((m) => m.name === defaultModel)?.name ||
            models.find((m) => m.kind === "causal-lm")?.name ||
            models[0]?.name ||
            "",
    );
    let status = $state<
        | "idle"
        | "checking"
        | "verified"
        | "failed"
        | "unavailable"
        | "oversized"
        | "unsupported"
    >("idle");
    let time = $state("");
    let report = $state<GPUQuotas>();
    let checkingQuotas = $state(false);
    const policy = $derived(
        /^(home|ws-[a-f0-9]{16})$/.test(owner.workspace) &&
            /^[a-f0-9]{64}$/.test(profile)
            ? `faraday managed quota-policy ./customer.json --workspace ${owner.workspace} --profile-sha256 ${profile}`
            : "",
    );
    const install = $derived(
        /^(home|ws-[a-f0-9]{16})$/.test(owner.workspace) &&
            /^[a-f0-9]{64}$/.test(profile) &&
            /^[a-z][a-z0-9-]{0,62}$/.test(model)
            ? `faraday managed install-model ./customer.json --workspace ${owner.workspace} --profile-sha256 ${profile} --model ${model} --source ./model`
            : "",
    );
    const aws = $derived(owner.provider === "aws");
    const privateCluster = $derived(owner.provider === "kubernetes");
    const checks = $derived(
        aws
            ? [
                  "workload_identity",
                  "bucket_owner",
                  "bucket_region",
                  "public_access_block",
                  "encryption",
              ]
            : [
                  "tenant_namespace",
                  "shared_volume",
                  ...(privateCluster ? [] : ["gpu_pool_accounts"]),
              ],
    );

    async function verify(quotas: boolean) {
        if (status === "checking") return;
        checkingQuotas = quotas;
        report = undefined;
        status = "checking";
        time = "";
        const selected = model;
        try {
            const result = await studio.api<{
                status: string;
                customer_compute: CustomerCompute;
                customer_setup_only?: true;
                project: string;
                profile_sha256: string;
                checks: string[];
                checked_at: string;
                model_files?: { model: string; status: string };
                gpu_quotas?: unknown;
            }>("/v1/managed-runs/verify-connection", {
                method: "POST",
                body:
                    selected || quotas
                        ? JSON.stringify({
                              ...(selected ? { model: selected } : {}),
                              ...(quotas ? { gpu_quotas: true } : {}),
                          })
                        : undefined,
                headers: { "X-Faraday-Profile-SHA256": profile },
                timeoutMs: 90000,
            });
            if (
                selected !== model ||
                !sameOwner(studio.managed.catalog, result) ||
                result.customer_setup_only !==
                    studio.managed.catalog?.customer_setup_only ||
                result.profile_sha256 !== profile ||
                result.project !== project ||
                JSON.stringify(result.checks) !== JSON.stringify(checks) ||
                typeof result.checked_at !== "string" ||
                !Number.isFinite(Date.parse(result.checked_at))
            )
                throw new Error("Unexpected connection response");
            const limits = quotas
                ? readQuotas(
                      result.gpu_quotas,
                      studio.managed.catalog?.compute_rate,
                  )
                : undefined;
            const files = result.model_files;
            if (selected && !files) {
                status = "unsupported";
                return;
            }
            if (files && (!selected || files.model !== selected))
                throw new Error("Wrong model");
            if (
                files &&
                (files.status === "unavailable" ||
                    files.status === "oversized") &&
                result.status === "model_unavailable"
            ) {
                report = limits;
                status = files.status;
                return;
            }
            if (
                result.status !== "verified" ||
                (files && files.status !== "present")
            )
                throw new Error("Unexpected model check");
            time = timestamp(result.checked_at);
            report = limits;
            status = "verified";
        } catch {
            status = "failed";
        }
    }
</script>

<div class="grid min-w-0 justify-items-start gap-2 rounded-md border p-3">
    <div class="flex max-w-full min-w-0 flex-wrap items-center gap-2">
        {#if models.length > 1}
            <label class="flex max-w-full min-w-0 items-center gap-2">
                <span>Model</span>
                <select
                    class="h-8 w-52 min-w-0 rounded-md border bg-background px-2"
                    aria-label="Model to check"
                    value={model}
                    disabled={status === "checking"}
                    onchange={(event) => {
                        choice = event.currentTarget.value;
                        report = undefined;
                        status = "idle";
                    }}
                >
                    {#each models as item (item.name)}<option value={item.name}>
                            {item.name}{item.kind === "reward-model"
                                ? " (reward)"
                                : ""}
                        </option>{/each}
                </select>
            </label>
        {:else if model}
            <span class="min-w-0 font-medium break-all">{model}</span>
        {/if}
        <ActionButton
            variant="outline"
            size="sm"
            disabled={status === "checking"}
            action={() => verify(false)}
        >
            {status === "checking" && !checkingQuotas
                ? "Checking…"
                : "Verify connection"}
        </ActionButton>
        {#if aws && studio.managed.catalog?.compute_rate?.instance_types?.length}
            <ActionButton
                variant="outline"
                size="sm"
                disabled={status === "checking"}
                action={() => verify(true)}
            >
                {status === "checking" && checkingQuotas
                    ? "Checking quotas…"
                    : "Check GPU quotas"}
            </ActionButton>
        {/if}
    </div>
    {#if status === "unavailable" || status === "oversized"}
        <p role="alert" class="text-sm text-destructive">
            {#if status === "oversized"}
                A model file exceeds 5 GiB. Use smaller shards for SageMaker or
                choose another model.
            {:else}
                Model files are missing or incomplete. Restore the approved
                snapshot{models.length > 1 ? " or choose another model" : ""}.
            {/if}
        </p>
    {:else if status === "unsupported"}
        <p role="alert">
            Model check unavailable. Check the operator version and try again.
        </p>
    {:else if status === "failed"}
        <p class="text-sm text-destructive" role="alert">
            {#if checkingQuotas}
                GPU quotas unverified. Refresh the profile and check the
                operator version, or verify the connection separately.
            {:else}
                Connection unverified. Refresh the profile and check
                {aws
                    ? "the AWS role and private bucket settings"
                    : "the cluster context, namespace and shared volume"}
                with your operator.
            {/if}
        </p>
    {:else}
        <p role="status" class="text-xs text-muted-foreground">
            {#if status === "verified"}
                {aws
                    ? "AWS role, bucket owner, region, public access blocks and encryption verified"
                    : privateCluster
                      ? "Namespace and shared volume verified"
                      : "Namespace, shared volume and GPU pool accounts verified"}
                {model ? " · Model files found" : ""} · {time}
            {:else if status === "checking"}
                Checking with your provider…
            {:else}
                Check {aws
                    ? "the AWS role and bucket settings"
                    : privateCluster
                      ? "the namespace and shared volume"
                      : "the namespace, shared volume and GPU pool accounts"}{model
                    ? " and model files"
                    : ""} without starting a GPU.
            {/if}
        </p>
    {/if}
    {#if report}
        <GPUQuotaTable {report} {policy} />
    {/if}
    {#if status === "unavailable" && install}
        <details class="w-full min-w-0 text-xs">
            <summary class="cursor-pointer font-medium text-primary">
                Install on the operator
            </summary>
            <div class="mt-2 grid min-w-0 gap-2">
                <p>
                    Run beside <code>customer.json</code> on the operator.
                    Replace <code>./model</code> with the approved local snapshot
                    directory. This verifies the files and copies them to the shared
                    mount. Existing files are never replaced.
                </p>
                <CodeBlock
                    class="[overflow-wrap:anywhere] whitespace-pre-wrap"
                    code={install}
                />
                <div>
                    <ActionButton
                        size="sm"
                        variant="outline"
                        action={() =>
                            copyText(studio, install, "Command copied.")}
                    >
                        Copy install command
                    </ActionButton>
                </div>
                <p>
                    When the copy finishes, select <strong>
                        Verify connection
                    </strong> again.
                </p>
            </div>
        </details>
    {/if}
    {#if status === "verified"}
        <p class="text-xs text-muted-foreground">
            GPU availability and credits remain unconfirmed.
        </p>
        {#if studio.managed.catalog?.customer_setup_only}
            <div class="space-y-1 border-t pt-2 text-xs">
                <p class="font-medium">Next step for your operator</p>
                <p>
                    Review isolation, rates and spending limits. When approved,
                    set <code>FARADAY_APPLY_ENABLED=true</code> on this
                    dedicated operator and restart it. Select
                    <strong>Refresh profile</strong>
                    and verify the account again.
                </p>
            </div>
        {/if}
    {/if}
</div>
