import { cleanUpload, field, parseUpload, suggest } from "./upload.ts";

export const mediaAccept =
    ".pdf,.txt,.png,.jpg,.jpeg,.webp,.wav,.mp3,.m4a,.mp4,.webm,.ogg,.aiff";

const extensions = new Set(mediaAccept.split(","));
export function isMedia(file: File) {
    return extensions.has(
        file.name.slice(file.name.lastIndexOf(".")).toLowerCase(),
    );
}

type Label = { group: string; answer: string; rejected: string };
export type MediaRow = Label & {
    name: string;
    prompt: string;
    included: boolean;
    state: "Queued" | "Reading" | "Processed" | "Cancelled";
    error: string;
};

const blank = { group: "", answer: "", rejected: "" };
const labelFormat =
    "Use a labels CSV with file, group, answer and optionally rejected.";

/** Names join local files to reviewed labels. They are never training fields. */
export function matchMedia(files: File[], csv?: string) {
    if (!files.length || files.length > 50 || !files.every(isMedia))
        throw new Error(
            "Choose 1 to 50 supported files and at most one labels CSV.",
        );
    const names = new Set(files.map((file) => file.name.normalize()));
    if (names.size !== files.length)
        throw new Error(
            "Choose files with distinct names so each label matches one file.",
        );
    const labels = new Map<string, Label & { row: number }>();
    const unused: number[] = [];
    let paired = false;
    if (csv !== undefined) {
        const { columns, inputs } = parseUpload(csv, "labels.csv");
        const fields = new Map(columns.map((c) => [c.toLowerCase(), c]));
        paired = fields.has("rejected");
        if (
            !["file", "group", "answer"].every((k) => fields.has(k)) ||
            fields.size !== (paired ? 4 : 3)
        )
            throw new Error(labelFormat);
        for (const { row, data } of inputs) {
            if (!data)
                throw new Error(
                    "Check the number of columns in labels row " + row + ".",
                );
            const read = (k: string) => field(data[fields.get(k)!]);
            const name = String(data[fields.get("file")!]).normalize();
            if (!names.has(name)) {
                unused.push(row);
                continue;
            }
            const entry = {
                row,
                group: read("group"),
                answer: read("answer"),
                rejected: paired ? read("rejected") : "",
            };
            const prior = labels.get(name);
            if (prior) {
                // A blank template line may accompany a reviewed row. Require explicit
                // confirmation to omit it. Never choose between two possible labels.
                if (!entry.answer && !entry.rejected) {
                    unused.push(row);
                    continue;
                }
                if (prior.answer || prior.rejected)
                    throw new Error(
                        "Labels rows " +
                            prior.row +
                            " and " +
                            row +
                            " refer to the same file. Keep one reviewed row per file.",
                    );
                unused.push(prior.row);
            }
            labels.set(name, entry);
        }
    }
    const rows: MediaRow[] = files.map(({ name }) => {
        const { group, answer, rejected } =
            labels.get(name.normalize()) ?? blank;
        return {
            name,
            group,
            answer,
            rejected,
            prompt: "",
            included: true,
            state: "Queued",
            error: "",
        };
    });
    return { rows, paired, unused };
}

// Stop after at most two edits. Shared prefixes take a single scan and the
// three edit choices (replace, delete, insert) branch at most twice.
function withinEdits(
    a: string[],
    b: string[],
    edits: number,
    i = 0,
    j = 0,
): boolean {
    if (Math.abs(a.length - i - (b.length - j)) > edits) return false;
    while (i < a.length && a[i] === b[j]) {
        i++;
        j++;
    }
    if (i === a.length || j === b.length) return true;
    return (
        edits > 0 &&
        (withinEdits(a, b, edits - 1, i + 1, j + 1) ||
            withinEdits(a, b, edits - 1, i + 1, j) ||
            withinEdits(a, b, edits - 1, i, j + 1))
    );
}

function similarInputs(rows: MediaRow[], issues: Map<number, string>) {
    // Prefer a document, then an image, then a recording. Only compare clean
    // rows, including duplicates, after any contact masking by the reviewer.
    const ranked = rows
        .flatMap(
            ({ name, included, prompt, group, answer, rejected }, index) => {
                if (
                    !included ||
                    (issues.has(index) &&
                        issues.get(index) !== "Duplicate question")
                )
                    return [];
                const text = prompt
                    .normalize()
                    .trim()
                    .toLowerCase()
                    .replace(/\s+/g, " ");
                const masks = text.match(/\[(?:email|phone)\]/g);
                return [
                    {
                        index,
                        key: JSON.stringify([
                            group.trim(),
                            answer.trim(),
                            rejected.trim(),
                            masks,
                        ]),
                        rank: /\.(pdf|txt)$/i.test(name)
                            ? 0
                            : /\.(jpe?g|png|webp)$/i.test(name)
                              ? 1
                              : 2,
                        text,
                        chars: Array.from(text),
                    },
                ];
            },
        )
        .sort((a, b) => a.rank - b.rank);
    const suggestions = new Map<number, number>();
    for (const target of ranked) {
        for (const source of ranked) {
            if (source.key !== target.key) continue;
            // The row itself also ends the search, preventing reciprocal suggestions.
            if (source.text === target.text) break;
            const edits = Math.min(
                2,
                Math.floor(
                    Math.min(source.chars.length, target.chars.length) / 12,
                ),
            );
            if (edits && withinEdits(source.chars, target.chars, edits)) {
                suggestions.set(target.index, source.index);
                break;
            }
        }
    }
    return suggestions;
}

/** Reuse the same privacy, deduplication and pair checks as the next review.
 * Exclusions are explicit, so an incomplete pair can never silently become SFT. */
export function reviewMedia(rows: MediaRow[], paired: boolean) {
    const columns = [
        "prompt",
        "group",
        "answer",
        ...(paired ? ["rejected"] : []),
    ];
    const inputs = rows.flatMap(
        ({ included, prompt, group, answer, rejected }, index) =>
            included
                ? [
                      {
                          row: index,
                          data: {
                              prompt: prompt.trim(),
                              group: group.trim(),
                              answer: answer.trim(),
                              ...(paired ? { rejected: rejected.trim() } : {}),
                          },
                      },
                  ]
                : [],
    );
    const review = cleanUpload(
        { columns, inputs },
        suggest(columns),
        new Set(),
    )!;
    const issues = new Map(
        review.skipped.map(({ row, reason }) => [row, reason]),
    );
    for (const { row, data } of inputs) {
        if (Object.values(data).some((v) => v.includes("\uFFFD")))
            issues.set(row, "Replace unreadable characters");
    }
    const valid = [...issues.values()].every(
        (reason) => reason === "Duplicate question",
    );
    const jsonl = valid
        ? inputs.map(({ data }) => JSON.stringify(data)).join("\n")
        : "";
    const problem = !valid
        ? "Complete or exclude the flagged rows."
        : review.groups < 3
          ? "Use at least three independent groups."
          : new TextEncoder().encode(jsonl).length > 1048576
            ? "Shorten or exclude rows to keep extracted data under 1 MiB."
            : "";
    return {
        issues,
        suggestions: similarInputs(rows, issues),
        contacts: review.contacts,
        groups: review.groups,
        included: inputs.length,
        problem,
        jsonl,
    };
}
