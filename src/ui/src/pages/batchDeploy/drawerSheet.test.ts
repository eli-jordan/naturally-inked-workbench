import { describe, expect, it } from "vitest";
import { fittedHeight, isExpandedHeight } from "./drawerSheet";

const bounds = { minimum: 250, collapsed: 620, expanded: 780 };

describe("fittedHeight", () => {
  it("brings a height grown on a taller screen back inside the new one", () => {
    const sideways = { minimum: 117, collapsed: 289, expanded: 359 };
    expect(fittedHeight(776, sideways)).toBe(359);
    expect(fittedHeight(300, sideways)).toBe(300);
  });
});

describe("isExpandedHeight", () => {
  it("splits collapsed and expanded at their midpoint", () => {
    expect(isExpandedHeight(701, bounds)).toBe(true);
    expect(isExpandedHeight(700, bounds)).toBe(false);
  });
});
