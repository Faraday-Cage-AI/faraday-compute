/**
 * Studio pages in sidebar order. `id` is the old `/studio/#id` link name, `path` the URL
 * path under the base path and `route` the route ID that `resolve` takes.
 */
export const pages = [
    {
        id: "overview",
        label: "Overview",
        path: "/",
        route: "/(app)",
        section: "main",
    },
    {
        id: "training",
        label: "Training",
        path: "/training",
        route: "/(app)/training",
        section: "main",
    },
    {
        id: "models",
        label: "Models",
        path: "/models",
        route: "/(app)/models",
        section: "main",
    },
    {
        id: "inference",
        label: "Inference",
        path: "/inference",
        route: "/(app)/inference",
        section: "main",
    },
    {
        id: "data",
        label: "Data",
        path: "/data",
        route: "/(app)/data",
        section: "data",
    },
    {
        id: "traces",
        label: "Trace inbox",
        path: "/traces",
        route: "/(app)/traces",
        section: "data",
    },
    {
        id: "environments",
        label: "Environments",
        path: "/environments",
        route: "/(app)/environments",
        section: "data",
    },
    {
        id: "evals",
        label: "Evaluations",
        path: "/evals",
        route: "/(app)/evals",
        section: "data",
    },
    {
        id: "reviews",
        label: "Reviews",
        path: "/reviews",
        route: "/(app)/reviews",
        section: "workspace",
    },
    {
        id: "budgets",
        label: "Budgets",
        path: "/budgets",
        route: "/(app)/budgets",
        section: "workspace",
    },
    {
        id: "billing",
        label: "Billing",
        path: "/billing",
        route: "/(app)/billing",
        section: "workspace",
    },
    {
        id: "deployment",
        label: "Deployment",
        path: "/deployment",
        route: "/(app)/deployment",
        section: "workspace",
    },
    {
        id: "developer",
        label: "Developer tools",
        path: "/developer",
        route: "/(app)/developer",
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
export type PageRoute = StudioPage["route"];

/** The page for a route ID. Route groups such as `(app)` are not part of the path. */
export function pageForRoute(routeId: string | null): StudioPage | undefined {
    if (routeId === null) return undefined;
    const path = routeId.replace(/\/\([^/]+\)/g, "") || "/";
    return pages.find((page) => page.path === path);
}

/**
 * The page an old `/studio/#page` link opened, or null when there is no hash.
 * Unknown names open Overview, as they did before.
 */
export function legacyPageRoute(hash: string): PageRoute | null {
    const id = hash.replace(/^#/, "");
    if (!id) return null;
    return pages.find((page) => page.id === id)?.route ?? "/(app)";
}
