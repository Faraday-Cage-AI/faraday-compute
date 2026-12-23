import { it, expect } from "vitest";
import {
    startLabels,
    projectLabels,
    mapRequests,
    mapReplyPairs,
    replyColumns,
} from "./upload-labels.ts";
import { parseUpload, independent } from "./upload.ts";

const parse = (rows: string[]) =>
    startLabels(parseUpload(rows.join("\n"), "replies.csv"));

it("does not infer ranks on unfamiliar, mapped or mixed exports", () => {
    for (const row of [
        "question,group,answer,rejected",
        "question,group,chosen,rejected",
        "prompt,group,reply_a,reply_c",
        "prompt,group,reply_a,reply_b,context",
        "prompt,group,answer_a,response_b",
        "prompt,customer_name",
        "question,group,rating",
    ])
        expect(parse([row, row])).toBeNull();
});
it("checks unranked inputs locally and projects only strict choices as preference pairs", () => {
    const labels = parse([
        "prompt,group,reply_a,reply_b",
        "One,g1,approved,other",
        "Two,g2,other,approved",
        "Three,g3,ok,okay",
        "Four,g4,wrong,also wrong",
        "Five,g5,one,two",
        "Secret,g6,contact@example.org,skip",
        "Six,g7,same,Same",
        "One,g1,approved,other",
        "Seven,g8,missing,",
    ])!;
    expect(labels.rows).toHaveLength(5);
    expect(labels.omitted).toEqual([7, 8, 9, 10]);
    expect(JSON.stringify(labels)).not.toContain("contact@example.org");
    const [a, b] = labels.rows;
    const decisions = [
        "a",
        "b",
        "tie",
        "skip",
        { written: "  My reply  " },
    ] as const;
    const pairs = projectLabels(labels.rows, [...decisions], true);
    expect(pairs.review.rows).toEqual([
        {
            row: 2,
            prompt: "One",
            group: "g1",
            answer: a.replies![0],
            rejected: a.replies![1],
        },
        {
            row: 3,
            prompt: "Two",
            group: "g2",
            answer: b.replies![1],
            rejected: b.replies![0],
        },
    ]);
    const chosen = projectLabels(labels.rows, [...decisions], false);
    expect(chosen.review.rows.map((r) => r.row)).toEqual([2, 3, 6]);
    expect(chosen.review.rows[2].answer).toBe("My reply");
    expect(JSON.stringify(chosen.parsed)).not.toMatch(
        /rejected|reply_a|reply_b|Three|Four/,
    );
});
it("rechecks written answers and preserves the group boundary on prompt-only exports", () => {
    const source = parse([
        "thread_id,user_message",
        "1,Hello",
        "1,Hello again",
        "2,What time?",
        "3,Unrelated",
        "4,private@example.org",
        ",Missing group",
    ])!;
    expect(source.paired).toBe(false);
    expect(source.omitted).toEqual([6, 7]);
    const { review } = projectLabels(
        source.rows,
        [
            { written: "Hi" },
            { written: "Hello" },
            { written: "later" },
            { written: "try@example.org" },
        ],
        false,
    );
    expect(review.groups).toBe(2);
    expect(review.rows.map((r) => r.row)).toEqual([2, 3, 4]);
    expect(review.skipped).toEqual([
        { row: 5, reason: "Possible contact or secret" },
    ]);
    expect(
        projectLabels(source.rows, [{ written: "Hi" }], true).parsed.inputs,
    ).toEqual([]);
});

