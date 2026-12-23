import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { endpoint } from "#lib/features/environments/comparisons/testing/fixtures.ts";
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

it("keeps typed prompts on a failed import and replaces them only after a valid read", async () => {
    show();
    await tab("Replies").click();
    await panel().getByRole("button", { name: "Compare prompts" }).click();
    const draft = page.getByLabelText(/Prompts ·/);
    await draft.fill("Keep this question");
    const file = page.getByLabelText("Prompt file");
    for (const [content, name, reason] of [
        ["group,answer\n1,sample", "wrong.csv", /prompt, question or input/],
        [" ".repeat(1048577), "large.txt", /1 MiB/],
        ["test\nTest", "repeat.txt", /duplicate/],
    ] as const) {
        await file.upload(new File([content], name));
        await expect.element(panel().getByText(reason)).toBeVisible();
        await expect.element(draft).toHaveValue("Keep this question");
    }
    await file.upload(new File(["question\nFirst\nSecond"], "prompts.csv"));
    await expect.element(draft).toHaveValue("First\nSecond");
    await expect
        .element(panel().getByText(/duplicate/))
        .not.toBeInTheDocument();
});

it("attaches context only on request and never joins it to reordered prompts", async () => {
    show();
    await tab("Replies").click();
    const action = (name: string) =>
        panel().getByRole("button", { name, exact: true });
    await action("Compare prompts").click();
    const file = page.getByLabelText("Prompt file");
    const draft = page.getByLabelText(/Prompts ·/);
    await file.upload(
        new File(
            [
                "prompt,context,expected\nOne,Fact 1,answer A\nTwo,Fact 2,answer B",
            ],
            "facts.csv",
        ),
    );
    await expect.element(draft).toHaveValue("One\nTwo");
    await action("Add row context").click();
    await expect.element(draft).toHaveValue("One Fact 1\nTwo Fact 2");
    await action("Remove row context").click();
    await expect.element(draft).toHaveValue("One\nTwo");
    await page.getByLabelText(/Reply instructions/).fill("Use one sentence");
    await draft.fill("Two\nOne");
    await expect.element(action("Add row context")).not.toBeInTheDocument();
    await file.upload(
        new File(["prompt,context\nThird,private@example.org"], "third.csv"),
    );
    await expect.element(panel().getByText(/Context omitted/)).toBeVisible();
    await expect.element(draft).toHaveValue("Third");
    await expect.element(action("Add row context")).not.toBeInTheDocument();
    await expect
        .element(page.getByLabelText(/Reply instructions/))
        .toHaveValue("");
    await expect
        .element(panel().getByText(/private@example/))
        .not.toBeInTheDocument();
});

it("sends the exact context and reply instructions shown before approval", async () => {
    const { sent } = await promptsFlow("enrich");
    await vi.waitFor(() => expect(sent).toHaveLength(12));
    expect(sent[0]).toContain("Support record.");
    expect(sent[0]).toContain("No placeholders or signature.");
    expect(sent[0]).toBe(sent[1]);
    expect(sent[2]).toContain("Billing record.");
    expect(sent[2]).not.toContain("Support record.");
});

