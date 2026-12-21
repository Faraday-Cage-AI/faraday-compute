import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    response,
    deferred,
    until,
} from "#lib/test/studio-harness.ts";
import { trainedModel } from "./testing/fixtures.ts";
import ShareAccess from "./share-access.svelte";
import SharedCheckpoint from "./shared-checkpoint.svelte";
import type { Plan } from "./sharing.ts";
const id = "a".repeat(32),
    workspace = "ws-0123456789abcdef";
const terms = {
    id,
    workspace,
    permissions: ["serve"],
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    remaining_usd: "1",
    allowance_usd: "1",
};
const path = "/w/" + workspace + "/v1/shared-checkpoints/" + id;
const button = (name: string | RegExp) => page.getByRole("button", { name });
function open() {
    const h = connectHarness(createHarness(), { workspace_role: "operator" });
    h.studio.workspaceId = workspace;
    return {
        h,
        show: () =>
            render(SharedCheckpoint, {
                props: { id, workspace },
                context: studioContext(h.studio),
            }),
    };
}
it("keeps the project link read only until a matching cost is confirmed", async () => {
    const { h, show } = open();
    let launched = false;
    const writes: Plan[] = [];
    h.route = (url, opts) => {
        if (url === path)
            return response(200, {
                ...terms,
                can_run: true,
                ...(launched
                    ? { session: { id, action: "serve", phase: "candidate" } }
                    : {}),
            });
        const body = JSON.parse(String(opts.body));
        writes.push(body);
        if (url === path + "/preview")
            return response(200, {
                ...body,
                grant_id: id,
                id: body.id.replaceAll("-", ""),
                approval_sha256: "b".repeat(64),
                remaining_usd: "1",
                total_usd: "0.5",
                requests_usd: "0.01",
                compute_usd: "0.49",
            });
        if (url === path + "/sessions") {
            launched = true;
            return response(202, { id });
        }
        throw Error("Unexpected write");
    };
    show();
    await expect.element(button("Review cost")).toBeVisible();
    expect(writes).toHaveLength(0);
    await button("Review cost").click();
    await expect.element(button(/Start serving/)).toBeVisible();
    expect(launched).toBe(false);
    await page.getByLabelText("Request limit").fill("4");
    await expect.element(button(/Start serving/)).not.toBeInTheDocument();
    await button("Review cost").click();
    await button(/Start serving/).click();
    await expect.element(page.getByText("Serving · candidate")).toBeVisible();
    expect(writes).toHaveLength(3);
    expect(writes[2]).toEqual({
        ...writes[1],
        id: writes[1].id.replaceAll("-", ""),
        approval_sha256: "b".repeat(64),
    });
});
it("clears the open link on revocation and discards a late answer", async () => {
    const { h, show } = open();
    const late = deferred<Response>();
    let revoked = false;
    h.route = (url) => {
        if (url === path + "/sessions/" + id + "/prompt") return late.wait();
        if (url !== path) throw Error("Wrong project");
        return revoked
            ? response(403, { detail: "Project access ended" })
            : response(200, {
                  ...terms,
                  can_run: true,
                  checkpoint: {
                      name: "Private model",
                      artifact_sha256: "c".repeat(64),
                      run_id: id,
                  },
                  session: {
                      id,
                      action: "serve",
                      phase: "serving",
                      max_output_tokens: 12,
                  },
              });
    };
    show();
    await expect.element(page.getByText("Serving · Ready")).toBeVisible();
    await page.getByLabelText("Test prompt").fill("private text");
    await button(/Send one request/).click();
    await until(() => late.requested);
    revoked = true;
    document.dispatchEvent(new Event("visibilitychange"));
    await expect.element(page.getByRole("alert")).toBeVisible();
    late.resolve(response(200, { answer: "private reply" }));
    await expect
        .element(page.getByText("Private model"))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText("private reply"))
        .not.toBeInTheDocument();
    await expect.element(button(/Send one request/)).not.toBeInTheDocument();
});
it("requires explicit payment permission and a separate revoke confirmation", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "admin" });
    const spec = trainedModel();
    spec.phase = "stopped";
    spec.kind = "causal-lm";
    spec.artifact_sha256 = "d".repeat(64);
    const writes: string[] = [];
    let created = false;
    h.route = (url, opts) => {
        if (opts.method === "POST") {
            const grant = JSON.parse(String(opts.body));
            writes.push(grant.allowance_usd);
            created = true;
            return response(201, terms);
        }
        if (opts.method === "DELETE") {
            writes.push(url);
            created = false;
            return response(200, { revoked: true });
        }
        return response(200, {
            targets: [{ id: workspace, name: "QA" }],
            items: created
                ? [{ ...terms, grantor: id, target_name: "QA", run_id: id }]
                : [],
        });
    };
    render(ShareAccess, {
        props: { model: spec, current: () => true },
        context: studioContext(h.studio),
    });
    await button("Share privately").click();
    await page.getByLabelText("Project workspace").selectOptions(workspace);
    await expect.element(button("Grant access")).toBeEnabled();
    await page.getByLabelText("Serve").click();
    await expect.element(button("Grant paid access")).toBeDisabled();
    await page.getByLabelText("Total allowance (USD)").fill("1");
    await button("Grant paid access").click();
    await button("Revoke").click();
    expect(writes).toEqual(["1"]);
    await button("Revoke and stop").click();
    await expect
        .element(page.getByLabelText("Private link"))
        .not.toBeInTheDocument();
    expect(writes).toEqual(["1", "/v1/checkpoint-grants/" + id]);
});
