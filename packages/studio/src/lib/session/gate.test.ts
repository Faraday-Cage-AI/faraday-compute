import { describe, expect, it } from "vitest";
import {
    connectButton,
    connectionStatus,
    signOutIdentity,
    updatedLabel,
    workspaceGate,
    type HeaderState,
} from "./gate.ts";

const idle: HeaderState = {
    checkingSession: false,
    reopeningSession: false,
    sessionIssue: "",
    connectionIssue: "",
    token: "",
    session: null,
    workspace: null,
};

describe("workspaceGate", () => {
    it("takes a broken link back to Studio without retrying another project", () => {
        const state = {
            ...idle,
            invalidLink: true,
            connectionIssue: "Invalid workspace link.",
        };
        expect(workspaceGate(state).actions).toEqual([
            { action: "open-studio", label: "Open Studio", primary: true },
        ]);
        expect(connectButton(state).disabled).toBe(true);
    });
    it("asks for company sign-in after a session issue", () => {
        const gate = workspaceGate({
            ...idle,
            sessionIssue: "Your company session ended.",
        });
        expect(gate).toEqual({
            title: "Sign in to continue",
            description: "Your company session ended.",
            busy: false,
            actions: [
                {
                    action: "connection-reload",
                    label: "Continue with company sign-in",
                    primary: true,
                },
            ],
        });
    });

    it("shows a busy loader without actions while opening", () => {
        const gate = workspaceGate({
            ...idle,
            checkingSession: true,
            sessionIssue: "Your company session ended.",
        });
        expect(gate.title).toBe("Opening your workspace");
        expect(gate.description).toBe("Loading your saved data and runs.");
        expect(gate.busy).toBe(true);
        expect(gate.actions).toEqual([]);
    });

    it("offers a retry and a sign-in check for a connection issue", () => {
        const gate = workspaceGate({
            ...idle,
            connectionIssue: "Temporary failure",
        });
        expect(gate.title).toBe("Workspace unavailable");
        expect(gate.description).toBe("Temporary failure");
        expect(gate.actions).toEqual([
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
        ]);
    });

    it("shows a connection issue while a retry check runs", () => {
        const gate = workspaceGate({
            ...idle,
            checkingSession: true,
            connectionIssue: "Checking again in 2 seconds.",
        });
        expect(gate.title).toBe("Opening your workspace");
        expect(gate.description).toBe("Checking again in 2 seconds.");
        expect(gate.busy).toBe(true);
    });

    it("offers to connect when idle", () => {
        expect(workspaceGate(idle)).toEqual({
            title: "Open your workspace",
            description:
                "Connect to this instance to load your data, training runs and models.",
            busy: false,
            actions: [
                {
                    action: "connect",
                    label: "Connect to instance",
                    primary: true,
                },
            ],
        });
    });

    it("explains a reopening session", () => {
        const gate = workspaceGate({
            ...idle,
            reopeningSession: true,
            sessionIssue: "Your company session ended.",
        });
        expect(gate.title).toBe("Reconnecting your workspace");
        expect(gate.description).toBe(
            "Checking your company sign-in. Your saved work stays here.",
        );
        expect(gate.busy).toBe(true);
        expect(gate.actions).toEqual([]);
    });
});

describe("connectButton", () => {
    const session = { email: "operator@example.com" };

    it("labels the next step for each connection state", () => {
        expect(connectButton({ ...idle, session })).toEqual({
            label: "Sign out",
            disabled: false,
        });
        expect(connectButton({ ...idle, token: "t" }).label).toBe("Disconnect");
        expect(connectButton({ ...idle, sessionIssue: "x" }).label).toBe(
            "Sign in again",
        );
        expect(connectButton({ ...idle, connectionIssue: "x" }).label).toBe(
            "Retry connection",
        );
        expect(connectButton(idle)).toEqual({
            label: "Connect",
            disabled: false,
        });
    });

    it("is disabled while opening without a session", () => {
        expect(connectButton({ ...idle, checkingSession: true }).disabled).toBe(
            true,
        );
        expect(
            connectButton({ ...idle, reopeningSession: true }).disabled,
        ).toBe(true);
        expect(
            connectButton({ ...idle, checkingSession: true, session }),
        ).toEqual({ label: "Sign out", disabled: false });
    });
});

describe("connectionStatus", () => {
    it("shows the signed-in email once the workspace loads", () => {
        expect(
            connectionStatus({
                ...idle,
                session: { email: "operator@example.com" },
                workspace: { tenant: "synthetic" },
            }),
        ).toEqual({
            text: "operator@example.com",
            title: "Signed in as operator@example.com · Operator",
            connected: true,
        });
    });

    it("shows Connected for a token, Connecting… while opening, else Not connected", () => {
        expect(
            connectionStatus({ ...idle, token: "t", workspace: {} }),
        ).toEqual({ text: "Connected", title: "", connected: true });
        expect(connectionStatus({ ...idle, checkingSession: true }).text).toBe(
            "Connecting…",
        );
        expect(connectionStatus({ ...idle, reopeningSession: true }).text).toBe(
            "Connecting…",
        );
        expect(connectionStatus(idle)).toEqual({
            text: "Not connected",
            title: "",
            connected: false,
        });
        expect(
            connectionStatus({
                ...idle,
                session: { email: "operator@example.com" },
            }),
        ).toEqual({
            text: "Not connected",
            title: "Signed in as operator@example.com · Operator",
            connected: false,
        });
    });
});

describe("signOutIdentity", () => {
    it("names the signed-in account", () => {
        expect(
            signOutIdentity({ session: { email: "operator@example.com" } }),
        ).toBe("Signed in as operator@example.com");
        expect(signOutIdentity({ session: null })).toBe("");
        expect(signOutIdentity({ session: {} })).toBe("");
    });
});

describe("updatedLabel", () => {
    it("shows the time of the last refresh", () => {
        const at = new Date(2026, 0, 2, 9, 5).getTime();
        expect(updatedLabel(at)).toBe(
            `Updated ${new Date(at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`,
        );
        expect(updatedLabel(null)).toBe("No data loaded");
        expect(updatedLabel(0)).toBe("No data loaded");
    });
});