it.each(["records.json", "records.jsonl"])(
    "preserves a mixed %s export in source order",
    (name) => {
        const mixed = [
            { prompt: "One", group: "g1" },
            { prompt: "Two", group: "g2", reply_a: "OK", reply_b: "Better" },
            { prompt: "Three", group: "g3" },
            { prompt: "Four", group: "g4", reply_a: "", reply_b: "missing" },
            { prompt: "private@example.org", group: "g5" },
        ];
        const source = parseUpload(
            name.endsWith(".json")
                ? JSON.stringify(mixed)
                : mixed.map((o) => JSON.stringify(o)).join("\n"),
            name,
        );
        const labels = startLabels(source)!;
        expect(labels.omitted).toEqual([4, 5]);
        expect(labels.rows.map((row) => [row.row, !!row.replies])).toEqual([
            [1, false],
            [2, true],
            [3, false],
        ]);
        const mapped = mapReplyPairs(source, {
            prompt: "prompt",
            group: "group",
            first: "reply_a",
            second: "reply_b",
            context: "",
        });
        if (typeof mapped === "string") throw Error(mapped);
        expect(mapped.rows.map((r) => [r.row, !!r.replies])).toEqual([
            [1, false],
            [2, true],
            [3, false],
        ]);
        expect(mapped.omitted).toEqual([4, 5]);
        const choices = [
            { written: "First" },
            "a",
            { written: "Third" },
        ] as const;
        expect(
            projectLabels(labels.rows, [...choices], true).review.rows.map(
                (r) => r.row,
            ),
        ).toEqual([2]);
        expect(
            projectLabels(labels.rows, [...choices], false).review.rows.map(
                (r) => r.row,
            ),
        ).toEqual([1, 2, 3]);
        const partial = [
            ...mixed,
            { prompt: "More", group: "g6", reply_a: "One" },
        ];
        expect(
            startLabels(parseUpload(JSON.stringify(partial), "rows.json")),
        ).toBeNull();
    },
);

it("keeps row facts separate until chosen and pairs them by source record after exclusions", () => {
    const source = parse([
        "group,question,Context",
        "first,Status?,Ready tomorrow.",
        "bad,private@example.org,Other order.",
        "second,Status?,Pickup only.",
    ])!;
    expect(source.omitted).toEqual([3]);
    expect(source.rows.map((r) => r.prompt)).toEqual(["Status?", "Status?"]);
    expect(source.context).toEqual({
        rows: [
            { row: 2, prompt: "Status? Ready tomorrow.", group: "first" },
            { row: 4, prompt: "Status? Pickup only.", group: "second" },
        ],
    });
    expect(JSON.stringify(source)).not.toMatch(/Other order|private@/);
    expect(parse(["prompt,group,other", "Tell me,id,Only"])).toBeNull();
});

it.each([
    "",
    "N/A",
    "name@example.org",
    "secret=hidden",
    '"line\nbreak"',
    "x".repeat(4000),
])(
    "withholds all row facts if one usable request has invalid context",
    (invalid) => {
        const source = parse([
            "prompt,group,context",
            "First,a,Do not include",
            "Second,b," + invalid,
        ])!;
        expect(source.rows.map((r) => r.prompt)).toEqual(["First", "Second"]);
        expect(source.context).toEqual({ blocked: 3 });
        expect(JSON.stringify(source)).not.toMatch(
            /Do not include|hidden|example.org/,
        );
    },
);
it("checks the assembled text for private details spanning two columns", () => {
    const source = parse(["prompt,group,context", "Bearer,first,only-part"]);
    expect(source?.context).toEqual({ blocked: 2 });
});

it("keeps missing and non-text fields out of JSON requests", () => {
    for (const context of [undefined, { a: "one" }, ["two"], false, 3]) {
        const file = JSON.stringify([
            { prompt: "What is the status?", group: "first", context },
            { prompt: "Two", group: "second", context: "safe" },
        ]);
        expect(startLabels(parseUpload(file, "facts.json"))?.context).toEqual({
            blocked: 1,
        });
    }
});

it.each([
    ["orders.csv", ","],
    ["orders.csv", ";"],
    ["orders.tsv", "\t"],
])(
    "keeps grouped requests but withholds facts when the last context cell is absent in %s",
    (name, separator) => {
        const text = [
            "prompt|group|context",
            "One|first|First record",
            "Two|second",
        ]
            .join("\n")
            .replaceAll("|", separator);
        const source = startLabels(parseUpload(text, name))!;
        expect(source.context).toEqual({ blocked: 3 });
        expect(source.rows.map((r) => r.prompt)).toEqual(["One", "Two"]);
        expect(JSON.stringify(source)).not.toContain("First record");
    },
);
it("never pads an answer, group or unknown column", () => {
    for (const header of [
        "prompt\tanswer\tcontext",
        "prompt\tcontext\tgroup",
        "group\tprompt\trecord",
        "group\tprompt\tanswer\tcontext",
    ]) {
        const values = header.split("\t").slice(0, -1).join("\t");
        expect(
            parseUpload(header + "\n" + values, "upload.tsv").inputs[0].data,
        ).toBeNull();
    }
});