async function promptsFlow(
    problem?:
        | "stop"
        | "failed"
        | "permission"
        | "enrich"
        | "match"
        | "stale"
        | "last",
) {
    const h = show();
    const sent: string[] = [];
    const models = ["first-writer", "second-writer"];
    h.studio.endpoints = models.map((name) =>
        endpoint(
            name,
            {
                trace: {
                    evidence_kind: "synthetic",
                    consent: {
                        fields: ["input", "output"],
                        retention_days: 2,
                        policy: {
                            allowed_uses: ["evaluation"],
                            approved_by: "ops",
                            rights_ref: "test",
                        },
                    },
                },
            },
            {
                enabled: true,
                digest: name,
                budget: {
                    digest: "e",
                    can_dispatch: true,
                    available_usd: "5",
                    config: { reserve_per_request_usd: "0.01" },
                },
            },
        ),
    );
    const current = h.route!;
    const path = "/v1/data/prompt-comparisons";
    let approvedText: string[] = [];
    let id = "";
    let release!: () => void;
    const waiting = new Promise<void>((resolve) => (release = resolve));
    const pauseAt =
        problem === "last"
            ? 11
            : problem === "stop" || problem === "stale"
              ? 1
              : 0;
    let starts = 0;
    h.route = async (url, options) => {
        if (url === path && options.method !== "POST") {
            const completed = sent.length - (problem === "failed" ? 1 : 0);
            return h.response(200, {
                items: !id
                    ? []
                    : [
                          {
                              id,
                              models,
                              prompts: 6,
                              completed,
                              claimed: sent.length,
                              created_at: "2026-07-30T10:00:00Z",
                              prompt_set: "f".repeat(64),
                              can_resume:
                                  completed < 12 && completed === sent.length,
                              evidence_kind: "synthetic",
                          },
                      ],
            });
        }
        if (!url.startsWith(path)) return current(url, options);
        const body = JSON.parse(String(options.body));
        if (url === path + "/preview" || url === path + "/resume-preview") {
            if (url.endsWith("/resume-preview")) {
                expect(body.run_id).toBe(id);
                expect(body.prompts).toEqual(approvedText);
                expect(body.evidence_kind).toBe("synthetic");
            } else id = body.run_id;
            expect(body.models).toEqual(models);
            expect(body.prompts).toHaveLength(6);
            approvedText = body.prompts;
            expect(Object.keys(body).sort()).toEqual([
                "evidence_kind",
                "models",
                "prompts",
                "run_id",
            ]);
            return h.response(200, {
                approval_digest: "a",
                id,
                hold_usd: "0.12",
                ...(sent.length
                    ? {
                          completed: problem === "stale" ? 2 : sent.length,
                          remaining_requests: 12 - sent.length,
                          remaining_hold_usd: (
                              (12 - sent.length) *
                              0.01
                          ).toFixed(2),
                      }
                    : {}),
                max_tokens: 64,
                endpoints: models.map((name) => ({
                    name,
                    digest: name,
                    budget_digest: "e",
                    budget: "team",
                    hold_usd: "0.01",
                    retention_days: 2,
                })),
            });
        }
        if (url === path) {
            expect(++starts).toBe(1);
            expect(body.approve_evaluation_capture).toBe(true);
            return h.response(201, {
                id,
                model_requests_made: 0,
                approved_requests: 12,
            });
        }
        expect(url).toBe(path + "/" + id + "/requests");
        expect(body.prompt).toBe(approvedText[Math.floor(sent.length / 2)]);
        sent.push(body.prompt);
        expect(body.position).toBe(sent.length - 1);
        expect(body.approve_one_request).toBe(true);
        if (problem === "failed" && sent.length === 3)
            return h.response(409, { detail: "canary-private" });
        if (sent.length === pauseAt) await waiting;
        return h.response(200, {
            id,
            completed: sent.length,
            model_requests_made: 1,
        });
    };
    await tab("Replies").click();
    const click = (name: string) =>
        panel().getByRole("button", { name, exact: true }).click();
    await click("Compare prompts");
    if (problem === "match") {
        await page
            .getByRole("combobox", { name: "Data", exact: true })
            .selectOptions(
                page.getByRole("option", { name: "Synthetic", exact: true }),
            );
        const ids = [1, 2, 3, 4, 5, 6];
        await page
            .getByLabelText("Prompt file")
            .upload(
                new File(
                    [
                        "ticket_id,prompt\n" +
                            ids
                                .map((i) => "private-" + i + ",Status?")
                                .join("\n"),
                    ],
                    "requests.csv",
                ),
            );
        await page.getByLabelText(/Reply instructions/).fill("Be brief");
        await click("Match a second file");
        await page.getByLabelText("Context file").upload(
            new File(
                [
                    "ticket_id,context,answer\n" +
                        ids
                            .reverse()
                            .map(
                                (i) =>
                                    "private-" +
                                    i +
                                    ",Ship on day " +
                                    i +
                                    ",canary",
                            )
                            .join("\n"),
                ],
                "context.csv",
            ),
        );
        await click("Use matched context");
        expect(sent).toHaveLength(0);
        expect(document.body.innerText).not.toMatch(/private-1|canary/);
    } else await click("Use sample");
    if (problem === "enrich") {
        await click("Add row context");
        await click("Use example instructions");
    }
    await page
        .getByLabelText("First model")
        .selectOptions(
            page.getByRole("option", { name: "first-writer" }).first(),
        );
    await page
        .getByLabelText("Second model")
        .selectOptions(
            page.getByRole("option", { name: "second-writer" }).last(),
        );
    await click("Check budget");
    if (problem === "enrich") {
        await expect
            .element(
                panel().getByText(
                    /replacement is late.*Support record.*No placeholders/,
                ),
            )
            .toBeVisible();
    }
    const approve = panel().getByRole("button", {
        name: "Approve and send 12 requests",
    });
    await expect.element(approve).toBeDisabled();
    await expect.element(panel().getByText(/\$0.12 total hold/)).toBeVisible();
    await panel()
        .getByRole("checkbox", { name: /I can send/ })
        .click();
    expect(sent).toHaveLength(0);
    if (problem === "permission") {
        h.studio.endpoints = [];
        await expect.element(approve).toBeDisabled();
        return { h, sent, id };
    }
    await approve.click();
    if (pauseAt) {
        await vi.waitFor(() => expect(sent).toHaveLength(pauseAt));
        await click("Stop after this request");
        release();
    }
    return { h, sent, id };
}

