export type Action = "evaluate" | "serve";
export type Permission = "inspect" | Action;
export interface Terms {
    id: string;
    workspace: string;
    expires_at: number;
    permissions: Permission[];
    allowance_usd: string;
    remaining_usd: string;
}
export interface OwnerRecord extends Terms {
    grantor: string;
    submitted_by: string | null;
    run_id: string;
    target_name: string;
    revoked_at: number | null;
}
export interface HistoryEntry {
    seq: number;
    at: number;
    action: string;
    member: string;
    session_id: string | null;
    committed_micro: number | null;
}
export interface Records<T> {
    items: T[];
    next_before: number | null;
}
export interface Shares extends Records<OwnerRecord> {
    targets: { id: string; name: string }[];
}
export interface Session {
    id: string;
    action: Action;
    phase: string;
    finished: boolean;
    stop_requested: boolean;
    max_output_tokens?: number;
    evaluation?: {
        score?: number;
        passed?: number;
        total?: number;
        gate_passed?: boolean;
    };
}
export interface Shared extends Terms {
    can_run: boolean;
    checkpoint?: {
        name: string;
        model: string;
        project: string;
        run_id: string;
        artifact_sha256: string;
        evaluation: Session["evaluation"];
    };
    session?: Session;
}
export interface Plan {
    id: string;
    action: Action;
    seconds: number;
    requests: number;
}
export interface Quote extends Plan {
    grant_id: string;
    approval_sha256: string;
    compute_usd: string;
    requests_usd: string;
    total_usd: string;
    remaining_usd: string;
    expires_at: number;
}

export function checkpointLink(
    params: Pick<URLSearchParams, "has" | "getAll">,
) {
    if (!params.has("checkpoint")) return null;
    const workspaces = params.getAll("workspace"),
        ids = params.getAll("checkpoint");
    if (
        params.has("invite") ||
        workspaces.length !== 1 ||
        ids.length !== 1 ||
        !/^ws-[a-f0-9]{16}$/.test(workspaces[0]) ||
        !/^[a-f0-9]{32}$/.test(ids[0])
    )
        return false;
    return { workspace: workspaces[0], id: ids[0] };
}

export function shareLink(row: Terms) {
    return `${location.origin}/studio/models?workspace=${row.workspace}&checkpoint=${row.id}`;
}

export const when = (unix: number) => new Date(unix * 1000).toLocaleString();
export const usd = (value: string) =>
    "$" +
    Number(value).toLocaleString("en-US", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 6,
    });
export const shareField =
    "w-full min-w-0 rounded-md border bg-background px-3 py-2 text-sm";