it.each([".json", ".jsonl"])(
    "distinguishes a numeric fact from text in %s without rounding the group",
    (ext) => {
        const read = (value: string) => {
            const record =
                '{"prompt":"How many?","group":9007199254740993,"Context":' +
                value +
                "}";
            return startLabels(
                parseUpload(
                    ext === ".json" ? "[" + record + "]" : record,
                    "draft" + ext,
                ),
            );
        };
        expect(read("3")?.context).toEqual({ blocked: 1 });
        expect(read('"3"')?.context).toEqual({
            rows: [
                { row: 1, prompt: "How many? 3", group: "9007199254740993" },
            ],
        });
    },
);

it("maps only the chosen fields and joins by the selected case ID", () => {
    const file = parseUpload(
        "Case ref,Inbound,Notes,id\n" +
            "0002,First question,private@example.org,other\n" +
            "0003,Second question,internal only,different\n" +
            "0002,Follow up,not shared,another",
        "export.csv",
        "guided",
    );
    expect(startLabels(file)).toBeNull();
    const queue = mapRequests(file, "Inbound", "Case ref")!;
    expect(queue.rows.map((r) => r.group)).toEqual(["0002", "0003", "0002"]);
    expect(JSON.stringify(queue)).not.toMatch(
        /example\.org|internal only|not shared|another/,
    );
    const join = queue.lookup!;
    expect(join.column).toBe("Case ref");
    expect(
        join
            .match("Case ref,context\n0003,Open\n0002,Closed", "record.csv")
            .rows.map((r) => r.prompt),
    ).toEqual([
        "First question Closed",
        "Second question Open",
        "Follow up Closed",
    ]);
    expect(() =>
        join.match("Case ref,context\n0003,Open\n2,Closed", "record.csv"),
    ).toThrow(/rows 2, 4/);
});

it("offers prompt-only files in guided upload and requires a grouping choice", () => {
    const text = 'prompt\n"One, two?"\n\nThree?\nFour?\nFive?';
    expect(() => parseUpload(text, "input.csv")).toThrow();
    const file = parseUpload(text, "input.csv", "guided");
    expect(mapRequests(file, "prompt", "")).toBeNull();
    const queue = mapRequests(file, "prompt", independent)!;
    expect(queue.lookup).toBeUndefined();
    expect(queue.rows.map((r) => r.row)).toEqual([2, 4, 5, 6]);
    const result = projectLabels(
        queue.rows,
        queue.rows.map((_, i) => ({ written: "Yes " + i })),
        false,
    );
    expect(result.review.groups).toBe(4);
    expect(result.review.rows[0]).toMatchObject({
        prompt: "One, two?",
        group: "one, two?",
    });
    expect(result.parsed.columns).not.toContain("group");
});

it("keeps independent duplicates together and supports long prompts and explicit preferences", () => {
    const question = "a".repeat(4000);
    const file = parseUpload(
        JSON.stringify([
            { content: question },
            { content: "ok" },
            { content: "OK" },
        ]),
        "input.json",
        "guided",
    );
    const queue = mapRequests(file, "content", independent)!;
    const rows = queue.rows.map((r) => ({
        ...r,
        replies: ["better", "worse"] as [string, string],
    }));
    const { review } = projectLabels(rows, ["a", "a", "a"], true);
    expect(review.groups).toBe(2);
    expect(review.rows[0]).toMatchObject({
        answer: "better",
        rejected: "worse",
        prompt: question,
    });
    expect(review.skipped).toHaveLength(1);
});

it("keeps a custom facts column all-or-nothing and never converts a numeric fact", () => {
    const file = parseUpload(
        '[{"ref":"007","body":"First","facts":"Open"},{"ref":"009","body":"Second","facts":199}]',
        "data.json",
        "guided",
    );
    const queue = mapRequests(file, "body", "ref", "facts")!;
    expect(queue.context).toEqual({ blocked: 2 });
    expect(queue.rows.map((r) => r.prompt)).toEqual(["First", "Second"]);
    expect(queue.lookup).toBeUndefined();
    const clean = parseUpload(
        "ref,body,facts\n1,Delivery?,By noon\n2,Return?,Not eligible",
        "custom.csv",
        "guided",
    );
    expect(mapRequests(clean, "body", "ref", "facts")!.context).toMatchObject({
        rows: [
            { prompt: "Delivery? By noon" },
            { prompt: "Return? Not eligible" },
        ],
    });
});

