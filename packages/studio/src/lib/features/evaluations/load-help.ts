import type { Studio } from "#lib/state/studio.svelte.ts";

/** Shows how to run a load test with the CLI. */
export function openLoadHelp(studio: Studio): void {
    studio.openDetail({
        key: "load-help",
        title: "Run a load test",
        label: "CLI workflow",
        view: "load-help",
    });
}
