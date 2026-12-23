<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onDestroy, untrack } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import CheckResults from "./check-results.svelte";
    import NumericEditor from "./numeric-editor.svelte";
    import {
        describe,
        draftRule,
        inferFields,
        kinds,
        sameRule,
        type CheckReport,
        type Field,
        type Numeric,
        type Preview,
        type Rule,
    } from "./checks.ts";

    let {
        report,
        limit,
        close,
        refresh,
    }: {
        report: CheckReport;
        limit: number;
        close: () => void;
        refresh: () => void;
    } = $props();

    const orderExample =
        "Return ship only if QA is A or B and Stock minus Reserved covers the Order. Otherwise return hold. Label only.\nOrder 10 | Reserved 3 | Stock 12 | QA B";
    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const original = untrack(() => report);
    const saved = original.settings.rule;
    const path =
        "/v1/inference/endpoints/" +
        encodeURIComponent(original.endpoint) +
        "/monitor";
    let mode = $state<Rule["mode"]>(saved.mode === "off" ? "json" : saved.mode);
    let fields = $state<Field[]>(
        Object.entries(saved.fields).map(([name, kind]) => ({ name, kind })),
    );
    let labels = $state(saved.labels.join(", "));
    let numeric = $state<Numeric>(
        saved.numeric
            ? { ...saved.numeric }
            : {
                  task: "compare",
                  input_format: "json",
                  left: "Budget",
                  right: "Expense",
                  yes: "approve",
                  no: "defer",
              },
    );
    let example = $state("");
    let preview = $state.raw<Preview | null>(null);
    let problem = $state("");
    let saving = $state(false);
    let pending = $state(false);
    let generation = 0;
    onDestroy(() => {
        generation++;
    });

    function reset() {
        generation++;
        preview = null;
        problem = "";
    }
    function useExample() {
        reset();
        try {
            fields = inferFields(example);
            example = "";
        } catch (error) {
            problem =
                error instanceof Error ? error.message : "Check the example.";
        }
    }
    function current(id: number, epoch: number, view: number) {
        return (
            generation === id &&
            studio.epoch === epoch &&
            studio.viewGeneration === view &&
            studio.connected &&
            studio.page === "inference" &&
            studio.inference.view === "monitor" &&
            original === report
        );
    }
    function change(rule: Rule) {
        return {
            revision: original.settings.revision,
            endpoint_digest: original.endpoint_digest,
            rule,
        };
    }
    async function test() {
        reset();
        const id = generation;
        const epoch = studio.epoch,
            view = studio.viewGeneration;
        let rule: Rule;
        try {
            rule = draftRule(mode, fields, labels, numeric);
            if (mode === "json" && example.trim())
                throw new Error(
                    "Use the example or clear it before previewing.",
                );
        } catch (error) {
            problem =
                error instanceof Error ? error.message : "Check the rule.";
            return;
        }
        pending = true;
        try {
            const p = await studio.post<Preview>(
                path + "/preview?limit=" + limit,
                change(rule),
            );
            if (!current(id, epoch, view)) return;
            if (
                p.model_requests !== 0 ||
                p.report.endpoint !== original.endpoint ||
                p.report.endpoint_digest !== original.endpoint_digest ||
                p.report.settings.revision !== original.settings.revision ||
                !sameRule(rule, p.report.settings.rule) ||
                !/^[a-f0-9]{64}$/.test(p.approval_digest)
            ) {
                throw new Error();
            }
            preview = p;
        } catch {
            if (current(id, epoch, view))
                problem =
                    mode === "order_release" || mode === "numeric"
                        ? "Check that the endpoint can capture inputs and replies for evaluation, then refresh."
                        : "Couldn’t verify this preview. Check the public names or refresh the endpoint.";
        } finally {
            pending = false;
        }
    }
    async function save() {
        const p = preview;
        if (!p || saving || studio.workspace?.workspace_role === "viewer")
            return;
        const id = generation;
        const epoch = studio.epoch,
            view = studio.viewGeneration;
        const rule = draftRule(mode, fields, labels, numeric);
        if (
            !current(id, epoch, view) ||
            !sameRule(rule, p.report.settings.rule)
        )
            return;
        saving = true;
        preview = null;
        try {
            const reply = await studio.post<CheckReport["settings"]>(
                path + "/checks",
                {
                    ...change(rule),
                    approved: true,
                    approval_digest: p.approval_digest,
                },
            );
            if (!current(id, epoch, view)) return;
            if (
                reply.revision !== original.settings.revision + 1 ||
                !sameRule(rule, reply.rule)
            )
                throw new Error();
            studio.notify(
                rule.mode === "off"
                    ? "Answer check removed."
                    : "Answer check saved.",
            );
            refresh();
        } catch {
            if (current(id, epoch, view))
                problem =
                    "Save unconfirmed. Refresh this endpoint before trying again.";
        } finally {
            saving = false;
        }
    }
    const control =
        "h-9 min-w-0 rounded-md border bg-background px-3 text-sm text-foreground";
</script>