it("skips unsafe requests without exposing them and refuses unsafe field choices", () => {
    const file = parseUpload(
        '{"case":"a","body":17,"api_key":"hidden","answer":"yes","id":"001"}\n' +
            '{"case":"b","body":"private@example.org"}\n' +
            '{"case":"c","body":"Normal question"}\n' +
            '{"case":null,"body":"Missing ID"}\n' +
            '{"case":"d","body":"null"}',
        "input.jsonl",
        "guided",
    );
    const safe = mapRequests(file, "body", "case")!;
    expect(safe.omitted).toEqual([1, 2, 4, 5]);
    expect(safe.rows).toEqual([
        { prompt: "Normal question", row: 3, group: "c" },
    ]);
    for (const [p, g, c] of [
        ["api_key", "case"],
        ["body", "api_key"],
        ["body", "answer"],
        ["answer", "case"],
        ["id", "case"],
        ["body", "body"],
        ["body", "case", "case"],
        ["body", "case", "answer"],
        ["body", "case", "api_key"],
        ["body", "case", "id"],
        ["body", "missing"],
    ])
        expect(mapRequests(file, p, g, c)).toBeNull();
});

it("allows one text field across formats only in the guided importer", () => {
    for (const [name, raw] of [
        ["request.tsv", "message\nHello"],
        ["request.jsonl", '{"message":"Hello"}'],
        ["request.json", '[{"message":"Hello"}]'],
    ]) {
        expect(() => parseUpload(raw, name)).toThrow();
        const mapped = mapRequests(
            parseUpload(raw, name, "guided"),
            "message",
            independent,
        );
        expect(mapped?.rows).toMatchObject([{ prompt: "Hello" }]);
    }
    expect(() =>
        parseUpload("message\t\nHello", "missing-header.tsv", "guided"),
    ).toThrow();
    expect(() =>
        parseUpload("prompt;answer\nWhat?\nWhen?", "bad.csv", "guided"),
    ).toThrow();
    expect(() =>
        parseUpload('prompt\n"unclosed', "bad.csv", "guided"),
    ).toThrow();
    expect(() =>
        parseUpload(
            "prompt,answer,target\nWhat?,,x\nWhen?,b,",
            "bad.csv",
            "guided",
        ),
    ).toThrow(/Mixed answer columns/);
});

it("recognizes a quoted request header without mistaking punctuation for a separator", () => {
    for (const [raw, column] of [
        ['"Customer question, verbatim"', "Customer question, verbatim"],
        ['"Ask ""as is""; Q | A"', 'Ask "as is"; Q | A'],
    ]) {
        const csv = raw + '\r\nFirst?\r\n"Second, please?"\r\nThird?';
        const file = parseUpload(csv, "questions.csv", "guided");
        expect(file.columns).toEqual([column]);
        expect(
            mapRequests(file, column, independent)?.rows.map((r) => r.prompt),
        ).toEqual(["First?", "Second, please?", "Third?"]);
        expect(() => parseUpload(csv, "questions.csv")).toThrow();
    }
    for (const header of [
        '"Customer question",',
        "message;",
        "prompt|",
        "prompt\t",
    ]) {
        expect(() =>
            parseUpload(
                header + "\nFirst?\nSecond?\nThird?",
                "bad.csv",
                "guided",
            ),
        ).toThrow();
    }
});

const pairFields = {
    prompt: "Request",
    group: "Case",
    first: "Left",
    second: "Right",
    context: "Facts",
};

it("suggests a single named pair, with no assumption about the winner", () => {
    expect(
        replyColumns(["Context", "Response A", "Response-b", "Order"]),
    ).toEqual({ first: "Response A", second: "Response-b" });
    for (const columns of [
        ["reply_a", "candidate_b"],
        ["reply_a", "reply b", "Reply.A"],
        ["answer a", "answer b", "reply a", "reply b"],
        ["approved", "rejected"],
    ]) {
        expect(replyColumns(columns)).toEqual({ first: "", second: "" });
    }
});

