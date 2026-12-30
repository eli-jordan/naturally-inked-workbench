import { describe, expect, it } from "vitest";
import { pinWeek, reviewPin, slotAt } from "../../test/pinterest";
import { type Pin, untilDue } from "./week";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const SLOT = Date.parse(slotAt(1));
const wait = (over: Partial<Pin>, before: number) =>
  untilDue([pinWeek([reviewPin({ id: "p1", ...over })])], SLOT - before);

describe("When the weeks are read again", () => {
  it.each<[string, Partial<Pin>, number, number]>([
    ["at a scheduled pin's time", { status: "scheduled" }, 10 * MINUTE, 10 * MINUTE],
    ["at the time an unapproved pin is missed", { status: "pending" }, 10 * MINUTE, 10 * MINUTE],
    ["at the last time to upload", { status: "approved" }, 3 * HOUR + MINUTE, MINUTE],
    ["at its time once on its way", { status: "approved", locked: true }, MINUTE, MINUTE],
    ["every 5 minutes for an upload", { status: "approved" }, 9 * HOUR, 5 * MINUTE],
    ["every 30 seconds while the app looks", { status: "scheduled" }, -MINUTE, 30_000],
    ["hourly before a distant time", { status: "scheduled" }, 48 * HOUR, HOUR],
    ["hourly once a pin didn't post", { status: "scheduled", error: "gone" }, -HOUR, HOUR],
    ["hourly once posted", { status: "posted" }, -HOUR, HOUR],
  ])("%s", (_when, over, before, expected) => {
    expect(wait(over, before)).toBe(expected);
  });

  it("reads hourly with no week", () => {
    expect(untilDue([], SLOT)).toBe(HOUR);
  });
});
