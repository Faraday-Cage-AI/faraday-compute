import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { cleanup, render } from "vitest-browser-svelte";
import { sha256 } from "#lib/features/data/logic.ts";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
} from "#lib/test/studio-harness.ts";
import { compareEnvironment } from "../comparisons/actions.ts";
import { openEnvironment } from "../open.ts";
import { workflowDetailViews } from "./detail-views.ts";
import { activity, environment } from "./testing/fixtures.ts";
import type { WorkflowActivity, WorkflowEnvironment } from "./types.ts";

vi.mock("../comparisons/actions.ts", () => ({
    compareEnvironment: vi.fn(() => true),
    showEnvironmentPreview: vi.fn(),
    startModelComparison: vi.fn(),
}));

const compare = vi.mocked(compareEnvironment);

beforeEach(() => {
    compare.mockClear();
});

afterEach(() => {
    resetShell();
    vi.unstubAllGlobals();
});

const recordPath = (id: string) => `/v1/environments/${id}`;
const activityPath = (id: string) => `/v1/environments/${id}/activity`;

function setup(
    route: (
        url: string,
        init: RequestInit,
    ) => Response | Promise<Response> | undefined,
) {
    const h = connectHarness(createHarness());
    h.route = async (url, init) => (await route(url, init)) ?? h.normal(url);
    render(DetailHost, {
        props: { views: workflowDetailViews },
        context: studioContext(h.studio),
    });
    return h;
}

function show(
    record: WorkflowEnvironment = environment("env"),
    saved: WorkflowActivity | null = activity(),
    route?: (url: string, init: RequestInit) => Response | undefined,
) {
    const h = setup((url, init) => {
        const answer = route?.(url, init);
        if (answer) return answer;
        if (url === recordPath(record.id)) return response(200, record);
        if (url === activityPath(record.id))
            return saved ? response(200, saved) : response(500, {});
    });
    openEnvironment(h.studio, { id: record.id });
    return h;
}

const dialog = () => page.getByRole("dialog");

it("test_navigation_ignores_closed_old_and_disconnected_reads", async ({
    onTestFinished,
}) => {
    const warnings = vi.spyOn(console, "warn");
    onTestFinished(() => {
        warnings.mockRestore();
    });
    const replies = new Map<string, ReturnType<typeof deferred<Response>>>();
    const reply = (url: string) => {
        if (!replies.has(url)) replies.set(url, deferred<Response>());
        return replies.get(url)!;
    };
    const h = setup((url) =>
        url.startsWith("/v1/environments/") ? reply(url).wait() : undefined,
    );
    const resolve = async (id: string) => {
        await expect.poll(() => reply(recordPath(id)).requested).toBe(true);
        reply(recordPath(id)).resolve(response(200, environment(id)));
        reply(activityPath(id)).resolve(response(200, activity()));
    };

    openEnvironment(h.studio, { id: "first" });
    await expect.poll(() => reply(recordPath("first")).requested).toBe(true);
    openEnvironment(h.studio, { id: "second" });
    await resolve("second");
    await expect.poll(() => h.studio.detail?.title).toBe("second");
    await expect.element(dialog().getByText("Run a baseline")).toBeVisible();
    expect(h.studio.selected?.id).toBe("second");

    await resolve("first");
    await Promise.resolve();
    expect(h.studio.detail?.title).toBe("second");
    expect(h.studio.selected?.id).toBe("second");

    openEnvironment(h.studio, { id: "third" });
    await expect.poll(() => reply(recordPath("third")).requested).toBe(true);
    h.studio.closeDetail();
    await resolve("third");
    await Promise.resolve();
    expect(h.studio.detail).toBeNull();
    expect(h.studio.selected?.id).toBe("second");

    openEnvironment(h.studio, { id: "fourth" });
    await expect.poll(() => reply(recordPath("fourth")).requested).toBe(true);
    h.studio.epoch++;
    await resolve("fourth");
    await Promise.resolve();
    expect(h.studio.selected?.id).toBe("second");
    expect(h.studio.detail?.title).toBe("Workflow environment");
    expect(warnings.mock.calls.flat().join(" ")).not.toContain("derived_inert");
});

