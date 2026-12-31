// The pin weeks the Pinterest page shows (technical design, *Review*): one query for the weeks
// under way, and what the dashboard's card says of the one to review. Every page loads this file for that
// card, so what only the Pinterest page needs is in `weekPage.ts` and `weekActions.ts`. Code says
// "pin week", never "batch" (plan, P8).
import { queryOptions } from "@tanstack/react-query";
import { client, dataOf } from "../../api/client";
import type { components } from "../../api/schema";

export type PinWeek = components["schemas"]["PinWeekView"];
export type WeekSlot = components["schemas"]["WeekSlot"];
export type Pin = components["schemas"]["ReviewPin"];
export type PinStatus = Pin["status"];
export type Pattern = Pin["pattern"];
export type PinChanges = components["schemas"]["PinChanges"];
export type ImageChange = components["schemas"]["ImageChange"];
export type RemakeRequest = components["schemas"]["RemakeRequest"];
export type ScenePrompt = components["schemas"]["ScenePrompt"];

/** How often a week with a render or a build still running is read again. */
const BUSY_POLL_MS = 1500;
/** A remake's scene, or the app's read of Pinterest's stats, takes minutes, so a week waiting only
 * for one is read less often. */
const SLOW_POLL_MS = 5000;

/** The app looks at a pin whose time has come at most once a minute. */
export const CHECKING_POLL_MS = 30_000;
/** An approved pin goes in an upload when the week's agent takes it, at no set time. */
const APPROVED_POLL_MS = 5 * 60_000;
/** The longest a week goes unread, whose next build starts at no time the page knows. */
const IDLE_POLL_MS = 60 * 60_000;
/** Pinterest takes hours over a bulk CSV, so an approved pin not uploaded this long before its
 * slot is missed unless it is on its way, which locks it (`LEAD` in the server's `posting.py`). */
const UPLOAD_LEAD_MS = 3 * 60 * 60_000;

/** Its time has passed and the app is still looking for it on Pinterest. */
export const checking = (pin: Pin, now: number) =>
  pin.status === "scheduled" &&
  pin.error == null &&
  pin.slot_at !== null &&
  Date.parse(pin.slot_at) <= now;

const busy = (week: PinWeek) =>
  week.status === "building" || week.slots.some((s) => s.pin?.media.render === "pending");

const slow = (week: PinWeek) =>
  week.slots.some((s) => s.pin?.remaking != null || s.pin?.stats?.state === "loading");

/** When the app next changes the pin by itself, or `null` for one it is done with. */
function pinDue(pin: Pin): number | null {
  if (pin.slot_at === null) return null;
  const slot = Date.parse(pin.slot_at);
  if (pin.status === "approved") return pin.locked ? slot : slot - UPLOAD_LEAD_MS;
  if (pin.status === "scheduled") return pin.error == null ? slot : null;
  return pin.status === "pending" || pin.status === "uploading" ? slot : null;
}

/** How long until a week with no work under way may show something new: the next pin's time,
 * and from then on every look the app takes. */
export function untilDue(weeks: readonly PinWeek[], now: number): number {
  const pins = weeks.flatMap((week) => week.slots.flatMap((s) => (s.pin ? [s.pin] : [])));
  const waits = pins
    .map(pinDue)
    .filter((due) => due !== null)
    .map((due) => (due <= now ? CHECKING_POLL_MS : due - now));
  const approved = pins.some((pin) => pin.status === "approved");
  return Math.min(approved ? APPROVED_POLL_MS : IDLE_POLL_MS, ...waits);
}

/** The weeks building, ready for review or posting, the earliest first; two from next week's
 * build until this week's last pin posts, none before the first build. */
export const weeksQuery = queryOptions({
  queryKey: ["pinterest", "weeks"],
  queryFn: () => dataOf(client.GET("/api/pinterest/weeks")),
  refetchInterval: (query) => {
    const weeks = query.state.data ?? [];
    if (weeks.some(busy)) return BUSY_POLL_MS;
    if (weeks.some(slow)) return SLOW_POLL_MS;
    return untilDue(weeks, Date.now());
  },
  meta: { refresh: "page" },
});

/** A plain mockup or slideshow is square, since the shop's mockups are already cropped for
 * Etsy; an AI scene or artwork alone is 2:3. */
export const squarePin = (pattern: Pattern) => pattern === "mockup" || pattern === "video";

/** What the pin's image is waiting for, in words: "Remaking…", "Rendering…", or nothing. */
export function imageBusy(pin: Pin): string | null {
  if (pin.remaking != null) return "Remaking…";
  return pin.media.render === "pending" ? "Rendering…" : null;
}

/** Pins waiting for review, whatever their image. */
export const toReview = (week: PinWeek) =>
  week.slots.filter((s) => s.pin?.status === "pending").length;
