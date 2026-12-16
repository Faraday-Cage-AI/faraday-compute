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

export function rememberWorkspace(id: string): void {
    try {
        if (id === "home") sessionStorage.removeItem(workspaceKey);
        else sessionStorage.setItem(workspaceKey, id);
    } catch {
        /* keep the current tab usable without storage */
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
