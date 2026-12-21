// Studio's only browser storage. The operator token stays in memory and is never written here.
const signInKey = "faraday.studio.signin-at";
const sidebarKey = "faraday.sidebar.compact";
const workspaceKey = "faraday.studio.workspace";

// Only an opaque workspace ID, scoped to this tab. Every request verifies access again.
export function currentWorkspace(): string {
    try {
        const id = sessionStorage.getItem(workspaceKey);
        if (id && /^ws-[a-f0-9]{16}$/.test(id)) return id;
    } catch {
        /* storage can be disabled */
    }
    return "home";
}

/** Report persistence separately from currentWorkspace's fallback to Home. */
export function rememberWorkspace(id: string): boolean {
    try {
        if (id === "home") sessionStorage.removeItem(workspaceKey);
        else sessionStorage.setItem(workspaceKey, id);
        return (
            sessionStorage.getItem(workspaceKey) === (id === "home" ? null : id)
        );
    } catch {
        return false;
    }
}

/**
 * When this tab last handed off to company sign-in, in milliseconds since the epoch,
 * or 0 when it has not. Throws when session storage is unavailable.
 */
export function lastSignInHandoff(): number {
    return Number(sessionStorage.getItem(signInKey)) || 0;
}

/** Records a sign-in handoff. Throws when session storage is unavailable or full. */
export function recordSignInHandoff(at: number): void {
    sessionStorage.setItem(signInKey, String(at));
}

/** Whether the operator left the sidebar collapsed. False when storage is unavailable. */
export function sidebarCompact(): boolean {
    try {
        return localStorage.getItem(sidebarKey) === "true";
    } catch {
        return false;
    }
}

/** Remembers the sidebar state. Without storage the choice lasts until the page reloads. */
export function rememberSidebarCompact(compact: boolean): void {
    try {
        localStorage.setItem(sidebarKey, String(compact));
    } catch {
        // Storage can be disabled or full; the sidebar still works for this page.
    }
}

// Only column names are kept for this tab. Never store a query, run ID, project or model value.
export const modelColumnNames = [
    "Method",
    "Evaluation",
    "Inference",
    "Updated",
    "Run ID",
    "Base model",
    "Created",
    "Project",
    "Archive size",
    "Training steps",
    "Owner",
    "LoRA rank",
    "Data origin",
    "Starting weights",
] as const;
export type ModelColumn = (typeof modelColumnNames)[number];
export const defaultModelColumns: ModelColumn[] = [
    "Method",
    "Evaluation",
    "Inference",
    "Updated",
];

function columnsKey(workspace: string) {
    return workspace === "home" || /^ws-[a-f0-9]{16}$/.test(workspace)
        ? "faraday.studio.model-columns.v1." + workspace
        : null;
}

export function modelColumns(workspace: string): ModelColumn[] {
    const key = columnsKey(workspace);
    if (key) {
        try {
            const saved = sessionStorage.getItem(key);
            if (saved && saved.length < 256) {
                const names: unknown = JSON.parse(saved);
                if (Array.isArray(names)) {
                    const visible = modelColumnNames.filter((name) =>
                        names.includes(name),
                    );
                    if (visible.length === names.length) return visible;
                }
            }
        } catch {
            /* storage may be unavailable */
        }
    }
    return defaultModelColumns;
}

export function rememberModelColumns(
    workspace: string,
    columns: ModelColumn[],
): void {
    const key = columnsKey(workspace);
    if (!key) return;
    try {
        sessionStorage.setItem(
            key,
            JSON.stringify(
                modelColumnNames.filter((name) => columns.includes(name)),
            ),
        );
    } catch {
        /* allow the current view even if storage is blocked */
    }
}
