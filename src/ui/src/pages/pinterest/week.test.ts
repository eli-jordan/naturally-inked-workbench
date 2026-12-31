import { describe, expect, it } from "vitest";
import { pinWeek, reviewPin, slotAt } from "../../test/pinterest";
import { type Pin, untilDue } from "./week";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const due_at = slotAt(1);
const wait = (over: Partial<Pin>, before: number) =>
  untilDue([pinWeek([reviewPin({ id: "p1", ...over })])], Date.parse(due_at) - before);

describe("When the weeks are read again", () => {
  it.each<[string, Partial<Pin>, number, number]>([
    ["when the app next changes a pin", { status: "scheduled", due_at }, 10 * MINUTE, 10 * MINUTE],
    ["at the last time to upload", { status: "approved", due_at }, MINUTE, MINUTE],
    ["every 5 minutes for an upload", { status: "approved", due_at }, 9 * HOUR, 5 * MINUTE],
    ["every 30 seconds while the app looks", { status: "scheduled", due_at }, -MINUTE, 30_000],
    ["hourly before a distant time", { status: "scheduled", due_at }, 48 * HOUR, HOUR],
    ["hourly once the app is done with it", { status: "scheduled", due_at: null }, -HOUR, HOUR],
  ])("%s", (_when, over, before, expected) => {
    expect(wait(over, before)).toBe(expected);
  });

  it("reads hourly with no week", () => {
    expect(untilDue([], Date.parse(due_at))).toBe(HOUR);
  });
});
