<script lang="ts">
    import { onDestroy, untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Textarea } from "#lib/components/ui/textarea/index.js";
    import { Progress } from "#lib/components/ui/progress/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { ApiError } from "#lib/api/errors.ts";
    import ReplyTrial from "./reply-trial.svelte";
    import { trialCandidate } from "./reply-trials.ts";
    import UploadTrainer from "../data/upload-trainer.svelte";
    import MatchContext from "../data/match-context.svelte";
    import { usd } from "../chat/format.ts";
    import { startInferenceSetup } from "../inference/setup/setup.ts";
    import { modelLabels } from "../inference/model-labels.ts";
    import {
        candidate,
        endpointIssue,
        samplePrompts,
        sampleInstructions,
        type PromptFile,
        checkPrompts,
        promptLines,
        promptsFromFile,
        promptPath,
        type Spec,
        type Evaluation,
        pendingQuote,
        type Kind,
        type Preview,
    } from "./prompt-comparisons.ts";

    let {
        finish,
        resume = null,
    }: {
        finish: (spec?: Spec, notice?: string) => void;
        resume?: Evaluation | null;
    } = $props();
    // The list mounts a fresh form for each run.
    const initial = untrack(() => resume);
    const studio = useStudio();
    const profile = $derived(studio.managed.catalog?.compute?.profile_sha256);
    const restricted = $derived(
        studio.workspace?.synthetic_only ||
            studio.managed.catalog?.synthetic_only,
    );
    const label = $derived(modelLabels(studio));
    let kind = $state<Kind>(initial?.evidence_kind ?? "customer");
    // The sample selects its own data permissions. Drop that default as
    // soon as an operator supplies text, preserving explicit selections.
    let sampleDefault = false;
    function useOwnData() {
        if (!sampleDefault) return;
        sampleDefault = false;
        kind = "customer";
        left = "";
        right = "";
    }
    let raw = $state("");
    let source = $state.raw<PromptFile | null>(null);
    let matching = $state(false);
    let instructions = $state("");
    function replaceDraft(next: PromptFile) {
        source = next;
        raw = next.plain;
        instructions = "";
        notice = "";
    }
    let file = $state<HTMLInputElement>();
    let replyInput = $state<HTMLInputElement>();
    let inTab = $state(false);
    const canTry = $derived(
        studio.endpoints.filter(trialCandidate).length >= 2,
    );
    let replyFile = $state.raw<File>();
    let busy = $state<"read" | "preview" | "run" | null>(null);
    let left = $state(initial?.models[0] ?? "");
    let right = $state(initial?.models[1] ?? "");
    let notice = $state("");
    let stop = $state(false);
    let progress = $state(0);
    let quote = $state.raw<{
        spec: Spec;
        plan: Preview;
        pending: ReturnType<typeof pendingQuote>;
        pin: string | undefined;
    } | null>(null);
    let consent = $state(false);
    let live = true;
    onDestroy(() => {
        live = false;
    });
    const models = $derived(
        studio.endpoints.filter((e) => {
            const lastReply =
                resume && resume.completed === resume.prompts * 2 - 1;
            return candidate(e, kind, !(lastReply && e.config.name === left));
        }),
    );
    const unavailable = $derived(
        studio.endpoints
            .map((e) => ({
                name: e.config.name,
                enabled: !!e.enabled,
                issue: endpointIssue(e, kind),
            }))
            .filter((e) => e.issue)
            .sort((a, b) => Number(b.enabled) - Number(a.enabled)),
    );
    const lines = $derived(promptLines(raw, instructions));
    const problem = $derived(
        instructions.trim() && checkPrompts([instructions.trim()])
            ? "Remove private details from the reply instructions."
            : checkPrompts(lines),
    );
    const selected = $derived(
        [left, right].every((n) => models.some((e) => e.config.name === n)) &&
            left !== right,
    );
    const changed = $derived(
        !!quote &&
            (profile !== quote.pin ||
                !selected ||
                quote.plan.endpoints.some(
                    (p, i) =>
                        !models.some(
                            (m) =>
                                p.name === quote?.spec.models[i] &&
                                p.name === m.config.name &&
                                p.digest === m.digest &&
                                p.budget_digest === m.budget?.digest,
                        ),
                )),
    );
    const total = $derived(lines.length * 2);
    const destination = $derived(
        profile ? { "X-Faraday-Profile-SHA256": profile } : undefined,
    );
    function context() {
        const epoch = studio.epoch,
            generation = studio.viewGeneration,
            workspace = studio.workspaceId,
            pin = profile;
        return () =>
            live &&
            studio.connected &&
            studio.reviewTab === "replies" &&
            studio.workspaceId === workspace &&
            studio.epoch === epoch &&
            studio.viewGeneration === generation &&
            profile === pin &&
            !restricted;
    }
    async function read() {
        const input = file?.files?.[0];
        if (!input || busy) return;
        const current = context();
        busy = "read";
        notice = "";
        try {
            if (input.size > 1048576)
                throw new Error("Choose a file up to 1 MiB.");
            const imported = promptsFromFile(await input.text(), input.name);
            if (current()) {
                useOwnData();
                replaceDraft(imported);
            }
        } catch (error) {
            if (current())
                notice =
                    error instanceof Error ? error.message : "Check the file.";
        } finally {
            if (file) file.value = "";
            busy = null;
        }
    }
    async function preview() {
        if (
            busy ||
            !selected ||
            !lines.length ||
            problem ||
            !studio.requireConnection()
        )
            return;
        const current = context();
        if (!current()) return;
        const spec: Spec = {
            run_id: resume?.id ?? crypto.randomUUID(),
            models: [left, right],
            prompts: [...lines],
            evidence_kind: kind,
        };
        busy = "preview";
        notice = "";
        consent = false;
        try {
            const plan = await studio.api<Preview>(
                promptPath + (resume ? "/resume-preview" : "/preview"),
                {
                    method: "POST",
                    headers: destination,
                    body: JSON.stringify(spec),
                },
            );
            if (!current()) return;
            quote = {
                spec,
                plan,
                pending: pendingQuote(plan, spec, resume),
                pin: profile,
            };
        } catch (error) {
            if (current())
                notice =
                    error instanceof ApiError
                        ? error.message
                        : resume
                          ? "Refresh the comparison and check the remaining requests."
                          : "Couldn’t check the budget. Refresh and try again.";
        } finally {
            busy = null;
        }
    }
    async function run() {
        if (
            !quote ||
            busy ||
            !consent ||
            changed ||
            !studio.requireConnection()
        )
            return;
        const current = context();
        if (!current()) return;
        const { spec, plan, pending } = quote;
        const headers = destination;
        const approval_digest = plan.approval_digest;
        busy = "run";
        notice = "";
        stop = false;
        progress = pending.start;
        try {
            if (!resume) {
                const receipt = await studio.api<{
                    id: string;
                    approved_requests: number;
                    model_requests_made: number;
                }>(promptPath, {
                    method: "POST",
                    headers,
                    body: JSON.stringify({
                        ...spec,
                        approval_digest,
                        approve_evaluation_capture: true,
                    }),
                });
                if (
                    receipt.id !== spec.run_id ||
                    receipt.approved_requests !== total ||
                    receipt.model_requests_made !== 0
                )
                    throw new Error();
            }
            for (let position = pending.start; position < total; position++) {
                if (!current() || stop) break;
                const result = await studio.api<{
                    id: string;
                    completed: number;
                    model_requests_made: number;
                }>(promptPath + "/" + spec.run_id + "/requests", {
                    method: "POST",
                    headers,
                    timeoutMs: 150000,
                    body: JSON.stringify({
                        prompt: spec.prompts[Math.floor(position / 2)],
                        position,
                        approval_digest,
                        approve_one_request: true,
                    }),
                });
                if (
                    result.id !== spec.run_id ||
                    result.completed !== position + 1 ||
                    result.model_requests_made !== 1
                )
                    throw new Error();
                progress = position + 1;
            }
            if (current())
                finish(
                    progress === total ? spec : undefined,
                    progress === total
                        ? ""
                        : "Stopped. You can review any completed pairs below.",
                );
        } catch {
            if (current())
                finish(
                    undefined,
                    "Comparison interrupted. Check saved pairs and request history before starting again. No automatic retries.",
                );
        } finally {
            busy = null;
            if (live && !current()) {
                quote = null;
                consent = false;
                notice = "The workspace or view changed. Check saved requests.";
            }
        }
    }