it("treats swapped pairs as duplicates and preserves row numbers, case boundaries and the combined input", () => {
    const source = parseUpload(
        [
            "Request,Case,Facts,Left,Right,Notes",
            "When?,a,Tuesday,Yes,No,never",
            "",
            "When?,a,Tuesday,No,Yes,never",
            "When?,a,Thursday,Later,Now,never",
            "Where?,b,London,Paris,Here,never",
            "Where?,c,London,Paris,Here,never",
            "Next?,d,Today,Late,LATE,never",
            "Another?,e,Today,name@example.org,Private,never",
            "More?,f,Today,,Incomplete,never",
        ].join("\n"),
        "case.csv",
    );
    const result = mapReplyPairs(source, pairFields);
    if (typeof result === "string") throw Error(result);
    expect(result.omitted).toEqual([4, 6, 7, 8, 9, 10]);
    expect(result.rows.map((r) => [r.row, r.prompt, r.group])).toEqual([
        [2, "When? Tuesday", "a"],
        [5, "When? Thursday", "a"],
    ]);
    expect(result.rows[0].replies?.slice().sort()).toEqual(["No", "Yes"]);
    expect(JSON.stringify(result)).not.toMatch(
        /never|name@|Incomplete|London|Private/,
    );
});

it("requires distinct safe columns and withholds the whole context preview on bad facts or answer copies", () => {
    const columns = [
        "Request",
        "Case",
        "Facts",
        "Left",
        "Right",
        "Authorization",
        "Order ID",
        "answer_a",
    ];
    const row = {
        Request: "When?",
        Case: "group",
        Facts: "Next week",
        Left: "Friday",
        Right: "Saturday",
        Authorization: "should not appear",
        "Order ID": "ID",
        answer_a: "Sunday",
    };
    const run = (overrides = {}, extra = {}) =>
        mapReplyPairs(
            { columns, inputs: [{ row: 3, data: { ...row, ...extra } }] },
            { ...pairFields, ...overrides },
        );
    for (const patch of [
        { first: "" },
        { first: "Unknown" },
        { first: "Right" },
        { first: "Case" },
        { second: "Authorization" },
        { second: "Order ID" },
        { context: "answer_a" },
        { context: "Left" },
        { group: "Facts" },
        { prompt: "Authorization" },
    ]) {
        expect(typeof run(patch)).toBe("string");
    }
    for (const facts of [
        "",
        "A\nB",
        "private@example.org",
        "  FRIDAY  ",
        "Saturday",
        "a".repeat(4000),
    ]) {
        expect(run({}, { Facts: facts })).toMatch(/row 3/);
    }
    expect(run({}, { Right: false })).toMatchObject({ rows: [], omitted: [3] });
    expect(run({ group: independent })).toMatchObject({
        rows: [{ group: null, prompt: "When? Next week" }],
    });
    expect(run({ context: "" })).toMatchObject({
        rows: [{ group: "group", prompt: "When?" }],
    });
});

it("does not silently turn spreadsheet numbers or JSON objects into text replies", () => {
    const source = parseUpload(
        JSON.stringify(
            [42, { answer: "yes" }, true, null, "42"].map((Left, i) => ({
                Request: "Request " + i,
                Case: i,
                Facts: "Today",
                Left,
                Right: "Tomorrow",
            })),
        ),
        "examples.json",
    );
    const pairs = mapReplyPairs(source, pairFields);
    if (typeof pairs === "string") throw Error(pairs);
    expect(pairs.rows).toHaveLength(1);
    expect(pairs.rows[0].replies).toContain("42");
    expect(pairs.omitted).toHaveLength(4);
});

it("keeps facts on requests with no draft keys and excludes present but unusable replies", () => {
    const raw = [
        { Request: "One", Case: "a", Facts: "On route" },
        {
            Request: "Two",
            Case: "b",
            Facts: "Still open",
            Left: "Maybe",
            Right: "Wait",
        },
        { Request: "Three", Case: "c", Facts: "Today", Left: "Only one" },
        {
            Request: "Four",
            Case: "d",
            Facts: "Check it",
            Left: null,
            Right: null,
        },
        { Request: "Five", Case: "e", Facts: "Later", Left: "", Right: "" },
        {
            Request: "Six",
            Case: "f",
            Facts: "Never",
            Left: "private@example.org",
            Right: "Never share",
        },
    ];
    const source = parseUpload(JSON.stringify(raw), "drafts.json");
    const queue = mapReplyPairs(source, pairFields);
    if (typeof queue === "string") throw Error(queue);
    expect(
        queue.rows.map(({ row, prompt, replies }) => [row, prompt, !!replies]),
    ).toEqual([
        [1, "One On route", false],
        [2, "Two Still open", true],
    ]);
    expect(queue.omitted).toEqual([3, 4, 5, 6]);
    expect(
        projectLabels(
            queue.rows,
            [{ written: "I'll check." }, "b"],
            true,
        ).parsed.inputs.map((r) => r.row),
    ).toEqual([2]);
});
