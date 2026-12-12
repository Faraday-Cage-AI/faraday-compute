/** Studio pages in sidebar order. `id` is the old `/studio/#id` link name. */
export const pages = [
    { id: "overview", label: "Overview", path: "/", section: "main" },
    { id: "training", label: "Training", path: "/training", section: "main" },
    { id: "models", label: "Models", path: "/models", section: "main" },
    {
        id: "inference",
        label: "Inference",
        path: "/inference",
        section: "main",
    },
    { id: "data", label: "Data", path: "/data", section: "data" },
    { id: "traces", label: "Trace inbox", path: "/traces", section: "data" },
    {
        id: "environments",
        label: "Environments",
        path: "/environments",
        section: "data",
    },
    { id: "evals", label: "Evaluations", path: "/evals", section: "data" },
    { id: "reviews", label: "Reviews", path: "/reviews", section: "workspace" },
    {
        id: "deployment",
        label: "Deployment",
        path: "/deployment",
        section: "workspace",
    },
    {
        id: "developer",
        label: "Developer tools",
        path: "/developer",
        section: "resources",
    },
] as const;

/** Sidebar groups: a visible heading (if any) and the accessible name of each navigation list. */
export const sections = [
    { id: "main", label: null, navigation: "Workspace" },
    {
        id: "data",
        label: "Data & evaluation",
        navigation: "Data and evaluation",
    },
    { id: "workspace", label: "Workspace", navigation: "Workspace settings" },
    { id: "resources", label: null, navigation: "Resources" },
] as const;

export type StudioPage = (typeof pages)[number];
export type PagePath = StudioPage["path"];

export function pageForRoute(routeId: string | null): StudioPage | undefined {
    return pages.find((page) => page.path === routeId);
}

/**
 * The page an old `/studio/#page` link opened, or null when there is no hash.
 * Unknown names open Overview, as they did before.
 */
export function legacyPagePath(hash: string): PagePath | null {
    const id = hash.replace(/^#/, "");
    if (!id) return null;
    return pages.find((page) => page.id === id)?.path ?? "/";
}
