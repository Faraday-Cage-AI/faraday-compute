// A Harbor task describes an environment. Only derive questions that can be
// answered from the visible order brief and (for audits) proposed quantities.
import { hashGroup, type ParsedUpload } from "./upload.ts";

export type ErpTask = {
    id: number;
    pattern: string;
    difficulty: string;
    instruction: string;
    allocations: [number, number, number][];
    orders: number;
    units: number;
    firstDue: number;
};
export type ErpDataset = { tasks: ErpTask[]; published: boolean };
export type Exercise = "orders" | "audit";

function record(value: unknown): Record<string, unknown> {
    if (!value || typeof value !== "object" || Array.isArray(value))
        throw new Error("Invalid task data.");
    return value as Record<string, unknown>;
}

function quantity(n: unknown) {
    if (
        typeof n !== "number" ||
        !Number.isSafeInteger(n) ||
        n < 0 ||
        n > 1_000_000
    )
        throw new Error("Invalid quantity.");
    return n;
}

export function taskFromFiles(
    folder: string,
    markdown: string,
    scenario: string,
    plan: string,
): ErpTask {
    const slug = /^(\d{1,9})_(easy|medium|hard)_([a-z0-9_]{1,120})$/.exec(
        folder,
    );
    const {
        scenario_number: id,
        instruction,
        customers,
    } = record(JSON.parse(scenario));
    const { allocations } = record(JSON.parse(plan));
    if (
        !slug ||
        id !== Number(slug[1]) ||
        typeof instruction !== "string" ||
        !instruction.trim() ||
        instruction.length > 3000 ||
        !markdown.replace(/\r\n/g, "\n").startsWith(instruction) ||
        !Array.isArray(customers) ||
        !Array.isArray(allocations) ||
        !allocations.length ||
        allocations.length > 50
    )
        throw new Error("Check the task folder, scenario and instruction.");

    // Join by customer reference, never by the order of the two files.
    const names = new Map<string, string>();
    for (const item of customers) {
        const { ref, name } = record(item);
        if (
            typeof ref !== "string" ||
            !ref ||
            typeof name !== "string" ||
            !name ||
            names.has(ref)
        )
            throw new Error("Invalid customer reference.");
        names.set(ref, name);
    }
    const expected = new Map<string, Record<string, unknown>>();
    for (const item of allocations) {
        const allocation = record(item);
        const name =
            typeof allocation.ref === "string" && names.get(allocation.ref);
        if (!name || expected.has(name))
            throw new Error("Invalid allocation reference.");
        expected.set(name, allocation);
    }
    let units = 0,
        firstDue = Infinity;
    const lines = instruction
        .split("\n")
        .filter((line) => line.startsWith("- "));
    const quantities = lines.map((line): [number, number, number] => {
        const order = /^- (.+?): (\d+) units? due in (\d+) days?\b/.exec(line);
        const a = order && expected.get(order[1]);
        if (
            !a ||
            !order ||
            a.demand !== Number(order[2]) ||
            a.deadline !== Number(order[3])
        )
            throw new Error("The orders and plan disagree.");
        expected.delete(order[1]);
        const demand = quantity(a.demand);
        const stock = quantity(a.stock_allocated),
            buy = quantity(a.purchase_units),
            build = quantity(a.assembly_units);
        if (
            !demand ||
            stock + buy + build !== a.fulfilled_demand ||
            a.fulfilled_demand > demand
        )
            throw new Error("Check the proposed quantities.");
        units += demand;
        firstDue = Math.min(firstDue, quantity(a.deadline));
        return [stock, buy, build];
    });
    if (expected.size) throw new Error("Unmatched allocations.");
    return {
        id,
        pattern: slug[3],
        difficulty: slug[2],
        instruction,
        allocations: quantities,
        orders: lines.length,
        units,
        firstDue,
    };
}

export async function identifyTasks(tasks: ErpTask[]): Promise<ErpDataset> {
    tasks.sort((a, b) => a.id - b.id);
    if (new Set(tasks.map((t) => t.id)).size !== tasks.length)
        throw new Error(
            "Duplicate ERP-Bench scenarios. Select just one copy of the dataset.",
        );
    // A folder name never confers synthetic status. Pin the complete normalized
    // projection of agentic-labs/erp-bench 1.0.0, independent of ZIP metadata.
    const published =
        tasks.length === 300 &&
        (await hashGroup(JSON.stringify(tasks))) ===
            "b400b05a5a0ab14d7bcefc70e506c45e90302baad7edb6771686788660567c26";
    return { tasks, published };
}

export function exerciseRows(tasks: ErpTask[], exercise: Exercise) {
    return tasks.map(
        ({
            id,
            pattern,
            instruction,
            orders,
            units,
            firstDue,
            allocations,
        }) => {
            const brief =
                "Order brief " + id + "\n" + instruction.trim() + "\n\n";
            const group = pattern;
            if (exercise === "orders")
                return {
                    group,
                    prompt:
                        brief +
                        "Extract the requested orders only. Return JSON with integer fields orders (count), units (total requested) and first_due_days (earliest deadline).",
                    answer: JSON.stringify({
                        orders,
                        units,
                        first_due_days: firstDue,
                    }),
                };
            const [stock, buy, build] = allocations.reduce(
                ([s, b, m], [x, y, z]) => [s + x, b + y, m + z],
                [0, 0, 0],
            );
            return {
                group,
                prompt:
                    brief +
                    "Proposed units per order, in the order listed [from stock, buy, build]\n" +
                    JSON.stringify(allocations) +
                    "\nAudit this plan. Return JSON with integer totals stock, buy, build and unfilled (requested units left uncovered).",
                answer: JSON.stringify({
                    stock,
                    buy,
                    build,
                    unfilled: units - stock - buy - build,
                }),
            };
        },
    );
}

// The 1 MiB file reader protects raw tables. These already-validated records
// have independent limits on the archive, task count and each task field.
export function projectExercises(
    tasks: ErpTask[],
    mode: Exercise,
): ParsedUpload {
    return {
        columns: ["group", "prompt", "answer"],
        inputs: exerciseRows(tasks, mode).map((data, i) => ({
            row: i + 1,
            data,
        })),
    };
}
