import { describe, expect, it } from "vitest";
import {
    independent,
    maskContact,
    pairCoverage,
    cleanUpload,
    parseUpload,
    practiceOrders,
    projectRows,
    suggest,
} from "./upload.ts";

function clean(text: string, name = "orders.csv") {
    const parsed = parseUpload(text, name);
    return cleanUpload(parsed, suggest(parsed.columns), new Set())!;
}

describe("reviewed imports", () => {
    it("counts usable pairs rather than trusting the column name", () => {
        const parsed = parseUpload(
            "id,question,answer,rejected\n1,A,a,b\n2,B,b,b\n3,C,c,\n4,D,d,c\n5,E,e,",
            "pairs.csv",
        );
        const mapping = suggest(parsed.columns);
        const noExclusions = new Set<number>();
        expect(pairCoverage(parsed, mapping, noExclusions)).toMatchObject({
            examples: 5,
            pairs: 2,
            preferAnswers: true,
        });
        parsed.inputs[1].data!.rejected = "c";
        expect(pairCoverage(parsed, mapping, noExclusions)).toMatchObject({
            pairs: 3,
            preferAnswers: false,
        });
        expect(pairCoverage(parsed, mapping, new Set([2]))?.preferAnswers).toBe(
            true,
        );
    });
    it("pairs corrections without leaking ambiguous, identical or sensitive responses", async () => {
        const rows = clean(
            [
                "id,prompt,chosen,rejected,notes",
                "1,a,yes,no,private",
                "2,b,ok,OK,private",
                "3,c,ok,key@example.com,private",
                "4,d,ok,no,private",
                "4,d,ok,other,private",
                "5,e,ok,,private",
            ].join("\n"),
        );
        const safe = await projectRows(rows.rows);
        expect(safe).toHaveLength(1);
        expect(safe[0]).toMatchObject({
            prompt: "a",
            answer: "yes",
            rejected: "no",
        });
        expect(JSON.stringify(safe)).not.toMatch(/private|example.com/);
        expect(rows.skipped).toHaveLength(5);
    });
    it("preserves numeric JSON identifiers and labels without rounding", () => {
        const example =
            '{"id":9007199254740993,"input":"A","target":99999999999999999}';
        for (const data of [
            clean(example, "x.jsonl"),
            clean("[" + example + "]", "x.json"),
        ]) {
            expect(data.rows[0].group).toBe("9007199254740993");
            expect(data.rows[0].answer).toBe("99999999999999999");
        }
    });
    it("folds Unicode duplicate prompts before sending them to the API", () => {
        const data = clean("id,question,answer\n1,Straße,yes\n1,STRASSE,no");
        expect(data.rows).toHaveLength(0);
        expect(data.skipped).toHaveLength(2);
    });
    it("only treats two-column examples as independent when explicitly selected", () => {
        const input = parseUpload(
            "question,answer\na,one\nb,two\nc,three\na,one",
            "test.csv",
        );
        const mapping = suggest(input.columns);
        expect(cleanUpload(input, mapping, new Set())).toBeNull();
        const ready = cleanUpload(
            input,
            { ...mapping, group: independent },
            new Set([2]),
        );
        expect(ready?.groups).toBe(2);
        expect(ready?.rows.map((r) => r.prompt)).toEqual(["b", "c"]);
    });
    it("accounts for every practice row and omits private columns", async () => {
        const ready = clean(practiceOrders());
        expect(ready.rows.length).toBe(60);
        expect(ready.groups).toBe(60);
        expect(ready.skipped.map(({ reason }) => reason)).toEqual([
            "Duplicate question",
            "Missing value",
            "Possible contact or secret",
            "Conflicting answer or group",
            "Conflicting answer or group",
        ]);
        const body = await projectRows(ready.rows);
        expect(JSON.stringify(body)).not.toContain("buyer@");
        expect(body[0]).toEqual({
            row: 2,
            prompt: "Order 1 has an active hold. Reply hold or release.",
            answer: "hold",
            group: expect.stringMatching(/^[a-f0-9]{64}$/),
        });
    });
    it("preserves quotes, tabs, mixed newlines and grouped examples", async () => {
        const result = clean(
            '\uFEFFCase_ID,Request,Resolution\r\nfoo,"Ship, ""now""?", wait \r\nfoo,"Check\r\nbalance",yes\r\nbar,short\r\n',
        );
        expect(result.rows.map((r) => r.prompt)).toEqual([
            'Ship, "now"?',
            "Check\nbalance",
        ]);
        expect(result.skipped[0].reason).toBe("Malformed record");
        const [a, b] = await projectRows(result.rows);
        expect(a.group).toBe(b.group);
        expect(a.group).not.toBe("foo");
        expect(
            clean("id\tinput\toutput\nfoo\tgo\tno\nbar\tstop\t", "test.tsv")
                .skipped[0].reason,
        ).toBe("Missing value");
    });
    it("quarantines broken lines, sensitive output and conflicting answers", () => {
        const rows = clean(
            [
                '{"id":1,"input":"A","label":0}',
                "broken",
                '{"id":2,"input":"B","label":"password=example"}',
                '{"id":3,"input":"b","label":null}',
            ].join("\n"),
            "test.jsonl",
        );
        expect(rows.rows).toHaveLength(1);
        expect(rows.rows[0].answer).toBe("0");
        expect(rows.skipped.map((r) => r.row)).toEqual([2, 3, 4]);
        expect(
            clean(
                JSON.stringify([
                    { id: 1, input: "Can I?", target: "yes" },
                    { id: 1, input: " CAN   I?", target: "no" },
                ]),
                "data.json",
            ).rows,
        ).toHaveLength(0);
    });
    it("requires a clear mapping, bounded UTF-8 files and unambiguous headers", () => {
        const text = "ID,Question,Unsure\n3,A,yes";
        const p = parseUpload(text, "text.csv");
        expect(cleanUpload(p, suggest(p.columns), new Set())).toBeNull();
        expect(
            cleanUpload(
                p,
                { prompt: "Question", answer: "Question", group: "ID" },
                new Set(),
            ),
        ).toBeNull();
        for (const bad of [
            "ID,Question, Question \n1,A,b",
            "x".repeat(1048577),
            text + "\n3,A,yes".repeat(1000),
            "\uFFFD",
        ])
            expect(() => parseUpload(bad, "data.csv")).toThrow();
    });
});

