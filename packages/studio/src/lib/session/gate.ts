/** What the workspace gate, connect button and status show. Pure functions of Studio state. */

export interface GateState {
    checkingSession: boolean;
    reopeningSession: boolean;
    sessionIssue: string;
    connectionIssue: string;
    invalidLink?: boolean;
}

export interface HeaderState extends GateState {
    token: string;
    session: { email?: string } | null;
    workspace: unknown;
}

export type GateActionName =
    "connection-reload" | "connection-retry" | "connect" | "open-studio";

export interface GateAction {
    action: GateActionName;
    label: string;
    primary: boolean;
}

export interface WorkspaceGate {
    title: string;
    description: string;
    /** Opening or reopening: show a loader instead of actions. */
    busy: boolean;
    actions: GateAction[];
}

export function workspaceGate(s: GateState): WorkspaceGate {
    if (s.invalidLink)
        return {
            title: "Can’t open this link",
            description: s.connectionIssue,
            busy: false,
            actions: [
                { action: "open-studio", label: "Open Studio", primary: true },
            ],
        };
    const opening = s.checkingSession || s.reopeningSession;
    const title = s.reopeningSession
        ? "Reconnecting your workspace"
        : opening
          ? "Opening your workspace"
          : s.sessionIssue
            ? "Sign in to continue"
            : s.connectionIssue
              ? "Workspace unavailable"
              : "Open your workspace";
    const description = s.reopeningSession
        ? "Checking your company sign-in. Your saved work stays here."
        : s.connectionIssue ||
          (opening
              ? "Loading your saved data and runs."
              : s.sessionIssue ||
                "Connect to this instance to load your data, training runs and models.");
    const actions: GateAction[] = opening
        ? []
        : s.sessionIssue
          ? [
                {
                    action: "connection-reload",
                    label: "Continue with company sign-in",
                    primary: true,
                },
            ]
          : s.connectionIssue
            ? [
                  {
                      action: "connection-retry",
                      label: "Retry connection",
                      primary: true,
                  },
                  {
                      action: "connection-reload",
                      label: "Check company sign-in",
                      primary: false,
                  },
              ]
            : [
                  {
                      action: "connect",
                      label: "Connect to instance",
                      primary: true,
                  },
              ];
    return { title, description, busy: opening, actions };
}

export interface ConnectButton {
    label:
        | "Sign out"
        | "Disconnect"
        | "Sign in again"
        | "Retry connection"
        | "Connect";
    disabled: boolean;
}

export function connectButton(s: HeaderState): ConnectButton {
    return {
        label: s.session
            ? "Sign out"
            : s.token
              ? "Disconnect"
              : s.sessionIssue
                ? "Sign in again"
                : s.connectionIssue
                  ? "Retry connection"
                  : "Connect",
        disabled:
            !!s.invalidLink ||
            ((s.checkingSession || s.reopeningSession) && !s.session),
    };
}

export interface ConnectionStatus {
    text: string;
    title: string;
    connected: boolean;
}

export function connectionStatus(s: HeaderState): ConnectionStatus {
    return {
        text: s.workspace
            ? s.session?.email || "Connected"
            : s.checkingSession || s.reopeningSession
              ? "Connecting…"
              : "Not connected",
        title: s.session?.email
            ? `Signed in as ${s.session.email} · Operator`
            : "",
        connected: Boolean(s.workspace),
    };
}

export function signOutIdentity(s: Pick<HeaderState, "session">): string {
    return s.session?.email ? `Signed in as ${s.session.email}` : "";
}

export function updatedLabel(updated: number | null): string {
    return updated
        ? `Updated ${new Date(updated).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`
        : "No data loaded";
}
