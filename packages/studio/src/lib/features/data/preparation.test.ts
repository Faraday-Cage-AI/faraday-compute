import { expect, it } from "vitest";
import { prepareFields, profileRows } from "./preparation.ts";
import { parseUpload, cleanUpload } from "./upload.ts";

it("keeps automatic inputs narrow and recognizes a typed worksheet without a question", () => {
    const data = parseUpload(
        "id,item_qty,Stock,QA,answer,Notes,Reserved\n01,4,8,A,A,a,1\n02,5,5,A,A,b,\n03,6,3,B,B,c,4",
        "stock.csv",
    );
    const plan = prepareFields(data);
    expect(plan.mapping.prompt).toBe("item_qty");
    expect(plan.extras).toEqual(["Stock"]);
    expect(plan.withheld).toEqual(["QA"]);
    const review = cleanUpload(data, plan.mapping, new Set(), {
        extras: plan.extras,
    })!;
    expect(JSON.parse(review.rows[0].prompt)).toEqual({
        item_qty: "4",
        Stock: "8",
    });
});
it("never suggests quantity or grade copies of a label hidden by blank answers", () => {
    const data = parseUpload(
        "id,item_qty,Stock,amount,answer\n01,4,8,10,4\n02,5,5,12,5\n03,6,3,9,6\n04,2,3,3,",
        "stock.csv",
    );
    const plan = prepareFields(data);
    expect(plan.mapping.prompt).toBe("amount");
    expect(plan.extras).toEqual(["Stock"]);
    expect(plan.withheld).toEqual(["item_qty"]);
});

it("flags skew, single-answer exports, and input leakage without displaying answer values", () => {
    const rows = Array.from({ length: 9 }, (_, i) => ({
        row: i + 1,
        prompt: "Check " + i,
        answer: i === 8 ? "Check 8" : "hold",
        group: "group-" + i,
    }));
    expect(profileRows(rows, 10)).toEqual({
        percent: 90,
        answers: 2,
        largest: 8,
        copied: 1,
        imbalanced: true,
    });
    expect(profileRows(rows.slice(0, 8), 10).answers).toBe(1);
});
