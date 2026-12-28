import { client } from "../api/client";

/** The names `public/sw.js` gives the versions it keeps, and the page each ends with. */
const VERSION = "app-";
const PAGE = "/index.html";
/** The whole app is about 600 KB; past this the connection has gone. */
const GIVE_UP_MS = 90_000;

/** When this device last downloaded a whole version of the app, or null when it keeps none:
 * on the PC the app runs on, or in a browser without service workers. */
export async function lastDownloaded(): Promise<Date | null> {
  if (!("caches" in window)) return null;
  const names = (await caches.keys()).filter((name) => name.startsWith(VERSION)).reverse();
  for (const name of names) {
    const page = await (await caches.open(name)).match(PAGE);
    const at = page?.headers.get("Date");
    if (at) return new Date(at);
  }
  return null;
}

/** Empties this browser's cache of the app and downloads the app again. The page goes on
 * showing the old one until it is reloaded. */
export async function downloadAgain(): Promise<void> {
  await client.POST("/api/app-files/clear");
  const worker = (await navigator.serviceWorker?.getRegistration())?.active;
  if (worker) await answerOf(worker);
}

function answerOf(worker: ServiceWorker): Promise<void> {
  const { port1, port2 } = new MessageChannel();
  return new Promise<void>((resolve, reject) => {
    const failed = () => reject(new Error("The download didn't finish."));
    const timer = window.setTimeout(failed, GIVE_UP_MS);
    port1.onmessage = ({ data }: MessageEvent<{ ok: boolean }>) => {
      window.clearTimeout(timer);
      if (data.ok) resolve();
      else failed();
    };
    worker.postMessage({ type: "download-again" }, [port2]);
  }).finally(() => port1.close());
}
