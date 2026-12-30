// A live post Pinterest gave no answer to and the app couldn't settle: only the seller can say
// whether it is there, and which pin it is (Pinterest API interactions, *Post now*).
import { useState } from "react";
import { client, dataOf } from "../../api/client";
import { ErrorText } from "../../components/ui/ErrorText";
import { queryClient } from "../../shell/query";
import { type Pin, weeksQuery } from "./week";
import { postsAtTime } from "./weekPage";

const addressOf = (id: string) => `https://www.pinterest.com/pin/${id}/`;

export function AskPosted({ pin }: { pin: Pin }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [address, setAddress] = useState("");
  const candidates = pin.candidates ?? [];
  // A posted pin is asked about only because several could be it, so the server needs to hear which.
  const needsAddress = pin.status === "posted";

  async function answer(posted: boolean, there?: string) {
    setSaving(true);
    setError("");
    try {
      const params = { path: { pin: pin.id } };
      const body = there ? { posted, address: there } : { posted };
      await dataOf(client.POST("/api/pinterest/pins/{pin}/posted", { params, body }));
      await queryClient.invalidateQueries({ queryKey: weeksQuery.queryKey });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="pp-posting">
      <p className="hint m-0 text-warning-ink">{pin.ask_posted}.</p>
      {candidates.length > 0 && (
        <ul className="m-0 pl-0 list-none grid gap-2">
          {candidates.map(({ id, created_at }) => (
            <li key={id} className="inline-flex flex-wrap items-center gap-2">
              <a href={addressOf(id)} target="_blank" rel="noreferrer">
                {created_at ? `Pinned ${postsAtTime(created_at)}` : `Pin ${id}`}
              </a>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={saving}
                onClick={() => void answer(true, addressOf(id))}
              >
                It&apos;s this one
              </button>
            </li>
          ))}
        </ul>
      )}
      <input
        className="input"
        value={address}
        aria-label="The pin's address on Pinterest"
        placeholder={needsAddress ? addressOf("…") : `${addressOf("…")} (optional)`}
        onChange={(e) => setAddress(e.target.value)}
      />
      <span className="inline-flex flex-wrap gap-2">
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          disabled={saving || (needsAddress && !address.trim())}
          onClick={() => void answer(true, address.trim())}
        >
          It&apos;s on Pinterest
        </button>
        {pin.status !== "posted" && (
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={saving}
            onClick={() => void answer(false)}
          >
            It isn&apos;t there
          </button>
        )}
      </span>
      {error && <ErrorText>{error}</ErrorText>}
    </div>
  );
}
