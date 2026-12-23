<script lang="ts">
    import { onDestroy } from "svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import { compareEnvironment } from "../environments/comparisons/actions.ts";
    import { openEnvironment } from "../environments/open.ts";
    import EvalSummary from "./eval-summary.svelte";
    import CpuTrial from "./cpu-trial.svelte";
    import {
        checkDataset,
        validTarget,
        type EvalCheck,
        type BenchmarkSetup,
    } from "./eval-check.ts";
    import BenchmarkSetupControl from "./benchmark-setup.svelte";
    import BenchmarkReady from "./benchmark-ready.svelte";

    let {
        dataset,
        model,
        expectedDev,
        showCheck = true,
        verifyDraft,
        disabled = false,
    }: {
        dataset: string;
        model?: string;
        expectedDev?: string;
        disabled?: boolean;
        showCheck?: boolean;
        /** In a saved draft, keep the grader and comparison tied to the reviewed revision. */
        verifyDraft?: () => Promise<boolean>;
    } = $props();
    const studio = useStudio();
    let pending = $state(false);
    let checking = $state(false);
    let setup = $state<BenchmarkSetup | null>(null);
    let report = $state.raw<EvalCheck | null>(null);
    let problem = $state("");
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    function selection(id: string) {
        const epoch = studio.epoch;
        return () =>
            alive &&
            studio.epoch === epoch &&
            dataset === id &&
            studio.connected &&
            !disabled &&
            studio.workspace?.workspace_role !== "viewer";
    }

    async function check() {
        if (disabled || pending || checking || !studio.requireConnection())
            return;
        const id = dataset;
        const current = selection(id);
        report = null;
        problem = "";
        checking = true;
        try {
            if (verifyDraft && !(await verifyDraft())) return;
            if (!current()) return;
            const result = await checkDataset(studio, {
                dataset: { id },
                setup,
                expectedDev,
            });
            if (current() && result.environment_id) await studio.refresh();
            if (current()) report = result;
        } catch (err) {
            if (current())
                problem =
                    err instanceof Error ? err.message : "Retry this check.";
        } finally {
            checking = false;
        }
    }
    async function build(mode: "benchmark" | "environment" | "review") {
        if (disabled || pending || checking || !studio.requireConnection())
            return;
        const source = dataset;
        const digest =
            expectedDev ??
            (report?.dataset_id === source ? report.dev_sha256 : undefined);
        const current = selection(source);
        problem = "";
        pending = true;
        try {
            if (verifyDraft && !(await verifyDraft())) return;
            if (!current()) return;
            const env = await studio.post<{
                id: string;
                name: string;
                dataset_id: string;
                files?: Record<string, string>;
            }>("/v1/environments/from-dataset", {
                dataset: source,
                approve_retained_copy: true,
            });
            if (!current()) return;
            if (env.dataset_id !== source || !env.id)
                throw new Error("Check the saved environment in Environments.");
            if (digest && digest !== env.files?.["dev.tasks.jsonl"])
                throw new Error(
                    "The development examples changed. Check this dataset again before comparing models.",
                );
            await studio.refresh();
            if (!current()) return;
            if (mode === "environment") {
                openEnvironment(studio, env);
                return;
            }
            const models =
                model &&
                studio.endpoints.some(
                    (e) => e.config?.name === model && e.enabled,
                )
                    ? [model]
                    : [];
            compareEnvironment(studio, env.id, {
                protocol: "direct_answer",
                split: "dev",
                ...(mode === "review" ? { blind_review: true } : {}),
                models,
            });
        } catch (err) {
            if (current())
                problem =
                    err instanceof Error
                        ? err.message
                        : "Check this dataset and try again.";
        } finally {
            pending = false;
        }
    }
</script>

<section
    class="mt-3 flex flex-col gap-2 border-t pt-3 text-sm"
    aria-label="Use the same examples"
>
    {#if showCheck}
        {#if !report?.environment_id || report.dataset_id !== dataset}
            {#if !verifyDraft}
                <BenchmarkSetupControl
                    bind:setup
                    disabled={disabled || pending || checking}
                />
            {/if}
            <div class="flex flex-wrap items-center justify-between gap-2">
                <span>Verify the grader without model calls.</span>
                <Button
                    size="sm"
                    variant="outline"
                    disabled={disabled ||
                        pending ||
                        checking ||
                        !validTarget(setup)}
                    onclick={check}
                >
                    {checking
                        ? "Checking…"
                        : setup
                          ? "Build evals"
                          : "Check evals"}
                </Button>
            </div>
        {/if}
        {#if report?.dataset_id === dataset && !disabled}
            <EvalSummary {report} />
            {#if !verifyDraft}
                {#key report}
                    <CpuTrial
                        {report}
                        disabled={disabled || pending || checking}
                    />
                {/key}
                <BenchmarkReady
                    {report}
                    disabled={disabled || pending || checking}
                />
            {/if}
        {/if}
    {/if}
    {#if !setup && (!report?.environment_id || report.dataset_id !== dataset)}
        <h3 class="font-medium">Benchmark on the same split</h3>
        <p class="text-muted-foreground">
            Each option saves a separate copy of the approved tasks. Model calls
            require a budget review.
        </p>
        <div class="flex flex-wrap gap-2">
            <Button
                size="sm"
                variant="outline"
                disabled={disabled || pending || checking}
                onclick={() => build("benchmark")}
            >
                {pending ? "Preparing…" : "Compare models"}
            </Button>
            <Button
                size="sm"
                variant="outline"
                disabled={disabled || pending || checking}
                onclick={() => build("review")}
            >
                Compare replies blind
            </Button>
            <Button
                size="sm"
                variant="ghost"
                disabled={disabled || pending || checking}
                onclick={() => build("environment")}
            >
                Build environment
            </Button>
        </div>
    {/if}
    {#if problem}<p class="text-destructive" role="alert">{problem}</p>{/if}
</section>
