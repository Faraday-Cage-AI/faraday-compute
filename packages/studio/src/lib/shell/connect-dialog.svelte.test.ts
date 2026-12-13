import { afterEach, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import {
    renderLayout,
    resetShell,
    signedOut,
} from "#lib/shell/testing/render-shell.ts";
import { createHarness, deferred } from "#lib/test/studio-harness.ts";

afterEach(() => {
    resetShell();
});

const token = "a".repeat(64);

async function openConnect() {
    const h = createHarness();
    signedOut(h);
    const screen = await renderLayout(h);
    await screen.getByRole("button", { name: "Connect to instance" }).click();
    const dialog = page.getByRole("dialog", {
        name: "Connect to this instance",
    });
    await expect.element(dialog).toBeVisible();
    return {
        h,
        screen,
        dialog,
        field: dialog.getByLabelText("Operator token"),
    };
}

it("asks for the operator token in a password field", async () => {
    const { dialog, field } = await openConnect();

    await expect
        .element(
            dialog.getByText(
                "Enter the operator token for this server. It is cleared when you disconnect or reload.",
            ),
        )
        .toBeVisible();
    await expect.element(field).toHaveAttribute("name", "token");
    await expect.element(field).toHaveAttribute("type", "password");
    await expect.element(field).toHaveAttribute("autocomplete", "off");
    await expect.element(field).toHaveAttribute("minlength", "32");
    await expect
        .element(field)
        .toHaveAttribute("placeholder", "FARADAY_API_TOKEN");
    await expect.element(field).toBeRequired();
    await expect.element(field).toHaveFocus();
    await expect
        .element(dialog.getByRole("button", { name: "Cancel" }))
        .toBeVisible();
    await expect
        .element(dialog.getByRole("button", { name: "Connect", exact: true }))
        .toHaveAttribute("type", "submit");
});

it("does not submit a short token", async () => {
    const { h, dialog, field } = await openConnect();
    await userEvent.type(field, "short");
    await dialog.getByRole("button", { name: "Connect", exact: true }).click();

    expect(h.studio.token).toBe("");
    expect((field.element() as HTMLInputElement).validity.valid).toBe(false);
    await expect.element(dialog).toBeVisible();
});

it("connects, closes and announces the connection", async () => {
    const { h, screen, dialog, field } = await openConnect();
    await userEvent.fill(field, token);
    await dialog.getByRole("button", { name: "Connect", exact: true }).click();

    await expect.element(dialog).not.toBeInTheDocument();
    await expect
        .element(screen.getByRole("status").filter({ hasText: "Connected." }))
        .toBeVisible();
    expect(h.studio.token).toBe(token);
    const read = h.calls.find((call) => call.path === "/v1/data/workspace");
    expect(read?.options.headers.Authorization).toBe(`Bearer ${token}`);
    await expect.element(screen.getByText("Page content")).toBeVisible();
});

it("keeps the dialog open with the error and an empty field when the token is refused", async () => {
    const { h, dialog, field } = await openConnect();
    h.route = async (path) =>
        path === "/v1/session"
            ? h.response(401, {})
            : h.response(401, { detail: "Invalid token" });
    await userEvent.fill(field, token);
    await dialog.getByRole("button", { name: "Connect", exact: true }).click();

    await expect
        .element(dialog.getByRole("alert"))
        .toHaveTextContent(
            "Token not accepted. Check the token for this instance.",
        );
    await expect.element(dialog).toBeVisible();
    await expect.element(field).toHaveValue("");
    expect(h.studio.token).toBe("");
    expect(h.studio.workspace).toBeNull();
});

it("disables its buttons and stays open while connecting", async () => {
    const { h, dialog, field } = await openConnect();
    const workspace = deferred<Response>();
    h.route = async (path) =>
        path === "/v1/data/workspace" ? workspace.wait() : h.normal(path);
    await userEvent.fill(field, token);
    await dialog.getByRole("button", { name: "Connect", exact: true }).click();

    const connect = dialog.getByRole("button", {
        name: "Connect",
        exact: true,
    });
    await expect.element(connect).toBeDisabled();
    await expect
        .element(dialog.getByRole("button", { name: "Cancel" }))
        .toBeDisabled();
    await expect
        .element(dialog.getByRole("button", { name: "Close" }))
        .toBeDisabled();
    // The token leaves the field as soon as it is read.
    await expect.element(field).toHaveValue("");
    await userEvent.keyboard("{Escape}");
    await expect.element(dialog).toBeVisible();
    expect(h.studio.connectDialogOpen).toBe(true);

    workspace.resolve(h.normal("/v1/data/workspace"));
    await expect.element(dialog).not.toBeInTheDocument();
});

it("clears the error when it opens again", async () => {
    const { h, screen, dialog, field } = await openConnect();
    h.route = async () => h.response(401, {});
    await userEvent.fill(field, token);
    await dialog.getByRole("button", { name: "Connect", exact: true }).click();
    await expect
        .element(dialog.getByRole("alert"))
        .toHaveTextContent(/Token not accepted/);

    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect.element(dialog).not.toBeInTheDocument();
    expect(h.studio.openForms).toBe(0);
    await screen.getByRole("button", { name: "Connect to instance" }).click();
    await expect.element(dialog).toBeVisible();
    await expect.element(dialog.getByRole("alert")).toHaveTextContent("");
    await expect.element(field).toHaveValue("");
    expect(h.studio.openForms).toBe(1);
});