it("checks the combined hold before sending matched prompts, then opens blind review", async () => {
    const { h, sent, id } = await promptsFlow();
    await vi.waitFor(() =>
        expect(h.studio.detail?.key).toBe("prompt-review:" + id),
    );
    expect(sent).toHaveLength(12);
    expect(sent.filter((_, i) => i % 2 === 0)).toEqual(
        sent.filter((_, i) => i % 2 === 1),
    );
    expect(h.studio.detail?.params?.mode).toBe("prompts");
});
it("leaves the completed work available without retrying on a model failure", async () => {
    const { h, sent } = await promptsFlow("failed");
    await expect
        .element(panel().getByText(/Comparison interrupted/))
        .toBeVisible();
    expect(sent).toHaveLength(3);
    await expect
        .element(panel().getByText(/A request is unconfirmed/))
        .toBeVisible();
    await expect
        .element(panel().getByRole("button", { name: "Resume" }))
        .not.toBeInTheDocument();
    expect(h.studio.detail).toBeFalsy();
});
it("refreshes resume eligibility when returning to Replies and keeps completed pairs available", async () => {
    const h = show();
    const current = h.route!;
    let expired = false;
    h.route = async (url, options) => {
        if (url !== "/v1/data/prompt-comparisons") return current(url, options);
        return h.response(200, {
            items: [expired ? "missing_reply" : null, "operator"].map(
                (resume_blocked, i) => ({
                    id: "stopped-" + i,
                    models: ["writer", "helper"],
                    prompts: 3,
                    claimed: 3,
                    completed: 3,
                    can_resume: resume_blocked === null,
                    resume_blocked,
                    created_at: "2026-07-30T10:00:00Z",
                    prompt_set: "e".repeat(64),
                    evidence_kind: "synthetic",
                }),
            ),
        });
    };
    await tab("Replies").click();
    await expect
        .element(panel().getByRole("button", { name: "Resume" }))
        .toBeVisible();
    await tab("Corrections").click();
    expired = true;
    await tab("Replies").click();
    await vi.waitFor(() => {
        const text = document.body.innerText;
        expect(text).toContain("unfinished pair is unavailable");
        expect(text).toContain("Only the operator who started");
    });
    await expect
        .element(panel().getByRole("button", { name: "Resume" }))
        .not.toBeInTheDocument();
    await expect
        .element(panel().getByRole("button", { name: "Review pairs" }).first())
        .toBeEnabled();
});
it("stops after an in-flight request", async () => {
    const { sent } = await promptsFlow("stop");
    await expect
        .element(panel().getByText(/Stopped. You can review/))
        .toBeVisible();
    expect(sent).toHaveLength(1);
});
it.each(["stop", "last", "stale"] as const)(
    "requires new approval and sends only unclaimed requests after %s",
    async (mode) => {
        const { h, sent } = await promptsFlow(mode);
        const count = mode === "last" ? 11 : 1;
        const button = (name: string) =>
            panel().getByRole("button", { name, exact: true });
        await button("Resume").click();
        if (mode === "last") {
            h.studio.endpoints[0].funded_requests = 0;
            h.studio.endpoints[0].budget!.can_dispatch = false;
        }
        await expect.element(page.getByLabelText("First model")).toBeDisabled();
        await expect
            .element(page.getByLabelText("Second model"))
            .toBeDisabled();
        await button("Use sample").click();
        await button("Check budget").click();
        if (mode === "stale") {
            await expect
                .element(panel().getByText(/Refresh the comparison/))
                .toBeVisible();
            expect(sent).toHaveLength(1);
            return;
        }
        const approve = button(
            count === 1
                ? "Approve and send 11 requests"
                : "Approve and send 1 request",
        );
        await expect.element(approve).toBeDisabled();
        await expect
            .element(
                panel().getByText(
                    count === 1
                        ? /\$0.11 remaining hold/
                        : /\$0.01 remaining hold/,
                ),
            )
            .toBeVisible();
        await expect
            .element(
                panel().getByText(/Only second-writer will receive prompt/),
            )
            .toBeVisible();
        expect(sent).toHaveLength(count);
        await panel()
            .getByRole("checkbox", { name: /I can send/ })
            .click();
        await approve.click();
        await vi.waitFor(() => expect(sent).toHaveLength(12));
        expect(sent.filter((_, i) => i % 2 === 0)).toEqual(
            sent.filter((_, i) => i % 2 === 1),
        );
        expect(h.studio.detail?.params?.mode).toBe("prompts");
    },
);