</script>

<section aria-label="Compare prompts" class="min-w-0 space-y-4 text-sm">
    {#if restricted}
        <p>Use a workspace that allows prompt uploads.</p>
    {:else if inTab}
        <ReplyTrial
            prompts={lines}
            {kind}
            back={() => (inTab = false)}
            {context}
        />
    {:else if replyFile}
        <UploadTrainer
            initialFile={replyFile}
            close={() => (replyFile = undefined)}
        />
    {:else if matching && source?.lookup}
        <MatchContext
            lookup={source.lookup}
            evaluation
            finish={(result) => {
                matching = false;
                notice = "";
                if (result && source?.lookup) {
                    const combined = result.rows.map((r) => r.prompt);
                    notice = checkPrompts(combined);
                    if (!notice) {
                        raw = combined.join("\n");
                        source = { ...source, withContext: raw };
                    }
                }
            }}
        />
    {:else if busy === "run"}
        <p role="status">
            Comparing replies · {progress} of {total} requests complete
        </p>
        <Progress aria-label="Model requests" value={progress} max={total} />
        <Button variant="outline" disabled={stop} onclick={() => (stop = true)}>
            {stop ? "Stopping…" : "Stop after this request"}
        </Button>
    {:else if quote}
        {@const plan = quote.plan}
        {@const pending = quote.pending}
        {@const firstPrompt = Math.floor(pending.start / 2)}
        <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="font-medium">
                {#if resume}Resume comparison · {pending.count}
                    {pending.count === 1 ? "request" : "requests"} left
                {:else}
                    {lines.length}
                    {kind === "customer" ? "company" : "synthetic"}
                    {lines.length === 1 ? "prompt" : "prompts"} · {total} requests
                {/if}
            </h3>
            <button
                class="text-primary hover:underline"
                onclick={() => {
                    quote = null;
                    consent = false;
                }}
            >
                Edit
            </button>
        </div>
        <div class="grid gap-3 sm:grid-cols-2">
            {#each plan.endpoints as p, i (p.name)}
                <article
                    class="min-w-0 rounded-lg border p-3 [overflow-wrap:anywhere]"
                >
                    <strong class="font-medium">{label(p.name)}</strong>
                    {#if resume}
                        {@const remaining =
                            lines.length -
                            Math.floor((pending.start + 1 - i) / 2)}
                        <p class="text-xs">
                            {remaining}
                            {remaining === 1 ? "request" : "requests"} left
                        </p>
                    {/if}
                    <p class="text-xs text-muted-foreground">
                        {p.model} · {p.revision}<br />{p.destination}
                    </p>
                    <p class="mt-2 text-xs">
                        Project {p.project} · {p.data_policy}
                    </p>
                    <p class="text-xs">
                        Capture for {p.retention_days}
                        {p.retention_days === 1 ? "day" : "days"} · {usd(
                            p.hold_usd,
                        )} per request from {p.budget}
                    </p>
                </article>
            {/each}
        </div>
        {#if pending.start % 2}
            <p>
                Only {label(plan.endpoints[1].name)} will receive prompt {firstPrompt +
                    1}.
            </p>
        {/if}
        <ol
            start={firstPrompt + 1}
            class="list-inside list-decimal divide-y rounded-md border px-3"
            aria-label="Prompts to send"
        >
            {#each quote.spec.prompts.slice(firstPrompt) as line (line)}<li
                    dir="auto"
                    class="py-2 [overflow-wrap:anywhere] whitespace-pre-wrap"
                >
                    {line}
                </li>{/each}
        </ol>
        <p>
            <strong>
                {usd(pending.hold) +
                    (resume ? " remaining hold" : " total hold")}
            </strong>
            · Up to {plan.max_tokens}
            output tokens per reply. Actual charges may differ.
        </p>
        {#if changed}<p role="alert">
                Funding or access changed. Edit and check the budget again.
            </p>{/if}
        <label class="flex items-start gap-2">
            <input type="checkbox" class="mt-1" bind:checked={consent} />I can
            send {resume
                ? "the remaining requests"
                : "these prompts to both models"} and retain the prompts and replies
            for evaluation only.
        </label>
        <Button disabled={changed || !consent} onclick={run}>
            Approve and send {pending.count}
            {pending.count === 1 ? "request" : "requests"}
        </Button>
    {:else}
        <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="font-medium">
                {resume
                    ? "Resume comparison"
                    : "Compare two models on the same prompts"}
            </h3>
            <label class="flex items-center gap-2 text-xs">
                Data
                <select
                    class="rounded-md border bg-background px-2 py-1"
                    bind:value={kind}
                    disabled={!!busy || !!resume}
                    onchange={() => {
                        sampleDefault = false;
                        left = "";
                        right = "";
                        notice = "";
                    }}
                >
                    <option value="customer">Company</option>
                    <option value="synthetic">Synthetic</option>
                </select>
            </label>
        </div>
        {#if resume}
            <p>
                {resume.completed} of {resume.prompts * 2} requests complete. Add
                the original {resume.prompts === 1
                    ? "prompt"
                    : resume.prompts + " prompts in the same order"}, including
                any context and reply instructions. Completed requests stay
                saved.
            </p>
        {/if}
        <div class="space-y-2">
            <div class="flex flex-wrap items-center justify-between gap-2">
                <label for="requests-input" class="mr-auto">
                    Prompts · {lines.length} of 25
                </label>
                {#if !raw.trim() && (!resume || kind === "synthetic")}
                    <Button
                        variant="ghost"
                        size="sm"
                        disabled={!!busy}
                        onclick={() => {
                            if (!resume) {
                                sampleDefault = true;
                                kind = "synthetic";
                                left = "";
                                right = "";
                            }
                            replaceDraft(samplePrompts);
                        }}
                    >
                        Use sample
                    </Button>
                {/if}
                {#if source?.lookup && !source.withContext}
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={!!busy}
                        onclick={() => {
                            matching = true;
                            notice = "";
                        }}
                    >
                        Match a second file
                    </Button>
                {:else if source?.withContext}
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={!!busy}
                        onclick={() => {
                            if (!source?.withContext) return;
                            raw =
                                raw === source.plain
                                    ? source.withContext
                                    : source.plain;
                            if (source.lookup && raw === source.plain)
                                source = { plain: raw, lookup: source.lookup };
                            notice = "";
                        }}
                    >
                        {raw === source.plain
                            ? "Add row context"
                            : "Remove row context"}
                    </Button>
                {/if}
                <input
                    type="file"
                    hidden
                    aria-label="Prompt file"
                    bind:this={file}
                    accept=".txt,.csv,.tsv,.json,.jsonl,.ndjson"
                    onchange={read}
                />
                <Button
                    size="sm"
                    variant="outline"
                    disabled={!!busy}
                    onclick={() => file?.click()}
                >
                    Import file
                </Button>
            </div>
            <Textarea
                id="requests-input"
                class="max-h-[50vh] min-h-32"
                placeholder="Paste one prompt per line, or import a CSV, TSV or JSON file with a prompt column."
                disabled={!!busy}
                bind:value={raw}
                oninput={(event) => {
                    // Once rows are edited, never attach the original context by position.
                    useOwnData();
                    source = null;
                    notice = "";
                    if (!event.currentTarget.value.trim()) instructions = "";
                }}
            />
            {#if source?.warning}
                <p role="status" class="text-muted-foreground">
                    {source.warning}
                </p>
            {:else if source?.withContext && raw === source.plain}
                <p class="text-xs text-muted-foreground">
                    The context column stays out until you add it. Add it before
                    editing prompts.
                </p>
            {/if}
            {#if raw.trim()}
                <div class="flex flex-wrap items-center justify-between gap-1">
                    <label for="reply-instructions" class="font-medium">
                        Reply instructions <span
                            class="font-normal text-muted-foreground"
                        >
                            (optional)
                        </span>
                    </label>
                    {#if source === samplePrompts && !instructions}
                        <button
                            class="text-primary hover:underline"
                            disabled={!!busy}
                            onclick={() => {
                                instructions = sampleInstructions;
                                notice = "";
                            }}
                        >
                            Use example instructions
                        </button>
                    {/if}
                </div>
                <Textarea
                    id="reply-instructions"
                    rows={2}
                    class="max-h-44 min-h-14"
                    autocomplete="off"
                    maxlength={1000}
                    disabled={!!busy}
                    placeholder="Add to every prompt, e.g. Reply in two sentences."
                    bind:value={instructions}
                    oninput={() => {
                        useOwnData();
                        notice = "";
                    }}
                />
            {/if}
            {#if problem}<p class="text-destructive" role="alert">
                    {problem}
                </p>{/if}
        </div>
        {#if !resume && canTry}
            <div
                class="flex flex-wrap items-center gap-3 rounded-lg border p-3"
            >
                <Button
                    variant={models.length >= 2 ? "outline" : "default"}
                    disabled={!!busy || !!problem || !lines.length}
                    onclick={() => {
                        notice = "";
                        inTab = true;
                    }}
                >
                    Compare in this tab
                </Button>
                <p class="min-w-44 flex-1 text-xs text-muted-foreground">
                    Judge replies side by side. Studio keeps usage records and
                    discards replies and votes when you leave.
                </p>
            </div>
            <h3 class="font-medium">Saved review</h3>
        {/if}
        {#if resume && !selected}
            <p role="alert">
                Check access and funding for {label(left)} and {label(right)} before
                resuming.
            </p>
        {:else if models.length >= 2}
            <div class="grid gap-3 sm:grid-cols-2">
                {#each ["First model", "Second model"] as name, i (name)}
                    <label class="min-w-0 font-medium">
                        {name}
                        <select
                            class="mt-1 block w-full min-w-0 rounded-md border bg-background p-2"
                            disabled={!!busy || !!resume}
                            value={i ? right : left}
                            onchange={(e) => {
                                if (i) right = e.currentTarget.value;
                                else left = e.currentTarget.value;
                                notice = "";
                            }}
                        >
                            <option value="">Choose a model</option>
                            {#each models as endpoint (endpoint.config.name)}
                                {@const value = endpoint.config.name}
                                <option
                                    {value}
                                    disabled={value === (i ? left : right)}
                                >
                                    {label(value) === value
                                        ? value
                                        : label(value) + " · " + value}
                                </option>
                            {/each}
                        </select>
                    </label>
                {/each}
            </div>
            <div class="flex flex-wrap items-center gap-3">
                <Button
                    disabled={!!busy || !selected || !!problem || !lines.length}
                    onclick={preview}
                >
                    {busy === "preview" ? "Checking…" : "Check budget"}
                </Button>
                <p class="text-xs text-muted-foreground">
                    Checks prompts in this workspace. No model calls.
                </p>
            </div>
        {:else}
            <p>
                {models.length} of 2 endpoints ready for {kind === "customer"
                    ? "company"
                    : "synthetic"} data. Both must be funded and allowed to keep prompts
                and replies for evaluation.
            </p>
            {#if unavailable.length}
                <details>
                    <summary class="cursor-pointer font-medium">
                        Why endpoints are unavailable
                    </summary>
                    <ul
                        class="mt-2 max-h-48 space-y-1 overflow-auto text-xs"
                        aria-label="Endpoint checks"
                    >
                        {#each unavailable as endpoint (endpoint.name)}
                            <li
                                class="flex flex-wrap justify-between gap-x-3 gap-y-1 border-b py-1"
                            >
                                <span class="min-w-0 wrap-anywhere">
                                    {label(endpoint.name)}
                                </span>
                                <span class="text-muted-foreground">
                                    {endpoint.issue}
                                </span>
                            </li>
                        {/each}
                    </ul>
                    <p class="mt-2 text-xs text-muted-foreground">
                        For capture, use an approved endpoint with trace
                        metadata and “Also keep prompts and replies for
                        evaluation”.
                    </p>
                </details>
            {/if}
            <div class="flex flex-wrap gap-2">
                <Button
                    size="sm"
                    variant="outline"
                    disabled={!!busy}
                    onclick={() =>
                        startInferenceSetup(studio, {
                            "trace.evidence_kind": kind,
                        })}
                >
                    Set up an endpoint
                </Button>
                <input
                    type="file"
                    hidden
                    aria-label="File with two replies per request"
                    bind:this={replyInput}
                    accept=".csv,.tsv,.json,.jsonl,.ndjson"
                    disabled={!!busy}
                    onchange={() => {
                        if (!busy && replyInput?.files?.[0]) {
                            replyFile = replyInput.files[0];
                            notice = "";
                        }
                    }}
                />
                <Button
                    size="sm"
                    variant="outline"
                    disabled={!!busy}
                    onclick={() => replyInput?.click()}
                >
                    Review replies from a file
                </Button>
            </div>
            <p class="text-xs text-muted-foreground">
                Already have two replies per request? Review them in your
                browser without calling a model.
            </p>
        {/if}
    {/if}
    {#if notice}<p role="alert">{notice}</p>{/if}
    {#if busy !== "run" && !matching && !replyFile && !inTab}
        <Button
            size="sm"
            disabled={!!busy}
            variant="ghost"
            onclick={() => finish()}
        >
            Cancel
        </Button>
    {/if}
</section>
