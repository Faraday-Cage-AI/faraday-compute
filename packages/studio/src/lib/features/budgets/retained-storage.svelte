<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { budgetMoney } from "#lib/format/index.ts";
    import { archiveSize, storageRate } from "#lib/features/models/storage.ts";
    import { managedMicros } from "#lib/features/training/managed.ts";
    import { amountPattern, archiveMicros, decimal } from "./budget.ts";

    let {
        reserve,
        active,
        onuse,
    }: {
        reserve: string;
        active: () => boolean;
        onuse: (amount: string) => void;
    } = $props();
    const studio = useStudio();
    const kinds = {
        snapshots: "Source snapshots",
        datasets: "Datasets",
        environments: "Environments",
        checkpoints: "Private checkpoints",
        receipts: "Checkpoint receipts",
    };
    const keys = Object.keys(kinds) as (keyof typeof kinds)[];
    type Size = { bytes: number; files: number };
    type Report = Size &
        Record<keyof typeof kinds, Size> & { measured_at: string };
    let report = $state.raw<Report>();
    let busy = $state(false);
    let failed = $state(false);
    let rate = $state("");
    const lifetime = new AbortController();
    onDestroy(() => lifetime.abort());

    async function measure() {
        if (busy || !active()) return;
        const { signal } = lifetime;
        busy = true;
        failed = false;
        report = undefined;
        try {
            const result = await studio.api<Report>(
                "/v1/workspace-budget/storage",
                { signal },
            );
            if (signal.aborted || !active()) return;
            for (const field of ["bytes", "files"] as const) {
                if (
                    !Number.isSafeInteger(result[field]) ||
                    !keys.every(
                        (k) =>
                            Number.isSafeInteger(result[k][field]) &&
                            result[k][field] >= 0,
                    ) ||
                    keys.reduce((n, k) => n + result[k][field], 0) !==
                        result[field]
                )
                    throw new Error("Incomplete measurement");
            }
            if (!Number.isFinite(Date.parse(result.measured_at)))
                throw new Error("Missing measurement date");
            report = result;
        } catch {
            if (!signal.aborted && active()) failed = true;
        } finally {
            if (!signal.aborted) busy = false;
        }
    }

    const cost = $derived(
        report && storageRate(rate) ? archiveMicros(report.bytes, rate) : null,
    );
    const amount = $derived(
        cost === null
            ? ""
            : decimal(
                  String(cost / 1000000n) +
                      "." +
                      String(cost % 1000000n).padStart(6, "0"),
              ),
    );
    const valid = new RegExp("^" + amountPattern + "$");
    const covered = $derived(
        cost !== null && valid.test(reserve) && managedMicros(reserve) >= cost,
    );
</script>

<div class="mt-2 min-w-0">
    <Button
        variant="outline"
        size="sm"
        type="button"
        disabled={busy}
        onclick={measure}
    >
        {busy ? "Measuring…" : report ? "Measure again" : "Measure storage"}
    </Button>
    {#if failed}
        <p role="alert" class="mt-2 text-sm text-destructive">
            Could not measure all files. Try again or ask the operator to check
            storage.
        </p>
    {:else if report}
        <div
            class="mt-3 grid min-w-0 gap-3 rounded-md border bg-muted/30 p-3 text-sm"
        >
            <div>
                <p role="status" class="font-medium">
                    {archiveSize(report.bytes)} on disk
                </p>
                <p class="text-xs text-muted-foreground">
                    {report.files.toLocaleString()}
                    {report.files === 1 ? "file" : "files"} · {new Date(
                        report.measured_at,
                    ).toLocaleString()}
                </p>
            </div>
            <dl class="grid gap-1 text-xs">
                {#each keys as key (key)}
                    <div class="flex flex-wrap justify-between gap-x-2">
                        <dt>{kinds[key]}</dt>
                        <dd class="tabular-nums">
                            {archiveSize(report[key].bytes)}
                        </dd>
                    </div>
                {/each}
            </dl>
            <p class="text-xs text-muted-foreground">
                Logical file sizes include withdrawn uploads still on disk.
                Model archives are separate.
            </p>
            {#if report.bytes > 0}
                <label class="grid min-w-0 gap-2 font-medium">
                    Volume rate (USD per GiB-month)
                    <Input
                        inputmode="decimal"
                        maxlength={13}
                        bind:value={rate}
                        onkeydown={(event) => {
                            if (event.key === "Enter") event.preventDefault();
                        }}
                    />
                </label>
                {#if cost !== null}
                    <div
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        <strong class="font-medium" aria-live="polite">
                            {budgetMoney(amount)} per month
                        </strong>
                        {#if covered}
                            <span class="text-xs">
                                Covered by the draft reserve
                            </span>
                        {:else if cost > 1000000000000000n}
                            <span class="text-xs">
                                Above the maximum reserve
                            </span>
                        {:else}
                            <Button
                                type="button"
                                variant="secondary"
                                size="sm"
                                onclick={() => {
                                    if (active()) onuse(amount);
                                }}
                            >
                                Use estimate
                            </Button>
                        {/if}
                    </div>
                {:else if rate}
                    <p role="alert" class="text-xs text-destructive">
                        Enter a positive volume rate below 10,000 with up to
                        eight decimal places.
                    </p>
                {/if}
                <p class="text-xs text-muted-foreground">
                    Estimate one month at your rate. Only the fixed amount is
                    saved. Measure again as usage changes.
                </p>
            {/if}
        </div>
    {/if}
</div>
