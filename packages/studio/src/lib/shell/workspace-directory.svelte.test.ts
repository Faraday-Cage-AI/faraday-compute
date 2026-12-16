import { it, expect, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import WorkspaceDirectory from "./workspace-directory.svelte";

const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
const root = "/v1/workspaces";
const me = "admin@example.com",
    email = "analyst@example.com",
    id = "a".repeat(32);
const lab = "ws-0123456789abcdef";
const directory = {
    email: me,
    company_sign_in: true,
    can_create: true,
    workspaces: [
        { id: "home", name: "Team", role: "admin", invitation: null },
        {
            id: lab,
            name: "Validation",
            role: "operator",
            invitation: id,
            expires: 2000000000,
        },
    ],
};

it("invites with explicit roles and confirms role changes and removals", async () => {
    const h = connectHarness(createHarness());
    const calls: unknown[] = [];
    let removed = false,
        invited = false;
    h.route = async (url, options) => {
        if (url === root) return h.response(200, directory);
        if (url === root + "/home/members")
            return h.response(200, [
                ...(removed
                    ? []
                    : [
                          {
                              id: "active",
                              email,
                              role: "viewer",
                              status: "active",
                          },
                      ]),
                ...(invited
                    ? [
                          {
                              id,
                              email: "guest@example.com",
                              role: "operator",
                              status: "pending",
                              expires: 2000000000,
                          },
                      ]
                    : []),
            ]);
        calls.push([
            options.method,
            url,
            options.body && JSON.parse(String(options.body)),
        ]);
        if (options.method === "DELETE") removed = true;
        if (options.method === "POST") invited = true;
        return h.response(200, { id });
    };
    render(WorkspaceDirectory, { context: studioContext(h.studio) });
    await button("Manage access for Team").click();
    await page.getByLabelText("Invite by email").fill("guest@example.com");
    await page.getByLabelText("Invitation role").selectOptions("operator");
    await button("Create invite").click();
    await expect.element(button("Copy link")).toBeVisible();
    await expect
        .element(page.getByRole("link", { name: "Email draft" }))
        .toHaveAttribute("href", expect.stringContaining(id));
    expect(calls).toEqual([
        [
            "POST",
            root + "/home/invitations",
            { email: "guest@example.com", role: "operator" },
        ],
    ]);
    await page.getByLabelText("Role for " + email).selectOptions("operator");
    expect(calls).toHaveLength(1);
    await button("Change role").click();
    await button("Remove " + email).click();
    expect(calls).toHaveLength(2);
    await button("Remove access").click();
    await expect
        .element(page.getByText("Workspace access removed."))
        .toBeVisible();
    expect(calls.slice(1)).toEqual([
        ["PATCH", root + "/home/members/active", { role: "operator" }],
        ["DELETE", root + "/home/members/active", undefined],
    ]);
});

it("joins only the selected invitation before switching", async () => {
    const h = connectHarness(createHarness());
    const join = root + "/" + lab + "/invitations/" + id + "/accept";
    let accepted = false;
    const enter = vi
        .spyOn(h.studio, "switchWorkspace")
        .mockImplementation(async () => {
            expect(accepted).toBe(true);
        });
    h.route = async (url, options) => {
        if (url === root) return h.response(200, directory);
        accepted = url === join && options.method === "POST";
        return h.response(200, { id: lab });
    };
    render(WorkspaceDirectory, { context: studioContext(h.studio) });
    await button("Join Validation").click();
    await expect.poll(() => enter.mock.calls).toEqual([[lab]]);
});
