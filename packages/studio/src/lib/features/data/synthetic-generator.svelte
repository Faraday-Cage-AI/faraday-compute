<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import MoreExamples from "./more-examples.svelte";
    import {
        generationPath as api,
        thresholdRecipe,
        orderPracticeCount,
        requestExamples,
        type Recipe,
        type PracticeRecipe,
        type Rule,
        type Generated,
    } from "./synthetic.ts";
    import { untrack } from "svelte";
    import ChevronDownIcon from "@lucide/svelte/icons/chevron-down";
    import DicesIcon from "@lucide/svelte/icons/dices";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { useStudio } from "#lib/state/context.ts";

    let {
        busy,
        feedback,
        startOpen = false,
        load,
    }: {
        busy: boolean;
        feedback: boolean;
        startOpen?: boolean;
        load: (
            content: string,
            file: string,
            sample: boolean,
            recipe?: Recipe | PracticeRecipe,
        ) => void;
    } = $props();
    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const epoch = untrack(() => studio.epoch);
    const uid = $props.id();

    const endpoints = $derived(
        studio.endpoints.filter(
            (e) =>
                e.enabled &&
                e.digest &&
                e.budget?.digest &&
                e.budget.can_dispatch &&
                e.funded_requests !== 0 &&
                (e.requests_remaining === undefined ||
                    e.requests_remaining > 0) &&
                !e.alias &&
                e.credential_configured !== false,
        ),
    );
    let model = $state("");
    const endpoint = $derived(endpoints.find((e) => e.config.name === model));
    let brief = $state("");
    const { task, left, right, yes, no } = thresholdRecipe;
    let rule = $state<Rule>({ task, left, right, yes, no });
    let singleCount = $state(thresholdRecipe.count);
    let groupCount = $state(orderPracticeCount);
    let groupOrders = $state(false);
    let variedWording = $state(false);
    let seed = $state(thresholdRecipe.seed);
    let edge = $state(thresholdRecipe.edge_percent);
    let pairs = $state(thresholdRecipe.pairs);
    let extraTests = $state(0);
    const extra = $derived(rule.task === "compare" ? extraTests : 0);
    const stockRequests = $derived(
        rule.left === "Stock" &&
            rule.right === "Demand" &&
            rule.yes === "yes" &&
            rule.no === "no",
    );
    let open = $state(untrack(() => startOpen));
    let pending = $state(false);
    let problem = $state("");
    let drafted = $state(false);
    let preview = $state.raw<{ key: string; data: Generated } | null>(null);
    const orderRelease = $derived(rule.task === "order_release");
    const matched = $derived(orderRelease && groupOrders);
    const count = $derived(matched ? groupCount : singleCount);
    function setCount(value: number) {
        if (matched) groupCount = value;
        else singleCount = value;
    }
    const config = $derived({
        ...rule,
        ...(orderRelease
            ? { left: "Stock", right: "Order", yes: "ship", no: "hold" }
            : {}),
        count,
        seed,
        edge_percent: edge,
        pairs: feedback && pairs,
        ...(extra
            ? {
                  wording_test: {
                      count: extra,
                      style: stockRequests
                          ? ("stock_request" as const)
                          : ("fields" as const),
                  },
              }
            : {}),
    });
    const recipe = $derived<Recipe | PracticeRecipe>(
        matched
            ? {
                  task: "order_release",
                  count,
                  seed,
                  ...(variedWording ? { varied_wording: true as const } : {}),
                  ...(feedback && pairs ? { pairs: true as const } : {}),
              }
            : config,
    );
    const key = $derived(JSON.stringify(recipe));
    const result = $derived(preview?.key === key ? preview.data : null);
    const valid = $derived(
        Number.isInteger(count) &&
            (matched ? count >= 12 && count % 4 === 0 : count >= 3) &&
            count + extra <= 1000 &&
            Number.isInteger(seed) &&
            seed >= 0 &&
            seed <= 2147483647 &&
            (matched || (Number.isInteger(edge) && edge >= 0 && edge <= 100)),
    );
    const near = $derived(Math.round((count * edge) / 100));
    const blocked = $derived(
        busy || pending || !studio.connected || studio.epoch !== epoch,
    );
    async function generate(appendCount = 0) {
        if (blocked || !valid || (appendCount && extra)) return;
        const requested = key;
        const current = appendCount ? result : null;
        pending = true;
        problem = "";
        try {
            const part = await requestExamples(
                studio,
                { ...recipe, count: appendCount || count },
                current?.count,
            );
            if (studio.epoch !== epoch || key !== requested) return;
            if (!current) {
                preview = { key: requested, data: part };
                return;
            }
            const rows = [...current.rows, ...part.rows];
            if (
                new Set(rows.map((r) => r.group)).size !==
                rows.length / (matched ? 4 : 1)
            )
                throw new Error(
                    "Duplicate examples. Your existing rows are unchanged.",
                );
            const labels =
                part.labels &&
                Object.fromEntries(
                    [config.yes.trim(), config.no.trim()].map((label) => [
                        label,
                        rows.filter((r) => r.answer === label).length,
                    ]),
                );
            setCount(rows.length);
            preview = {
                key: JSON.stringify({ ...recipe, count: rows.length }),
                data: {
                    ...part,
                    count: rows.length,
                    rows,
                    labels,
                    edge_cases: current.edge_cases + part.edge_cases,
                },
            };
        } catch (err) {
            problem =
                err instanceof Error
                    ? err.message
                    : "Unable to generate examples.";
        } finally {
            pending = false;
        }
    }
    async function draft() {
        if (blocked || !endpoint || brief.trim().length < 5) return;
        pending = true;
        drafted = false;
        problem = "";
        const id = crypto.randomUUID();
        try {
            const data = await studio.api<{
                recipe: Rule;
                request_id: string;
                model_requests: number;
            }>(api + "/draft", {
                method: "POST",
                timeoutMs: 90000,
                body: JSON.stringify({
                    brief: brief.trim(),
                    model,
                    endpoint_digest: endpoint.digest,
                    budget_digest: endpoint.budget?.digest,
                    request_id: id,
                    approve_one_request: true,
                }),
            });
            if (epoch !== studio.epoch) return;
            if (
                data.request_id !== id ||
                data.model_requests !== 1 ||
                !data.recipe?.task
            )
                throw new Error("No usable rule. Check usage before retrying.");
            rule = data.recipe;
            preview = null;
            drafted = true;
        } catch (err) {
            problem =
                err instanceof Error
                    ? err.message
                    : "Check usage before retrying.";
        } finally {
            pending = false;
            if (epoch === studio.epoch) await studio.refreshWorkspace();
        }
    }
