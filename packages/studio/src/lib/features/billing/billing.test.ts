import { expect, it } from "vitest";
import { amount } from "./billing.ts";

it("formats processor minor units for zero, two and three decimal currencies", () => {
    expect(amount(1234, "jpy")).toBe("¥1,234");
    expect(amount(1234, "usd")).toBe("$12.34");
    expect(amount(1000, "kwd")).toMatch(/1\.000$/);
    expect(amount(1100, "BHD")).toMatch(/1\.100$/);
    expect(amount(1000, "isk")).toMatch(/10$/);
    expect(amount(1000, "ugx")).toMatch(/10$/);
});
