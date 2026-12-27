// This Year's occasions (interactions, *This Year*; spec, *This Year: occasions*): the one
// query, the writes that answer with the whole list, and the words a row shows. The server
// works out each occasion's next window; nothing here does date maths beyond placing it.
import { queryOptions } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, client, dataOf } from "../../api/client";
import type { components } from "../../api/schema";
import { errorMessage } from "../../errors";
import { plural } from "../../plural";
import { queryClient, showAnswer } from "../../shell/query";

export type Occasions = components["schemas"]["OccasionsResponse"];
export type OccasionRow = components["schemas"]["OccasionRow"];
export type Occasion = components["schemas"]["Occasion"];
export type OccasionBody = components["schemas"]["OccasionBody"];
export type Rule = Occasion["rule"];
export type Weekday = components["schemas"]["NthWeekdayRule"]["weekday"];

export const occasionsQuery = queryOptions({
  queryKey: ["pinterest", "occasions"],
  queryFn: () => dataOf(client.GET("/api/pinterest/occasions")),
  meta: { refresh: "page" },
});

const pathOf = (id: string) => ({ path: { occasion_id: id } });

export const occasionListingsQuery = (id: string) =>
  queryOptions({
    queryKey: ["pinterest", "occasions", id, "listings"],
    queryFn: () =>
      dataOf(client.GET("/api/pinterest/occasions/{occasion_id}/listings", { params: pathOf(id) })),
  });

/** What a refused write says: the server's message, then each field it names. */
export function refusedText(error: unknown): string {
  const fields = error instanceof ApiError ? Object.entries(error.fieldErrors) : [];
  return [errorMessage(error), ...fields.map(([field, why]) => `${field}: ${why}`)].join(" ");
}

/** Occasion `id`, at the revision the list was read at. */
const at = (id: string) => ({
  params: {
    ...pathOf(id),
    header: { "if-match": queryClient.getQueryData(occasionsQuery.queryKey)?.revision ?? "" },
  },
});

/** The writes. Each sends the revision the list was read at and shows the list the server
 * answers with; a refusal shows as `failure`. Either way the list is read again. */
export function useOccasionActions() {
  const [failure, setFailure] = useState("");
  const run = async (write: Promise<{ data?: Occasions }>): Promise<boolean> => {
    setFailure("");
    try {
      showAnswer(occasionsQuery.queryKey, await dataOf(write));
      return true;
    } catch (error) {
      setFailure(refusedText(error));
      return false;
    } finally {
      // Each occasion's listings as well, whose keys start with this one.
      void queryClient.invalidateQueries({ queryKey: occasionsQuery.queryKey });
    }
  };
  return {
    failure,
    clear: () => setFailure(""),
    save: (id: string, body: OccasionBody) =>
      run(client.PUT("/api/pinterest/occasions/{occasion_id}", { ...at(id), body })),
    remove: (id: string) => run(client.DELETE("/api/pinterest/occasions/{occasion_id}", at(id))),
  };
}

export type OccasionActions = ReturnType<typeof useOccasionActions>;

/** The body that saves `occasion` as it is. */
export const bodyOf = (occasion: Occasion): OccasionBody => {
  const { name, rule, lead_days, sections, keywords, always, never } = occasion;
  return { name, rule, lead_days, sections, keywords, always, never };
};

/** An id for a new occasion from its name, unlike any in `taken`: "Graduation" is
 * `graduation`, a second one `graduation-2` (the server takes lower-case slugs). */
export function newId(name: string, taken: readonly string[]): string {
  const base =
    name
      .toLowerCase()
      .match(/[a-z0-9]+/g)
      ?.join("-") ?? "occasion";
  let id = base;
  let n = 2;
  while (taken.includes(id)) id = `${base}-${n++}`;
  return id;
}

/* ——— Words ——— */

const spelled = (date: Date, part: "month" | "weekday") =>
  date.toLocaleDateString("en-US", { [part]: "long" });

export const MONTHS = Array.from({ length: 12 }, (_, i) => spelled(new Date(2026, i), "month"));
const DAYS: Weekday[] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
/** June 2026 starts on a Monday. */
export const WEEKDAYS = DAYS.map((id, i) => ({
  id,
  name: spelled(new Date(2026, 5, 1 + i), "weekday"),
}));

/** Which of a month's weekdays, -1 for the last. */
export const nth = (n: number) => ["Last", "1st", "2nd", "3rd", "4th", "5th"][Math.max(0, n)];

/** A `YYYY-MM-DD` day as a local date: a time without a zone is read as local, a bare day isn't. */
export const localDay = (day: string) => new Date(`${day}T00:00`);

const short = (day: string, year?: "numeric") =>
  localDay(day).toLocaleDateString("en-US", { month: "short", day: "numeric", year });

/** "2nd Sunday in May", "Day after the 4th Thursday in November". */
function nthText(rule: Extract<Rule, { kind: "nth_weekday" }>): string {
  const weekday = WEEKDAYS.find((w) => w.id === rule.weekday)?.name ?? rule.weekday;
  const day = `${nth(rule.n)} ${weekday} in ${MONTHS[rule.month - 1]}`;
  if (rule.offset_days === 0) return day;
  const side = rule.offset_days > 0 ? "after" : "before";
  const apart = Math.abs(rule.offset_days);
  return apart === 1
    ? `Day ${side} the ${day.replace(/^Last/, "last")}`
    : `${apart} days ${side} the ${day}`;
}

/** The row's date: "Dec 25", "All of February · Feb 1 – Feb 28", "2nd Sunday in May · May 9,
 * 2027", "Easter Sunday · Mar 28, 2027". */
export function dateLine(row: OccasionRow): string {
  const { rule } = row.occasion;
  if (rule.kind === "fixed") return short(row.day);
  if (rule.kind === "month")
    return `All of ${MONTHS[rule.month - 1]} · ${short(row.first)} – ${short(row.day)}`;
  const named = rule.kind === "easter" ? "Easter Sunday" : nthText(rule);
  return `${named} · ${short(row.day, "numeric")}`;
}

/** The phone row's date, short: "Dec 25", or "December" for a whole month. */
export const shortDate = (row: OccasionRow): string =>
  row.occasion.rule.kind === "month"
    ? (MONTHS[row.occasion.rule.month - 1] ?? short(row.day))
    : short(row.day);

export const matchCount = (n: number) => `${plural(n, "listing")} match`;

/** Soonest first. The server sends them so; a list shown after a write keeps the order too. */
export const byDay = (rows: readonly OccasionRow[]) =>
  [...rows].sort((a, b) => a.day.localeCompare(b.day));