it("test_failed_activity_keeps_data_and_failed_data_offers_retry", async () => {
    const h = show(environment("first"), null);
    await expect
        .element(
            dialog().getByText(/Could not load this workflow's saved work/),
        )
        .toBeVisible();
    await expect
        .element(
            dialog().getByRole("button", {
                name: "Data, tools and training files",
            }),
        )
        .toBeVisible();
    expect(h.studio.selected?.id).toBe("first");
    expect(h.studio.detail?.title).toBe("first");
    cleanup();

    let fail = true;
    const second = show(environment("second"), activity(), (url) =>
        url === recordPath("second") && fail
            ? response(500, { detail: "private-error" })
            : undefined,
    );
    await expect
        .element(dialog().getByText(/could not be loaded/))
        .toBeVisible();
    expect(second.studio.detail).toMatchObject({
        title: "Workflow unavailable",
        label: "Try again",
    });
    expect(document.body.textContent).not.toMatch(/private-error/);

    fail = false;
    await dialog().getByRole("button", { name: "Try again" }).click();
    await expect.element(dialog().getByText("Run a baseline")).toBeVisible();
    expect(second.studio.detail).toMatchObject({
        title: "second",
        label: "Workflow environment",
    });
});

it("test_partial_synthetic_results_cost_holds_and_plan_state_are_not_success", async () => {
    const a = activity();
    a.comparisons.items = [
        {
            id: "run",
            state: "interrupted",
            split: "dev",
            protocol: "native_tools",
            evidence_kind: "synthetic",
            models: ["<script>"],
            created_at: "2026-01-02T03:04:05Z",
            summary: [
                {
                    model: "<script>",
                    passed: 1,
                    planned_cases: 5,
                    completed_cases: 2,
                    coverage_gaps: 1,
                },
            ],
            request_costs: {
                held_usd: "0.10",
                recorded_charges_usd: "0",
                awaiting_charge_review: 2,
                unrecorded_accounting: 0,
            },
        },
    ];
    a.drafts.items = [
        {
            id: "draft",
            spec: { name: "<script>", method: "sft_env" },
            revision: 2,
            missing: [],
            plan_id: null,
        },
    ];
    a.plans.items = [
        {
            id: "plan",
            name: "draft",
            method: "sft_env",
            status: "submitted",
            draft_revision: 1,
            compute_budget: { max_compute_usd: 2 },
        },
    ];
    a.drafts.truncated = true;
    const h = show(environment("env"), a);

    await expect
        .element(dialog().getByText(/1 \/ 5 tasks passed · 2 evaluated/))
        .toBeVisible();
    await expect
        .element(dialog().getByText(/2 awaiting charge review/))
        .toBeVisible();
    await expect
        .element(dialog().getByText(/Provider bill not verified/))
        .toBeVisible();
    await expect
        .element(dialog().getByText("submitted", { exact: true }))
        .toBeVisible();
    await expect
        .element(dialog().getByText(/latest 50 learning drafts/))
        .toBeVisible();
    await expect
        .element(dialog().getByText("Workflow SFT · revision 2"))
        .toBeVisible();
    await expect
        .element(dialog().getByText("Workflow SFT · compute cap $2"))
        .toBeVisible();
    await expect
        .element(dialog().getByText("Review your results"))
        .toBeVisible();
    await expect.element(dialog().getByText("Not configured")).toBeVisible();
    expect(document.querySelector("[role=dialog] script")).toBeNull();

    await dialog().getByRole("button", { name: "Resume draft" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "learning-draft:draft",
        title: "<script>",
    });
});

it("opens the plan, the report and the deployment page from saved work", async () => {
    const a = activity();
    a.compute.cluster_configured = true;
    a.comparisons.items = [
        {
            id: "active-run",
            state: "running",
            models: ["baseline"],
            summary: [],
            request_costs: { held_usd: 0, recorded_charges_usd: 0 },
        },
    ];
    a.plans.items = [
        { id: "plan", name: "job", method: "grpo_env", status: "draft" },
    ];
    const h = show(environment("env"), a);
    await expect
        .element(dialog().getByText("Configured · readiness not checked"))
        .toBeVisible();
    await expect
        .element(dialog().getByRole("link", { name: "Open deployment" }))
        .toHaveAttribute("href", "/studio/deployment");

    await dialog().getByRole("button", { name: "Follow comparison" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "environment-report:active-run",
        view: "environment-report",
    });

    openEnvironment(h.studio, { id: "env" });
    await dialog().getByRole("button", { name: "Review job plan" }).click();
    expect(h.studio.detail).toMatchObject({ key: "plan:plan", title: "job" });
});

it("starts comparisons and learning drafts with this data version selected", async () => {
    const h = show();
    const method = () =>
        h.studio.form?.fields.find((f) => f.name === "method")?.value;
    await dialog().getByRole("button", { name: "Compare models" }).click();
    expect(compare).toHaveBeenLastCalledWith(h.studio, "env");
    await dialog().getByRole("button", { name: "New comparison" }).click();
    expect(compare).toHaveBeenCalledTimes(2);

    await dialog().getByRole("button", { name: "New SFT draft" }).click();
    await expect.poll(() => h.studio.form?.title).toBe("New learning draft");
    expect(method()).toBe("sft_env");
    h.studio.closeForm();
    await dialog().getByRole("button", { name: "New RL draft" }).click();
    await expect.poll(method).toBe("grpo_env");
    h.studio.closeForm();

    await dialog()
        .getByRole("button", { name: "Data, tools and training files" })
        .click();
    await dialog().getByRole("button", { name: "Teach this workflow" }).click();
    await expect.poll(method).toBe("sft_env");
    h.studio.closeForm();
    await dialog()
        .getByRole("button", { name: "Start workflow RL draft" })
        .click();
    await expect.poll(method).toBe("grpo_env");
    h.studio.closeForm();
    await dialog()
        .getByRole("button", { name: "Compare models" })
        .last()
        .click();
    expect(compare).toHaveBeenCalledTimes(3);
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(0);
});

it("checks recorded paths, opens the rules and downloads verified files", async () => {
    const content = "rows";
    const record = environment("env");
    record.files = { "train.sft.jsonl": await sha256(new Blob([content])) };
    const h = show(record, activity(), (url, init) => {
        if (url === "/v1/environments/env/verify" && init.method === "POST")
            return response(200, { checked: 4 });
        if (url.endsWith("/files/train.sft.jsonl"))
            return {
                ...response(200, {}),
                blob: async () => new Blob([content]),
            } as unknown as Response;
    });

    await dialog()
        .getByRole("button", { name: "Data, tools and training files" })
        .click();
    await dialog()
        .getByRole("button", { name: "Check recorded paths" })
        .click();
    await expect
        .element(
            dialog().getByText(
                "4 reference paths passed. No model called. This checks the recorded tasks and grader, not model quality.",
            ),
        )
        .toBeVisible();

    await dialog()
        .getByRole("button", { name: "Download training and eval files" })
        .click();
    await dialog()
        .getByRole("button", { name: "Download train.sft.jsonl" })
        .click();
    await expect
        .poll(() => h.downloads.map((d) => d.filename))
        .toEqual(["train.sft.jsonl"]);
    expect(
        h.calls.some(
            (c) =>
                c.path ===
                "/v1/data/artifacts/environments/env/files/train.sft.jsonl",
        ),
    ).toBe(true);

    await dialog().getByRole("button", { name: "Evaluation rules" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "workflow-rules:env",
        title: "Evaluation rules",
        label: "Final test",
    });
});

it("a blocked source keeps its counts but disables comparisons, drafts, rules and downloads", async () => {
    const blocked = {
        state: "blocked" as const,
        usable: false,
        reason: "A source trace was withdrawn.",
        traces: [{ id: "tr-1", state: "withdrawn" }],
    };
    const record = { ...environment("env"), source_eligibility: blocked };
    const a = activity();
    a.source_eligibility = blocked;
    show(record, a);

    await expect
        .element(dialog().getByText("Review source permissions"))
        .toBeVisible();
    await expect.element(dialog().getByText("4 tasks")).toBeVisible();
    for (const name of [
        "New comparison",
        "New SFT draft",
        "New RL draft",
        "Evaluation rules",
    ])
        await expect
            .element(dialog().getByRole("button", { name, exact: true }))
            .toBeDisabled();
    expect(
        dialog().getByRole("button", { name: "Compare models" }).elements(),
    ).toHaveLength(0);

    await dialog()
        .getByRole("button", { name: "Data, tools and training files" })
        .click();
    for (const name of [
        "Compare models",
        "Check recorded paths",
        "Teach this workflow",
        "Start workflow RL draft",
    ])
        await expect
            .element(dialog().getByRole("button", { name }))
            .toBeDisabled();
    await dialog()
        .getByRole("button", { name: "Download training and eval files" })
        .click();
    await expect
        .element(
            dialog().getByRole("button", { name: "Download train.sft.jsonl" }),
        )
        .toBeDisabled();
    await expect
        .element(
            dialog()
                .getByRole("button", { name: "Review source trace" })
                .first(),
        )
        .toBeVisible();
});

it("refreshing the workflow reads the saved state again without writing", async () => {
    const h = show();
    await expect.element(dialog().getByText("Run a baseline")).toBeVisible();
    const before = h.calls.filter((c) => c.path === activityPath("env")).length;
    await dialog().getByRole("button", { name: "Refresh workflow" }).click();
    await expect
        .poll(
            () => h.calls.filter((c) => c.path === activityPath("env")).length,
        )
        .toBe(before + 1);
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(0);
});

it("reviews Harbor LoRA without spending and submits only the reviewed ID", async () => {
    const env = environment("orders");
    env.policy.project = "inventory";
    const sent: Record<string, unknown>[] = [];
    const h = show(env, activity(), (url, init) => {
        if (init.method !== "POST") return;
        const body = JSON.parse(String(init.body));
        if (url === "/v1/managed-runs/prepare?include_blocked=true") {
            expect(body.method).toBe("grpo_env");
            expect(body.dataset).toBe("orders");
            return response(200, {
                reserved: false,
                profile_sha256: "a".repeat(64),
                request: {
                    id: body.id,
                    source: { kind: "environments", id: body.dataset },
                    recipe: {
                        method: body.method,
                        lora_rank: 16,
                        max_steps: 32,
                    },
                    model: body.model,
                    serving_requests: 32,
                    serving_seconds: 900,
                    evaluation: { min_score: 0.9 },
                },
                compute_hold_usd: "2.37",
                inference_hold_usd: "0.32",
                idle_seconds: 300,
            });
        }
        if (url === "/v1/managed-runs") {
            expect(
                new Headers(init.headers).get("X-Faraday-Profile-SHA256"),
            ).toBe("a".repeat(64));
            sent.push(body);
            return response(202, {
                id: body.id.replaceAll("-", ""),
                phase: "queued",
                request: body,
            });
        }
    });
    h.studio.managed.catalog = {
        available: true,
        compute: { profile_sha256: "a".repeat(64) },
        project: "inventory",
        models: [],
        synthetic_only: true,
        training_options: [{ method: "grpo_env", models: ["tiny"] }],
    };
    await dialog().getByRole("button", { name: "Review run" }).click();
    await expect.element(dialog().getByText(/Budget hold/)).toBeVisible();
    expect(sent).toHaveLength(0);
    await dialog().getByRole("button", { name: "Start training" }).click();
    await vi.waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toMatchObject({
        source: { id: "orders" },
        recipe: { lora_rank: 16, method: "grpo_env" },
    });
});
