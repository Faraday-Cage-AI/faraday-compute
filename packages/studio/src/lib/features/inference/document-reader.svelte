<script lang="ts">
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import { readerName, type Reader, type Pass } from "./efficiency.ts";

    let {
        run,
        reader,
        passes,
    }: { run: string; reader: Reader; passes: Pass[] } = $props();
    const studio = useStudio();
    const phrases = $derived(
        passes.find(
            (pass) =>
                pass.field_kernel === "phrases" ||
                pass.field_kernel === "dictionary" ||
                pass.field_kernel === "glossary" ||
                pass.field_kernel === "expanded_roles" ||
                pass.field_kernel === "roles",
        ),
    );
    const reuse = $derived(
        passes
            .filter(
                (p) =>
                    p.encoded_words !== undefined &&
                    p.reused_words !== undefined,
            )
            .reduce(
                (acc, p) => ({
                    encoded: acc.encoded + (p.encoded_words ?? 0),
                    reused: acc.reused + (p.reused_words ?? 0),
                }),
                { encoded: 0, reused: 0 },
            ),
    );
    const examples = {
        Shipment:
            "ORDER AB-68401\nRevised demand 320 | Boxes shipped 5 @ 45 each | Superseded total 211 | Ref 780",
        Repair: "Field repair log RM-10230\nTechnician corrected count to 45 | Passed after repair 36 | Original ticket count 15",
        Inspection:
            "Quality inspection QA-12346\nAllowed defects 5 | Recorded rejects 8 | False positives 4 | Inspected 120",
        Parts: "Parts inventory PM-43210\nFree 21 units + usable return 6 | Units needed 30 | Restricted inventory 5",
    };
    type Answer = { id: string; units: number; yes_no: "yes" | "no" };
    let prompt = $state(examples.Shipment),
        busy = $state(false),
        answers = $state<(Answer | null)[]>([]),
        problem = $state("");
    function reset(value: string) {
        prompt = value;
        answers = [];
        problem = "";
    }
    async function predict(all = false) {
        const prompts = all ? Object.values(examples) : [prompt];
        busy = true;
        reset(prompt);
        const epoch = studio.epoch;
        try {
            const res = await studio.post<{
                run_id: string;
                sha256: string;
                execution: string;
                provider_requests: number;
                predictions: (Answer | null)[];
            }>("/v1/operator/inference-study/predict-documents", {
                run_id: run,
                sha256: reader.sha256,
                evidence_kind: "synthetic",
                prompts,
            });
            if (epoch !== studio.epoch) return;
            if (
                res.run_id !== run ||
                res.sha256 !== reader.sha256 ||
                res.execution !== "operator_cpu" ||
                res.provider_requests !== 0 ||
                res.predictions.length !== prompts.length ||
                res.predictions.some(
                    (v, i) =>
                        v !== null &&
                        v.id !==
                            prompts[i]
                                .split("\n---\n")
                                .at(-1)
                                ?.match(/\b[A-Z]{2,5}-[0-9]{5,6}\b/)?.[0],
                )
            )
                throw new Error();
            answers = res.predictions;
            if (answers.length === 1 && !answers[0])
                problem = "The reader could not calculate a valid result.";
        } catch {
            if (epoch === studio.epoch)
                problem =
                    "Check that the record has one ID and 2 to 9 whole numbers.";
        } finally {
            busy = false;
        }
    }
</script>

<section
    class="rounded-lg border bg-card p-4 text-sm"
    aria-label="Document reader"
