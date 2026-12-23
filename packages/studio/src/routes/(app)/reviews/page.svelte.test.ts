import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import {
    capability,
    correction,
    sent,
} from "#lib/features/reviews/testing/fixtures.ts";
import type { Capability, Correction } from "#lib/features/reviews/types.ts";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import Page from "./+page.svelte";

beforeEach(async () => {
    await page.viewport(1280, 800);
});

afterEach(() => {
    vi.unstubAllGlobals();
    gotoCalls.length = 0;
});

const lateFees = correction({
    id: "beef000002",
    status: "approved",
    created_at: "2026-12-02T10:00:00+00:00",
    content: {
        ...correction().content,
        lesson_key: "late-fees",
        workflow: "collections",
        submitted_by: "Linus",
    },
});

interface Records {
    corrections?: Correction[];
    capabilities?: Capability[];
}

function show({
    corrections = [correction(), lateFees],
    capabilities = [capability()],
}: Records = {}) {
    const h = connectHarness(createHarness());
    const lists = { corrections, capabilities };
    h.studio.corrections = corrections;
    h.studio.capabilities = capabilities;
    h.route = async (url, options) => {
        if (url === "/v1/learning/corrections" && options.method === "POST") {
            const created = correction({
                id: "new0000001",
                content: JSON.parse(String(options.body)),
            });
            lists.corrections = [created, ...lists.corrections];
            return h.response(201, created);
        }
        if (url === "/v1/learning/capabilities" && options.method === "POST") {
            const created = capability({ id: "newcab0001" });
            lists.capabilities = [created, ...lists.capabilities];
            return h.response(201, created);
        }
        if (url === "/v1/learning/corrections")
            return h.response(200, lists.corrections);
        if (url === "/v1/learning/capabilities")
            return h.response(200, lists.capabilities);
        return h.normal(url);
    };
    const context = studioContext(h.studio);
    render(Page, { context });
    render(FormHost, { context });
    return h;
}

const headers = () =>
    [
        ...document.querySelectorAll(
            '[role="tabpanel"][data-state="active"] thead th',
        ),
    ].map((th) => th.textContent?.trim());
const tab = (name: string) => page.getByRole("tab", { name });
const panel = () => page.getByRole("tabpanel");
const filter = () =>
    page.getByRole("searchbox", { name: "Filter by name, workflow or ID" });

it("counts every loaded record on its tab and switches through reviewTab", async () => {
    const h = show();

    await expect
        .element(tab("Corrections 2"))
        .toHaveAttribute("aria-selected", "true");
    await expect.element(tab("Lesson sets 1")).toBeVisible();
    expect(headers()).toEqual([
        "Correction",
        "Submitted by",
        "State",
        "Created",
        "Actions",
    ]);
    await expect
        .element(panel().getByRole("button", { name: "Review refund-policy" }))
        .toBeVisible();
    await expect
        .element(panel().getByRole("button", { name: "Open late-fees" }))
        .toBeVisible();
    await expect
        .element(panel().getByText("billing · c0ffee0001", { exact: true }))
        .toBeVisible();
    await expect
        .element(panel().getByText("Linus", { exact: true }))
        .toBeVisible();

    await tab("Lesson sets 1").click();
    expect(h.studio.reviewTab).toBe("capabilities");
    await expect
        .poll(headers)
        .toEqual(["Lesson set", "Version", "Lessons", "State", "Actions"]);
    await expect
        .element(
            panel().getByRole("button", { name: "refund-rules", exact: true }),
        )
        .toBeVisible();
    await expect
        .element(panel().getByText("v2", { exact: true }))
        .toBeVisible();
    await expect
        .element(panel().getByText("draft", { exact: true }))
        .toBeVisible();

    h.studio.reviewTab = "corrections";
    await expect
        .element(tab("Corrections 2"))
        .toHaveAttribute("aria-selected", "true");
});

