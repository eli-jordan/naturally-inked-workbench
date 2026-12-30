// What only the Pinterest page reads of the pin week, and the words it builds from it.
import { queryOptions } from "@tanstack/react-query";
import { client, dataOf } from "../../api/client";
import type { components } from "../../api/schema";
import type { Pattern, Pin, PinStatus, PinWeek, ScenePrompt, WeekSlot } from "./week";

export const connectionQuery = queryOptions({
  queryKey: ["pinterest", "connection"],
  queryFn: () => dataOf(client.GET("/api/pinterest/connection")),
  meta: { refresh: "page" },
});

/** What the seller runs on the PC to sign in, and for the sandbox alone. */
export const AUTH_COMMAND = "etsy-listings pinterest auth";
export const SANDBOX_AUTH_COMMAND = "etsy-listings pinterest auth --sandbox-only";

type Connection = components["schemas"]["PinterestConnectionView"];
type SignIn = components["schemas"]["SignInStatus"];

/** The app can call Pinterest's `environment`: signed in, and not refused since. */
export const signedIn = (
  connection: Connection,
  environment: components["schemas"]["Environment"],
) => connection[environment].state === "working";

/** Until when the app makes no call with this sign-in, or null when it may. */
export function pausedUntil(signIn: SignIn | undefined, now: number): string | null {
  const until = signIn?.paused_until;
  return until && Date.parse(until) > now ? until : null;
}

export const optionsQuery = (pin: string) =>
  queryOptions({
    queryKey: ["pinterest", "options", pin],
    queryFn: () =>
      dataOf(client.GET("/api/pinterest/options/{pin}", { params: { path: { pin } } })),
  });

export const fillListingsQuery = (week: string, q: string) =>
  queryOptions({
    queryKey: ["pinterest", "listings", week, q],
    queryFn: () =>
      dataOf(
        client.GET("/api/pinterest/weeks/{week}/listings", {
          params: { path: { week }, query: { q } },
        }),
      ),
  });

/* ——— Types ——— */

export type PinType = "app" | "scene" | "video";

/** How each pattern is made, which the row's chip and Pin stats' colours go by. */
export const TYPE_OF: Record<Pattern, PinType> = {
  mockup: "app",
  artwork: "app",
  model: "scene",
  flatlay: "scene",
  video: "video",
};

/* ——— Words ——— */

const ZONE = "America/New_York";
const part = (at: string, options: Intl.DateTimeFormatOptions) =>
  new Intl.DateTimeFormat("en-US", { timeZone: ZONE, ...options }).format(new Date(at));

/** "Mon". */
export const weekday = (at: string) => part(at, { weekday: "short" });
/** "Monday". */
export const longWeekday = (at: string) => part(at, { weekday: "long" });
/** "Dec 28". */
export const monthDay = (at: string) => part(at, { month: "short", day: "numeric" });
/** "28". */
export const dayOfMonth = (at: string) => part(at, { day: "numeric" });
const clock = (at: string) =>
  part(at, { hour: "numeric", minute: "2-digit", hour12: true }).toLowerCase().replace(/\s/g, " ");
/** "8 pm", "8:30 pm". */
export const clockTime = (at: string) => clock(at).replace(":00", "");
/** "Mon Dec 28, 8:00 pm ET". */
export const postsAt = (at: string) => `${weekday(at)} ${monthDay(at)}, ${clock(at)} ET`;
/** "Mon Dec 28 at 8:00 pm ET". */
export const postsAtTime = (at: string) => `${weekday(at)} ${monthDay(at)} at ${clock(at)} ET`;

/** The days part of the meta line: "Every day", or "Mon, Wed, Fri". */
function postingDays(slots: readonly WeekSlot[]): string {
  const days = [...new Set(slots.map((s) => weekday(s.at)))];
  return days.length === 7 ? "Every day" : days.join(", ");
}

/** The week's usual posting time: the one most slots share (a 10-a-week schedule's noon
 * second pins are the fewer). */
function usualTime(slots: readonly WeekSlot[]): string {
  const counts = new Map<string, number>();
  for (const s of slots) counts.set(clockTime(s.at), (counts.get(clockTime(s.at)) ?? 0) + 1);
  return [...counts].sort((a, b) => b[1] - a[1])[0]?.[0] ?? "";
}

