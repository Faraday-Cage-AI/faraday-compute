<script lang="ts" module>
    import type { PageId } from "#lib/state/types.ts";

    // One drawing per destination, shared by the sidebar, quick links and search.
    const lines: Record<PageId, string> = {
        overview: "M2.5 3.5h15v13h-15zM8 3.5v13M8 9.5h9.5",
        training:
            "M2 14.5C10 14.5 10 5.5 18 5.5M2 10.5C8 10.5 8 2.5 14 2.5M6 17.5C12 17.5 12 9.5 18 9.5",
        models: "m10 2 8 4.5-8 4.5-8-4.5zM2 10l8 4.5 8-4.5M2 13.5l8 4.5 8-4.5",
        inference: "M1.5 10h3l2.2-5.5 3.4 12 3.1-13 2.4 6.5h2.9",
        data: "M2.5 3.5h15v13h-15zM2.5 8h15M2.5 12.5h15M7.5 8v8.5",
        traces: "M5 6v8M5 8c0 5 10 0 10 6M3 2h4v4H3zM3 14h4v4H3zM13 14h4v4h-4z",
        environments:
            "M7 2.5H2.5V7m10.5-4.5h4.5V7m0 6v4.5H13m-6 0H2.5V13M7 7h6v6H7z",
        evals: "M2.5 17h15M4 13.5v-5m6 5V3m6 10.5V6",
        reviews: "M16.5 10v6.5h-14v-13H12M6 9l3.5 3.5L18 4",
        billing:
            "M3 4h14a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1ZM2 8h16M5 12h3",
        budgets:
            "M17 6H4a2 2 0 0 1 0-4h11v4M2 4v11a2 2 0 0 0 2 2h13V6M17 10h-4a1.5 1.5 0 0 0 0 3h4",
        deployment: "M10 13V2m-4.5 4.5L10 2l4.5 4.5M2.5 11v6h15v-6",
        developer: "m3 4.5 5.5 5.5L3 15.5m7.5 0H17",
    };
</script>

<script lang="ts">
    import type { SVGAttributes } from "svelte/elements";
    let { name, ...props }: { name: PageId } & SVGAttributes<SVGSVGElement> =
        $props();
</script>

<svg
    {...props}
    data-page-icon={name}
    aria-hidden="true"
    focusable="false"
    width="18"
    height="18"
    viewBox="0 0 20 20"
    fill="none"
    stroke="currentColor"
    stroke-width="1.5"
    stroke-linecap="round"
    stroke-linejoin="round"
>
    <path d={lines[name]} />
</svg>