it("filters corrections by key, workflow, ID or status and keeps the counts", async () => {
    const h = show();

    await filter().fill("collections");
    await expect
        .element(panel().getByRole("button", { name: "Open late-fees" }))
        .toBeVisible();
    await expect
        .element(panel().getByRole("button", { name: "Review refund-policy" }))
        .not.toBeInTheDocument();
    await filter().fill("pending");
    await expect
        .element(panel().getByRole("button", { name: "Review refund-policy" }))
        .toBeVisible();
    await filter().fill("c0ffee");
    await expect
        .element(panel().getByRole("button", { name: "Review refund-policy" }))
        .toBeVisible();
    await expect.element(tab("Corrections 2")).toBeVisible();

    await filter().fill("nothing-like-this");
    await expect
        .element(
            panel().getByRole("heading", { name: "No matching corrections" }),
        )
        .toBeVisible();

    await tab("Lesson sets 1").click();
    await expect
        .element(
            panel().getByRole("heading", { name: "No matching lesson sets" }),
        )
        .toBeVisible();
    await filter().fill("billing");
    await expect
        .element(panel().getByRole("button", { name: "Open refund-rules" }))
        .toBeVisible();
    expect(h.studio.filter).toBe("billing");
});

it("explains empty lists and offers their forms", async () => {
    const h = show({ corrections: [], capabilities: [] });

    await expect
        .element(panel().getByRole("heading", { name: "No corrections yet" }))
        .toBeVisible();
    await expect
        .element(
            panel().getByText(
                "Record an incorrect answer, the corrected answer and when the correction applies.",
            ),
        )
        .toBeVisible();
    await page.getByRole("button", { name: "Record correction" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "Record correction" }))
        .toBeVisible();
    await userEvent.keyboard("{Escape}");
    await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();

    await tab("Lesson sets 0").click();
    await expect
        .element(panel().getByRole("heading", { name: "No lesson sets yet" }))
        .toBeVisible();
    await expect
        .element(
            panel().getByText("Build a version from approved corrections."),
        )
        .toBeVisible();
    await page.getByRole("button", { name: "Build lesson set" }).click();
    expect(h.studio.form).toBeNull();
    expect(h.studio.notice.message).toBe(
        "Approve at least one correction before building a lesson set.",
    );
});

it("rows open the correction and lesson set views", async () => {
    const h = show();

    await panel()
        .getByRole("button", { name: "refund-policy", exact: true })
        .click();
    expect(h.studio.detail).toEqual({
        key: "correction:c0ffee0001aa",
        title: "refund-policy",
        label: "Correction",
        view: "correction",
        params: { id: "c0ffee0001aa" },
    });
    await panel().getByRole("button", { name: "Open late-fees" }).click();
    expect(h.studio.detail?.key).toBe("correction:beef000002");

    await tab("Lesson sets 1").click();
    await panel().getByRole("button", { name: "Open refund-rules" }).click();
    expect(h.studio.detail).toEqual({
        key: "capability:cab0000001bb",
        title: "refund-rules",
        label: "Lesson set · version 2",
        view: "capability",
        params: { id: "cab0000001bb" },
    });
});

it("renders untrusted keys and names as text", async () => {
    show({
        corrections: [
            correction({
                content: {
                    ...correction().content,
                    lesson_key: "<img src=x onerror=alert(1)>",
                    submitted_by: "<b>Grace</b>",
                },
            }),
        ],
        capabilities: [
            capability({
                content: { ...capability().content, name: "<i>rules</i>" },
            }),
        ],
    });

    await expect
        .element(
            panel().getByRole("button", {
                name: "<img src=x onerror=alert(1)>",
                exact: true,
            }),
        )
        .toBeVisible();
    await expect
        .element(panel().getByText("<b>Grace</b>", { exact: true }))
        .toBeVisible();
    await tab("Lesson sets 1").click();
    await expect
        .element(
            panel().getByRole("button", { name: "<i>rules</i>", exact: true }),
        )
        .toBeVisible();
    expect(document.querySelector("img, b, i")).toBeNull();
});

it("states the list limits and that reviewers are declared", async () => {
    show();

    await expect
        .element(
            page.getByText(
                "Showing up to 200 corrections and 200 lesson sets. Reviewer identities are operator declarations.",
            ),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Review corrections and manage versioned lesson sets.",
            ),
        )
        .toBeVisible();
});