</script>

<section class="mt-4 rounded-xl border text-sm" aria-label="Synthetic data">
    {#if !startOpen}
        <button
            type="button"
            class="flex w-full items-center gap-3 rounded-xl p-4 text-left hover:bg-muted/40"
            aria-controls={uid}
            aria-expanded={open}
            disabled={busy || pending}
            onclick={() => (open = !open)}
        >
            <DicesIcon class="size-5 shrink-0 text-primary" />
            <span class="flex-1">
                <span class="block font-medium">Generate synthetic data</span>
                <span class="text-xs text-muted-foreground">
                    3–1,000 examples with answers · No file needed
                </span>
            </span>
            <ChevronDownIcon class={["size-4", open && "rotate-180"]} />
        </button>
    {/if}
    <div hidden={!open} id={uid}>
        {#if open}
            <fieldset class="min-w-0 space-y-4 border-t p-4" disabled={blocked}>
                {#if endpoints.length}
                    <details>
                        <summary
                            class="cursor-pointer font-medium text-primary"
                        >
                            Draft a rule with a model
                        </summary>
                        <div class="mt-3 space-y-2">
                            <label class="block">
                                Describe a two-number task
                                <Input
                                    class="mt-1"
                                    placeholder="Approve when budget covers cost"
                                    maxlength={600}
                                    bind:value={brief}
                                />
                            </label>
                            <label class="block">
                                Model
                                <select
                                    class="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                                    bind:value={model}
                                >
                                    <option value="">Choose an endpoint</option>
                                    {#each endpoints as ep (ep.config.name)}
                                        <option value={ep.config.name}>
                                            {modelLabel(
                                                ep.config.name,
                                                ep.config.model ??
                                                    ep.config.provider,
                                            )}
                                        </option>
                                    {/each}
                                </select>
                            </label>
                            <p class="text-xs text-muted-foreground">
                                Sends your description and rule format only.
                                Leave out private data.
                                {#if endpoint}Budget hold of ${endpoint.budget
                                        ?.config.reserve_per_request_usd} for one
                                    request, even if the rule is unusable.{/if}
                            </p>
                            <Button
                                type="button"
                                variant="outline"
                                size="sm"
                                disabled={!endpoint ||
                                    brief.trim().length < 5 ||
                                    blocked}
                                onclick={draft}
                            >
                                Draft rule · 1 request
                            </Button>
                            {#if drafted}<p role="status">
                                    Rule drafted. Check the fields and answers
                                    below.
                                </p>{/if}
                        </div>
                    </details>
                {/if}
                <label class="block font-medium">
                    Task
                    <select
                        class="mt-1 block h-9 w-full rounded-md border bg-background px-2 font-normal"
                        bind:value={rule.task}
                    >
                        <option value="compare">Compare two numbers</option>
                        <option value="difference">
                            Subtract the second number from the first
                        </option>
                        <option value="extract">
                            Extract two numbers as JSON
                        </option>
                        <optgroup label="Example templates">
                            <option value="order_release">
                                Order fulfillment
                            </option>
                        </optgroup>
                    </select>
                </label>
                {#if orderRelease}
                    <p class="rounded-md border p-3 text-sm">
                        <strong>Ship</strong> if QA is A or B and unreserved
                        stock covers the order.
                        <strong>Hold</strong> otherwise.
                        <span class="mt-1 block text-xs text-muted-foreground">
                            {#if matched}
                                Each order gets two stock levels and two QA
                                grades. All four versions stay together in
                                training or evaluation.
                            {:else if count >= 48}
                                Includes all 26 grades. Check coverage after
                                splitting the data.
                            {:else}
                                Choose at least 48 examples to include all 26
                                grades.
                            {/if}
                        </span>
                    </p>
                    <label class="flex items-center gap-2">
                        <input type="checkbox" bind:checked={groupOrders} />
                        Test four versions of each order
                    </label>
                    {#if matched}
                        <div class="grid gap-1">
                            <label class="flex items-center gap-2">
                                <input
                                    type="checkbox"
                                    bind:checked={variedWording}
                                />
                                Use different wording for evaluation
                            </label>
                            <p class="text-xs text-muted-foreground">
                                Write orders as notes. Training, development and
                                final tests each use different phrasing.
                            </p>
                        </div>
                    {/if}
                {:else}
                    <div class="grid gap-3 sm:grid-cols-2">
                        <label>
                            First field<Input
                                class="mt-1"
                                maxlength={40}
                                bind:value={rule.left}
                            />
                        </label>
                        <label>
                            Second field<Input
                                class="mt-1"
                                maxlength={40}
                                bind:value={rule.right}
                            />
                        </label>
                        {#if rule.task === "compare"}
                            <label class="min-w-0 break-words">
                                If {rule.left} ≥ {rule.right}<Input
                                    class="mt-1"
                                    maxlength={40}
                                    bind:value={rule.yes}
                                />
                            </label>
                            <label>
                                Otherwise<Input
                                    class="mt-1"
                                    maxlength={40}
                                    bind:value={rule.no}
                                />
                            </label>
                        {/if}
                    </div>
                {/if}
                <div
                    class="grid grid-cols-2 gap-3 border-t pt-4 sm:grid-cols-3"
                >
                    <label class="font-medium">
                        Examples<Input
                            class="mt-1"
                            type="number"
                            min={matched ? 12 : 3}
                            max={1000}
                            step={matched ? 4 : 1}
                            bind:value={() => count, setCount}
                        />
                    </label>
                    {#if !matched}
                        <label>
                            Edge cases (%)<Input
                                class="mt-1"
                                type="number"
                                min={0}
                                max={100}
                                step={1}
                                bind:value={edge}
                            />
                        </label>
                    {/if}
                    <label>
                        Random seed<Input
                            class="mt-1"
                            type="number"
                            min={0}
                            max={2147483647}
                            step={1}
                            bind:value={seed}
                        />
                    </label>
                </div>
                <p class="text-xs text-muted-foreground" aria-live="polite">
                    {#if valid && matched}
                        {count / 4} orders · {count / 2} examples at the stock limit
                        or one unit short.
                    {:else if matched}
                        Use a multiple of four from 12 to 1,000 and a whole seed
                        from 0 to 2147483647.
                    {:else if extra && count + extra > 1000}
                        Reduce the base set to {1000 - extra} examples or fewer.
                    {:else if valid && orderRelease}
                        {near} of {count} examples are at the stock limit or one unit
                        away.
                    {:else if valid}{near} of {count} examples have numbers equal
                        or one apart. Change the seed for a new set.
                    {:else}Use 3–1,000 examples, 0–100% edge cases and a seed
                        from 0 to 2147483647. Whole numbers only.{/if}
                </p>
                {#if rule.task === "compare"}
                    <label class="flex flex-wrap items-center gap-2">
                        Extra tests with new wording
                        <select
                            class="rounded-md border bg-background px-2 py-1"
                            bind:value={extraTests}
                        >
                            <option value={0}>None</option>
                            {#each [24, 48, 120, 240] as n (n)}
                                <option value={n}>{n} questions</option>
                            {/each}
                        </select>
                    </label>
                    {#if extra}
                        <p class="text-xs text-muted-foreground">
                            These {extra} questions use new values and four ways of
                            asking the same question. They only appear in the final
                            test.
                        </p>
                    {/if}
                {/if}
                {#if feedback}<label class="flex items-center gap-2">
                        <input type="checkbox" bind:checked={pairs} /> Include a rejected
                        answer for each example
                    </label>
                    {#if matched && pairs}
                        <p class="text-xs text-muted-foreground">
                            Each order gets both decisions. The stock and QA
                            rules pick the correct one for DPO.
                        </p>
                    {/if}
                {/if}
                {#if !result}
                    <div class="flex flex-wrap items-center gap-3">
                        <Button
                            type="button"
                            onclick={() => generate()}
                            disabled={blocked || !valid}
                        >
                            {pending
                                ? "Working…"
                                : valid
                                  ? "Preview " + (count + extra) + " examples"
                                  : "Preview examples"}
                        </Button>
                        <span class="text-xs text-muted-foreground">
                            No model calls or GPU charges
                        </span>
                    </div>
                {:else}
                    <div class="divide-y rounded-lg border">
                        <p class="p-3 text-xs font-medium" role="status">
                            {result.count} examples · {result.edge_cases} edge cases
                            · {result.metric === "json_match"
                                ? "JSON match"
                                : "Exact match"}
                            {#if result.labels}{#each Object.entries(result.labels) as [label, n] (label)}
                                    · {n} {label}{/each}{/if}
                        </p>
                        {#if result.wording_test}
                            {@const split = result.wording_test.counts}
                            <div class="space-y-1 p-3 text-xs">
                                <strong>
                                    {split.train} train · {split.dev} development
                                    · {split.test} test
                                </strong>
                                <p>Test only · {result.rows[count].prompt}</p>
                            </div>
                        {/if}
                        {#each result.rows.slice(0, matched ? 4 : 3) as row (row.row)}
                            <div
                                class="flex flex-wrap items-center justify-between gap-2 p-3 text-xs"
                            >
                                <span
                                    class="min-w-0 break-words whitespace-pre-wrap"
                                >
                                    {matched
                                        ? row.prompt.split("\n").at(-1)
                                        : row.prompt}
                                </span>
                                <span class="font-mono font-medium break-all">
                                    {row.answer}{#if row.rejected}<span
                                            class="ml-2 text-muted-foreground line-through"
                                        >
                                            {row.rejected}
                                        </span>{/if}
                                </span>
                            </div>
                        {/each}
                    </div>
                    {#if !extra}<MoreExamples
                            count={result.count}
                            step={matched ? 4 : 1}
                            disabled={blocked}
                            append={generate}
                        />{/if}
                    {@const file =
                        (matched
                            ? variedWording
                                ? "order-notes"
                                : "order-checks"
                            : "generated-" + rule.task) +
                        "-" +
                        seed +
                        ".json"}
                    <div class="flex flex-wrap gap-2">
                        <Button
                            type="button"
                            onclick={() =>
                                load(JSON.stringify(result.rows), file, true, {
                                    ...recipe,
                                })}
                        >
                            Review all {result.count} examples
                        </Button>
                        <Button
                            type="button"
                            variant="outline"
                            onclick={() => studio.saveJson(result.rows, file)}
                        >
                            Download JSON
                        </Button>
                    </div>
                {/if}
            </fieldset>
            {#if problem}<p class="px-4 pb-4 text-destructive" role="alert">
                    {problem}
                </p>{/if}
        {/if}
    </div>
</section>
