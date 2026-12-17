<script lang="ts">
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { studentPython } from "./student-client.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import type { Student } from "./efficiency.ts";
    let { run, student }: { run: string; student: Student } = $props();
    const studio = useStudio();
    let values = $state<Record<string, string>>({});
    let snippet = $state("");
    let answer = $state(""),
        problem = $state(""),
        pending = $state(false);
    const fields = $derived([...student.fields, ...student.categories]);
    const ready = $derived(
        fields.every(
            (k) =>
                Object.hasOwn(values, k) &&
                values[k]?.trim() &&
                (!student.fields.includes(k) ||
                    /^-?(?:0|[1-9][0-9]{0,9})$/.test(values[k])),
        ),
    );
    async function check() {
        if (!ready || pending || !studio.connected) return;
        const epoch = studio.epoch;
        pending = true;
        answer = "";
        problem = "";
        const row = Object.fromEntries(
            fields.map((k) => [
                k,
                student.fields.includes(k) ? Number(values[k]) : values[k],
            ]),
        );
        try {
            const res = await studio.post<{
                run_id: string;
                sha256: string;
                bits: number;
                predictions: string[];
                execution: string;
                provider_requests: number;
                evidence_kind: string;
            }>("/v1/operator/inference-study/predict-student", {
                run_id: run,
                bits: student.bits,
                sha256: student.sha256,
                evidence_kind: "synthetic",
                rows: [row],
            });
            if (epoch !== studio.epoch) return;
            if (
                res.run_id !== run ||
                res.sha256 !== student.sha256 ||
                res.bits !== student.bits ||
                res.execution !== "operator_cpu" ||
                res.provider_requests !== 0 ||
                res.evidence_kind !== "synthetic" ||
                res.predictions.length !== 1 ||
                !/^[a-z]{1,32}$/.test(res.predictions[0])
            )
                throw new Error();
            answer = res.predictions[0];
            snippet = studentPython(run, student, row);
        } catch {
            if (epoch === studio.epoch)
                problem =
                    "Check the fields and categories or refresh the study.";
        } finally {
            pending = false;
        }
    }
</script>

<section class="space-y-3 rounded-lg border bg-card p-4 text-sm">
    <div class="flex flex-wrap items-baseline justify-between gap-2">
        <h3 class="font-semibold">
            CPU classifier · {student.bits}-bit teacher
        </h3>
        <p class="font-medium tabular-nums">
            {student.correct} / {student.count} correct · {(
                (100 * student.correct) /
                student.count
            ).toFixed(1)}%
        </p>
    </div>
    <div class="grid gap-4 rounded-md bg-muted/50 p-3 text-sm sm:grid-cols-3">
        <div>
            <p class="text-xs text-muted-foreground">
                GPU labels · {student.teacher_examples} examples
            </p>
            <p>
                {student.teacher_s.toFixed(2)} s{#if student.teacher_usd !== null}
                    · ${student.teacher_usd.toFixed(5)}{/if}
            </p>
        </div>
        <div>
            <p class="text-xs text-muted-foreground">CPU training</p>
            <p>
                {(student.fit_s * 1000).toFixed(2)} ms · {student.bytes.toLocaleString()}
                bytes
            </p>
        </div>
        <div>
            <p class="text-xs text-muted-foreground">
                CPU scoring · excludes network
            </p>
            <p>
                {((student.cpu_s * 1e6) / student.count).toFixed(2)} µs per case
            </p>
        </div>
    </div>
    <form
        class="flex flex-wrap items-end gap-3"
        onsubmit={(event) => {
            event.preventDefault();
            void check();
        }}
    >
        {#each fields as field (field)}
            <label class="min-w-24 flex-1 space-y-1">
                <span>{field}</span>
                <input
                    type="text"
                    class="h-9 w-full rounded-md border border-input bg-background px-2"
                    maxlength={student.fields.includes(field) ? 11 : 64}
                    placeholder={student.fields.includes(field)
                        ? "Integer"
                        : "Category"}
                    disabled={pending}
                    value={Object.hasOwn(values, field) ? values[field] : ""}
                    oninput={(e) => {
                        values[field] = e.currentTarget.value;
                        answer = "";
                        problem = "";
                    }}
                />
            </label>
        {/each}
        <Button type="submit" disabled={!ready || pending || !studio.connected}>
            {pending ? "Checking…" : "Try a synthetic case"}
        </Button>
    </form>
    {#if answer}
        <div class="rounded-md border p-3">
            <p role="status">CPU prediction <strong>{answer}</strong></p>
            <details class="mt-2 min-w-0">
                <summary class="cursor-pointer font-medium text-primary">
                    Use this classifier in Python
                </summary>
                <div class="mt-3 space-y-3">
                    <p class="text-muted-foreground">
                        This example includes the synthetic case above. Keep one
                        queue open per operator and model. It groups up to 32
                        cases over 20 ms.
                    </p>
                    <ActionButton
                        variant="outline"
                        requiresConnection={false}
                        action={() =>
                            copyText(studio, snippet, "Python example copied.")}
                    >
                        Copy Python
                    </ActionButton>
                    <CodeBlock code={snippet} />
                </div>
            </details>
        </div>
    {/if}
    {#if problem}<p role="alert" class="text-destructive">{problem}</p>{/if}
</section>