>
    <div class="flex flex-wrap justify-between gap-3">
        <div>
            <h3 class="font-semibold">Document accuracy</h3>
            <p class="mt-1 text-xs text-muted-foreground">
                {#if phrases?.field_kernel === "expanded_roles"}
                    The CPU reader uses training words, your glossary and up to
                    8,192 model words. Check accuracy on new wording below.
                {:else if phrases?.field_kernel === "roles"}
                    Each task learns its own field roles. The CPU uses training
                    words and approved field names. The GPU can read new words.
                {:else if phrases?.field_kernel === "glossary"}
                    The CPU uses training words and approved field names. The
                    GPU can read additional words. Compare both on the same
                    records.
                {:else if phrases?.field_kernel === "dictionary"}
                    The CPU uses training words plus a fixed vocabulary from the
                    {phrases.bits} bit model. The GPU can also read words outside
                    that list.
                {:else if phrases}
                    The GPU reads new words. The CPU uses only the vocabulary
                    learned at {phrases.bits} bit. All three fields must match.
                {:else}
                    Each score counts complete records. The CPU reader trains
                    separately on the same examples.
                {/if}
            </p>
        </div>
        <p class="font-medium tabular-nums">
            CPU · {((reader.seconds * 1000) / reader.count).toFixed(3)} ms per record
            in memory
        </p>
    </div>
    {#if reuse.reused > 0}
        <p class="mt-3 text-xs text-muted-foreground tabular-nums">
            Across batches, the GPU encoded {reuse.encoded.toLocaleString()} new words
            and reused {reuse.reused.toLocaleString()} word scores. Each pass starts
            fresh.
        </p>
    {/if}
    <div class="my-3 overflow-x-auto">
        <table class="w-full text-right text-xs whitespace-nowrap tabular-nums">
            <caption class="sr-only">
                Correct records per task. CPU time covers in-memory predictions.
            </caption>
            <thead class="text-muted-foreground">
                <tr>
                    <th class="py-2 text-left">Method</th>
                    {#each Object.keys(reader.documents) as name (name)}
                        <th class="px-2 capitalize">{name}</th>
                    {/each}
                    {#if reader.wording}
                        <th class="border-l px-2">Known words</th>
                        <th class="px-2">New words</th>
                    {/if}
                    <th class="pl-2">All records</th>
                </tr>
            </thead>
            <tbody>
                {#each [...passes, reader] as row, i (i)}
                    {#if row.documents}
                        <tr class="border-t">
                            <th class="py-2 pr-2 text-left font-medium">
                                {#if "mode" in row}
                                    {row.field_kernel === "roles" ||
                                    row.field_kernel === "expanded_roles"
                                        ? "GPU · " +
                                          readerName(row.field_kernel)
                                        : row.field_kernel === "glossary"
                                          ? row.document_layers === 1
                                              ? "GPU · layer 1"
                                              : "GPU · 10 layers"
                                          : row.field_kernel === "phrases" ||
                                              row.field_kernel === "dictionary"
                                            ? "GPU phrases"
                                            : row.mode === "operands"
                                              ? "Field extraction"
                                              : row.mode} · {row.bits} bit · batch
                                    {row.width}
                                    · pass {row.repeat}
                                {:else if phrases?.field_kernel === "roles" || phrases?.field_kernel === "expanded_roles"}CPU
                                    · {readerName(
                                        phrases.field_kernel,
                                    )}{:else if phrases?.field_kernel === "glossary"}CPU
                                    · approved words{:else if phrases?.field_kernel === "dictionary"}CPU
                                    · expanded vocabulary{:else if phrases}CPU ·
                                    training words{:else}CPU reader{/if}
                            </th>
                            {#each Object.keys(reader.documents) as name (name)}
                                {@const result = row.documents[name]}
                                <td class="px-2">
                                    {result
                                        ? result.correct + "/" + result.count
                                        : "—"}
                                </td>
                            {/each}
                            {#if reader.wording}
                                {#each ["known", "new"] as key (key)}
                                    {@const bucket = row.wording?.[key]}
                                    <td
                                        class="px-2"
                                        class:border-l={key === "known"}
                                    >
                                        {bucket
                                            ? bucket.correct +
                                              "/" +
                                              bucket.count
                                            : "—"}
                                    </td>
                                {/each}
                            {/if}
                            <td class="pl-2 font-medium">
                                {row.correct}/{row.count}
                            </td>
                        </tr>
                    {/if}
                {/each}
            </tbody>
        </table>
    </div>
    {#if reader.wording}
        <p class="mb-3 text-xs text-muted-foreground">
            “New words” counts records with at least one word missing from the
            training examples. IDs and quantities are ignored.
        </p>
    {/if}
    <details class="border-t pt-3">
        <summary class="cursor-pointer font-medium">
            Try a synthetic record
        </summary>
        <div class="mt-3 flex flex-wrap items-center gap-2">
            {#each Object.entries(examples) as [title, value] (title)}
                <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onclick={() => reset(value)}
                >
                    {title}
                </Button>
            {/each}
        </div>
        <label class="mt-3 block space-y-2 text-xs text-muted-foreground">
            <span>
                Use fictional records only. Check predictions before acting.
            </span>
            <textarea
                class="block w-full rounded-md border bg-background p-3 text-sm text-foreground"
                maxlength="750"
                rows="3"
                disabled={busy}
                value={prompt}
                oninput={(event) => reset(event.currentTarget.value)}
            ></textarea>
        </label>
        <div class="mt-3 flex flex-wrap items-center gap-3">
            <Button
                size="sm"
                disabled={busy || !prompt.trim()}
                onclick={() => void predict()}
            >
                {busy ? "Reading…" : "Run on CPU"}
            </Button>
            <Button
                variant="outline"
                size="sm"
                disabled={busy}
                onclick={() => void predict(true)}
            >
                Run all four
            </Button>
            <div aria-live="polite" class="basis-full">
                {#if problem}<span class="text-destructive">{problem}</span>
                {:else if answers.length > 0}
                    <ul class="space-y-1 tabular-nums">
                        {#each answers as answer, i (i)}
                            <li>
                                {#if answers.length > 1}<span
                                        class="inline-block w-24 text-muted-foreground"
                                    >
                                        {Object.keys(examples)[i]}
                                    </span>{/if}{#if answer}<span>
                                        {answer.id} · {answer.units} units · {answer.yes_no}
                                    </span>{:else}No valid result{/if}
                            </li>
                        {/each}
                    </ul>
                {/if}
            </div>
        </div>
    </details>
</section>
