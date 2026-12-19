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
    reservedInput,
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

describe("automatic choices for conversations and transcripts", () => {
    function user(content: string) {
        return { role: "user", content };
    }
    function reply(content: string) {
        return { role: "assistant", content };
    }
    it("groups chat histories and keeps the final answer out of the input", async () => {
        const parsed = parseUpload(
            JSON.stringify([
                {
                    id: 1,
                    conversation_id: "same-thread",
                    messages: [user(" Question one "), reply("First answer")],
                },
                {
                    id: 2,
                    conversation_id: "same-thread",
                    messages: [
                        { role: "system", content: "Answer briefly." },
                        user("Question one"),
                        reply("First answer"),
                        user(" Question two "),
                        reply(" Final answer "),
                    ],
                },
                {
                    id: 3,
                    conversation_id: "other-thread",
                    messages: [user("Question three"), reply("Third answer")],
                },
            ]),
            "chats.json",
        );
        expect(parsed.columns).not.toContain("messages");
        const ready = cleanUpload(parsed, suggest(parsed.columns), new Set())!;
        expect(ready.groups).toBe(2);
        const safe = await projectRows(ready.rows);
        expect(safe[0].prompt).toBe("Question one");
        expect(safe[1].prompt).toBe(
            "system: Answer briefly.\nuser: Question one\nassistant: First answer\nuser: Question two",
        );
        expect(safe[1].answer).toBe("Final answer");
        expect(safe[0].group).toBe(safe[1].group);
        expect(JSON.stringify(safe)).not.toContain("same-thread");
    });
    it("requires matching histories for preference training, including prior replies", () => {
        const history = [user("Check"), reply("Ready"), user("Next?")];
        const pair = {
            thread_id: 2,
            chosen: [...history, reply("Ship")],
            rejected: [...history, reply("Wait")],
        };
        const cleaned = clean(JSON.stringify(pair), "feedback.ndjson");
        expect(cleaned.rows[0]).toMatchObject({
            prompt: "user: Check\nassistant: Ready\nuser: Next?",
            answer: "Ship",
            rejected: "Wait",
        });
        pair.rejected[1] = reply("Hold");
        expect(() => clean(JSON.stringify(pair), "feedback.ndjson")).toThrow(
            /matching chosen and rejected/,
        );
    });
    it("refuses ambiguous chat formats, non-text content and partial histories", () => {
        for (const row of [
            { messages: [user("Question"), reply("Yes")], prompt: "Other" },
            { messages: [user("Question"), reply("Yes")], answer: "No" },
            { messages: [user("Question"), reply("Yes"), user("Next")] },
            { messages: [user("Question"), user("Yes"), reply("No")] },
            {
                messages: [
                    user("Question"),
                    { ...reply("Done"), tool_calls: [] },
                ],
            },
            {
                messages: [
                    { role: "user", content: [{ type: "image_url" }] },
                    reply("No"),
                ],
            },
            { messages: [user("Question"), { role: "tool", content: "Yes" }] },
            { chosen: [user("Question"), reply("Yes")], rejected: "No" },
        ]) {
            expect(() =>
                clean(JSON.stringify({ id: 1, ...row }), "chats.jsonl"),
            ).toThrow(/Row 1/);
        }
    });
    it("quarantines sensitive chat content before review and rechecks after masking", () => {
        const rows = [
            { id: 1, messages: [user("Bearer secret-value"), reply("ok")] },
            { id: 2, messages: [user("Q2"), reply("auth_token=private")] },
            {
                id: 3,
                messages: [user("Ask a@example.invalid"), reply("release")],
            },
            { id: 4, messages: [user("Q4"), reply("hold")] },
        ];
        const parsed = parseUpload(JSON.stringify(rows), "chat.json");
        const mapping = suggest(parsed.columns);
        expect(cleanUpload(parsed, mapping, new Set())!.rows).toHaveLength(1);
        const safe = cleanUpload(parsed, mapping, new Set(), { mask: true })!;
        expect(safe.rows.map((r) => r.prompt)).toEqual(["Ask [email]", "Q4"]);
        expect(JSON.stringify(safe)).not.toMatch(/secret-value|private|@/);
    });
    it.each([
        ["Recording ID", "Transcript"],
        ["document_id", "OCR Text"],
        ["Document ID", "Document Text"],
        ["image.id", "caption"],
        ["videoId", "Transcript"],
    ])("supports reviewed text from %s and %s", (group, prompt) => {
        const { rows } = clean(
            JSON.stringify([
                { [group]: "v1", [prompt]: "A transcript", label: false },
            ]),
            "rows.json",
        );
        expect(rows[0]).toMatchObject({
            group: "v1",
            prompt: "A transcript",
            answer: "false",
        });
    });
    it("prevents ambiguous automatic aliases and mixed answer columns from dropping targets", () => {
        expect(
            suggest(["ID", "User-Message", "User Message", "Answer"]).prompt,
        ).toBe("");
        expect(() =>
            clean("id,question,chosen,answer,rejected\n1,a,b,,x\n2,c,,d,y"),
        ).toThrow(/Mixed answer columns/);
    });
    it("protects known labels and identifiers from automatic feature selection", () => {
        for (const column of [
            "Decision",
            "rejected_response",
            "case.id",
            "Thread ID",
            "Approved Answer",
            "reference",
        ]) {
            expect(reservedInput(column)).toBe(true);
        }
        for (const column of [
            "Question",
            "Available",
            "Requested",
            "OCR text",
        ]) {
            expect(reservedInput(column)).toBe(false);
        }
    });
    it("checks duplicate keys per object and recognizes JSON escapes", () => {
        for (const duplicate of [
            String.raw`{"id":1,"prompt":"go","answer":"hold","answ\u0065r":"ship"}`,
            '{"id":1,"messages":[{"role":"user","content":"q"},{"role":"assistant","content":"ok","content":"no"}]}',
        ]) {
            expect(() => clean(duplicate, "test.jsonl")).toThrow(
                /distinct JSON keys/,
            );
            expect(() => clean("[" + duplicate + "]", "test.json")).toThrow(
                /distinct JSON keys/,
            );
        }
        const question = 'Read {"key": "text", "key": 1}. Does "." count?';
        expect(
            clean(
                JSON.stringify([
                    { id: 1, prompt: question, answer: "yes" },
                    { id: 2, prompt: "Question", answer: "no" },
                ]),
                "data.json",
            ).rows,
        ).toHaveLength(2);
    });
    it("compares nested JSON alternatives without discarding large numeric IDs or changing types", () => {
        const rows = [
            {
                id: 1,
                prompt: "A",
                chosen: '{"a":[true,{"b":4,"c":5}],"d":"ok"}',
                rejected: '{"d":"ok","a":[true,{"c":5,"b":4}]}',
            },
            {
                id: 2,
                prompt: "B",
                chosen: '{"quantity":1}',
                rejected: '{"quantity":"1"}',
            },
            {
                id: 3,
                prompt: "C",
                chosen: '{"quantity":9007199254740993}',
                rejected: '{"quantity":9007199254740992}',
            },
            { id: 4, prompt: "D", chosen: "[1,2]", rejected: "[2,1]" },
        ];
        const reviewed = clean(JSON.stringify(rows), "preferences.json");
        expect(reviewed.rows.map((r) => r.row)).toEqual([2, 3, 4]);
        expect(reviewed.skipped).toEqual([
            { row: 1, reason: "Answers are identical" },
        ]);
    });
    it("checks approved answers for conflicts even when the alternatives are incomplete", () => {
        const rows = clean(
            [
                "id,prompt,chosen,rejected",
                "1,a,ship,hold",
                "1,A,hold,",
                "2,b,ship,hold",
                "2,B,hold,hold",
                "3,c,ship,",
                "3,C,ship,hold",
                "4,d,ship,hold",
                "5,D,ship,",
            ].join("\n"),
        );
        expect(rows.rows.map((r) => r.row)).toEqual([7]);
        expect(
            rows.skipped
                .filter((r) => r.reason === "Conflicting answer or group")
                .map((r) => r.row),
        ).toEqual([2, 3, 4, 5, 8, 9]);
        expect(
            rows.skipped
                .filter((r) => r.reason === "Missing value")
                .map((r) => r.row),
        ).toEqual([6]);
    });
});
