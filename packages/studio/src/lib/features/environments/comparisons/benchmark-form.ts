import type { FieldSpec, FieldValues, FormValues } from "#lib/forms/index.ts";
import { inferenceKeyProvider } from "#lib/features/inference/key-provider.ts";
import type { InferenceEndpoint } from "#lib/features/inference/types.ts";
import { endpointConfig, type ComparisonSpec } from "./types.ts";

/** The tool protocol a form starts with: native only when every chosen model supports it. */
export function comparisonProtocol(
    endpoints: readonly InferenceEndpoint[],
    previous: ComparisonSpec,
): string {
    if (previous.protocol) return previous.protocol;
    const selected = endpoints.filter((e) =>
        (previous.models ?? []).includes(endpointConfig(e).name ?? ""),
    );
    return selected.length &&
        selected.every((e) => endpointConfig(e).tool_calling === "native")
        ? "native_tools"
        : "json_actions";
}

/** Whether choosing `names` requires JSON actions, as one of them lacks native tool calls. */
export function needsJsonActions(
    endpoints: readonly InferenceEndpoint[],
    names: readonly string[],
): boolean {
    return endpoints.some(
        (e) =>
            names.includes(endpointConfig(e).name ?? "") &&
            endpointConfig(e).tool_calling !== "native",
    );
}

/** The "Benchmark models" fields, restoring `previous` choices. */
export function comparisonFields(
    endpoints: readonly InferenceEndpoint[],
    previous: ComparisonSpec = {},
    developmentCount?: number,
): FieldSpec[] {
    const names = endpoints.map((e) => endpointConfig(e).name ?? "");
    const direct = previous.protocol === "direct_answer";
    const models: FieldSpec = {
        name: "models",
        label: "Models",
        type: "choices",
        value: (previous.models ?? []).filter((name) => names.includes(name)),
    };
    if (previous.blind_review) {
        const max = Math.min(developmentCount || 128, 128);
        return [
            models,
            {
                name: "max_cases",
                label: "Development questions",
                type: "number",
                value: Math.min(
                    max,
                    typeof previous.max_cases === "number"
                        ? previous.max_cases
                        : 5,
                ),
                min: 1,
                max,
                required: true,
                hint: "Two calls per question. Reference answers and final tests stay in this workspace.",
            },
        ];
    }
    return [
        models,
        {
            name: "protocol",
            label: direct ? "Response format" : "How the model uses tools",
            value: comparisonProtocol(endpoints, previous),
            required: true,
            advanced: true,
            options: [
                {
                    value: "direct_answer",
                    label: "Direct answers",
                },
                {
                    value: "native_tools",
                    label: "Native tool calls",
                },
                {
                    value: "json_actions",
                    label: "JSON actions",
                },
            ],
            hint: "Use direct answers for tasks without tools.",
        },
        {
            name: "split",
            label: "Task split",
            value: previous.split || "dev",
            required: true,
            options: [
                { value: "dev", label: "Development" },
                {
                    value: "test",
                    label: "Test · final results",
                },
            ],
        },
        {
            name: "full_split",
            label: "Use every task in this split",
            type: "checkbox",
            value: previous.max_cases === "all",
            live: true,
        },
        {
            name: "max_cases",
            label: "Tasks per model",
            type: "number",
            value: previous.max_cases === "all" ? 3 : previous.max_cases || 3,
            min: 1,
            max: 256,
            required: true,
        },
        ...(direct
            ? [
                  {
                      name: "prompt_search",
                      type: "checkbox" as const,
                      label: "Try to improve the prompt",
                      advanced: true,
                      value: previous.prompt_search ?? false,
                      hint: "One model on development tasks. Try up to two more prompts if the original misses a task.",
                  },
              ]
            : []),
        {
            name: "max_requests",
            label: "Total request limit",
            type: "number",
            value: previous.max_requests || 24,
            min: 1,
            max: 256,
            required: true,
        },
        {
            name: "repetitions",
            label: "Repeats per task",
            type: "number",
            value: previous.repetitions || 1,
            min: 1,
            max: 10,
            required: true,
            advanced: true,
            hint: "Repeats measure variation on the same tasks.",
        },
        {
            name: "concurrency",
            label: "Concurrent tasks",
            type: "number",
            value: previous.concurrency || 1,
            min: 1,
            max: 4,
            required: true,
            advanced: true,
        },
        {
            name: "warmup_cases",
            label: "Warm-up tasks per model",
            type: "number",
            value: previous.warmup_cases || 0,
            min: 0,
            max: 5,
            required: true,
            advanced: true,
            hint: "Warm-up is excluded from quality and timing results. Its requests and charges still count.",
        },
        {
            name: "seed",
            label: "Order seed",
            type: "number",
            value: previous.seed || 0,
            min: 0,
            max: 4294967295,
            required: true,
            advanced: true,
        },
        {
            name: "task_deadline_ms",
            label: "Time per task (ms)",
            type: "number",
            value: previous.task_deadline_ms,
            min: 1,
            max: 600000,
            advanced: true,
            hint: "Score cost per correct, on-time result. This does not cancel requests.",
        },
        {
            name: "deadline_seconds",
            label: "Request deadline (seconds)",
            type: "number",
            value: previous.deadline_seconds || 600,
            min: 1,
            max: 600,
            required: true,
            advanced: true,
            hint: "Stops new requests. Calls already sent may finish and incur charges.",
        },
    ];
}

