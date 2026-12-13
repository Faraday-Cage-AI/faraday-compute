import { afterEach, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import type { TraceCredential } from "../types.ts";
import { newTraceCredential, openTraceCredential } from "./open.ts";
import { credential, issued, secret } from "./testing/fixtures.ts";

afterEach(() => {
    vi.restoreAllMocks();
    resetShell();
});

function show(record: TraceCredential = credential()) {
    const h = connectHarness(createHarness());
    let current = record;
    h.route = async (path, options) => {
        if (path === "/v1/trace-credentials" && options.method === "POST")
            return h.response(201, issued(JSON.parse(String(options.body))));
        if (path === `/v1/trace-credentials/${record.id}`)
            return h.response(200, current);
        if (path === `/v1/trace-credentials/${record.id}/revoke`) {
            current = { ...current, status: "revoked" };
            return h.response(200, current);
        }
        if (path === "/v1/trace-credentials")
            return h.response(200, { items: [current], errors: [] });
        return h.normal(path);
    };
    const context = studioContext(h.studio);
    render(DetailHost, { context });
    render(FormHost, { context });
    return h;
}

const posted = (h: Harness, path: string) =>
    h.calls
        .filter((call) => call.path === path && call.options.method === "POST")
        .map((call) =>
            call.options.body === undefined
                ? undefined
                : JSON.parse(String(call.options.body)),
        );

const clipboard = () =>
    vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);

const code = (text: string) =>
    [...document.querySelectorAll("pre")].find((element) =>
        element.textContent?.includes(text),
    )?.textContent ?? "";

async function fillCredential(form: ReturnType<typeof page.getByRole>) {
    await form
        .getByRole("textbox", { name: "Application name" })
        .fill("orders");
    await form.getByRole("textbox", { name: "Project" }).fill("synthetic");
    await form
        .getByRole("textbox", { name: "Workflow" })
        .fill("shipment-review");
    await form
        .getByRole("textbox", { name: "Service reference" })
        .fill("order-service");
    await form
        .getByRole("combobox", { name: "Data origin" })
        .selectOptions("synthetic");
}

it("shows content choices only after content capture is allowed", async () => {
    const h = show();
    newTraceCredential(h.studio);
    const form = page.getByRole("dialog", { name: "Connect an application" });
    await expect.element(form).toBeVisible();
    await expect
        .element(
            form.getByText(
                "Trace captures and outcomes share the record limits.",
                { exact: false },
            ),
        )
        .toBeVisible();
    await expect
        .element(form.getByRole("checkbox", { name: "Requests" }))
        .not.toBeInTheDocument();

    await form
        .getByRole("checkbox", {
            name: "Allow selected content after a data review",
        })
        .click();

    await expect
        .element(form.getByRole("checkbox", { name: "Requests" }))
        .toBeVisible();
    await expect
        .element(
            form.getByRole("textbox", { name: "Data permission reference" }),
        )
        .toHaveAttribute("required");
    await expect
        .element(
            form.getByRole("textbox", { name: "Data permission approved by" }),
        )
        .toHaveValue("");
});

