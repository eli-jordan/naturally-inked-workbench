// Post now on every approved pin (D6, ADR-0082; Pinterest API interactions, *Post now*). During
// Trial it makes a sandbox copy and leaves the pin approved; once Standard access is on it
// confirms first and publishes to production.
import { FlaskIcon } from "@phosphor-icons/react/dist/csr/Flask";
import { PaperPlaneTiltIcon } from "@phosphor-icons/react/dist/csr/PaperPlaneTilt";
import { useState } from "react";
import type { components } from "../../api/schema";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorText } from "../../components/ui/ErrorText";
import { Spinner } from "../../components/ui/Spinner";
import { useNow } from "../../hooks/useNow";
import { queryClient, useData } from "../../shell/query";
import type { Pin } from "./week";
import { useWeek } from "./weekActions";
import { connectionQuery, lookedAt, postsAt, postsAtTime, signedIn } from "./weekPage";

type Connection = components["schemas"]["PinterestConnectionView"];
type BlockReason = "video" | "unconnected" | "sandbox" | "loading" | null;

const CODE = "font-mono text-[0.92em] px-1.5 py-[1px] rounded-[6px] bg-ink-6";

function blockReason(pin: Pin, conn: Connection | undefined, standard: boolean): BlockReason {
  if (pin.pattern === "video") return "video";
  if (!conn) return "loading";
  if (signedIn(conn, standard ? "production" : "sandbox")) return null;
  return !standard && signedIn(conn, "production") ? "sandbox" : "unconnected";
}

function sandboxError(reason: string): string {
  return /^the sandbox\b|^pinterest\b/i.test(reason) ? reason : `The sandbox refused it: ${reason}`;
}

function PostNowHint({
  pin,
  standard,
  reason,
}: {
  pin: Pin;
  standard: boolean;
  reason: BlockReason;
}) {
  if (reason === "video") {
    return <p className="hint m-0">Videos can&apos;t be tested in the sandbox.</p>;
  }
  if (reason === "unconnected" || reason === "sandbox") {
    const first =
      reason === "sandbox" ? "Sign in to Pinterest's sandbox first" : "Connect Pinterest first";
    return (
      <p className="hint m-0">
        {first}: run <code className={CODE}>etsy-listings pinterest auth</code>.
      </p>
    );
  }
  if (standard) return null;
  const trial = pin.slot_at
    ? `Trial: makes a private test copy in Pinterest's sandbox. The real pin still posts ${postsAt(pin.slot_at)}.`
    : "Trial: makes a private test copy in Pinterest's sandbox.";
  return <p className="hint m-0">{trial}</p>;
}

function PostNowOutcome({
  pin,
  error,
  posting,
  now,
}: {
  pin: Pin;
  error: string;
  posting: boolean;
  now: number;
}) {
  if (posting) return null;
  if (error) return <ErrorText>{error}</ErrorText>;
  if (pin.sandbox?.status === "failed") {
    return <ErrorText>{sandboxError(pin.sandbox.error ?? "unknown error")}</ErrorText>;
  }
  if (pin.sandbox?.status === "made") {
    return (
      <p className="inline-flex gap-1.5 items-center text-sm text-ink-soft m-0">
        <FlaskIcon aria-hidden="true" />
        {`Sandbox test made ${lookedAt(pin.sandbox.at, now)}`}
      </p>
    );
  }
  return null;
}

function confirmBody(pin: Pin): string {
  if (!pin.slot_at) return `It goes on Pinterest at once, on the board ${pin.board}.`;
  return `It goes on Pinterest at once, on the board ${pin.board}, and won't post again ${postsAtTime(pin.slot_at)}.`;
}

/** Post now button and its status line; full-width on a phone pin page. */
export function PostNow({ pin, full = false }: { pin: Pin; full?: boolean }) {
  const { actions } = useWeek();
  const now = useNow();
  const conn = useData(connectionQuery).data;
  const [posting, setPosting] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");

  if (pin.status !== "approved") return null;

  const standard = conn?.access === "standard";
  const reason = blockReason(pin, conn, standard);

  async function send() {
    setConfirming(false);
    setPosting(true);
    setError("");
    try {
      await actions.postNow(pin.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      void queryClient.invalidateQueries({ queryKey: connectionQuery.queryKey });
    } finally {
      setPosting(false);
    }
  }

  const wrap = full
    ? "grid gap-2 justify-items-stretch my-3"
    : "grid gap-2 justify-items-start mt-3";
  const buttonClass = full ? "btn btn-secondary min-h-[48px] justify-center" : "btn btn-secondary";

  return (
    <div className={wrap}>
      <button
        type="button"
        className={buttonClass}
        disabled={reason !== null || posting}
        aria-label={posting ? "Post now" : undefined}
        aria-busy={posting || undefined}
        onClick={() => (standard ? setConfirming(true) : void send())}
      >
        {posting ? <Spinner size={14} /> : <PaperPlaneTiltIcon aria-hidden="true" />}
        {posting ? "Posting…" : "Post now"}
      </button>
      <PostNowHint pin={pin} standard={standard} reason={reason} />
      <PostNowOutcome pin={pin} error={error} posting={posting} now={now} />
      {confirming && (
        <ConfirmDialog
          title="Post this pin now?"
          confirmLabel="Post now"
          onConfirm={() => void send()}
          onCancel={() => setConfirming(false)}
        >
          <p className="m-0">{confirmBody(pin)}</p>
        </ConfirmDialog>
      )}
    </div>
  );
}
