<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { sameOwner, type CustomerCompute } from "./customer-compute.ts";

    let {
        owner,
        profile,
        project,
    }: {
        owner: CustomerCompute;
        profile: string;
        project: string;
    } = $props();
    const studio = useStudio();
    let status = $state<"idle" | "checking" | "verified" | "failed">("idle");
    let time = $state("");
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

    async function verify() {
        status = "checking";
        time = "";
        try {
            const result = await studio.api<{
                status: string;
                customer_compute: CustomerCompute;
                project: string;
                profile_sha256: string;
                checks: string[];
                checked_at: string;
            }>("/v1/managed-runs/verify-connection", {
                method: "POST",
                headers: { "X-Faraday-Profile-SHA256": profile },
                timeoutMs: 90000,
            });
            if (
                result.status !== "verified" ||
                !sameOwner(studio.managed.catalog, result) ||
                result.profile_sha256 !== profile ||
                result.project !== project ||
                JSON.stringify(result.checks) !== JSON.stringify(checks) ||
                typeof result.checked_at !== "string" ||
                !Number.isFinite(Date.parse(result.checked_at))
            )
                throw new Error("Unexpected connection response");
            time = timestamp(result.checked_at);
            status = "verified";
        } catch {
            status = "failed";
        }
    }
</script>

<div class="grid justify-items-start gap-2 rounded-md border p-3">
    <ActionButton variant="outline" size="sm" action={verify}>
        {status === "checking" ? "Checking…" : "Verify connection"}
    </ActionButton>
    {#if status === "failed"}
        <p class="text-sm text-destructive" role="alert">
            Connection unverified. Refresh the profile and check
            {aws
                ? "the AWS role and private bucket settings"
                : "the cluster context, namespace and shared volume"}
            with your operator.
        </p>
    {:else}
        <p role="status" class="text-xs text-muted-foreground">
            {#if status === "verified"}
                {aws
                    ? "AWS role, bucket owner, region, public access blocks and encryption verified"
                    : privateCluster
                      ? "Namespace and shared volume verified"
                      : "Namespace, shared volume and GPU pool accounts verified"}
                · {time}
            {:else if status === "checking"}
                Checking with your provider…
            {:else}
                Check {aws
                    ? "the AWS role and bucket settings"
                    : privateCluster
                      ? "the namespace and shared volume"
                      : "the namespace, shared volume and GPU pool accounts"} without
                starting a GPU.
            {/if}
        </p>
    {/if}
    {#if status === "verified"}
        <p class="text-xs text-muted-foreground">
            GPU availability and credits remain unconfirmed.
        </p>
    {/if}
</div>