const DECIDED: readonly PinStatus[] = ["approved", "uploading", "scheduled", "posted"];

function weekDates(week: PinWeek): string {
  const monday = `${week.id}T12:00:00-05:00`;
  const sunday = new Date(Date.parse(monday) + 6 * 86_400_000).toISOString();
  return `${monthDay(monday)} – ${monthDay(sunday)}`;
}

/** "Dec 28 – Jan 3 · Every day, 8 pm ET · 0 of 7 approved". */
function weekMeta(week: PinWeek): string {
  const approved = week.slots.filter((s) => s.pin && DECIDED.includes(s.pin.status)).length;
  const when = `${postingDays(week.slots)}, ${usualTime(week.slots)} ET`;
  return `${weekDates(week)} · ${when} · ${approved} of ${week.slots.length} approved${needYou(week)}`;
}

/** " · 1 needs you · 1 not sure": the pins that didn't post, then those the app can't tell. */
function needYou({ didnt_post, slots }: PinWeek): string {
  // Counted here, so that it follows the pin a button answered with.
  const uncertain = slots.filter((s) => s.pin?.posting?.state === "uncertain").length;
  const parts = [];
  if (didnt_post > 0) parts.push(` · ${didnt_post} ${didnt_post === 1 ? "needs" : "need"} you`);
  if (uncertain > 0) parts.push(` · ${uncertain} not sure`);
  return parts.join("");
}

/** Uploaded, but not on Pinterest 2 hours after its time. */
export const notFound = (pin: Pin) => pin.status === "scheduled" && pin.error != null;

/** The app's reason without the status chip's words: "Not on Pinterest 2 hours after its time." */
export function whyNotFound(pin: Pin): string {
  const why = (pin.error ?? "").replace(/^Didn't post: /, "");
  return `${why.charAt(0).toUpperCase()}${why.slice(1)}.`;
}

/** "Didn't post": not found, or an approved pin Pinterest refused from the upload that hasn't been
 * sent again since. */
export const didntPost = (pin: Pin) =>
  notFound(pin) || (pin.status === "approved" && pin.error != null && !pin.locked_reason);

const readerTime = (at: Date) =>
  at.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }).toLowerCase();

/** "Dec 30, 9:14 pm", on the reader's clock. */
function readerDayTime(at: Date): string {
  const day = at.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return `${day}, ${readerTime(at)}`;
}

/** "9:14 pm" today, else "Dec 30, 9:14 pm", on the reader's clock: when the app looked. */
export function lookedAt(at: string, now: number): string {
  const looked = new Date(at);
  const today = looked.toDateString() === new Date(now).toDateString();
  return today ? readerTime(looked) : readerDayTime(looked);
}

const lowerFirst = (text: string) => text.charAt(0).toLowerCase() + text.slice(1);

