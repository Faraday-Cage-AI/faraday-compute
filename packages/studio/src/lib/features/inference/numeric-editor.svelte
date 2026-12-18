<script lang="ts">
    import type { Numeric } from "./checks.ts";

    let { rule = $bindable(), reset }: { rule: Numeric; reset: () => void } =
        $props();
    const control =
        "h-9 min-w-0 w-full rounded-md border bg-background px-3 text-sm text-foreground";
    const label = "grid min-w-0 gap-1.5 text-xs text-muted-foreground";
    const left = $derived(rule.left.trim() || "Left");
    const right = $derived(rule.right.trim() || "Right");
    const sample = $derived.by(() => {
        const input = JSON.stringify({ [left]: 9, [right]: 10 });
        let header, answer;
        if (rule.task === "compare") {
            header = `Return ${rule.yes.trim()} when ${left} is at least ${right}, otherwise ${rule.no.trim()}. Label only.`;
            answer = rule.no.trim();
        } else if (rule.task === "difference") {
            header = `Subtract ${right} from ${left}. Return only the signed integer, without a leading plus.`;
            answer = "-1";
        } else {
            header = `Extract ${left} and ${right} as integers. Return only JSON with these exact keys.`;
            answer = input;
        }
        return {
            input:
                rule.input_format === "json"
                    ? input
                    : header + "\n" + left + " 9 | " + right + " 10",
            answer,
        };
    });
</script>

<div class="grid min-w-0 gap-3">
    <div class="grid gap-3 sm:grid-cols-2">
        <label class={label}>
            Calculation
            <select
                class={control}
                bind:value={rule.task}
                onchange={(e) => {
                    reset();
                    if (e.currentTarget.value === "extract")
                        rule.input_format = "worksheet";
                }}
            >
                <option value="compare">Compare two amounts</option>
                <option value="difference">Subtract right from left</option>
                <option value="extract">Extract both fields as JSON</option>
            </select>
        </label>
        <label class={label}>
            Input format
            <select
                class={control}
                bind:value={rule.input_format}
                onchange={reset}
                disabled={rule.task === "extract"}
            >
                <option value="json">JSON object</option>
                <option value="worksheet">Generated worksheet</option>
            </select>
        </label>
        <label class={label}>
            Left field<input
                class={control}
                bind:value={rule.left}
                maxlength="40"
                oninput={reset}
            />
        </label>
        <label class={label}>
            Right field<input
                class={control}
                bind:value={rule.right}
                maxlength="40"
                oninput={reset}
            />
        </label>
        {#if rule.task === "compare"}
            <label class={label}>
                <span class="wrap-anywhere">If {left} ≥ {right}</span><input
                    class={control}
                    bind:value={rule.yes}
                    maxlength="40"
                    oninput={reset}
                />
            </label>
            <label class={label}>
                Otherwise<input
                    class={control}
                    bind:value={rule.no}
                    maxlength="40"
                    oninput={reset}
                />
            </label>
        {/if}
    </div>
    <div class="grid min-w-0 gap-2 rounded-md bg-muted/60 p-3 text-xs">
        <span class="text-muted-foreground">Example input</span>
        <code class="wrap-anywhere whitespace-pre-wrap">{sample.input}</code>
        <span class="wrap-anywhere">
            Expected reply <code class="ml-1 font-medium">{sample.answer}</code>
        </span>
    </div>
    <p class="text-xs leading-5 text-muted-foreground">
        {rule.input_format === "json"
            ? "Use a dedicated endpoint. Only JSON objects with exactly these two integer fields count."
            : "Keep the first line exactly as shown. Both integer fields can appear in either order."}
        Use public names. Both input and reply need evaluation permission.
    </p>
</div>