it("requires a fresh preview after the selected endpoints disappear", async () => {
    const { sent } = await promptsFlow("permission");
    expect(sent).toHaveLength(0);
});

it("sends only the approved facts for each record to the same two models", async () => {
    const { sent } = await promptsFlow("match");
    await vi.waitFor(() => expect(sent).toHaveLength(12));
    expect(sent).toEqual(
        [1, 2, 3, 4, 5, 6].flatMap((i) =>
            Array(2).fill("Status? Ship on day " + i + " Be brief"),
        ),
    );
});

it("detaches a second file when prompts change and prevents reuse of stale links", async () => {
    show();
    await tab("Replies").click();
    const action = (name: string) =>
        panel().getByRole("button", { name, exact: true });
    await action("Compare prompts").click();
    await page
        .getByLabelText("Prompt file")
        .upload(new File(["group,prompt\na,First\nb,Second"], "in.csv"));
    await action("Match a second file").click();
    await page
        .getByLabelText("Context file")
        .upload(
            new File(["group,context\nb,Refunded\na,Dispatched"], "facts.csv"),
        );
    await action("Use matched context").click();
    const draft = page.getByLabelText(/Prompts ·/);
    await expect
        .element(draft)
        .toHaveValue("First Dispatched\nSecond Refunded");
    await action("Remove row context").click();
    await expect.element(draft).toHaveValue("First\nSecond");
    await expect.element(action("Match a second file")).toBeVisible();
    await draft.fill("Second\nFirst");
    await expect.element(action("Match a second file")).not.toBeInTheDocument();
    await expect.element(action("Add row context")).not.toBeInTheDocument();
});

it.each(["upload", "edit", "instructions"])(
    "clears the sample's synthetic data setting on %s",
    async (action) => {
        show();
        await tab("Replies").click();
        await panel().getByRole("button", { name: "Compare prompts" }).click();
        await panel().getByRole("button", { name: "Use sample" }).click();
        const kind = panel().getByRole("combobox", {
            name: "Data",
            exact: true,
        });
        await expect.element(kind).toHaveValue("synthetic");
        const file = page.getByLabelText("Prompt file");
        if (action === "upload") {
            await file.upload(
                new File(["answer,other\nbad,wrong"], "wrong.csv"),
            );
            await expect
                .element(panel().getByText(/Include a prompt/))
                .toBeVisible();
            await expect.element(kind).toHaveValue("synthetic");
            await file.upload(
                new File(
                    ["question,group\nIs my order ready?,first"],
                    "orders.csv",
                ),
            );
            await expect
                .element(page.getByLabelText(/Prompts ·/))
                .toHaveValue("Is my order ready?");
        } else if (action === "edit") {
            await page.getByLabelText(/Prompts ·/).fill("An internal request");
        } else {
            await page
                .getByLabelText(/Reply instructions/)
                .fill("Company policy");
        }
        expect((kind.element() as HTMLSelectElement).value).toBe("customer");
    },
);

