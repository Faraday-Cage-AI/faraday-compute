import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { traceLinkedExample } from "#lib/codegen/trace-links.js";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { openTraceLinkedGuide, openTraceOtelGuide } from "./index.ts";

afterEach(() => {
    vi.restoreAllMocks();
    resetShell();
});

function show() {
    const h = connectHarness(createHarness());
    const context = studioContext(h.studio);
    render(DetailHost, { context });
    render(FormHost, { context });
    return h;
}

const clipboard = () =>
    vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);

it("opens nothing while Studio is not connected", () => {
    const h = createHarness();
    h.studio.checkingSession = false;
    openTraceLinkedGuide(h.studio);
    openTraceOtelGuide(h.studio);
    expect(h.studio.detail).toBeNull();
    expect(h.studio.connectDialogOpen).toBe(true);
});

it("the linked guide shows the handoff and copies the two-service example", async () => {
    const h = show();
    const writeText = clipboard();
    openTraceLinkedGuide(h.studio);
    expect(h.studio.detail).toMatchObject({
        key: "trace-linked-guide",
        view: "trace-linked-guide",
    });

    const detail = page.getByRole("dialog", {
        name: "Follow a request across services",
    });
    await expect.element(detail.getByText("Capture from code")).toBeVisible();
    await expect
        .element(detail.getByText("headers = orders.propagation_headers()"))
        .toBeVisible();
    await expect
        .element(
            detail.getByRole("heading", {
                level: 3,
                name: "Try two services locally",
            }),
        )
        .toBeVisible();
    await detail.getByRole("button", { name: "Python example" }).click();
    await expect
        .element(detail.getByText("Synthetic HTTP handoff.", { exact: false }))
        .toBeVisible();

    await detail.getByRole("button", { name: "Copy linked example" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Linked example copied");
    expect(writeText).toHaveBeenCalledWith(traceLinkedExample());

    await detail.getByRole("button", { name: "Application access" }).click();
    await expect.element(detail).not.toBeInTheDocument();
    await expect
        .element(page.getByRole("dialog", { name: "Connect an application" }))
        .toBeVisible();
});

it("the OpenTelemetry guide follows the language, capture and field choices", async () => {
    const h = show();
    const writeText = clipboard();
    openTraceOtelGuide(h.studio);

    const detail = page.getByRole("dialog", {
        name: "Use the traces you already collect",
    });
    await expect
        .element(detail.getByText("OpenTelemetry · Python"))
        .toBeVisible();
    await detail
        .getByRole("button", { name: "Python setup · updates as you type" })
        .click();
    await expect
        .element(detail.getByText("FaradaySpanExporter(", { exact: false }))
        .toBeVisible();

    await detail
        .getByRole("group", { name: "Application language" })
        .getByRole("radio", { name: "Node.js" })
        .click();
    await expect
        .element(detail.getByText("OpenTelemetry · Node.js"))
        .toBeVisible();
    expect(h.studio.detail?.label).toBe("OpenTelemetry · Node.js");
    await expect
        .element(
            detail.getByRole("button", {
                name: "Node.js setup · updates as you type",
            }),
        )
        .toBeVisible();

    await detail
        .getByRole("button", { name: "Copy OpenTelemetry example" })
        .click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("OpenTelemetry example copied");
    expect(writeText.mock.calls[0][0]).toContain(
        "import { FaradaySpanExporter } from '@faraday-compute/telemetry';",
    );

    await detail
        .getByRole("textbox", { name: "Instrumentation scope" })
        .fill("");
    await expect
        .element(detail.getByRole("status"))
        .toHaveTextContent(
            "Enter the tracer's instrumentation scope, up to 160 characters.",
        );
    await expect
        .element(
            detail.getByRole("button", { name: "Copy OpenTelemetry example" }),
        )
        .toBeDisabled();
    await detail
        .getByRole("textbox", { name: "Instrumentation scope" })
        .fill("synthetic.orders");

    await expect
        .element(detail.getByRole("textbox", { name: "Request attribute" }))
        .not.toBeInTheDocument();
    await detail
        .getByRole("group", { name: "OpenTelemetry capture" })
        .getByRole("radio", { name: "Approved text" })
        .click();
    const attribute = detail.getByRole("textbox", {
        name: "Request attribute",
    });
    await expect.element(attribute).toHaveValue("approved.input");
    await attribute.fill("http.authorization");
    await expect
        .element(detail.getByRole("status"))
        .toHaveTextContent(
            "Choose approved text attributes. Credential and secret fields cannot be selected.",
        );
    await attribute.fill("approved.input");
    await expect.element(detail.getByRole("status")).toHaveTextContent("");

    await detail
        .getByRole("button", { name: "Cloudflare service headers: off" })
        .click();
    await expect
        .element(
            detail.getByText(
                "Headers are sent only to the selected HTTPS operator.",
                {
                    exact: false,
                },
            ),
        )
        .toBeVisible();
    await detail
        .getByRole("button", { name: "Copy OpenTelemetry example" })
        .click();
    await expect.poll(() => writeText.mock.calls.length).toBe(2);
    expect(writeText.mock.calls[1][0]).toContain(
        "accessClientIdEnv: 'CF_ACCESS_CLIENT_ID'",
    );
    expect(writeText.mock.calls[1][0]).toContain(
        '"input_attribute": "approved.input"',
    );
});
