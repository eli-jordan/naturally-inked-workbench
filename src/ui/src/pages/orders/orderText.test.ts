import { describe, expect, it } from "vitest";
import { relativeDay, shortAge } from "./orderText";

const NOW = new Date(2026, 11, 2, 15, 0).getTime();
const at = (day: number, hour: number, minute = 0) =>
  new Date(2026, 11, day, hour, minute).toISOString();

describe("shortAge", () => {
  it.each([
    [at(2, 15), "Just now"],
    [at(2, 14, 59), "1m ago"],
    [at(2, 14, 46), "14m ago"],
    [at(2, 14), "1h ago"],
    [at(2, 9), "6h ago"],
    [at(1, 9), "Yesterday"],
  ])("says %s as %s", (iso, words) => {
    expect(shortAge(iso, NOW)).toBe(words);
  });
});

describe("relativeDay", () => {
  it.each([
    [at(2, 9), "Today"],
    [at(3, 9), "Tomorrow"],
    [at(1, 9), "Yesterday"],
    [at(5, 9), "In 3 days"],
    [new Date(2026, 10, 29, 12).toISOString(), "3 days ago"],
  ])("says %s as %s", (iso, words) => {
    expect(relativeDay(iso, NOW)).toBe(words);
  });
});
