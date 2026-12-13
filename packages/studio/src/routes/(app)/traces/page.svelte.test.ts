import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { traceWatchPoll } from "#lib/features/traces/live.ts";
import type { TraceRecord } from "#lib/features/traces/types.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    response,
    type Harness,
} from "#lib/test/studio-harness.ts";
import TracesPage from "./+page.svelte";

afterEach(() => {
    vi.unstubAllGlobals();
});

const trace = (
    id: string,
    status = "pending",
    body: Record<string, unknown> = {},
): TraceRecord => ({
    id,
    project: "synthetic",
    status,
    trace_id: `${id}-trace-0000`,
    created_at: "2026-12-09T10:00:00Z",
    expires_at: "2027-01-09T10:00:00Z",
    body: {
        workflow: "order-review",
        source_kind: "sdk",
        evidence_kind: "synthetic",
        ...body,
    },
});

const approved = (id: string) =>
    trace(id, "approved", {
        operation: "orders.check",
        consent: { policy: { allowed_uses: ["training", "evaluation"] } },
    });

const inbox = (items: TraceRecord[], next_cursor: number | null = null) => ({
    items,
    errors: [] as unknown[],
    next_cursor,
});

type Answer = Response | Promise<Response> | undefined;

interface Options {
    items?: TraceRecord[];
    route?: (path: string, options: RequestInit) => Answer;
}

/** Renders the inbox and runs its first live check. */
async function show({ items = [], route }: Options = {}) {
    const h = connectHarness(createHarness());
    h.studio.page = "traces";
    let latest = inbox(items);
    const harness = Object.assign(h, {
        setLatest(next: ReturnType<typeof inbox>) {
            latest = next;
        },
    });
    h.route = async (path, options) => {
        const answer = route?.(path, options);
        if (answer) return answer;
        if (path === "/v1/traces") return response(200, latest);
        return h.normal(path);
    };
    const context = studioContext(h.studio);
    render(TracesPage, { context });
    render(FormHost, { context });
    await expect
        .element(page.getByRole("heading", { name: "Recorded work" }))
        .toBeVisible();
    await expect.poll(() => h.studio.polls.has(traceWatchPoll)).toBe(true);
    await h.tick();
    return harness;
}

const writes = (h: Harness) =>
    h.calls.filter((c) => c.options.method && c.options.method !== "GET");

