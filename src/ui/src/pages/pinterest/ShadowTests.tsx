// What the shadow trial has shown so far, in Settings' Pinterest connection (D5, ADR-0082;
// Pinterest API interactions, *Settings: Pinterest connection*).
import { queryOptions } from "@tanstack/react-query";
import { client, dataOf } from "../../api/client";
import type { components } from "../../api/schema";
import { useData } from "../../shell/query";
import { lateBy, postsAt } from "./weekPage";

type Connection = components["schemas"]["PinterestConnectionView"];
type Copy = components["schemas"]["ShadowCopyView"];

const DAYS_NEEDED = 3;

const historyQuery = queryOptions({
  queryKey: ["pinterest", "shadow-history"],
  queryFn: () => dataOf(client.GET("/api/pinterest/shadow-history")),
  meta: { refresh: "page" },
});

const LATEST: Record<"manual" | "broken", string> = {
  manual: "No automatic copies that day",
  broken: "A copy was late or failed",
};

/** "2 of 3", and why the latest day added nothing: "0 of 3 · Dec 29: A copy was late or failed". */
export function CleanDays({ connection }: { connection: Connection }) {
  const { shadow_clean_days: days, shadow_latest_day: day, shadow_latest: latest } = connection;
  const count = `${Math.min(days ?? 0, DAYS_NEEDED)} of ${DAYS_NEEDED}`;
  if (!day || !latest || latest === "clean") return count;
  const on = new Date(`${day}T12:00:00`).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
  });
  return `${count} · ${on}: ${LATEST[latest]}`;
}

function result({ outcome, late_minutes: late }: Copy): string {
  switch (outcome) {
    case "on_time":
      return "Made on time";
    case "retried":
      return "Made on time, but not at the first try";
    case "late":
      return `Made ${lateBy(late ?? 0)} late`;
    case "by_hand":
      return "Made by you with Post now";
    case "failed":
      return "Failed";
    case "skipped":
      return "Skipped: videos can't go in the sandbox";
    case "uncertain":
      return "Uncertain";
    case "waiting":
      return "Not made yet";
    case "forgotten":
      return "Made before Pinterest was disconnected";
  }
}

const withReason = (copy: Copy) =>
  copy.reason && copy.outcome !== "forgotten" ? `${result(copy)}: ${copy.reason}` : result(copy);

/** Every copy the trial has owed so far, folded away. */
export function ShadowHistory() {
  const copies = useData(historyQuery).data;
  if (!copies || copies.length === 0) return null;
  return (
    <details className="mt-3 text-sm [&_summary]:cursor-pointer [&_summary]:font-semibold [&_summary]:text-ink-soft">
      <summary>Shadow test history ({copies.length})</summary>
      <ul className="grid gap-2 m-0 mt-2 p-0 list-none">
        {copies.map((copy) => (
          <li key={copy.pin} className="grid">
            <span>{copy.title}</span>
            <span className="text-ink-soft">
              {postsAt(copy.slot_at)} · {withReason(copy)}
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}
