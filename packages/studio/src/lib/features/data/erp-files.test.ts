import { describe, expect, it } from "vitest";
import {
    BlobWriter,
    TextReader,
    ZipWriter,
} from "@zip.js/zip.js/index-native.js";
import { exerciseRows, identifyTasks, projectExercises } from "./erp-bench.ts";
import { readErpDataset } from "./erp-files.ts";
import { cleanUpload, parseUpload, projectRows, suggest } from "./upload.ts";

// Invented records with the Harbor folder layout. Nothing is fetched in CI.
const brief =
    "Review both orders.\n- Forest: 5 units due in 4 days\n- Fern: 2 units due in 2 days";
function task(id = 7, pattern = "01_test", prefix = "tasks") {
    const directory = prefix + "/" + id + "_easy_" + pattern + "/";
    const scenario = {
        scenario_number: id,
        instruction: brief,
        customers: [
            { ref: "b", name: "Fern" },
            { ref: "a", name: "Forest", email: "hidden@example.invalid" },
        ],
        unused: "DO_NOT_SEND",
    };
    const plan = {
        allocations: [
            {
                ref: "b",
                demand: 2,
                deadline: 2,
                stock_allocated: 0,
                purchase_units: 0,
                assembly_units: 0,
                fulfilled_demand: 0,
            },
            {
                ref: "a",
                demand: 5,
                deadline: 4,
                stock_allocated: 2,
                purchase_units: 2,
                assembly_units: 1,
                fulfilled_demand: 5,
            },
        ],
        solver_trace: "DO_NOT_SEND",
    };
    return [
        ["task.toml", 'schema_version = "1.1"'],
        ["instruction.md", brief + "\n\nDO_NOT_SEND"],
        ["environment/scenario_data.json", JSON.stringify(scenario)],
        ["solution/optimal_plan.json", JSON.stringify(plan)],
        ["solution/solve.sh", "DO_NOT_SEND"],
    ].map(([name, data]) =>
        Object.defineProperty(new File([data], name), "webkitRelativePath", {
            value: directory + name,
        }),
    );
}
async function zip(files: File[]) {
    const writer = new ZipWriter(new BlobWriter(), { useWebWorkers: false });
    for (const file of files)
        await writer.add(
            file.webkitRelativePath,
            new TextReader(await file.text()),
        );
    return new File([await writer.close()], "erp-bench.zip");
}
describe("ERP-Bench task bundles", () => {
    it("counts only unique tasks and stops ZIP and folder reads on cancellation", async () => {
        const files = [
            ...Array.from({ length: 6 }, (_, i) => task(i + 1)).flat(),
            ...task(1, "01_test", "tasks_ui"),
        ];
        for (const source of [files, await zip(files)]) {
            const seen: number[] = [];
            const result = await readErpDataset(source, {
                onProgress: ({ done, total }) => {
                    expect(total).toBe(6);
                    seen.push(done);
                },
            });
            expect(seen).toEqual([0, 5, 6]);
            expect(result.tasks).toHaveLength(6);
            const stop = new AbortController();
            await expect(
                readErpDataset(source, {
                    signal: stop.signal,
                    onProgress: ({ done }) => {
                        if (done === 5) stop.abort();
                    },
                }),
            ).rejects.toMatchObject({ name: "AbortError" });
        }
    });

    it("limits the ZIP before buffering it and keeps aborts distinct from invalid files", async () => {
        const huge = Object.defineProperty(new File([], "large.zip"), "size", {
            value: 64 * 1024 * 1024 + 1,
        });
        huge.arrayBuffer = () => {
            throw new Error("read oversized ZIP");
        };
        await expect(readErpDataset(huge)).rejects.toThrow("up to 64 MiB");
        await expect(
            readErpDataset(huge, { signal: AbortSignal.abort() }),
        ).rejects.toMatchObject({ name: "AbortError" });
    });

    it("joins out-of-order references, skips parallel UI copies, and projects only reviewed fields", async () => {
        const files = [
            ...task(8),
            ...task(),
            ...task(7, "01_test", "tasks_ui"),
            ...task(9, "02_test"),
            ...task(10, "03_test"),
        ];
        const data = await readErpDataset(files);
        expect(await readErpDataset(await zip(files))).toEqual(data);
        expect(data.published).toBe(false);
        expect(data.tasks.map((t) => t.id)).toEqual([7, 8, 9, 10]);
        const orders = exerciseRows(data.tasks, "orders");
        expect(JSON.parse(orders[0].answer)).toEqual({
            orders: 2,
            units: 7,
            first_due_days: 2,
        });
        expect(orders[0].prompt).not.toContain("Proposed units");
        const audit = exerciseRows(data.tasks, "audit");
        expect(audit[0].prompt).toContain("[[2,2,1],[0,0,0]]");
        expect(JSON.parse(audit[0].answer)).toEqual({
            stock: 2,
            buy: 2,
            build: 1,
            unfilled: 2,
        });
        for (const records of [orders, audit]) {
            const parsed = parseUpload(JSON.stringify(records), "review.json");
            const review = cleanUpload(
                parsed,
                suggest(parsed.columns),
                new Set(),
            )!;
            expect(review.groups).toBe(3);
            const sent = await projectRows(review.rows);
            expect(sent).toHaveLength(4);
            expect(sent[0].group).toBe(sent[1].group);
            expect(JSON.stringify(sent)).not.toMatch(/@|DO_NOT_SEND|01_test/);
        }
    });
    it("rejects partial, duplicate, unsafe and non-ERP bundles before review", async () => {
        await expect(
            readErpDataset([...task(), ...task(9).slice(0, 3)]),
        ).rejects.toThrow("Task 9 needs solution/optimal_plan.json");
        await expect(readErpDataset([...task(), ...task()])).rejects.toThrow(
            "Duplicate task",
        );
        await expect(
            readErpDataset([...task(), ...task(7, "02_test")]),
        ).rejects.toThrow("Duplicate ERP-Bench");
        await expect(
            readErpDataset(task(7, "01_test", "../bad")),
        ).rejects.toThrow("Invalid path");
        await expect(readErpDataset([])).rejects.toThrow("No ERP-Bench");
        await expect(
            readErpDataset(new File(["invalid"], "tasks.zip")),
        ).rejects.toThrow("Cannot read");
    });
    it("checks quantities, names and dates against the instruction, including in ZIP files", async () => {
        for (const [key, value] of [
            ["ref", "other"],
            ["deadline", 3],
            ["demand", 1],
            ["purchase_units", -1],
            ["fulfilled_demand", 2],
        ] as const) {
            const files = task();
            const raw = JSON.parse(await files[3].text());
            raw.allocations[0][key] = value;
            files[3] = Object.defineProperty(
                new File([JSON.stringify(raw)], "plan.json"),
                "webkitRelativePath",
                { value: files[3].webkitRelativePath },
            );
            await expect(readErpDataset(await zip(files))).rejects.toThrow(
                "Task 7 has inconsistent",
            );
        }
    });
    it("never trusts a dataset name or a matching row count to grant synthetic status", async () => {
        const { tasks } = await readErpDataset(task());
        expect(
            (
                await identifyTasks(
                    Array.from({ length: 300 }, (_, i) => ({
                        ...tasks[0],
                        id: 2000 + i,
                    })),
                )
            ).published,
        ).toBe(false);
    });
});

