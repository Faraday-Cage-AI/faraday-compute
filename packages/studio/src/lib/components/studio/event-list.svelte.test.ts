import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import EventList from "#lib/components/studio/event-list.svelte";

it("lists each event's time, action and detail, escaping markup", async () => {
    const screen = await render(EventList, {
        props: {
            events: [
                {
                    at: "2026-12-01T10:00:00Z",
                    action: "plan_approved",
                    detail: { note: "<img src=x>" },
                },
                { at: "2026-12-01T11:00:00Z", event: "submitted" },
            ],
        },
    });

    const items = page.getByRole("listitem");
    await expect.element(items.nth(0)).toHaveTextContent("plan approved");
    await expect
        .element(items.nth(0))
        .toHaveTextContent(new Date("2026-12-01T10:00:00Z").toLocaleString());
    await expect
        .element(items.nth(0))
        .toHaveTextContent('"note": "<img src=x>"');
    await expect.element(items.nth(1)).toHaveTextContent("submitted");
    expect(items.elements()).toHaveLength(2);
    expect(screen.container.querySelector("img")).toBeNull();
});

it("says when no events are recorded", async () => {
    // "events" is also a mount option name, so props are passed explicitly.
    await render(EventList, { props: { events: [] } });

    await expect.element(page.getByText("No events recorded.")).toBeVisible();
});