it("issues a credential and shows its secret once, outside Studio state", async () => {
    const h = show();
    const writeText = clipboard();
    newTraceCredential(h.studio);
    const form = page.getByRole("dialog", { name: "Connect an application" });
    await fillCredential(form);
    await form.getByRole("button", { name: "Create credential" }).click();

    const detail = page.getByRole("dialog", {
        name: "Save your application credential",
    });
    await expect.element(detail).toBeVisible();
    expect(posted(h, "/v1/trace-credentials")[0]).toMatchObject({
        name: "orders",
        capture: {
            project: "synthetic",
            workflow: "shipment-review",
            source_kind: "code",
            source_ref: "order-service",
            evidence_kind: "synthetic",
        },
        expires_in_hours: 24,
        max_records: 1000,
        records_per_minute: 60,
    });
    const field = detail.getByLabelText("Application credential", {
        exact: true,
    });
    await expect.element(field).toHaveAttribute("type", "password");
    await expect.element(field).toHaveValue(secret);
    expect(JSON.stringify(h.studio.detail)).not.toContain(secret);
    expect(JSON.stringify(h.studio.selected)).not.toContain(secret);
    expect(location.href).not.toContain(secret);
    expect([...h.storage.values()].join()).not.toContain(secret);

    await detail.getByRole("button", { name: "Copy credential" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Credential copied. Store it in your service's secret manager.");
    expect(writeText).toHaveBeenCalledWith(secret);

    const shown = h.studio.detail!;
    h.studio.closeDetail();
    await expect.element(detail).not.toBeInTheDocument();
    h.studio.openDetail({ ...shown });
    await expect
        .element(
            page.getByText(
                "The secret is no longer available. Create a replacement.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByLabelText("Application credential", { exact: true }))
        .not.toBeInTheDocument();
});

it("shows the credential's policy and use, and its SDK setup by delivery", async () => {
    const h = show(
        credential({
            name: "<img src=x onerror=alert(1)>",
            capture: {
                ...credential().capture,
                consent: { fields: ["input", "output", "outcomes"] },
            },
            last_used_at: "2026-12-01T12:00:00+00:00",
        }),
    );
    const writeText = clipboard();
    openTraceCredential(h.studio, { id: "cred-0001" });

    const detail = page.getByRole("dialog", {
        name: "<img src=x onerror=alert(1)>",
    });
    await expect.element(detail).toBeVisible();
    expect(document.querySelector("[role=dialog] img")).toBeNull();
    await expect
        .element(detail.getByText("synthetic / shipment-review"))
        .toBeVisible();
    await expect
        .element(
            detail.getByText("Requests, Replies, Later outcomes", {
                exact: true,
            }),
        )
        .toBeVisible();
    await expect.element(detail.getByText("3 / 1000")).toBeVisible();
    await expect
        .element(detail.getByText("operator@example.com"))
        .toBeVisible();
    await expect
        .element(
            detail.getByRole("heading", {
                level: 3,
                name: "Connect your service",
            }),
        )
        .toBeVisible();
    expect(code("TraceClient")).not.toContain("TraceOutbox");
    expect(code("TraceClient")).toContain("orders.outcome(");

    await detail
        .getByRole("group", { name: "Trace delivery" })
        .getByRole("radio", { name: "Recover after restart" })
        .click();
    await expect
        .element(
            detail.getByRole("heading", {
                name: "Pick up where your service stopped.",
            }),
        )
        .toBeVisible();
    await expect.poll(() => code("TraceClient")).toContain("TraceOutbox");

    await detail.getByRole("button", { name: "Copy setup code" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Setup code copied. It contains no credential secret.");
    expect(writeText.mock.calls[0][0]).toContain("TraceOutbox");

    await detail
        .getByRole("button", { name: "Download capture policy" })
        .click();
    expect(h.downloads[0].filename).toBe(
        "<img src=x onerror=alert(1)>-capture.json",
    );
    expect(JSON.parse(await h.downloads[0].blob.text())).toEqual(
        credential({
            capture: {
                ...credential().capture,
                consent: { fields: ["input", "output", "outcomes"] },
            },
        }).capture,
    );
});

it("revokes after asking and shows the revoked credential", async () => {
    const h = show();
    openTraceCredential(h.studio, credential());
    const detail = page.getByRole("dialog", { name: "order-service" });
    await detail.getByRole("button", { name: "Revoke credential" }).click();

    const confirm = page.getByRole("alertdialog", {
        name: "Revoke application credential",
    });
    await expect.element(confirm).toBeVisible();
    await confirm.getByRole("button", { name: "Revoke credential" }).click();

    await expect.element(confirm).not.toBeInTheDocument();
    expect(posted(h, "/v1/trace-credentials/cred-0001/revoke")).toHaveLength(1);
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Credential revoked.");
    await expect.element(detail.getByText("revoked")).toBeVisible();
    await expect
        .element(detail.getByRole("button", { name: "Revoke credential" }))
        .not.toBeInTheDocument();
});

it("creates a replacement with the same policy", async () => {
    const h = show();
    openTraceCredential(h.studio, credential());
    await page
        .getByRole("dialog", { name: "order-service" })
        .getByRole("button", { name: "Create replacement" })
        .click();

    const form = page.getByRole("dialog", {
        name: "Create replacement credential",
    });
    await expect
        .element(form.getByRole("textbox", { name: "Application name" }))
        .toHaveValue("order-service-replacement");
    await expect
        .element(
            form.getByText(
                "synthetic / shipment-review · 1000 new records · 60 per minute. The old credential remains active until you revoke it.",
            ),
        )
        .toBeVisible();
    await form.getByRole("button", { name: "Create replacement" }).click();

    await expect
        .element(
            page.getByRole("dialog", {
                name: "Save your application credential",
            }),
        )
        .toBeVisible();
    expect(posted(h, "/v1/trace-credentials")[0]).toMatchObject({
        name: "order-service-replacement",
        capture: credential().capture,
    });
});

it("prepares the connection check in Python or Node.js", async () => {
    const h = show();
    const writeText = clipboard();
    openTraceCredential(h.studio, credential());
    await page
        .getByRole("dialog", { name: "order-service" })
        .getByRole("button", { name: "Check connection" })
        .click();

    const detail = page.getByRole("dialog", {
        name: "Check from your service",
    });
    await expect.element(detail).toBeVisible();
    await expect
        .element(detail.getByText("Application connection"))
        .toBeVisible();
    await expect
        .poll(() => code("faraday trace check-connection"))
        .toBe("faraday trace check-connection 'order-service-capture.json'");

    await detail
        .getByRole("button", { name: "Company access headers: off" })
        .click();
    await expect
        .poll(() => code("faraday trace check-connection"))
        .toContain("--access-client-id-env CF_ACCESS_CLIENT_ID");
    await detail
        .getByRole("group", { name: "Connection check language" })
        .getByRole("radio", { name: "Node.js" })
        .click();
    await expect
        .poll(() => code("checkTraceConnection"))
        .toContain("accessClientIdEnv: 'CF_ACCESS_CLIENT_ID'");

    await detail.getByRole("button", { name: "Copy Node check" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Connection check copied. Run it from your service environment.");
    expect(writeText.mock.calls[0][0]).toContain("checkTraceConnection");

    await detail.getByRole("button", { name: "Back to application" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "order-service" }))
        .toBeVisible();
});

it("explains when the credential cannot be loaded", async () => {
    const h = show();
    h.route = async (path) =>
        path === "/v1/trace-credentials/missing"
            ? h.response(404, { detail: "Credential not found" })
            : h.normal(path);
    openTraceCredential(h.studio, { id: "missing" });

    const alert = page.getByRole("dialog").getByRole("alert");
    await expect
        .element(alert)
        .toHaveTextContent("This credential could not be loaded.");
    await expect.element(alert).toHaveTextContent("Credential not found");
    await userEvent.keyboard("{Escape}");
});
