// Pinterest API connection banner and Settings section (interactions, *Pinterest needs you*,
// *Settings: Pinterest connection*; D1, ADR-0082).
import { CheckIcon } from "@phosphor-icons/react/dist/csr/Check";
import { CopyIcon } from "@phosphor-icons/react/dist/csr/Copy";
import { useEffect, useState } from "react";
import type { components } from "../../api/schema";
import { copyText } from "../../clipboard";
import { Alert } from "../../components/ui/Alert";
import { IconButton } from "../../components/ui/IconButton";
import { Pill } from "../../components/ui/Pill";
import { useData } from "../../shell/query";
import { connectionQuery } from "./weekPage";

type PinterestConnection = components["schemas"]["PinterestConnectionView"];

const AUTH_COMMAND = "etsy-listings pinterest auth";
const DISCONNECT_COMMAND = "etsy-listings pinterest disconnect";
const CODE = "font-mono text-[0.92em] px-1.5 py-[1px] rounded-[6px] bg-ink-6";
const SHORT_MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
] as const;

/** Shown under the Pinterest tabs whenever Pinterest isn't connected yet (`info`) or a token
 * refresh failed (`danger`). */
export function ConnectionAlert() {
  const read = useData(connectionQuery);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(timer);
  }, [copied]);

  if (!read.data || read.data.state === "connected") return null;

  const tone = read.data.state === "needs_auth" ? "danger" : "info";

  async function copy() {
    if (await copyText(AUTH_COMMAND)) setCopied(true);
  }

  return (
    <Alert tone={tone} className="mb-4">
      <span className="grid gap-1">
        <span>
          <b>Pinterest needs you:</b> run <code className={CODE}>{AUTH_COMMAND}</code> on the PC.
          <IconButton
            label={copied ? "Copied" : "Copy the command"}
            className="inline-flex align-middle ml-1"
            onClick={() => void copy()}
          >
            {copied ? <CheckIcon aria-hidden="true" /> : <CopyIcon aria-hidden="true" />}
          </IconButton>
        </span>
        <span className="text-ink-soft">
          Until then the app can&apos;t check that pins posted, read Monday&apos;s links or load
          stats.
        </span>
      </span>
    </Alert>
  );
}

function formatDay(isoDate: string): string {
  const [, month, day] = isoDate.split("-").map(Number);
  return `${SHORT_MONTHS[(month ?? 1) - 1]} ${day ?? 1}`;
}

function formatTime(at: Date): string {
  const hours = at.getHours();
  const suffix = hours >= 12 ? "pm" : "am";
  const twelve = hours % 12 || 12;
  const minutes = String(at.getMinutes()).padStart(2, "0");
  return `${twelve}:${minutes} ${suffix}`;
}

function accessText(connection: PinterestConnection): string {
  if (connection.access === "standard") return "Standard";
  if (connection.sandbox_shadow_until) {
    return `Trial: pins post by bulk CSV; sandbox tests until ${formatDay(connection.sandbox_shadow_until)}`;
  }
  return "Trial: pins post by bulk CSV";
}

function cleanDaysText(days: number): string {
  if (days === 0) return "The last posting day had a late or failed copy";
  const run = days === 1 ? "1 posting day" : `${days} posting days in a row`;
  return `Every copy made on time for ${run}`;
}

function statsText(connection: PinterestConnection): string {
  if (connection.stats_loading) return "Loading…";
  if (!connection.stats_read_at) return "Not read yet";
  const readAt = new Date(connection.stats_read_at);
  const now = new Date();
  const sameDay =
    readAt.getFullYear() === now.getFullYear() &&
    readAt.getMonth() === now.getMonth() &&
    readAt.getDate() === now.getDate();
  const when = sameDay ? "today" : `${SHORT_MONTHS[readAt.getMonth()]} ${readAt.getDate()}`;
  const pins = connection.stats_pins === 1 ? "1 pin" : `${connection.stats_pins} pins`;
  return `Read ${when} at ${formatTime(readAt)} · ${pins}`;
}

/** Read-only Pinterest connection section at the top of Settings. */
export function ConnectionSection() {
  const read = useData(connectionQuery);
  if (!read.data) return null;
  const connection = read.data;
  const connected = connection.state === "connected";

  return (
    <section className="card p-4 mb-6" aria-labelledby="pa-conn">
      <h2 id="pa-conn" className="mt-0 mb-3 text-lg">
        Pinterest connection
      </h2>
      <dl className="pp-facts">
        <div>
          <dt>Account</dt>
          <dd>
            {connected ? (
              <Pill tone="ok">
                <CheckIcon weight="bold" aria-hidden="true" />
                Connected
              </Pill>
            ) : (
              <span className="inline-flex flex-wrap items-center gap-2">
                <Pill tone={connection.state === "needs_auth" ? "danger" : "warn"}>Needs you</Pill>
                <span>
                  Run <code className={CODE}>{AUTH_COMMAND}</code>
                </span>
              </span>
            )}
          </dd>
        </div>
        <div>
          <dt>Access</dt>
          <dd>{accessText(connection)}</dd>
        </div>
        {connection.shadow_clean_days != null && (
          <div>
            <dt>Sandbox tests</dt>
            <dd>{cleanDaysText(connection.shadow_clean_days)}</dd>
          </div>
        )}
        <div>
          <dt>Stats</dt>
          <dd>{statsText(connection)}</dd>
        </div>
      </dl>
      <p className="hint mb-0 mt-3">
        Disconnect with <code className={CODE}>{DISCONNECT_COMMAND}</code>. It deletes the sign-in,
        the stats and the pins&apos; Pinterest links.
      </p>
    </section>
  );
}
