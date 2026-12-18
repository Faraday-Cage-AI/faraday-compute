import { describe, expect, it } from "vitest";
import {
    comparisonActive,
    comparisonRow,
    comparisonState,
    environmentContracts,
    environmentName,
    environmentProtocol,
    environmentTools,
    listSummary,
    matchingEnvironments,
    matchingWorkflowReports,
    workerStatus,
} from "./list.ts";
import { importBody } from "./actions.ts";
import { comparison, environment, environments } from "./testing/fixtures.ts";

const connected = {
    workspace: true,
    checkingSession: false,
    connectionIssue: "",
    connected: true,
};

describe("environment filters", () => {
    it("test_environment_filters_keep_blocked_records_visible_and_escape_names", () => {
        const list = environments([
            environment("a", "erp-review"),
            environment("b", "<script>", "customer", false),
        ]);

        expect(matchingEnvironments(list, "ERP", "")).toHaveLength(2);
        expect(
            matchingEnvironments(list, "ERP", "customer").map((e) => e.id),
        ).toEqual(["b"]);
        expect(matchingEnvironments(list, "missing", "")).toHaveLength(0);
        expect(matchingEnvironments(list, "", "")).toHaveLength(2);
    });

    it("matches the name, project, ID and tool names", () => {
        const list = environments([
            { ...environment("e1", "orders"), project: "ops" },
        ]);
        for (const filter of ["orders", "OPS", "e1", "read_function"])
            expect(matchingEnvironments(list, filter, "")).toHaveLength(1);
    });

    it("shows two tools and how many more, or Answer only", () => {
        expect(environmentTools(environment("a", "x"))).toEqual({
            label: "erp.get_order · code.read_function",
            more: 0,
        });
        expect(
            environmentTools({
                id: "b",
                tool_names: ["a", "b", "c", "d"],
            }),
        ).toEqual({ label: "a · b", more: 2 });
        expect(environmentTools({ id: "c", tool_names: [] }).label).toBe(
            "Answer only",
        );
    });
});

describe("comparison filters", () => {
    it("test_comparison_search_and_status_do_not_treat_partial_runs_as_success", () => {
        const list = environments([environment("a", "order-review")]);
        const reports = [
            comparison("running", "a", "running"),
            comparison("partial", "a", "interrupted"),
            comparison("done", "a"),
        ];

        expect(
            matchingWorkflowReports(
                reports,
                list,
                "order-review",
                "finished",
            ).map((r) => r.id),
        ).toEqual(["partial", "done"]);
        expect(
            matchingWorkflowReports(reports, list, "", "active").map(
                (r) => r.id,
            ),
        ).toEqual(["running"]);
        expect(
            matchingWorkflowReports(reports, list, "order-review"),
        ).toHaveLength(3);
        expect(matchingWorkflowReports(reports, list, "unknown")).toEqual([]);
        expect(
            matchingWorkflowReports(
                reports,
                list,
                "Order assistant",
                "active",
                (name) => (name === "candidate" ? "Order assistant" : name),
            ),
        ).toEqual([reports[0]]);
        const row = comparisonRow(reports[1], list);
        expect(row).toEqual({
            name: "order-review",
            split: "dev",
            state: "interrupted",
            evidence: "synthetic",
            models: "base · candidate",
            responses: "20 / up to 24",
        });
    });

    it("prefers the execution state over the status", () => {
        const report = {
            ...comparison("r", "a"),
            execution: { state: "stopping" },
        };
        expect(comparisonState(report)).toBe("stopping");
        expect(comparisonActive(report)).toBe(true);
        expect(comparisonActive(comparison("q", "a", "queued"))).toBe(true);
        expect(comparisonActive(comparison("f", "a", "failed"))).toBe(false);
    });

    it("names unknown environments by their short ID", () => {
        expect(environmentName(environments([]), "0123456789abcdef")).toBe(
            "0123456789",
        );
    });
});

it("summarises filtered counts", () => {
    expect(listSummary(1, 1, "environment", false)).toBe("1 environment");
    expect(listSummary(0, 3, "comparison", true)).toBe("0 comparisons of 3");
});

it("labels the tool protocol and lists model contracts", () => {
    expect(environmentProtocol("native_tools")).toBe("Native tool calls");
    expect(environmentProtocol("json")).toBe("JSON actions");
    expect(environmentContracts({})).toEqual([]);
    expect(
        environmentContracts({
            model_contracts: { base: { model_revision: "r1" } },
        }),
    ).toEqual([
        {
            name: "base",
            model_revision: "r1",
            chat_template_ref: "Template not recorded",
            chat_template_sha256: "",
        },
    ]);
});

describe("worker status", () => {
    it("waits for the workspace and for a connection", () => {
        expect(
            workerStatus(null, {
                ...connected,
                workspace: false,
                checkingSession: true,
            }).detail,
        ).toBe("Comparison status will load when the workspace reconnects.");
        expect(
            workerStatus(null, { ...connected, connected: false }).detail,
        ).toBe("Connect to see comparison availability.");
    });

    it("is unavailable without a running worker or after an error", () => {
        for (const worker of [null, { running: true, last_error: "boom" }])
            expect(workerStatus(worker, connected)).toMatchObject({
                state: "unavailable",
                title: "Comparisons are unavailable",
                detail: "Existing reports are still available. Ask the operator to restore the worker, then refresh.",
            });
    });

    it("counts progress, waiting runs and slots", () => {
        const worker = {
            running: true,
            accepting: true,
            active: 3,
            queued: 1,
            available_slots: 1,
            max_active: 4,
            checked_at: "2026-12-10T00:00:00Z",
        };
        expect(workerStatus(worker, connected)).toEqual({
            state: "ready",
            title: "Ready for comparisons",
            detail: "2 in progress · 1 waiting · 1 of 4 slots available",
            checkedAt: "2026-12-10T00:00:00Z",
        });
        expect(
            workerStatus({ ...worker, accepting: false }, connected),
        ).toMatchObject({ state: "full", title: "Comparison queue is full" });
    });
});

it("sends the import policy with split principals and both uses", () => {
    expect(
        importBody(
            {
                name: "orders",
                format: "tasks",
                content: "{}",
                evidence_kind: "customer",
                project: "ops",
                source_ref: "export-1",
                reviewer: "Ada",
                rights_ref: "dpa-7",
                principals: " svc-a, ,bob ",
                confirmed: true,
            },
            "synthetic",
        ),
    ).toEqual({
        name: "orders",
        format: "tasks",
        content: "{}",
        evidence_kind: "customer",
        source_ref: "export-1",
        policy: {
            tenant: "synthetic",
            project: "ops",
            principals: ["svc-a", "bob"],
            allowed_uses: ["training", "evaluation"],
            approved_by: "Ada",
            rights_ref: "dpa-7",
        },
    });
});