describe("structured and repaired inputs", () => {
    it("finds extra input columns that copy every retained answer", () => {
        const parsed = parseUpload(
            "id,question,answer,Decision,region\n1,One,yes,YES,west\n2,Two,no,no,west\n3,Three,yes,yes,east\n4,Four,yes,no,south",
            "orders.csv",
        );
        const mapping = suggest(parsed.columns);
        const options = { extras: ["region", "Decision"] };
        expect(
            cleanUpload(parsed, mapping, new Set(), options)?.copies,
        ).toEqual([]);
        expect(
            cleanUpload(parsed, mapping, new Set([5]), options)?.copies,
        ).toEqual(["Decision"]);
        expect(
            cleanUpload(parsed, mapping, new Set([5]), { extras: ["region"] })
                ?.copies,
        ).toEqual([]);
    });
    it("includes only selected fields and screens values before JSON escaping", async () => {
        const parsed = parseUpload(
            [
                "id,question,sku,approved answer,notes,api_key",
                "1,Confirm,001,yes,private,shh",
                "2,Confirm,002,no,private,shh",
                "3,Confirm,,yes,private,shh",
                "4,Check,password=dummy,yes,private,shh",
                "5,Review,\u000bA\u0000B,yes,private,shh",
            ].join("\n"),
            "parts.csv",
        );
        const mapping = suggest(parsed.columns);
        for (const bad of [
            "id",
            "question",
            "approved answer",
            "api_key",
            "not a column",
        ])
            expect(
                cleanUpload(parsed, mapping, new Set(), { extras: [bad] }),
            ).toBeNull();
        const review = cleanUpload(parsed, mapping, new Set(), {
            extras: ["sku"],
        })!;
        const safe = await projectRows(review.rows);
        expect(safe.map((v) => JSON.parse(v.prompt))).toEqual([
            { question: "Confirm", sku: "001" },
            { question: "Confirm", sku: "002" },
        ]);
        expect(review.skipped.map((r) => r.reason)).toEqual([
            "Missing value",
            "Possible contact or secret",
            "Unsupported character",
        ]);
        expect(JSON.stringify(safe)).not.toMatch(
            /private|shh|notes|password|api_key/,
        );
    });
    it("preserves nearby quantities and refuses credential columns for any role", () => {
        expect(maskContact("Call +1 (555) 555-1234 8 units")).toBe(
            "Call [phone] 8 units",
        );
        expect(maskContact("Call +442079460000 20.50")).toBe(
            "Call [phone] 20.50",
        );
        const parsed = parseUpload(
            "id,prompt,answer,api_key\n1,x,y,opaque",
            "data.csv",
        );
        for (const role of ["prompt", "answer", "group", "rejected"]) {
            expect(
                cleanUpload(
                    parsed,
                    { ...suggest(parsed.columns), [role]: "api_key" },
                    new Set(),
                ),
            ).toBeNull();
        }
    });
    it("only masks input contacts, rechecks collisions and keeps credentials out", () => {
        const parsed = parseUpload(
            [
                "id,question,answer",
                "1,Ask one@example.invalid about shipping,yes",
                "2,Ask two@example.invalid about shipping,no",
                "3,Notify <abc@example.invalid>,wait",
                "4,Phone +1 (555) 555-1234 for pickup,go",
                "5,Call back,reply@example.invalid",
                "6,password=someone@example.invalid,unsafe",
                "7,Other prompt,wait",
            ].join("\n"),
            "data.csv",
        );
        const mapping = suggest(parsed.columns);
        expect(cleanUpload(parsed, mapping, new Set())?.rows).toHaveLength(1);
        const result = cleanUpload(parsed, mapping, new Set(), { mask: true })!;
        expect(result.rows.map((r) => r.prompt)).toEqual([
            "Notify <[email]>",
            "Phone [phone] for pickup",
            "Other prompt",
        ]);
        expect(result.masked).toBe(2);
        expect(result.skipped.map((r) => r.reason)).toEqual([
            "Conflicting answer or group",
            "Conflicting answer or group",
            "Possible contact or secret",
            "Possible contact or secret",
        ]);
        expect(JSON.stringify(result)).not.toMatch(/@|555|password/);
    });
});