/** "12 min", "3 h", "2 days". */
export function lateBy(minutes: number): string {
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h` : `${Math.round(hours / 24)} days`;
}

/** How the pin's latest copy in Pinterest's sandbox went, and how late the app was with it. */
export function sandboxResult(test: NonNullable<Pin["sandbox"]>): string {
  const { status, at, error, late_minutes: late } = test;
  if (status === "skipped") return `Skipped: ${lowerFirst(error ?? "")}`;
  if (status === "waiting") return `Not made yet: ${error}`;
  const when = readerDayTime(new Date(at));
  if (status === "uncertain") return `Uncertain ${when}: ${error}`;
  const made = late ? `${when}, ${lateBy(late)} late` : when;
  return status === "made" ? `Made ${made}` : `Failed ${made}: ${error}`;
}

const AI_LABELS: Record<Pin["ai_labels"][number], string> = {
  AI_MODIFIED: "AI-modified",
  SYNTHETIC_PERFORMER: "synthetic performer",
};

/** "AI-modified, synthetic performer": what Pinterest is told of the pin's making. */
export const aiLabel = (pin: Pin) => pin.ai_labels.map((label) => AI_LABELS[label]).join(", ");

/** The pin's image is the one to approve: rendered, and no new scene on its way. */
export const canApprove = (pin: Pin) => pin.media.render === "done" && pin.remaking == null;

const PROMPT_LABELS: Record<string, keyof ScenePrompt> = {
  setting: "setting",
  person: "person",
  props: "props",
  mood: "mood",
};

/** A scene's prompt read back into Edit prompt's fields: the labelled lines the skill and the
 * app write ("Setting: …"); other text is taken as the setting. */
export function parsePrompt(text: string): Required<ScenePrompt> {
  const fields = { setting: "", person: "", props: "", mood: "" };
  const loose: string[] = [];
  for (const line of text.split("\n")) {
    const colon = line.indexOf(":");
    const key = colon > 0 ? PROMPT_LABELS[line.slice(0, colon).trim().toLowerCase()] : undefined;
    if (key) fields[key] = line.slice(colon + 1).trim();
    else if (line.trim()) loose.push(line.trim());
  }
  if (!fields.setting && loose.length > 0) fields.setting = loose.join(" ");
  return fields;
}

/* ——— The weeks on the page ——— */

/** One week as the page heads and folds it. */
export interface WeekView {
  /** "This week". */
  name: string;
  meta: string;
  /** The slots folded behind "5 earlier pins". */
  earlier: readonly WeekSlot[];
}

/** A running week with a later one also running still waits for a pin to turn up. */
function weekName(week: PinWeek, next: PinWeek | undefined): string {
  if (week.status !== "running") return "Next week";
  return next?.status === "running" ? "Last week" : "This week";
}

const UNSETTLED: readonly (PinStatus | undefined)[] = ["approved", "uploading", "scheduled"];

/** Its time has passed, with nothing left to do: not a pin that isn't on Pinterest yet. */
const settled = (slot: WeekSlot, now: number) =>
  Date.parse(slot.at) <= now && !UNSETTLED.includes(slot.pin?.status);

const TO_POST: readonly PinStatus[] = ["pending", "approved", "uploading", "scheduled"];

/** A week's heading and folded slots. A week with a later one (`next`) under it folds the days
 * it is done with, so the pins still to post lead straight on to the next week's (interactions,
 * *The weeks on the page*). */
export function weekView(week: PinWeek, next: PinWeek | undefined, now: number): WeekView {
  const name = weekName(week, next);
  if (!next) return { name, meta: weekMeta(week), earlier: [] };
  const earlier = week.slots.filter((s) => settled(s, now));
  const left = week.slots.filter(
    (s) => !earlier.includes(s) && s.pin && TO_POST.includes(s.pin.status) && !notFound(s.pin),
  ).length;
  return { name, meta: `${weekDates(week)} · ${left} still to post${needYou(week)}`, earlier };
}

export type Reason = "seasonal" | "best" | "new";

/** The reason the shortlist took the pin under: the first it has in the shortlist's order
 * (technical design, *The shortlist*); none for a listing the seller filled in by hand. */
export function reasonOf(pin: Pin): Reason | null {
  const { seasonal, units_sold, created_at } = pin.reasons;
  if (seasonal.length > 0) return "seasonal";
  if (units_sold > 0) return "best";
  return created_at ? "new" : null;
}

/** "in 3 days", "tomorrow", "today": from the pin's own day to the occasion's. */
function until(day: string, at: string | null): string {
  const pinDay =
    at === null
      ? day
      : new Intl.DateTimeFormat("en-CA", {
          timeZone: "America/New_York",
        }).format(new Date(at));
  const days = Math.round((Date.parse(day) - Date.parse(pinDay)) / 86_400_000);
  if (days > 1) return `in ${days} days`;
  if (days === 1) return "tomorrow";
  // Past its day (a whole month, or a pin late in the lead), it has been on since its start.
  return days === 0 ? "today" : "since " + monthDay(day + "T12:00:00-05:00");
}

/** Why the pin was picked: "Seasonal · New Years Eve in 3 days", each reason it has. */
export function whyLine(pin: Pin): string {
  const { seasonal, units_sold, created_at } = pin.reasons;
  const parts = seasonal.map((o) => `Seasonal · ${o.name} ${until(o.day, pin.slot_at)}`);
  if (units_sold > 0) parts.push(`Best seller · ${units_sold} sold in 90 days`);
  if (created_at) parts.push("New listing");
  return parts.length > 0 ? parts.join(", ") : "You picked it to fill the day";
}