it("counts the loaded traces and lists them with their review state", async () => {
    await show({
        items: [
            trace("a"),
            approved("b"),
            trace("c", "metadata_only"),
            trace("d", "pending", { model: "llama" }),
        ],
        route: (path) =>
            path === "/v1/inference/trace-delivery"
                ? response(200, {
                      delivered: 4,
                      pending: 0,
                      failed: 1,
                      dropped: 0,
                      suppressed_content: 0,
                  })
                : path === "/v1/traces/retention"
                  ? response(200, {
                        state: "attention",
                        storage_available: true,
                        inbox: { due: 3 },
                        last_cleanup: null,
                    })
                  : undefined,
    });

    const stat = (label: string) =>
        page
            .getByText(label, { exact: true })
            .element()
            .closest("[data-slot=card]");
    expect(stat("Needs review")?.textContent).toContain("2");
    expect(stat("Approved")?.textContent).toContain("1");
    expect(stat("Metadata only")?.textContent).toContain("1");
    await expect
        .element(
            page.getByRole("button", { name: "orders.check", exact: true }),
        )
        .toBeVisible();
    expect(
        page
            .getByRole("button", { name: /^Review trace order-review$/ })
            .elements(),
    ).toHaveLength(2);
    await expect
        .element(page.getByRole("button", { name: "Open trace orders.check" }))
        .toBeVisible();
    await expect.element(page.getByText("llama")).toBeVisible();
    await expect
        .element(page.getByText("No model recorded").first())
        .toBeVisible();

    await expect
        .element(
            page.getByText(
                "Automatic trace cleanup needs attention. Check the Retention panel before relying on data expiry.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByText("Needs attention", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("Not yet checked")).toBeVisible();
    await expect
        .element(
            page.getByText(
                "4 delivered · 0 pending · 1 failed · 0 dropped · 0 content captures omitted.",
                { exact: false },
            ),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByText("Some traces or content could not be saved.", {
                exact: false,
            }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { name: "Application access" }))
        .toBeVisible();
});

it("explains an empty inbox and a search without matches", async () => {
    await show();
    await expect
        .element(
            page.getByRole("heading", { name: "Bring one useful example" }),
        )
        .toBeVisible();
    await page
        .getByRole("searchbox", {
            name: "Filter by operation, workflow or project",
        })
        .fill("orders");
    await expect
        .element(page.getByRole("heading", { name: "No matching traces" }))
        .toBeVisible();
});

it("shows the live status and pauses and resumes updates", async () => {
    const h = await show({ items: [trace("a")] });
    await expect
        .element(page.getByText("Live updates", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Checks every 10 seconds while this inbox is open.",
                {
                    exact: false,
                },
            ),
        )
        .toBeVisible();
    expect(h.readTimers().map(([, timer]) => timer.delay)).toEqual([10000]);

    await page.getByRole("button", { name: "Pause updates" }).click();
    await expect
        .element(page.getByText("Updates paused", { exact: true }))
        .toBeVisible();
    expect(h.studio.polls.has(traceWatchPoll)).toBe(false);

    await page.getByRole("button", { name: "Resume updates" }).click();
    await expect
        .element(page.getByText("Checking for traces…", { exact: true }))
        .toBeVisible();
    expect(h.readTimers().map(([, timer]) => timer.delay)).toEqual([0]);

    h.route = async () => response(403, { detail: "PRIVATE-PERMISSION" });
    await h.tick();
    await expect
        .element(page.getByText("Updates stopped", { exact: true }))
        .toBeVisible();
    expect(document.body.textContent).not.toContain("PRIVATE");
    await expect
        .element(page.getByRole("button", { name: "Retry updates" }))
        .toBeVisible();
});

it("a live update keeps the search text, its selection, the focused row and the scroll position", async () => {
    const h = await show({ items: [trace("a"), trace("b")] });
    const search = page
        .getByRole("searchbox", {
            name: "Filter by operation, workflow or project",
        })
        .element() as HTMLInputElement;
    await page
        .getByRole("searchbox", {
            name: "Filter by operation, workflow or project",
        })
        .fill("order");
    search.focus();
    search.setSelectionRange(1, 3);
    const scroll = [window.scrollX, window.scrollY];

    h.setLatest(inbox([trace("new"), trace("a"), trace("b")]));
    await h.tick();
    await expect
        .poll(
            () => document.querySelectorAll("button[data-action=open]").length,
        )
        .toBe(3);
    expect(page.getByRole("searchbox").element()).toBe(search);
    expect(document.activeElement).toBe(search);
    expect([search.selectionStart, search.selectionEnd]).toEqual([1, 3]);
    expect(search.value).toBe("order");
    expect(h.studio.filter).toBe("order");
    expect([window.scrollX, window.scrollY]).toEqual(scroll);

    const row = document.querySelector<HTMLButtonElement>(
        'button[data-action=review][data-id="b"]',
    );
    row?.focus();
    h.setLatest(inbox([trace("newer"), trace("new"), trace("a"), trace("b")]));
    await h.tick();
    await expect
        .poll(
            () => document.querySelectorAll("button[data-action=open]").length,
        )
        .toBe(4);
    expect(document.activeElement).toBe(row);
});

it("loading more appends older traces and pauses updates until returning to the latest", async () => {
    const h = await show({
        route: (path) =>
            path === "/v1/traces?after=100"
                ? response(200, inbox([trace("older")]))
                : undefined,
    });
    h.setLatest(inbox([trace("a")], 100));
    h.studio.traceLive.needsCheck = true;
    await h.tick();
    await expect
        .element(
            page.getByText("older records are available below", {
                exact: false,
            }),
        )
        .toBeVisible();

    await page.getByRole("button", { name: "Load more traces" }).click();
    await expect
        .poll(
            () => document.querySelectorAll("button[data-action=open]").length,
        )
        .toBe(2);
    await expect
        .element(page.getByText("Browsing older traces", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Load more traces" }))
        .not.toBeInTheDocument();
    expect(h.studio.polls.has(traceWatchPoll)).toBe(false);

    await page.getByRole("button", { name: "Back to latest" }).click();
    await h.tick();
    await expect
        .poll(
            () => document.querySelectorAll("button[data-action=open]").length,
        )
        .toBe(1);
});

it("exports the selected approved examples as a download", async () => {
    const h = await show({
        items: [approved("b"), trace("a")],
        route: (path) =>
            path === "/v1/traces/exports"
                ? response(200, { id: "bundle-1" })
                : path === "/v1/traces/exports/bundle-1"
                  ? new Response(new Blob(["zip"]), { status: 200 })
                  : undefined,
    });

    await page.getByRole("button", { name: "Export examples" }).click();
    const form = page.getByRole("dialog", { name: "Export reviewed examples" });
    await expect.element(form).toBeVisible();
    await expect
        .element(
            form.getByText("The export includes reviewed tasks", {
                exact: false,
            }),
        )
        .toBeVisible();
    expect(
        form
            .getByRole("checkbox", { name: /order-review · synthetic/ })
            .elements(),
    ).toHaveLength(1);
    await form
        .getByRole("checkbox", { name: /order-review · synthetic/ })
        .click();
    await form
        .getByRole("checkbox", {
            name: "I will manage retention for this downloaded copy",
        })
        .click();
    await form.getByRole("button", { name: "Download examples" }).click();

    await expect.poll(() => h.downloads.length).toBe(1);
    expect(h.downloads[0].filename).toBe("traces-bundle-1.zip");
    expect(
        writes(h).map((c) => [c.path, JSON.parse(String(c.options.body))]),
    ).toEqual([
        ["/v1/traces/exports", { name: "reviewed-workflow", trace_ids: ["b"] }],
    ]);
    await expect
        .poll(() => h.studio.notice.message)
        .toBe(
            "Examples downloaded. Unzip and run: faraday env build environment.json tasks.jsonl",
        );
    await expect.element(form).not.toBeInTheDocument();
});

it("export asks for an approved example first", async () => {
    const h = await show({ items: [trace("a")] });
    await page.getByRole("button", { name: "Export examples" }).click();
    expect(h.studio.form).toBeNull();
    expect(h.studio.notice.message).toBe(
        "Approve an example with training and evaluation permission first.",
    );
});

it("checks retention now and reads the cleanup status again", async () => {
    let checked = false;
    const h = await show({
        route: (path) => {
            if (path === "/v1/traces/retention/check") {
                checked = true;
                return response(200, { removed: 2, remaining: 0 });
            }
            if (path === "/v1/traces/retention")
                return response(200, {
                    state: checked ? "waiting" : "catching_up",
                    storage_available: true,
                    inbox: { due: checked ? 0 : 2 },
                    last_cleanup: checked
                        ? { checked_at: "2026-12-09T10:00:00Z", removed: 2 }
                        : null,
                });
            return undefined;
        },
    });
    await expect.element(page.getByText("Catching up")).toBeVisible();
    await page.getByRole("button", { name: "Check now" }).click();
    await expect.element(page.getByText("Up to date")).toBeVisible();
    expect(h.studio.notice.message).toBe(
        "2 expired records cleaned up. No expired content waiting.",
    );
    expect(writes(h).map((c) => c.path)).toEqual([
        "/v1/traces/retention/check",
    ]);
});

it("tries the synthetic example and opens it for review", async () => {
    const h = await show({
        route: (path) =>
            path === "/v1/traces/example"
                ? response(200, { id: "example-1" })
                : undefined,
    });
    await page
        .getByRole("group", { name: "Trace inbox actions" })
        .getByRole("button", { name: "Try an example" })
        .click();
    await expect.poll(() => h.studio.detail?.key).toBe("trace:example-1");
    expect(h.studio.detail).toMatchObject({
        view: "trace",
        params: { id: "example-1" },
    });
    expect(writes(h).map((c) => c.path)).toEqual(["/v1/traces/example"]);
});

it("opens a trace from its row and the guides from the page", async () => {
    const h = await show({ items: [approved("b")] });
    await page
        .getByRole("button", { name: "orders.check", exact: true })
        .click();
    expect(h.studio.detail).toMatchObject({
        key: "trace:b",
        title: "orders.check",
        view: "trace",
    });
    expect(h.studio.polls.has(traceWatchPoll)).toBe(false);
    h.studio.closeDetail();
    await expect.poll(() => h.studio.polls.has(traceWatchPoll)).toBe(true);
    expect(h.studio.traceLive.needsCheck).toBe(true);

    await page
        .getByRole("button", { name: "Capture from code or the CLI" })
        .click();
    expect(h.studio.detail).toMatchObject({
        key: "trace-sdk-guide",
        title: "Connect your application",
        label: "Python SDK",
    });
    h.studio.closeDetail();
    await page.getByRole("button", { name: "Connect services" }).click();
    expect(h.studio.detail?.view).toBe("trace-linked-guide");
    h.studio.closeDetail();
    await page.getByRole("button", { name: "Use OpenTelemetry" }).click();
    expect(h.studio.detail?.view).toBe("trace-otel-guide");
});