it("compares finished runs on the same requests and clears stale results", async () => {
    const h = show();
    const current = h.route!;
    const path = "/v1/data/prompt-comparisons";
    const ids: string[][] = [];
    const runs = Array.from({ length: 8 }, (_, i) => ({
        id: "saved-" + i,
        models: ["writer", "helper-" + i],
        prompts: 2,
        completed: i === 6 ? 3 : 4,
        claimed: i === 6 ? 3 : 4,
        created_at: "2026-07-30T10:00:00Z",
        prompt_set: "e".repeat(64),
        comparison_key: (i === 7 ? "c" : "b").repeat(64),
        evidence_kind: "synthetic",
    }));
    let fail = false;
    h.route = async (url, options) => {
        if (url === path) return h.response(200, { items: runs });
        if (url !== path + "/results") return current(url, options);
        const body = JSON.parse(String(options.body));
        ids.push(body.run_ids);
        if (fail) return h.response(409, { detail: "Review changed" });
        return h.response(200, {
            prompts: 2,
            max_tokens: 64,
            prompt_set: runs[0].prompt_set,
            items: body.run_ids.map((id: string) => {
                if (id === "saved-0") return { id, status: "unavailable" };
                if (id === "saved-2") return { id, status: "needs_review" };
                return {
                    id,
                    status: "ready",
                    models: runs
                        .find((r) => r.id === id)!
                        .models.map((name, i) => ({
                            model: name,
                            revision: "snapshot-" + id,
                            endpoint_digest: "c".repeat(64),
                            wins: i ? 0 : 1,
                            accepted: i ? 0 : 2,
                            recorded_usd: i ? null : 0.01,
                            usd_per_accepted: i ? null : 0.005,
                            p50_ms: 40,
                            p95_ms: i ? null : 91,
                        })),
                };
            }),
        });
    };
    await tab("Replies").click();
    const button = (name: string) =>
        panel().getByRole("button", { name, exact: true });
    await expect
        .element(button("Compare saved runs for saved-6"))
        .not.toBeInTheDocument();
    await expect
        .element(button("Compare saved runs for saved-7"))
        .not.toBeInTheDocument();
    await button("Compare saved runs for saved-1").click();
    const first = panel().getByRole("table", {
        name: "Results for run saved-1",
    });
    await expect.element(first).toHaveTextContent("snapshot-saved-1");
    await expect.element(first).toHaveTextContent("$0.005");
    await expect.element(first).toHaveTextContent("91 ms");
    await expect.element(first).toHaveTextContent("1 / 2");
    await expect.element(first).toHaveTextContent("—");
    await expect.element(panel()).toHaveTextContent("Scores are hidden");
    await expect.element(panel()).toHaveTextContent("Finish your review");
    await button("Next runs").click();
    await expect
        .element(
            panel().getByRole("table", { name: "Results for run saved-5" }),
        )
        .toBeVisible();
    await expect.element(first).toBeVisible();
    expect(ids).toEqual([
        ["saved-1", "saved-0", "saved-2", "saved-3", "saved-4"],
        ["saved-1", "saved-5"],
    ]);
    fail = true;
    await button("Refresh results").click();
    await expect
        .element(panel().getByRole("alert"))
        .toHaveTextContent("Couldn’t verify");
    await expect.element(first).not.toBeInTheDocument();
    await button("Back to runs").click();
    await expect
        .element(button("Compare saved runs for saved-1"))
        .toBeVisible();
});