<fieldset class="grid min-w-0 gap-4" disabled={saving}>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="font-medium">
            Check replies from <span class="break-all">
                {modelLabel(original.endpoint)}
            </span>
        </h3>
        <Button variant="ghost" size="sm" onclick={close}>Cancel</Button>
    </div>
    <label class="grid max-w-xs gap-1 text-xs text-muted-foreground">
        Expected answer
        <select class={control} bind:value={mode} onchange={reset}>
            <option value="json">JSON object</option>
            <option value="labels">One of these labels</option>
            <option value="numeric">Check two fields</option>
            <optgroup label="Example templates">
                <option value="order_release">Order fulfillment</option>
            </optgroup>
            {#if saved.mode !== "off"}<option value="off">
                    Turn off this check
                </option>{/if}
        </select>
    </label>
    {#if mode === "json"}
        <div class="grid gap-2">
            <label class="grid gap-1 text-xs text-muted-foreground">
                Example reply · optional
                <textarea
                    class="min-h-16 w-full rounded-md border bg-background px-3 py-2 font-mono text-sm text-foreground"
                    bind:value={example}
                    oninput={reset}
                    maxlength="16000"
                    placeholder={'{"decision":"ship","units":3}'}></textarea>
            </label>
            <div class="flex flex-wrap items-center gap-x-3 gap-y-1">
                <Button
                    size="sm"
                    variant="outline"
                    disabled={!example.trim()}
                    onclick={useExample}
                >
                    Use example
                </Button>
                <span class="text-xs text-muted-foreground">
                    Values stay in this tab. Review top-level field names and
                    types.
                </span>
            </div>
        </div>
        <div class="grid gap-2">
            <p class="text-xs font-medium">Required fields</p>
            {#each fields as field, i (field)}
                <div class="flex flex-wrap gap-2">
                    <input
                        class={control + " flex-1 basis-36"}
                        aria-label={"Field " + (i + 1)}
                        placeholder="Field name"
                        maxlength="40"
                        bind:value={field.name}
                        oninput={reset}
                    />
                    <select
                        class={control + " flex-1 basis-44"}
                        aria-label={"Type for field " + (i + 1)}
                        bind:value={field.kind}
                        onchange={reset}
                    >
                        {#each Object.entries(kinds) as [key, label] (key)}
                            <option value={key}>{label}</option>
                        {/each}
                    </select>
                    <Button
                        size="sm"
                        variant="ghost"
                        aria-label={"Remove field " + (i + 1)}
                        onclick={() => {
                            reset();
                            fields.splice(i, 1);
                        }}
                    >
                        Remove
                    </Button>
                </div>
            {/each}
            <div class="flex flex-wrap items-center gap-3">
                <Button
                    size="sm"
                    variant="outline"
                    disabled={fields.length >= 16}
                    onclick={() => {
                        reset();
                        fields.push({ name: "", kind: "text" });
                    }}
                >
                    Add field
                </Button>
                <span class="text-xs text-muted-foreground">
                    {fields.length
                        ? "Extra fields are allowed."
                        : "Leave empty to accept any JSON object."}
                </span>
            </div>
        </div>
    {:else if mode === "numeric"}
        <NumericEditor bind:rule={numeric} {reset} />
    {:else if mode === "order_release"}
        <p class="text-sm text-muted-foreground">
            Ship only when QA is A or B and stock after reservations covers the
            order. Otherwise hold. Both inputs and replies must be approved for
            evaluation.
        </p>
        <details class="min-w-0 text-sm">
            <summary class="cursor-pointer">Required worksheet format</summary>
            <p class="my-2 text-muted-foreground">
                Keep the first line exactly as shown. Use the four fields on the
                next line. Other formats are skipped.
            </p>
            <pre
                class="rounded-md bg-muted p-3 text-xs whitespace-pre-wrap">{orderExample}</pre>
        </details>
    {:else if mode === "labels"}
        <label class="grid gap-1 text-xs text-muted-foreground">
            Allowed labels · comma separated, case sensitive
            <input
                class={control}
                bind:value={labels}
                oninput={reset}
                maxlength="900"
                placeholder="ship, hold, review"
            />
        </label>
    {/if}
    {#if problem}<p role="alert" class="text-sm text-destructive">
            {problem}
        </p>{/if}
    {#if preview}
        <div class="grid gap-3 rounded-lg border p-3">
            <h4 class="text-sm font-medium break-words">
                Preview · {describe(preview.report.settings.rule)}
            </h4>
            {#if mode !== "off"}
                <CheckResults
                    counts={preview.report.results.current}
                    previous={preview.report.results.previous}
                    reasons={preview.report.results.reasons}
                />
                {#if mode === "order_release" && !preview.report.results.current.checked}
                    <p class="text-sm text-muted-foreground">
                        No matching orders in this window. Check the worksheet
                        wording and capture settings.
                    </p>
                {:else if mode === "numeric" && !preview.report.results.current.checked}
                    <p class="text-sm text-muted-foreground">
                        No matching inputs. Check the field names, format and
                        capture settings.
                    </p>
                {/if}
            {:else}
                <p>
                    Stop checking replies on this endpoint. Review history stays
                    available.
                </p>
            {/if}
            <div class="flex flex-wrap items-center gap-3">
                <ActionButton action={save}>
                    {mode === "off" ? "Turn off check" : "Save check"}
                </ActionButton>
                <span class="text-xs text-muted-foreground">
                    Applies across this workspace to {modelLabel(
                        original.endpoint,
                    )}.
                </span>
            </div>
        </div>
    {:else}
        <div class="flex flex-wrap items-center gap-3">
            <ActionButton action={test} disabled={pending || saving}>
                {mode === "off"
                    ? "Preview removal"
                    : "Preview on recent replies"}
            </ActionButton>
            <span class="text-xs text-muted-foreground">
                {mode === "order_release" || mode === "numeric"
                    ? "Flags go to review. Grades and model replies stay unchanged."
                    : "No model calls. Only use public field names and labels."}
            </span>
        </div>
    {/if}
</fieldset>