it("reads every batch of a dropped directory and never opens executable files", async () => {
    const items = task().map((file) => ({
        name: file.name.split("/").at(-1),
        isFile: true,
        file: (done: (file: File) => void) => {
            if (file.name.endsWith(".sh")) throw new Error("Opened a script");
            done(file);
        },
    }));
    function directory(name: string, entries: unknown[]) {
        return {
            name,
            isDirectory: true,
            createReader() {
                const pages = [entries.slice(0, 1), entries.slice(1), []];
                return {
                    readEntries: (done: (batch: unknown[]) => void) =>
                        done(pages.shift() ?? []),
                };
            },
        };
    }
    const folder = directory("7_easy_01_test", [
        items[0],
        items[1],
        directory("environment", [items[2]]),
        directory("solution", items.slice(3)),
    ]);
    expect(
        await readErpDataset(folder as unknown as FileSystemDirectoryEntry),
    ).toEqual(await readErpDataset(task()));
});

it("rejects oversized compressed data and ignores unrelated large scripts", async () => {
    const files = task();
    for (const i of [4, 2]) {
        files[i] = Object.defineProperty(
            new File(["x".repeat(170 * 1024)], "long"),
            "webkitRelativePath",
            { value: files[i].webkitRelativePath },
        );
        const archive = await zip(files);
        if (i === 4)
            expect((await readErpDataset(archive)).tasks).toHaveLength(1);
        else await expect(readErpDataset(archive)).rejects.toThrow("160 KiB");
    }
});

it("reviews larger validated task projections without lifting the raw-file cap", async () => {
    const { tasks } = await readErpDataset(task());
    const rows = Array.from({ length: 400 }, (_, id) => ({
        ...tasks[0],
        id,
        pattern: "pattern_" + (id % 10),
        instruction: "A".repeat(2700) + brief,
    }));
    const view = projectExercises(rows, "audit");
    const raw = JSON.stringify(view.inputs.map((item) => item.data));
    expect(() => parseUpload(raw, "table.json")).toThrow("1 MiB");
    const review = cleanUpload(view, suggest(view.columns), new Set())!;
    expect(review.rows).toHaveLength(400);
    expect(
        new TextEncoder().encode(JSON.stringify(await projectRows(review.rows)))
            .length,
    ).toBeLessThan(2 * 1024 * 1024);
});
