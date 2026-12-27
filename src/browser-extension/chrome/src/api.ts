// The app's extension endpoints (PR 14), typed from the SPA's generated OpenAPI schema so a
// changed route or field fails `npm run typecheck` (technical design, *Chrome extension*).
// Only the service worker calls the app: a content script's fetch carries etsy.com's origin
// and runs into CORS and Local Network Access (spike 6).
import type { components, paths } from "../../../ui/src/api/schema";

type Schemas = components["schemas"];
export type ExtensionOrder = Schemas["ExtensionOrder"];
export type CapturedMessage = Schemas["CapturedMessage"];
export type CaptureReport = Schemas["CaptureReport"];
export type MessageKind = Schemas["PanelMessage"]["kind"];
export type NeedsYouOrder = Schemas["NeedsYouOrder"];
export type OutboxSend = Schemas["OutboxSend"];
export type OutboxSent = Schemas["OutboxSent"];
export type OutboxFailed = Schemas["OutboxFailed"];
type Stale = Schemas["StaleExtension"]["detail"];

type Json<R> = R extends { content: { "application/json": infer B } } ? B : never;
/** What a route answers: nothing for a 204. */
type Ok<Op> = Op extends { responses: { 200: infer R } } ? Json<R> : undefined;
type Body<P extends keyof paths> = paths[P]["post"] extends {
  requestBody: { content: { "application/json": infer B } };
}
  ? B
  : Record<string, never>;
type OrderOp = paths["/api/extension/orders/{receipt}"]["get"];
type OrderQuery = NonNullable<OrderOp["parameters"]["query"]>;

export const VERSION_HEADER = "X-Extension-Version";
export const DEFAULT_APP_URL = "http://localhost:8000";
export const MESSAGE_KINDS: readonly MessageKind[] = [
  "proof",
  "revised-proof",
  "extra-revised-proof",
  "extra-revision-price",
  "photo-request",
  "reminder",
  "printing-notice",
  // Follow-ups, which every Etsy order can get
  "ship-by-extended",
  "shipped",
  "delivered",
  "review-request",
];

/** 409: the app has another build of the extension; reload to it (extension-updates.md). */
export class StaleExtension extends Error {
  constructor(readonly detail: Stale) {
    super(detail.message);
  }
}

function isStale(detail: unknown): detail is Stale {
  return typeof detail === "object" && detail !== null && "expected" in detail;
}

/** The app answers without the extension's routes: it needs updating. */
export class AppTooOld extends Error {
  constructor() {
    super("The app doesn't have the extension's routes yet. Update and restart the app.");
  }
}

/** 404: the receipt isn't a custom order the app knows. */
export class NotCustomOrder extends Error {}

export type AppClient = ReturnType<typeof appClient>;

export function appClient(base: string, build: string, fetcher: typeof fetch = fetch) {
  const root = base.replace(/\/+$/, "");

  async function call<T>(path: string, init: RequestInit = {}, checked = true): Promise<T> {
    const headers = new Headers(init.headers);
    if (checked) headers.set(VERSION_HEADER, build);
    const res = await fetcher(root + path, { ...init, headers, cache: "no-store" });
    if (res.status === 409 && checked) {
      // A route's own refusal is a 409 too; only the build check's names the build expected.
      const { detail } = (await res.json()) as { detail?: unknown };
      if (isStale(detail)) throw new StaleExtension(detail);
      throw new Error(typeof detail === "string" ? detail : `${path}: HTTP 409`);
    }
    if (res.status === 404) {
      // FastAPI's own 404 for a route it lacks: an app from before these routes.
      const { detail } = (await res.json().catch(() => ({}))) as { detail?: unknown };
      if (detail === "Not Found") throw new AppTooOld();
      throw new NotCustomOrder(path);
    }
    if (res.status === 405) throw new AppTooOld();
    if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
    if (res.status === 204) return undefined as T;
    return (await res.json()) as T;
  }

  // A route the schema lacks fails the type check, here and in what it takes and answers.
  function get<P extends keyof paths>(path: P, receipt = 0, query = "") {
    return call<Ok<paths[P]["get"]>>(at(path, receipt) + query);
  }

  function post<P extends keyof paths>(path: P, body: Body<P>, receipt = 0) {
    return call<Ok<paths[P]["post"]>>(at(path, receipt), {
      method: "POST",
      body: JSON.stringify(body),
      headers: { "Content-Type": "application/json" },
    });
  }

  return {
    version: () => call<Ok<paths["/api/extension/version"]["get"]>>("/api/extension/version", {}, false),
    order: (receipt: number, message?: OrderQuery["message"]) =>
      get("/api/extension/orders/{receipt}", receipt, message ? `?message=${message}` : ""),
    /** The orders waiting on the seller, for the popup. */
    needsYou: () => get("/api/extension/needs-you"),
    /** What to check this minute after sends the extension couldn't see (a phone's). */
    sendWatch: () => get("/api/extension/send-watch"),
    /** The note for Etsy's ship-by dialog, for the new date `to`. */
    shipByNote: (receipt: number, to: number) => get("/api/extension/orders/{receipt}/ship-by", receipt, `?to=${to}`),
    /** The seller moved the order's ship-by date to `to` on Etsy. */
    shipByMoved: (receipt: number, to: number) => post("/api/extension/orders/{receipt}/ship-by", { to }, receipt),
    messages: (body: Body<"/api/extension/messages">) => post("/api/extension/messages", body),
    sent: (body: Body<"/api/extension/sent">) => post("/api/extension/sent", body),
    health: (body: Body<"/api/extension/health">) => post("/api/extension/health", body),
    /** A buyer's photo, downloaded from Etsy, for the order's message `messageId`. */
    attachment(receipt: number, messageId: string, url: string, image: Blob) {
      const form = new FormData();
      form.append("receipt", String(receipt));
      form.append("message_id", messageId);
      form.append("url", url);
      form.append("image", image, "attachment");
      const path = "/api/extension/attachments";
      return call<Ok<paths[typeof path]["post"]>>(path, { method: "POST", body: form });
    },
    /** Starts sending the order's approved message, answered as it reads now; refused (409)
     * unless it is still approved, so it goes once. */
    outboxClaim: (receipt: number) => post("/api/extension/outbox/{receipt}/claim", {}, receipt),
    /** The approved message, read back from the conversation; none for a ship-by date. */
    outboxSent: (receipt: number, body: OutboxSent) => post("/api/extension/outbox/{receipt}/sent", body, receipt),
    outboxFailed: (receipt: number, body: OutboxFailed) =>
      post("/api/extension/outbox/{receipt}/failed", body, receipt),
    async image(path: string) {
      const res = await fetcher(new URL(path, root + "/").toString(), { cache: "no-store" });
      if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
      return res.blob();
    },
  };
}

const at = (path: keyof paths, receipt: number) => path.replace("{receipt}", String(receipt));