it("records a correction, then opens it on the Reviews page", async () => {
    const h = show();

    await page
        .getByRole("group", { name: "Reviews actions" })
        .getByRole("button", { name: "Record correction" })
        .click();
    const form = page.getByRole("dialog", { name: "Record correction" });
    await expect
        .element(form)
        .toHaveAccessibleDescription(
            "Record the changed answer, the reason and where the lesson applies.",
        );
    const fill = (name: string, value: string) =>
        form.getByRole("textbox", { name, exact: true }).fill(value);
    await fill("Workflow", "billing");
    await fill("Lesson key", "refund-window");
    await fill("Scope", '{"site":"plant-a"}');
    await fill("Input", "Refund after 40 days?");
    await fill("Original answer", "Yes.");
    await fill("Corrected answer", "No, 30 days.");
    await fill("Lesson", "Refunds end at 30 days.");
    await fill("Reason", "Policy.");
    await fill("Source reference", "ticket-7");
    await fill("Submitted by", "Grace");
    await form.getByRole("button", { name: "Record correction" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, "/v1/learning/corrections")).toEqual({
        workflow: "billing",
        lesson_key: "refund-window",
        scope: { site: "plant-a" },
        input: "Refund after 40 days?",
        original_output: "Yes.",
        corrected_output: "No, 30 days.",
        lesson: "Refunds end at 30 days.",
        reason: "Policy.",
        source_ref: "ticket-7",
        submitted_by: "Grace",
    });
    expect(gotoCalls).toEqual(["/studio/reviews"]);
    expect(h.studio.detail).toMatchObject({
        key: "correction:new0000001",
        title: "refund-window",
        view: "correction",
    });
    expect(h.studio.notice.message).toBe(
        "Correction recorded. Review is pending.",
    );
    await expect.element(tab("Corrections 3")).toBeVisible();
});

it("builds a draft lesson set from approved corrections only", async () => {
    const h = show();
    h.studio.page = "reviews";

    await page
        .getByRole("group", { name: "Reviews actions" })
        .getByRole("button", { name: "Build lesson set" })
        .click();
    const form = page.getByRole("dialog", { name: "Build lesson set" });
    await expect
        .element(form)
        .toHaveAccessibleDescription(
            "Select approved corrections from one workflow. Building creates a draft version.",
        );
    const choice = form.getByRole("checkbox", {
        name: "late-fees · collections · beef000002",
    });
    await expect.element(choice).toBeVisible();
    await expect
        .element(form.getByRole("checkbox", { name: /refund-policy/ }))
        .not.toBeInTheDocument();
    await expect
        .element(form.getByRole("combobox", { name: "Workflow" }))
        .toHaveValue("collections");
    await form.getByRole("textbox", { name: "Lesson set name" }).fill("fees");

    await form.getByRole("button", { name: "Build version" }).click();
    await expect
        .element(form.getByRole("alert"))
        .toHaveTextContent("Select at least one approved correction.");

    await choice.click();
    await form.getByRole("button", { name: "Build version" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, "/v1/learning/capabilities")).toEqual({
        name: "fees",
        workflow: "collections",
        correction_ids: ["beef000002"],
    });
    expect(gotoCalls).toEqual([]);
    expect(h.studio.reviewTab).toBe("capabilities");
    await expect
        .element(tab("Lesson sets 2"))
        .toHaveAttribute("aria-selected", "true");
    expect(h.studio.detail).toMatchObject({
        key: "capability:newcab0001",
        view: "capability",
        label: "Lesson set · version 2",
    });
    expect(h.studio.notice.message).toBe("Draft lesson set created.");
});

it("lists only completed development comparisons with two captured replies", async () => {
    const h = show();
    const run = (id: string, split: string, mode = "content") => ({
        id,
        status: "completed",
        plan: {
            spec: { models: ["one", id], protocol: "direct_answer", split },
            capture_contracts: {
                one: { mode: "content", fields: ["output"] },
                [id]: { mode, fields: ["output"] },
            },
        },
    });
    h.studio.environmentReports = [
        run("eligible", "dev"),
        run("holdout", "test"),
        run("excluded", "dev", "metadata"),
        { ...run("pending", "dev"), status: "running" },
    ];
    await tab("Replies").click();
    await expect.element(panel().getByText("one · eligible")).toBeVisible();
    await expect
        .element(panel())
        .not.toHaveTextContent(/holdout|excluded|pending/);
    await panel().getByRole("button", { name: "Review replies" }).click();
    expect(h.studio.detail?.key).toBe("reply-review:eligible");
});
