import { describe, expect, it } from "vitest";
import { matchMedia, reviewMedia, isMedia } from "./media-manifest.ts";
import { cleanUpload, parseUpload, suggest } from "./upload.ts";

const file = (name: string) => new File([], name);
const files = ["one.txt", "two.png", "three.mp4"].map(file);
const labels =
    "file,group,answer\none.txt,t-1,red\ntwo.png,t-2,blue\nthree.mp4,t-3,green";
function labeled() {
    const { rows } = matchMedia(files, labels);
    for (const [i, row] of rows.entries()) row.prompt = "Question " + i;
    return rows;
}

describe("local media labels", () => {
    it("matches supported files, preserves quoted answers and reports unselected CSV rows", () => {
        for (const ext of [
            "pdf",
            "txt",
            "PNG",
            "jpg",
            "jpeg",
            "webp",
            "wav",
            "mp3",
            "m4a",
            "MP4",
            "webm",
            "ogg",
            "aiff",
        ])
            expect(isMedia(file("x." + ext))).toBe(true);
        const { rows, unused, paired } = matchMedia(
            files,
            '\uFEFFAnswer,Group,File\n"yes, please",001,two.png\nno,002,other.txt\n,003,two.png',
        );
        expect(paired).toBe(false);
        expect(rows[1]).toMatchObject({ group: "001", answer: "yes, please" });
        expect(rows[0]).toMatchObject({ group: "", answer: "", prompt: "" });
        expect(unused).toEqual([3, 4]);
    });

    it("refuses duplicate identities, unknown columns, malformed records and unsupported inputs", () => {
        expect(() => matchMedia([file("é.txt"), file("e\u0301.txt")])).toThrow(
            /distinct/,
        );
        expect(() => matchMedia(files, labels + "\none.txt,t-1,blue")).toThrow(
            /same file/,
        );
        expect(() =>
            matchMedia(files, "file,group,answer,notes\none.txt,a,b,c"),
        ).toThrow(/labels CSV/);
        expect(() => matchMedia(files, labels + "\none.txt,t-1")).toThrow(
            /columns/,
        );
        expect(() => matchMedia([file("other.zip")])).toThrow(/supported/);
        expect(() =>
            matchMedia(Array.from({ length: 51 }, (_, i) => file(i + ".pdf"))),
        ).toThrow(/50/);
    });

    it("keeps complete pairs in company JSONL, including multiline text, without filenames", () => {
        const { rows, paired } = matchMedia(
            files,
            "file,group,answer,rejected\none.txt,1,red,blue\ntwo.png,2,blue,red\nthree.mp4,3,green,",
        );
        expect(paired).toBe(true);
        rows.forEach((r, i) => (r.prompt = "read\ncase " + i));
        expect(reviewMedia(rows, paired).issues.get(2)).toBe("Missing value");
        rows[2].rejected = "GREEN";
        expect(reviewMedia(rows, paired).issues.get(2)).toBe(
            "Answers are identical",
        );
        rows[2].rejected = "red";
        const ready = reviewMedia(rows, paired);
        expect(ready.problem).toBe("");
        expect(ready.jsonl).not.toMatch(
            /one.txt|two.png|three.mp4|included|state/,
        );
        const parsed = parseUpload(ready.jsonl, "media.jsonl");
        expect(
            cleanUpload(parsed, suggest(parsed.columns), new Set())?.rows[2],
        ).toEqual({
            row: 3,
            prompt: "read\ncase 2",
            group: "3",
            answer: "green",
            rejected: "red",
        });
    });

    it("requires three clean groups and rechecks duplicate, privacy and conflict decisions", () => {
        const rows = labeled();
        expect(reviewMedia(rows, false).groups).toBe(3);
        rows[2].group = rows[1].group;
        expect(reviewMedia(rows, false).problem).toMatch(
            /three independent groups/,
        );
        rows[2].prompt = "buyer@company.invalid";
        expect(reviewMedia(rows, false).issues.get(2)).toBe(
            "Possible contact or secret",
        );
        rows[2].prompt = rows[1].prompt;
        expect(reviewMedia(rows, false).issues.get(1)).toBe(
            "Conflicting answer or group",
        );
        rows[2].answer = rows[1].answer;
        expect(reviewMedia(rows, false).issues.get(2)).toBe(
            "Duplicate question",
        );
        rows[2].included = false;
        expect(reviewMedia(rows, false)).toMatchObject({
            groups: 2,
            included: 2,
        });
    });
});

describe("local wording checks", () => {
    function quoteRows() {
        const rows = labeled();
        const names = ["call.mp4", "scan.png", "source.pdf"];
        for (const [index, row] of rows.entries()) {
            row.name = names[index];
            row.group = "order-1";
            row.answer = "sales";
            row.rejected = "repair";
            row.prompt =
                index < 2
                    ? "Please send me a prize quote."
                    : "Please send me a price quote.";
        }
        return rows;
    }
    it("points both mismatches at the document and changes nothing until review", () => {
        const rows = quoteRows();
        const result = reviewMedia(rows, true);
        expect([...result.suggestions]).toEqual([
            [1, 2],
            [0, 2],
        ]);
        expect(JSON.parse(result.jsonl.split("\n")[0]).prompt).toBe(
            "Please send me a prize quote.",
        );
        rows[0].prompt = " Please SEND  me a price quote. ";
        rows[1].prompt = "Please send a different quote.";
        expect(reviewMedia(rows, true).suggestions.size).toBe(0);
        rows[0].prompt = "Please send mee a price quote";
        expect(reviewMedia(rows, true).suggestions.get(0)).toBe(2);
        rows[0].prompt = "Please send meeee a price quote.";
        expect(reviewMedia(rows, true).suggestions.size).toBe(0);
    });
    it.each([
        { group: "order-2" },
        { answer: "finance" },
        { rejected: "delivery" },
        { rejected: "" },
        { included: false },
        { prompt: "Please send me a price quote. person@company.invalid" },
    ])("never borrows from incompatible sources %o", (patch) => {
        const rows = quoteRows();
        Object.assign(rows[2], patch);
        expect(reviewMedia(rows, true).suggestions.size).toBe(0);
    });
    it("skips unmasked contacts, mask differences and short codes", () => {
        const rows = quoteRows();
        for (const row of rows) row.prompt += " user@company.invalid";
        expect(reviewMedia(rows, true).suggestions.size).toBe(0);
        rows[0].prompt = "Send a quote to [email].";
        rows[1].prompt = "Send a quote to email.";
        rows[2].prompt = "Send a quote to [email].";
        expect(reviewMedia(rows, true).suggestions.size).toBe(0);
        rows.forEach((row, i) => (row.prompt = "Order " + i));
        expect(reviewMedia(rows, true).suggestions.size).toBe(0);
    });
});