it("explains missing endpoints and reviews existing replies without sending a draft", async () => {
    await page.viewport(375, 812);
    const h = show();
    const funded = {
        enabled: true,
        digest: "pinned",
        budget: {
            digest: "budget",
            can_dispatch: true,
            available_usd: "1",
            config: { reserve_per_request_usd: "0.10" },
        },
    };
    h.studio.endpoints = [
        endpoint("retired", {}, { enabled: false }),
        endpoint("limited", {}, { ...funded, funded_requests: 0 }),
        endpoint("writer", {}, { ...funded, credential_configured: false }),
        endpoint(
            "metadata-only",
            { trace: { evidence_kind: "customer" } },
            funded,
        ),
    ];
    const action = (name: string) =>
        panel().getByRole("button", { name, exact: true });
    await tab("Replies").click();
    await action("Compare prompts").click();
    const draft = page.getByLabelText(/Prompts ·/);
    await draft.fill("Keep this draft");
    await panel().getByText("Why endpoints are unavailable").click();
    const reasons = panel().getByRole("list", { name: "Endpoint checks" });
    await expect
        .element(reasons)
        .toHaveTextContent(/limited.*No request funding available/);
    await expect
        .element(reasons)
        .toHaveTextContent(/writer.*Missing credentials/);
    await expect
        .element(reasons)
        .toHaveTextContent(/metadata-only.*capture unavailable/);
    await expect.element(reasons).toHaveTextContent(/retired.*Paused/);
    await expect.element(action("Check budget")).not.toBeInTheDocument();
    await expect.element(action("Review replies from a file")).toBeVisible();
    const file = new File(
        [
            [
                "prompt,group,reply_a,reply_b",
                "First issue,g1,Use this,Use that",
                "Next issue,g2,Next one,Next two",
                "Last issue,g3,Last one,Last two",
            ].join("\n"),
        ],
        "answers.csv",
    );
    await page.getByLabelText("File with two replies per request").upload(file);
    await expect
        .element(panel().getByText("First issue", { exact: true }))
        .toBeVisible();
    await action("Both work").click();
    await expect
        .element(panel().getByText("Next issue", { exact: true }))
        .toBeVisible();
    await action("Close").click();
    await expect.element(draft).toHaveValue("Keep this draft");
    expect(
        h.calls.filter((c) => c.options.method && c.options.method !== "GET"),
    ).toHaveLength(0);
});

async function trialFlow(trouble?: "blocked" | "stop" | "lost" | "leave") {
    const h = show();
    const base = "/v1/data/reply-trials";
    const route = h.route!;
    const models = ["Alpha", "Beta"];
    h.studio.endpoints = models.map((name, i) =>
        endpoint(
            name,
            {
                model_revision: name + "-v1",
                provider: i ? "anthropic" : "openai",
            },
            {
                enabled: true,
                digest: name,
                credential_configured: false,
                budget: {
                    digest: "budget",
                    can_dispatch: true,
                    available_usd: "1",
                    config: { name: "review", reserve_per_request_usd: "0.01" },
                },
            },
        ),
    );
    const posts: { path: string; headers: Headers; raw: string }[] = [];
    let release!: () => void;
    const wait = new Promise<void>((r) => (release = r));
    h.route = async (url, options) => {
        if (!url.startsWith(base)) return route(url, options);
        const raw = String(options.body);
        posts.push({ path: url, headers: new Headers(options.headers), raw });
        const sent = JSON.parse(raw);
        if (url === base + "/preview") {
            return h.response(200, {
                id: sent.run_id,
                mode: "tab",
                evidence_kind: sent.evidence_kind,
                approval_digest: "f".repeat(64),
                prompt_digests: ["1".repeat(64), "2".repeat(64)],
                hold_usd: "0.040000",
                max_tokens: 64,
                endpoints: h.studio.endpoints.map((e) => ({
                    name: e.config.name,
                    digest: e.digest,
                    model: e.config.model,
                    revision: e.config.model_revision,
                    data_policy: e.config.data_policy_ref,
                    destination: e.config.base_url,
                    personal_provider: e.config.provider,
                    budget: "review",
                    budget_digest: "budget",
                    hold_usd: "0.01",
                })),
            });
        }
        if ((trouble === "stop" || trouble === "leave") && sent.position === 0)
            await wait;
        if (trouble === "lost" && sent.position === 1)
            return h.response(503, { detail: "fixture failed" });
        return h.response(200, {
            id: sent.run_id,
            position: sent.position,
            request_id: "request-" + sent.position,
            // Formatting is part of the answer for a case-sensitive identifier.
            reply: ["Same reply", "Same reply", "sku_ab", "SKU_AB"][
                sent.position
            ],
            elapsed_ms: 12 + sent.position,
            estimated_token_cost_usd: 0.001,
        });
    };
    const button = (name: string) =>
        panel().getByRole("button", { name, exact: true });
    await tab("Replies").click();
    await button("Compare prompts").click();
    const draft = "When can I collect the item?\nWhere is the store?";
    await page.getByLabelText(/Prompts ·/).fill(draft);
    await button("Compare in this tab").click();
    await page
        .getByLabelText("First model")
        .selectOptions(page.getByRole("option", { name: /Alpha/ }).first());
    await page
        .getByLabelText("Second model")
        .selectOptions(page.getByRole("option", { name: /Beta/ }).last());
    await button("Check trial budget").click();
    const run = button("Run comparison in this tab");
    await expect.element(run).toBeDisabled();
    await page.getByLabelText(/I approve sending these company/).click();
    await page.getByLabelText("OpenAI API key").fill("fixture-first");
    await expect.element(run).toBeDisabled();
    expect(posts.length).toBe(1);
    await page.getByLabelText("Anthropic API key").fill("fixture-second");
    if (trouble === "blocked") {
        h.studio.endpoints[1].credential_configured = true;
    } else {
        await run.click();
    }
    return { button, posts, draft, release };
}

