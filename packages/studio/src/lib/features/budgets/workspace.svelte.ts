import { untrack } from "svelte";
import { useStudio } from "#lib/state/context.ts";
import { matchesWorkspace, type Summary } from "./budget.ts";
import { watchBudget } from "./watch.ts";

// Billing and Budgets must use the same revision, access and stale-read rules.
// Only the full Budgets page needs the change history.
export function workspaceBudget({ history }: { history: boolean }) {
    const path = history
        ? "/v1/workspace-budget?history=true"
        : "/v1/workspace-budget";
    const studio = useStudio();
    // Renewal replaces the workspace object. Only a change in access should
    // discard an editor for this connection.
    const workspaceRole = $derived(studio.workspace?.workspace_role);
    const admin = $derived(workspaceRole === "admin");
    let record = $state.raw<Summary>();
    let editing = $state(false);
    let error = $state(false);
    let loading = $state(false);
    let ticket = $state(0);
    let stale = $state(false);
    const showingBalance = $derived(!!record && !editing && !loading && !error);
    function setSummary(info: Summary) {
        if (!matchesWorkspace(info, studio.workspaceId))
            throw new Error("Check the budget's compute account.");
        stale = false;
        record = info;
        if (admin && studio.workspace) {
            studio.workspace.budget_notice_unavailable = false;
            const warnings = [info, ...info.projects]
                .filter((x) => x.status && x.status !== "ok")
                .sort(
                    (a, b) => Number(a.available_usd) - Number(b.available_usd),
                );
            const warning = warnings[0];
            studio.workspace.budget_alert =
                warning?.status && warning.status !== "ok"
                    ? {
                          status: warning.status,
                          available_usd: warning.available_usd ?? "0",
                          project:
                              "project" in warning ? warning.project : null,
                          next_reset: info.next_reset,
                          other_alerts: warnings.length - 1,
                      }
                    : undefined;
        }
    }
    async function refresh() {
        if (editing || loading) return;
        const id = ++ticket;
        const epoch = studio.epoch;
        error = false;
        loading = true;
        try {
            const info = await studio.api<Summary>(path);
            if (id === ticket && epoch === studio.epoch) setSummary(info);
        } catch {
            if (id === ticket && epoch === studio.epoch) {
                error = true;
                record = undefined;
                if (admin && studio.workspace)
                    studio.workspace.budget_notice_unavailable = true;
            }
        } finally {
            if (id === ticket) loading = false;
        }
    }
    $effect(() => {
        const connected = studio.connected;
        const epoch = studio.epoch;
        const role = workspaceRole;
        const workspace = studio.workspaceId;
        untrack(() => {
            editing = false;
            record = undefined;
            error = false;
            loading = false;
            if (
                connected &&
                role &&
                epoch === studio.epoch &&
                workspace === studio.workspaceId
            )
                void refresh();
        });
        return () => {
            ticket++;
        };
    });
    // Keep the editor pinned to its reviewed version. A background read that
    // started before an edit or manual refresh can never replace their result.
    $effect(() => {
        const role = workspaceRole;
        if (!studio.connected || !role || !showingBalance) return;
        const epoch = studio.epoch;
        const workspace = studio.workspaceId;
        const id = ticket;
        return watchBudget(studio, "budget.summary", async (tick) => {
            const active = () =>
                tick.active &&
                showingBalance &&
                studio.epoch === epoch &&
                workspace === studio.workspaceId &&
                workspaceRole === role &&
                ticket === id;
            if (!active()) return;
            try {
                const updated = await studio.api<Summary>(path, {
                    signal: tick.signal,
                });
                if (active()) setSummary(updated);
            } catch {
                if (!active()) return;
                stale = true;
                if (admin && studio.workspace)
                    studio.workspace.budget_notice_unavailable = true;
            }
        });
    });

    function saved(summary: Summary, verified: boolean) {
        editing = false;
        setSummary(summary);
        studio.notify(
            verified
                ? "The saved budget matches your changes."
                : "Monthly budget saved.",
        );
    }

    return {
        get record() {
            return record;
        },
        get editing() {
            return editing;
        },
        get error() {
            return error;
        },
        get loading() {
            return loading;
        },
        get stale() {
            return stale;
        },
        get admin() {
            return admin;
        },
        edit() {
            if (admin && record && !loading && !stale && !error) editing = true;
        },
        cancel(reload = false) {
            editing = false;
            if (reload) void refresh();
        },
        refresh,
        saved,
    };
}
