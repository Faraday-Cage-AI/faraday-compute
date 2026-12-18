import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import DetailHost from "#lib/shell/detail-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openPlan } from "./open.ts";
import PlanView from "./plan-view.svelte";
import { digest, plan, profile, requested, sent } from "./testing/fixtures.ts";
import type { Plan, PlanProvenance } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const id = "9a7e000001ab";
const path = `/v1/plans/${id}`;

const provenance: PlanProvenance = {
    learning_draft_id: "1ea4d4af7001",
    revision: 3,
    model_choice: "Qwen2.5-7B",
    source: {
        kind: "environments",
        id: "e9v1r0n0001",
        name: "triage-flow",
        file: "train.sft.jsonl",
    },
    verification: "Model identity and cluster inputs still need verification.",
};

const blockedSource = {
    state: "blocked" as const,
    usable: false,
    reason: "A source trace was withdrawn.",
    traces: [{ id: "tr-1", state: "withdrawn" }],
};

function file(h: Harness, text: string): Response {
    return {
        ...h.response(200, {}),
        blob: async () => new Blob([text]),
    } as unknown as Response;
}

async function show(
    record: Plan = plan(),
    { writes = false, profiles = [] as ReturnType<typeof profile>[] } = {},
) {
    const h = connectHarness(createHarness(), { apply_enabled: writes });
    h.studio.profiles = profiles;
    let current = record;
    h.route = async (url, options) => {
        if (url === path && !options.method) return h.response(200, current);
        if (url === path && options.method === "DELETE") {
            current = { ...current, status: "deletion_requested" };
            return h.response(200, current);
        }
        if (url === `${path}/approve`) {
            current = { ...current, status: "approved" };
            return h.response(200, current);
        }
        if (url === `${path}/apply`) {
            current = { ...current, status: "submitted" };
            return h.response(200, current);
        }
        if (url === `${path}/status`)
            return h.response(200, {
                phase: "running",
                observed_at: "2026-12-02T10:00:00+00:00",
                plan_status: current.status,
            });
        if (url === `${path}/results`)
            return h.response(200, {
                gate_passed: true,
                score: 0.875,
                total: 16,
                errors: 1,
            });
        if (url === `${path}/events`)
            return h.response(200, [
                {
                    at: "2026-12-01T10:00:00+00:00",
                    action: "plan_created",
                    detail: { digest },
                },
            ]);
        if (url.startsWith(`${path}/manifests?`)) return file(h, "kind: Job");
        if (url.startsWith(`${path}/preparation?`))
            return h.response(200, { resources: [{ kind: "Namespace" }] });
        if (url === "/v1/plans") return h.response(200, [current]);
        if (url === "/v1/cluster/profiles") return h.response(200, profiles);
        if (url === "/v1/environments")
            return h.response(200, { items: [], errors: [] });
        return h.normal(url);
    };
    openPlan(h.studio, { id });
    const context = studioContext(h.studio);
    render(PlanView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    render(FormHost, { context });
    await expect
        .element(page.getByText(record.id, { exact: true }))
        .toBeVisible();
    return h;
}

it("loads the plan, shows its record and renames the detail", async () => {
    const h = await show(plan({ spec: { compute_budget: null } }));

    await expect
        .element(page.getByText("draft", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("faraday-synthetic-support", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText(digest, { exact: true }))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "Show full digest" }).click();
    await expect.element(page.getByText(digest, { exact: true })).toBeVisible();
    await expect
        .element(page.getByText("kind-faraday", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Configuration" }))
        .toBeVisible();
    await expect
        .element(
            page.getByRole("button", {
                name: "Kubernetes manifest (2 resources)",
            }),
        )
        .toBeVisible();
    expect(h.studio.detail).toMatchObject({
        key: `plan:${id}`,
        title: "support-tune",
        label: "training plan",
    });
});

it("estimates a training plan's compute against its budget", async () => {
    await show(
        plan({
            spec: {
                compute_budget: { gpu_hourly_usd: 2.5, max_compute_usd: 25 },
                timeout_seconds: 7200,
            },
        }),
    );

    await expect
        .element(page.getByRole("note"))
        .toHaveTextContent("Up to $5.00 estimated job compute · $25.00 budget");
    await expect
        .element(page.getByRole("note"))
        .toHaveTextContent(
            "Based on your GPU rate and job deadline. Storage, idle cluster costs and termination delays are separate.",
        );
});

it("asks for a budget when a training plan has none", async () => {
    await show();

    await expect
        .element(page.getByRole("note"))
        .toHaveTextContent(
            "Add a compute budget in a new plan before submitting training. This draft can be reviewed now.",
        );
});

it("a blocked source disables its downloads and approval and says why", async () => {
    await show(plan({ source_eligibility: blockedSource, provenance }), {
        writes: true,
    });
    const reason = "Review source permissions before using this copy.";

    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Source permission needs attention");
    for (const name of [
        "Download YAML",
        "Stage inputs",
        "Review and approve",
    ]) {
        const button = page.getByRole("button", { name });
        await expect.element(button).toBeDisabled();
        await expect.element(button).toHaveAccessibleDescription(reason);
        await expect
            .element(button)
            .toHaveAttribute(
                "title",
                "Review source permissions before using this copy",
            );
    }
    await expect.element(page.getByText(reason, { exact: true })).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Foundation YAML" }))
        .toBeEnabled();
});

it("disabled cluster writes disable deletion and say why", async () => {
    await show(plan({ status: "approved" }));
    const reason =
        "Cluster writes are disabled on this instance. Approval saves a decision; it does not start the workload.";

    for (const name of ["Submit to cluster", "Delete namespace"]) {
        const button = page.getByRole("button", { name });
        await expect.element(button).toBeDisabled();
        await expect.element(button).toHaveAccessibleDescription(reason);
        await expect
            .element(button)
            .toHaveAttribute("title", "Cluster writes are disabled");
    }
    await expect
        .element(page.getByRole("button", { name: "Review and approve" }))
        .not.toBeInTheDocument();
});

it("reads live status and the audit trail into the output", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Check live status" }).click();
    await expect
        .element(page.getByRole("heading", { level: 3, name: "Live status" }))
        .toBeVisible();
    await expect
        .element(page.getByText("running", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText(/Saved plan\s+state: draft\./))
        .toBeVisible();

    await page.getByRole("button", { name: "Audit trail" }).click();
    await expect
        .element(page.getByRole("heading", { level: 3, name: "Audit trail" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { level: 3, name: "Live status" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText("plan created", { exact: true }))
        .toBeVisible();
    expect(requested(h, `${path}/events`)).toBe(true);
    await expect
        .element(page.getByRole("button", { name: "Collect results" }))
        .not.toBeInTheDocument();
});

it("collects an evaluation's results", async () => {
    await show(plan({ spec: { kind: "evaluation", name: "support-eval" } }));

    await page.getByRole("button", { name: "Collect results" }).click();

    await expect
        .element(
            page.getByRole("heading", { level: 3, name: "Evaluation results" }),
        )
        .toBeVisible();
    await expect
        .element(page.getByText("passed", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("87.5%", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("16", { exact: true })).toBeVisible();
});

it("downloads the manifest and the foundation resources", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Download YAML" }).click();
    await expect.poll(() => h.downloads.length).toBe(1);
    await page.getByRole("button", { name: "Foundation YAML" }).click();
    await expect.poll(() => h.downloads.length).toBe(2);

    expect(h.downloads.map((d) => d.filename)).toEqual([
        "support-tune.yaml",
        "support-tune-foundation.yaml",
    ]);
    expect(requested(h, `${path}/manifests?foundation_only=false`)).toBe(true);
    expect(requested(h, `${path}/manifests?foundation_only=true`)).toBe(true);
    expect(await h.downloads[0].blob.text()).toBe("kind: Job");
});

it("approving posts the digest and reloads the plan", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Review and approve" }).click();
    const form = page.getByRole("dialog", { name: "Approve plan" });
    await expect.element(form).toBeVisible();
    await expect
        .element(
            form.getByText(
                "support-tune · faraday-synthetic-support · context: kind-faraday",
            ),
        )
        .toBeVisible();
    await expect
        .element(form.getByRole("textbox", { name: "Plan digest" }))
        .toHaveValue(digest);
    await form
        .getByRole("checkbox", {
            name: "I reviewed this plan's configuration, manifest and cluster target.",
        })
        .click();
    await form.getByRole("button", { name: "Approve plan" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, `${path}/approve`)).toEqual({ digest });
    await expect
        .element(page.getByText("approved", { exact: true }))
        .toBeVisible();
    expect(h.studio.notice.message).toBe(
        "Plan approved. No workload was submitted.",
    );
});

it("submitting needs the plan name typed out", async () => {
    const h = await show(plan({ status: "approved" }), { writes: true });

    await page.getByRole("button", { name: "Submit to cluster" }).click();
    const form = page.getByRole("dialog", { name: "Submit to cluster" });
    await expect
        .element(
            form.getByText(
                "Submit support-tune to kind-faraday, namespace faraday-synthetic-support. This can start a paid workload.",
            ),
        )
        .toBeVisible();
    await form
        .getByRole("textbox", { name: "Type support-tune to confirm" })
        .fill("support");
    await form
        .getByRole("checkbox", {
            name: "I approve starting this workload on the displayed cluster.",
        })
        .click();
    await form.getByRole("button", { name: "Submit workload" }).click();
    await expect
        .element(form.getByRole("alert"))
        .toHaveTextContent(
            "The confirmation does not match the displayed target.",
        );
    expect(requested(h, `${path}/apply`)).toBe(false);

    await form
        .getByRole("textbox", { name: "Type support-tune to confirm" })
        .fill("support-tune");
    await form.getByRole("button", { name: "Submit workload" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(requested(h, `${path}/apply`)).toBe(true);
    await expect
        .element(page.getByText("submitted", { exact: true }))
        .toBeVisible();
    expect(h.studio.notice.message).toBe(
        "Workload submitted. Check live status for readiness.",
    );
});

it("deleting the namespace asks in an alert dialog and sends DELETE", async () => {
    const h = await show(plan(), { writes: true });

    await page.getByRole("button", { name: "Delete namespace" }).click();
    const form = page.getByRole("alertdialog", { name: "Delete namespace" });
    await expect.element(form).toBeVisible();
    await form
        .getByRole("textbox", {
            name: "Type faraday-synthetic-support to confirm",
        })
        .fill("faraday-synthetic-support");
    await form
        .getByRole("checkbox", {
            name: "I reviewed the namespace and storage to be deleted.",
        })
        .click();
    await form.getByRole("button", { name: "Delete namespace" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(
        h.calls.some((c) => c.path === path && c.options.method === "DELETE"),
    ).toBe(true);
    await expect
        .element(page.getByText("deletion requested", { exact: true }))
        .toBeVisible();
    expect(h.studio.notice.message).toBe(
        "Deletion requested. Check live status to confirm completion.",
    );
});

it("preparing storage needs a compute setup for the plan's context", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Prepare storage" }).click();

    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Add a compute setup for this plan's cluster context first.");
    expect(h.studio.notice.error).toBe(true);
    expect(h.studio.form).toBeNull();
});

it("preparing storage downloads the setup's resources", async () => {
    const h = await show(plan(), {
        profiles: [
            profile(),
            profile({ context: "other", name: "elsewhere" }, "x"),
        ],
    });

    await page.getByRole("button", { name: "Prepare storage" }).click();
    const form = page.getByRole("dialog", { name: "Prepare private storage" });
    await expect
        .element(form.getByRole("combobox", { name: "Compute setup" }))
        .toHaveTextContent("gpu-pool");
    await expect
        .element(form.getByRole("combobox", { name: "Compute setup" }))
        .not.toHaveTextContent("elsewhere");
    await form.getByRole("button", { name: "Download preparation" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(requested(h, `${path}/preparation?profile_id=pr0f11e0001`)).toBe(
        true,
    );
    expect(h.downloads.map((d) => d.filename)).toEqual([
        `${id}-preparation.json`,
    ]);
    expect(JSON.parse(await h.downloads[0].blob.text())).toEqual({
        apiVersion: "v1",
        kind: "List",
        items: [{ kind: "Namespace" }],
    });
    expect(h.studio.notice.message).toBe(
        "Preparation downloaded. No cluster resources changed.",
    );
});

it("a learning draft plan links its workflow, draft and staging steps", async () => {
    const h = await show(
        plan({
            provenance,
            spec: { compute_budget: { gpu_hourly_usd: 1, max_compute_usd: 5 } },
        }),
    );

    await expect
        .element(page.getByText("From learning draft, revision 3"))
        .toBeVisible();
    await expect
        .element(page.getByText("Qwen2.5-7B · triage-flow · train.sft.jsonl"))
        .toBeVisible();
    await expect
        .element(
            page.getByRole("button", { name: "Learning draft provenance" }),
        )
        .toBeVisible();

    await page.getByRole("button", { name: "Back to workflow" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "environment:e9v1r0n0001",
        view: "environment",
        title: "triage-flow",
    });
    await page.getByRole("button", { name: "Open learning draft" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "learning-draft:1ea4d4af7001",
        view: "learning-draft",
    });
    await page.getByRole("button", { name: "Stage inputs" }).click();
    expect(h.studio.detail).toEqual({
        key: `plan-training-inputs:${id}`,
        title: "Prepare training inputs",
        label: "support-tune",
        view: "plan-training-inputs",
        params: { id },
    });
});

it("shows why the plan could not be loaded", async () => {
    const h = connectHarness(createHarness());
    h.route = async (url) =>
        url === path ? h.response(404, { detail: "Not found" }) : h.normal(url);
    openPlan(h.studio, { id });
    render(PlanView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });

    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("This plan could not be loaded.");
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Not found");
});

const markup = "<b>tune</b><img src=x onerror=alert(1)>";

it("renders untrusted plan fields, the detail title, events and live status as text", async () => {
    const h = connectHarness(createHarness());
    const record = plan({
        namespace: "<i>ns</i>",
        target_context: "<script>alert(1)</script>",
        endpoint: "<a href=javascript:alert(1)>endpoint</a>",
        spec: { kind: "model", name: markup },
    });
    h.route = async (url) => {
        if (url === path) return h.response(200, record);
        if (url === `${path}/events`)
            return h.response(200, [
                {
                    at: null,
                    action: "<b>approved</b>",
                    detail: { note: markup },
                },
            ]);
        if (url === `${path}/status`)
            return h.response(200, {
                phase: "<img src=y onerror=alert(2)>",
                plan_status: "<u>draft</u>",
            });
        return h.normal(url);
    };
    openPlan(h.studio, { id });
    render(DetailHost, {
        props: { views: { plan: () => import("./plan-view.svelte") } },
        context: studioContext(h.studio),
    });
    const detail = page.getByRole("dialog", { name: markup });

    await expect.element(detail).toBeVisible();
    expect(h.studio.detail?.title).toBe(markup);
    await expect
        .element(detail.getByText("<i>ns</i>", { exact: true }))
        .toBeVisible();
    await expect
        .element(detail.getByText("<script>alert(1)</script>", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            detail.getByText("<a href=javascript:alert(1)>endpoint</a>", {
                exact: true,
            }),
        )
        .toBeVisible();

    await detail.getByRole("button", { name: "Audit trail" }).click();
    await expect
        .element(detail.getByText("<b>approved</b>", { exact: true }))
        .toBeVisible();
    await expect
        .element(detail.getByText(/"note": "<b>tune<\/b>/))
        .toBeVisible();

    await detail.getByRole("button", { name: "Check live status" }).click();
    await expect
        .element(
            detail.getByText("<img src=y onerror=alert(2)>", { exact: true }),
        )
        .toBeVisible();
    await expect
        .element(detail.getByText(/state: <u>draft<\/u>\./))
        .toBeVisible();

    const injected = detail
        .element()
        .querySelectorAll("b, i, u, img, script, a[href^='javascript']");
    expect(injected).toHaveLength(0);
});

it("a failed read shows its error and keeps the earlier output", async () => {
    const h = await show();
    const route = h.route;
    h.route = async (url, options) =>
        url === `${path}/status`
            ? h.response(503, { detail: "Cluster API unreachable" })
            : route(url, options);

    await page.getByRole("button", { name: "Audit trail" }).click();
    await expect
        .element(page.getByRole("heading", { level: 3, name: "Audit trail" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Check live status" }).click();

    await expect.poll(() => h.studio.notice.error).toBe(true);
    expect(h.studio.notice.message).toContain("Cluster API unreachable");
    await expect
        .element(page.getByRole("heading", { level: 3, name: "Audit trail" }))
        .toBeVisible();
    await expect
        .element(page.getByText("plan created", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { level: 3, name: "Live status" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Check live status" }))
        .toBeEnabled();
});
