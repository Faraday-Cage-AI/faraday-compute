import { it, expect } from "vitest";
import { startLabels } from "./upload-labels.ts";
import { parseUpload } from "./upload.ts";
import { promptsFromFile } from "../reviews/prompt-comparisons.ts";

const questions = [
    "ticket_id,request",
    "id-1,When will this ship?",
    "id-2,private@example.org",
    "id-3,Can I pick up?",
    "id-1,How much?",
].join("\n");

const labels = () => startLabels(parseUpload(questions, "requests.csv"))!;

it("matches by exact ID across reordered exports, omitted rows and repeat customers", () => {
    const source = labels();
    expect(source.omitted).toEqual([3]);
    const joined = source.lookup!.match(
        [
            "Ticket_ID,context,answer,private_note",
            "id-3,Pickup on Friday.,forbidden,secret",
            "id-2,No share,not needed,unused",
            "id-1,Ships Tuesday for $6.,never,send",
        ].join("\n"),
        "records.csv",
    );
    expect(joined).toEqual({
        unused: 1,
        rows: [
            {
                row: 2,
                matchedRow: 4,
                prompt: "When will this ship? Ships Tuesday for $6.",
            },
            {
                row: 4,
                matchedRow: 2,
                prompt: "Can I pick up? Pickup on Friday.",
            },
            {
                row: 5,
                matchedRow: 4,
                prompt: "How much? Ships Tuesday for $6.",
            },
        ],
    });
    expect(source.rows[0].prompt).toBe("When will this ship?");
    expect(JSON.stringify(joined)).not.toMatch(
        /id-|secret|unused text|forbidden|No share/,
    );
});

it.each([
    ["ticket_id,context\nid-3,Third", /request row.*2.*5/i],
    ["ticket_id,context\nid-1,First\nID-3,Third", /request row.*4/i],
    ["ticket_id,context\nid-3,Third\nid-1,First\nid-3,Third", /rows 2 and 4/i],
    ["ticket_id,context\nid-1,First\n,Third", /row 3/i],
    ["ticket_id,context\nid-1,First\nid-3,Third,extra", /row 3/i],
    ["ticket_id,context\nid-1,First\nid-3,na@example.org", /row 3/i],
    ['ticket_id,context\nid-1,First\nid-3,"two\nlines"', /row 3/i],
    ["ticket_id,context\nid-1,First\nid-3," + "a".repeat(4000), /row 3/i],
    ["ticket_id,answer\nid-3,Third\nid-1,First", /context/],
    ["order_id,context\nid-1,First\nid-3,Third", /ticket_id/],
] as const)("prevents a partial match for records %#", (text, message) => {
    const source = labels();
    const run = () => source.lookup!.match(text, "orders.csv");
    expect(run).toThrow(message);
    expect(run).not.toThrow(/id-|na@|First|Third/);
    expect(source.rows.every((r) => !r.prompt.includes("First"))).toBe(true);
});

it("preserves numeric ID spelling, leading zeros and nonconsecutive JSONL lines", () => {
    const lookup = promptsFromFile(
        '{"group":9007199254740993,"prompt":"One"}\n\n{"group":"002","prompt":"Two"}',
        "a.jsonl",
    ).lookup!;
    expect(
        lookup.match(
            "group\tcontext\n002\tAvailable\n9007199254740993\tOn hold",
            "b.tsv",
        ).rows,
    ).toEqual([
        { row: 1, matchedRow: 3, prompt: "One On hold" },
        { row: 3, matchedRow: 2, prompt: "Two Available" },
    ]);
    expect(() =>
        lookup.match(
            "group,context\n2,Available\n9007199254740992,On hold",
            "b.csv",
        ),
    ).toThrow(/request row.*1.*3/i);
    expect(JSON.stringify(lookup)).not.toMatch(/900719|002/);
});

it("checks the merged text, rejects non-text facts and never treats a boolean as an ID", () => {
    const lookup = promptsFromFile("prompt,group\nBearer,one", "a.csv").lookup!;
    expect(() =>
        lookup.match('{"group":"one","context":"example"}', "b.ndjson"),
    ).toThrow(/row 1/i);
    for (const value of [false, 3, ["item"], {}]) {
        expect(() =>
            lookup.match(
                JSON.stringify([{ group: "one", context: value }]),
                "b.json",
            ),
        ).toThrow(/row 1/i);
    }
    expect(() =>
        lookup.match('[{"group":true,"context":"ok"}]', "b.json"),
    ).toThrow(/row 1/i);
    expect(
        promptsFromFile('{"prompt":"Question","group":true}', "a.jsonl").lookup,
    ).toBeUndefined();
});

it("offers a lookup only with an unambiguous key and no existing context or replies", () => {
    for (const content of [
        "prompt,customer_id,order_id\nHello,abc,def",
        "prompt,group,context\nHello,abc,Details",
        "prompt,group\nHello,private@example.com",
        "prompt,group\nHello,",
        "prompt\nHello",
    ]) {
        expect(promptsFromFile(content, "a.csv").lookup).toBeUndefined();
    }
    expect(
        startLabels(
            parseUpload(
                "prompt,group,reply_a,reply_b\nHello,x,One,Two",
                "a.csv",
            ),
        )?.lookup,
    ).toBeUndefined();
});

it("allows identical questions on different records to be disambiguated before review", () => {
    const file = promptsFromFile(
        "prompt,case_id\nStatus?,first\nStatus?,second",
        "in.csv",
    );
    expect(
        file
            .lookup!.match(
                "case_id,context\nsecond,Done\nfirst,Still open",
                "out.csv",
            )
            .rows.map((r) => r.prompt),
    ).toEqual(["Status? Still open", "Status? Done"]);
});

it.each([
    ["csv", ","],
    ["tsv", "\t"],
    ["csv", ";"],
])(
    "keeps spreadsheet row numbers through blank records in %s with %j",
    (extension, delimiter) => {
        const sheet = (rows: string[]) =>
            rows.join("\r\n").replaceAll("|", delimiter);
        const name = "export." + extension;
        const requests = sheet([
            " ",
            "ticket_id|request",
            "",
            "id-1|When will it ship?",
            "|",
            "id-2|Is pickup available?",
        ]);
        const records = sheet([
            "ticket_id|context",
            "",
            "id-2|Saturday only.",
            "   |  ",
            "id-1|Tuesday.",
        ]);
        const source = startLabels(parseUpload(requests, name))!;
        const lookup = source.lookup!;
        expect(lookup.match(records, name).rows).toMatchObject([
            { row: 4, matchedRow: 5 },
            { row: 6, matchedRow: 3 },
        ]);
        expect(() =>
            lookup.match(records.replace("id-1", "id-2"), name),
        ).toThrow(/rows 3 and 5/);
        expect(() =>
            lookup.match(records.replace("id-2", "id-3"), name),
        ).toThrow(/request row 6/);
        expect(() => lookup.match(records.replace("id-1", ""), name)).toThrow(
            /context row 5/,
        );
    },
);

it("counts a quoted line break inside a field as one spreadsheet row", () => {
    const records =
        'ticket_id,context,note\n\nid-3,Friday,"a\nb"\n\nid-1,Tuesday,x';
    expect(
        labels()
            .lookup!.match(records, "rows.csv")
            .rows.map((r) => r.matchedRow),
    ).toEqual([5, 3, 5]);
});
