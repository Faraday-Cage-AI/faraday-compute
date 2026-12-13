import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import Page from "./+page.svelte";

afterEach(() => {
    vi.unstubAllGlobals();
    document.body.replaceChildren();
});

it("opens from the cookie session alone and names the page", async () => {
    const calls: [string, RequestInit][] = [];
    vi.stubGlobal(
        "fetch",
        vi.fn(async (path: string, init: RequestInit) => {
            calls.push([path, init]);
            return new Response("{}", { status: 401 });
        }),
    );
    render(Page);
    await expect
        .element(
            page.getByText(
                "Could not open chat. Check your company sign-in and model access.",
            ),
        )
        .toBeVisible();
    expect(document.title).toBe("Chat · Faraday Compute");
    expect(calls.map(([path]) => path)).toEqual(["/v1/session"]);
    expect(calls[0][1]).toMatchObject({
        credentials: "same-origin",
        redirect: "error",
        cache: "no-store",
    });
    expect(new Headers(calls[0][1].headers).get("Authorization")).toBeNull();
    await expect.element(page.getByRole("navigation")).not.toBeInTheDocument();
});