it("only sends a personal key to the matching provider and discards tab votes", async () => {
    const timeout = vi.spyOn(AbortSignal, "timeout");
    const { button, posts, draft } = await trialFlow();
    try {
        await expect.element(button("Use A")).toBeDisabled();
        expect(timeout.mock.calls.filter(([ms]) => ms === 150000)).toHaveLength(
            4,
        );
    } finally {
        timeout.mockRestore();
    }
    expect(posts.length).toBe(5);
    for (const [i, post] of posts.entries()) {
        expect(post.raw).not.toContain("fixture-");
        expect(post.headers.get("X-Faraday-OpenAI-Key")).toBe(
            i % 2 ? "fixture-first" : null,
        );
        expect(post.headers.get("X-Faraday-Anthropic-Key")).toBe(
            i && !(i % 2) ? "fixture-second" : null,
        );
        if (i) {
            expect(post.path).toBe("/v1/data/reply-trials/requests");
            expect(JSON.parse(post.raw)).toMatchObject({
                position: i - 1,
                prompt: draft.split("\n")[Math.floor((i - 1) / 2)],
                approve_one_request: true,
            });
        }
    }
    expect(panel().element().textContent).not.toMatch(/Alpha|Beta|p50/);
    await button("Both work").click();
    await expect.element(button("Use A")).toBeEnabled();
    await button("Neither works").click();
    await expect
        .element(panel().getByText("Alpha", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            panel()
                .getByText(/1 of 2 accepted/)
                .first(),
        )
        .toBeVisible();
    await button("Discard trial and return to prompts").click();
    await expect.element(page.getByLabelText(/Prompts ·/)).toHaveValue(draft);
    expect(posts).toHaveLength(5);
    for (const storage of [localStorage, sessionStorage])
        expect(JSON.stringify(storage)).not.toMatch(
            /fixture-first|fixture-second|Same reply/,
        );
});
it("withdraws approval when the credential route changes", async () => {
    const { button, posts } = await trialFlow("blocked");
    await expect
        .element(panel().getByText(/endpoint or budget changed/))
        .toBeVisible();
    await expect
        .element(button("Run comparison in this tab"))
        .not.toBeInTheDocument();
    expect(posts).toHaveLength(1);
});
it.each(["lost", "stop", "leave"] as const)(
    "halts a tab comparison after %s without retrying",
    async (trouble) => {
        const { button, posts, release } = await trialFlow(trouble);
        await vi.waitFor(() => expect(posts.length).toBeGreaterThanOrEqual(2));
        if (trouble === "stop") await button("Stop after this request").click();
        if (trouble === "leave") await tab("Corrections").click();
        release();
        if (trouble !== "leave") {
            await expect
                .element(panel().getByText(/0 of 2 pairs ready/))
                .toBeVisible();
            await expect
                .element(
                    panel().getByText(
                        trouble === "lost"
                            ? /Nothing was retried/
                            : /Stopped early/,
                    ),
                )
                .toBeVisible();
        } else {
            await vi.waitFor(() =>
                expect(panel().element().textContent).toContain("Correction"),
            );
            await new Promise<void>((resolve) =>
                requestAnimationFrame(() => resolve()),
            );
        }
        expect(posts).toHaveLength(trouble === "lost" ? 3 : 2);
    },
);
