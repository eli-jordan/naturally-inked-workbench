// A live post Pinterest gave no answer to and the app couldn't settle: only the seller can say
// whether it is there (Pinterest API interactions, *Post now*).
import { useState } from "react";
import { client, dataOf } from "../../api/client";
import { ErrorText } from "../../components/ui/ErrorText";
import { queryClient } from "../../shell/query";
import { type Pin, weeksQuery } from "./week";

export function AskPosted({ pin }: { pin: Pin }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function answer(posted: boolean) {
    setSaving(true);
    setError("");
    try {
      const params = { path: { pin: pin.id } };
      await dataOf(client.POST("/api/pinterest/pins/{pin}/posted", { params, body: { posted } }));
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
      <span className="inline-flex flex-wrap gap-2">
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          disabled={saving}
          onClick={() => void answer(true)}
        >
          It&apos;s on Pinterest
        </button>
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          disabled={saving}
          onClick={() => void answer(false)}
        >
          It isn&apos;t there
        </button>
      </span>
      {error && <ErrorText>{error}</ErrorText>}
    </div>
  );
}
