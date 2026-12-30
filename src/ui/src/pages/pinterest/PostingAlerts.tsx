// What of a week's posting waits for the seller without having failed (Pinterest API interactions,
// *Uploads nobody answered for*, *Pins held for their board*).
import { useState } from "react";
import { client, dataOf } from "../../api/client";
import type { components } from "../../api/schema";
import { Alert } from "../../components/ui/Alert";
import { ErrorText } from "../../components/ui/ErrorText";
import { plural } from "../../plural";
import { queryClient } from "../../shell/query";
import { weeksQuery } from "./week";
import { postsAtTime } from "./weekPage";

type Upload = components["schemas"]["UnansweredUploadView"];
type Held = components["schemas"]["HeldPins"];

/** One upload that may be on Pinterest already, until the seller says what became of it. Try again
 * on another upload's failure leaves it as it is. */
export function UnansweredUpload({ week, upload }: { week: string; upload: Upload }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const pins = upload.pins.map((pin) => pin.id);

  async function answer(uploaded: boolean) {
    setSaving(true);
    setError("");
    try {
      const params = { path: { week } };
      const body = { upload: upload.upload, pins, uploaded };
      await dataOf(client.POST("/api/pinterest/weeks/{week}/unanswered", { params, body }));
      await queryClient.invalidateQueries({ queryKey: weeksQuery.queryKey });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Alert tone="warn" className="mb-4">
      <div className="grid gap-2">
        <p className="m-0">
          Upload of {plural(pins.length, "pin")} on {postsAtTime(upload.sent_at)} may already be on
          Pinterest: check your scheduled pins, then confirm.
        </p>
        <ul className="m-0 pl-5">
          {upload.pins.map((pin) => (
            <li key={pin.id}>{pin.title}</li>
          ))}
        </ul>
        <span className="inline-flex flex-wrap gap-2">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={saving}
            onClick={() => void answer(true)}
          >
            They&apos;re scheduled there
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={saving}
            onClick={() => void answer(false)}
          >
            None is there: upload again
          </button>
        </span>
        <p className="hint m-0">
          If only some are there, leave this: the app looks for each pin at its time.
        </p>
        {error && <ErrorText>{error}</ErrorText>}
      </div>
    </Alert>
  );
}

/** Approved pins that can't go up yet, and what to do before it's too late for them. */
export function HeldPins({ held }: { held: Held }) {
  return (
    <Alert tone="warn" className="mb-4">
      <span>
        <strong>{plural(held.pins, "approved pin")} can&apos;t go up yet</strong>
        <br />
        {held.why}. Pinterest needs the upload by {postsAtTime(held.upload_by)}.
      </span>
    </Alert>
  );
}