/**
 * Providers whose personal keys the chosen models need: public OpenAI or Anthropic
 * endpoints without a configured credential.
 */
export function personalProviders(
    endpoints: readonly InferenceEndpoint[],
    models: readonly string[],
): string[] {
    const providers = endpoints
        .filter(
            (e) =>
                models.includes(endpointConfig(e).name ?? "") &&
                e.credential_configured === false &&
                inferenceKeyProvider(e),
        )
        .map((e) => endpointConfig(e).provider ?? "");
    return [...new Set(providers)];
}

/** The benchmark-plan request for the submitted values. Rejects zero or over four models. */
export function benchmarkRequest(
    values: FieldValues,
    endpoints: readonly InferenceEndpoint[],
    blind = false,
): ComparisonSpec {
    const models = (values.models as string[] | undefined) ?? [];
    if (!models.length || models.length > 4)
        throw new Error("Select one to four endpoints.");
    if (blind) {
        const count = Number(values.max_cases);
        if (
            models.length !== 2 ||
            models[0] === models[1] ||
            !Number.isInteger(count) ||
            count < 1 ||
            count > 128
        )
            throw new Error(
                "Choose two different models and 1 to 128 development questions.",
            );
        values = {
            models,
            blind_review: true,
            protocol: "direct_answer",
            split: "dev",
            max_cases: count,
            max_requests: count * 2,
        };
    }
    const spec: ComparisonSpec = { ...values, models };
    if (values.full_split === true) {
        if (spec.prompt_search)
            throw new Error("Turn off prompt search to use the full split.");
        spec.max_cases = "all";
    }
    delete spec.full_split;
    if (spec.prompt_search && Number(spec.max_cases) > 20)
        throw new Error("Choose up to 20 tasks for prompt search.");
    if (!spec.prompt_search) delete spec.prompt_search;
    else if (
        models.length !== 1 ||
        spec.split !== "dev" ||
        spec.protocol !== "direct_answer" ||
        (spec.repetitions ?? 1) !== 1 ||
        spec.warmup_cases
    )
        throw new Error(
            "Use one model, direct answers and development tasks. Turn off repeats and warm-ups to improve the prompt.",
        );
    const providers = personalProviders(endpoints, models);
    if (providers.length) spec.personal_providers = providers;
    return spec;
}

/** Fill a new direct-answer comparison's request limit only until the user edits it. */
export function coverageControls(
    counts: { dev?: number; test?: number } | undefined,
    previous: ComparisonSpec,
) {
    let edited = previous.max_requests !== undefined;
    const size = (values: FormValues) =>
        values.split === "test" ? counts?.test : counts?.dev;
    const requests = (values: FormValues) => {
        const tasks = size(values);
        if (
            !tasks ||
            values.protocol !== "direct_answer" ||
            !Array.isArray(values.models)
        )
            return 0;
        return (
            values.models.length *
            (tasks * Number(values.repetitions || 1) +
                Math.min(tasks, Number(values.warmup_cases || 0)))
        );
    };
    return {
        change(name: string, values: FormValues) {
            if (name === "max_requests") edited = true;
            if (edited) return;
            if (values.full_split && requests(values))
                values.max_requests = Math.min(requests(values), 256);
            else if (name === "full_split") values.max_requests = 24;
        },
        update(values: FormValues) {
            const count = size(values);
            const needed = requests(values);
            return {
                full_split: {
                    hidden: !!values.prompt_search,
                    hint:
                        values.full_split && count
                            ? `${count} tasks per model${needed ? " · " + needed + " requests total" : ""}${needed > 256 ? ". Over the 256 request limit. Choose fewer models or tasks." : ""}`
                            : values.split === "test"
                              ? "A held-out split can be used once. Include every model you want to compare."
                              : undefined,
                },
                max_cases: {
                    hidden: !!values.full_split,
                    max: values.prompt_search ? 20 : 256,
                },
                prompt_search: { hidden: !!values.full_split },
            };
        },
    };
}
