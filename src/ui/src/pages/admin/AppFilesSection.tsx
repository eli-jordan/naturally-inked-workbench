import { useState } from "react";
import { downloadAgain, lastDownloaded } from "../../appFiles/appFiles";
import { Alert } from "../../components/ui/Alert";
import { Spinner } from "../../components/ui/Spinner";
import { clock, dayMonth } from "../../dates";
import { errorMessage } from "../../errors";
import { deviceName } from "../../push/support";
import { useData } from "../../shell/query";
import { Panel } from "./Panel";

/** Admin → App files (ADR-0081): when this device last downloaded the app, and the button that
 * clears what it keeps and downloads it again. */
export function AppFilesSection() {
  const kept = useData({ queryKey: ["app-files"], queryFn: lastDownloaded, staleTime: 0 });
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState("");
  const clear = async () => {
    setBusy(true);
    setFailed("");
    try {
      await downloadAgain();
      window.location.reload();
    } catch (failure) {
      setFailed(errorMessage(failure));
      setBusy(false);
    }
  };
  return (
    <Panel
      id="app-files"
      title="App files"
      lede="A phone, or any computer but the one the app runs on, keeps a copy of the app so it opens without waiting for the network. After an update, it opens once more in the version before."
    >
      {kept.data && (
        <p className="mb-3 text-base">
          {`This ${deviceName()}'s copy was downloaded on ${dayMonth(kept.data)} at ${clock(kept.data)}.`}
        </p>
      )}
      {failed && (
        <Alert tone="warn" className="mb-3">
          <span>{`${failed} The app still works, and downloads what it needs as you go.`}</span>
        </Alert>
      )}
      <button
        type="button"
        className="btn btn-secondary"
        disabled={busy}
        onClick={() => void clear()}
      >
        {busy ? (
          <>
            <Spinner /> Downloading…
          </>
        ) : (
          "Clear and download again"
        )}
      </button>
      <p className="hint mt-2">
        Clears the app's files and pictures on this device only, then reloads the page. Listings,
        orders and notifications aren't touched.
      </p>
    </Panel>
  );
}
