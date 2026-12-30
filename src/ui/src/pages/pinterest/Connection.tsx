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
import { useNow } from "../../hooks/useNow";
import { useData } from "../../shell/query";
import { CleanDays, ShadowHistory } from "./ShadowTests";
import { connectionQuery, lookedAt, pausedUntil } from "./weekPage";

type PinterestConnection = components["schemas"]["PinterestConnectionView"];

const AUTH_COMMAND = "etsy-listings pinterest auth";
const SANDBOX_AUTH_COMMAND = "etsy-listings pinterest auth --sandbox-only";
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

const BOARD_WAITS = "an approved pin waits if the app hasn't confirmed its board";

/** Which sign-in needs the seller, the command for it and what waits meanwhile. The sandbox is
 * for Trial only, and the account's own checks and stats go on without it, but a board that may be
 * the sandbox's takes no pin until it can be read. */
function whatIsNeeded(connection: PinterestConnection): { command: string; effect: string } {
  const own = connection.production.state !== "working";
  const sandbox = connection.access === "trial" && connection.sandbox.state !== "working";
  const command = own ? AUTH_COMMAND : SANDBOX_AUTH_COMMAND;
  const unread = "check that pins posted, read Monday's links or load stats";
  if (own) {
    const copies = sandbox ? ", or make test copies" : "";
    return { command, effect: `${BOARD_WAITS}, and the app can't ${unread}${copies}` };
  }
  return {
    command,
    effect: `the app can't make test copies in Pinterest's sandbox, and ${BOARD_WAITS}. Checks and stats still work`,
  };
}

/** Shown under the Pinterest tabs whenever a sign-in Pinterest needs isn't there yet (`info`) or
 * was refused (`danger`). */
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
  const { command, effect } = whatIsNeeded(read.data);

  async function copy() {
    if (await copyText(command)) setCopied(true);
  }

  return (
    <Alert tone={tone} className="mb-4">
      <span className="grid gap-1">
        <span>
          <b>Pinterest needs you:</b> run <code className={CODE}>{command}</code> on the PC.
          <IconButton
            label={copied ? "Copied" : "Copy the command"}
            className="inline-flex align-middle ml-1"
            onClick={() => void copy()}
          >
            {copied ? <CheckIcon aria-hidden="true" /> : <CopyIcon aria-hidden="true" />}
          </IconButton>
        </span>
        <span className="text-ink-soft">{`Until then ${effect}.`}</span>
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

function pauseText(connection: PinterestConnection, now: number): string | null {
  const until = pausedUntil(connection.production, now) ?? pausedUntil(connection.sandbox, now);
  return until && `Waiting until ${lookedAt(until, now)} before it calls Pinterest again`;
}

/** Read-only Pinterest connection section at the top of Settings. */
export function ConnectionSection() {
  const read = useData(connectionQuery);
  const now = useNow();
  if (!read.data) return null;
  const connection = read.data;
  const connected = connection.state === "connected";
  const pause = pauseText(connection, now);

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
                  Run <code className={CODE}>{whatIsNeeded(connection).command}</code>
                </span>
              </span>
            )}
          </dd>
        </div>
        <div>
          <dt>Access</dt>
          <dd>{accessText(connection)}</dd>
        </div>
        {pause && (
          <div>
            <dt>Next call</dt>
            <dd>{pause}</dd>
          </div>
        )}
        {connection.shadow_clean_days != null && (
          <div>
            <dt>Clean days</dt>
            <dd>
              <CleanDays connection={connection} />
            </dd>
          </div>
        )}
        <div>
          <dt>Stats</dt>
          <dd>{statsText(connection)}</dd>
        </div>
      </dl>
      {connection.shadow_clean_days != null && <ShadowHistory />}
      <p className="hint mb-0 mt-3">
        Disconnect with <code className={CODE}>{DISCONNECT_COMMAND}</code>. It deletes the sign-in,
        the stats and the pins&apos; Pinterest links.
      </p>
    </section>
  );
}
