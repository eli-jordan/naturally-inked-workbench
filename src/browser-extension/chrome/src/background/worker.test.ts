import { describe, expect, it, vi } from "vitest";
import { AppTooOld, NotCustomOrder, StaleExtension, appClient, type AppClient, type CapturedMessage } from "../api";
import { RECEIPT, buyer, fakeApp, seller } from "./fake-app";
import { restoreIds, runHourly, runSendWatch, type HourlyDeps, type TabResults } from "./hourly";
import { memoryStore } from "./store";
import { checkForUpdate, type UpdateCheck, type UpdateDeps } from "./updates";

describe("app client", () => {
  /** The extension's build b1, with an app that gives every request this answer. */
  function client(status: number, body: unknown) {
    const fetcher = vi.fn<typeof fetch>(async () => new Response(JSON.stringify(body), { status }));
    return { app: appClient("http://localhost:8000/", "b1", fetcher), requests: fetcher.mock.calls };
  }

  it("asks each route at the app's address, saying its build unless it asks for the version", async () => {
    const { app, requests } = client(200, {});

    await app.version();
    await app.order(RECEIPT, "proof");
    await app.needsYou();
    await app.shipByNote(1, 1798498740);
    await app.shipByMoved(1, 1798498740);
    await app.sent({ receipt: 1, message_id: "m", kind: null, text: "", at: null });
    await app.health({ page: "inbox", messages: 0 });
    await app.image("/api/orders/1/proof-design/v1");
    await app.attachment(RECEIPT, "1", "https://i.etsystatic.com/biscuit.jpg", new Blob(["jpeg"]));

    expect(requests.map(([url, init]) => [url, new Headers(init?.headers).get("X-Extension-Version")])).toEqual([
      ["http://localhost:8000/api/extension/version", null],
      [`http://localhost:8000/api/extension/orders/${RECEIPT}?message=proof`, "b1"],
      ["http://localhost:8000/api/extension/needs-you", "b1"],
      ["http://localhost:8000/api/extension/orders/1/ship-by?to=1798498740", "b1"],
      ["http://localhost:8000/api/extension/orders/1/ship-by", "b1"],
      ["http://localhost:8000/api/extension/sent", "b1"],
      ["http://localhost:8000/api/extension/health", "b1"],
      ["http://localhost:8000/api/orders/1/proof-design/v1", null],
      ["http://localhost:8000/api/extension/attachments", "b1"],
    ]);
    expect(requests[4]![1]).toMatchObject({ method: "POST", body: '{"to":1798498740}' });
    expect(Object.fromEntries(requests[8]![1]!.body as FormData)).toEqual({
      receipt: String(RECEIPT),
      message_id: "1",
      url: "https://i.etsystatic.com/biscuit.jpg",
      image: expect.any(Blob),
    });
  });

  const stale = { message: "Extension out of date, reloading", expected: "b2", got: "b1" };
  it.each<[string, number, unknown, Error]>([
    ["a stale build", 409, stale, new StaleExtension(stale)],
    ["the app's own refusal", 409, "order 1: cannot leave approved", new Error("order 1: cannot leave approved")],
    ["an order that isn't custom", 404, "no custom order 1", new NotCustomOrder("/api/extension/orders/1")],
    ["an app without the route", 404, "Not Found", new AppTooOld()],
    ["an app with only another method there", 405, undefined, new AppTooOld()],
  ])("tells %s from the other refusals", async (_what, status, detail, error) => {
    await expect(client(status, { detail }).app.order(1)).rejects.toStrictEqual(error);
  });
});

describe("staying on the app's build", () => {
  const NOW = 1_000_000;

  /** The check by a loaded b1 whose app has b2, and whether it reloaded. */
  async function check(over: Partial<UpdateDeps> = {}) {
    const reload = vi.fn();
    const deps = { app: fakeApp().app, store: memoryStore(), loaded: "b1", now: () => NOW, reload, busy: () => false };
    return { found: await checkForUpdate({ ...deps, ...over }), reloaded: reload.mock.calls.length > 0 };
  }
  const appWith = (version: AppClient["version"]) => ({ app: fakeApp({ version }).app });

  it.each<[string, UpdateCheck, Partial<UpdateDeps>]>([
    ["the app has another build", "reloading", {}],
    ["the app has this one", "current", { loaded: "b2" }],
    ["there is no build yet", "current", appWith(async () => ({ version: null, simulator: false }))],
    ["the app can't be reached", "unknown", appWith(() => Promise.reject(new TypeError("Failed to fetch")))],
    ["an Insert proof is in progress", "deferred", { busy: () => true }],
  ])("when %s, is %s", async (_when, found, over) => {
    expect(await check(over)).toEqual({ found, reloaded: found === "reloading" });
  });

  it("doesn't reload in a loop when a reload didn't bring the app's build", async () => {
    const store = memoryStore();
    await check({ store });
    expect((await check({ store, now: () => NOW + 60_000 })).found).toBe("current");
    expect((await check({ store, now: () => NOW + 11 * 60_000 })).found).toBe("reloading");
  });
});

describe("the hourly check", () => {
  const NOW = 36_000_000;
  const ETSY = "https://www.etsy.com/messages/all";
  const refresh = (url: string) => `${url}#studio-assist-refresh`;
  const restore = (url: string) => `${url}#studio-assist-restore`;
  const thread = (id: string) => refresh(`https://www.etsy.com/messages/${id}`);

  /** An inbox page's conversations, those ending in `*` unread. */
  const page = (conversations: string, nextPage: string | null = null): TabResults["inbox"] => ({
    rows: conversations.split(" ").map((id) => ({ conversationId: id.replace("*", ""), unread: id.endsWith("*") })),
    nextPage,
  });

  /** A background tab whose content script reports what each Etsy page shows: the inbox's pages by
   * address, and conversations by id. */
  function fakeEtsy(inboxes: Record<string, TabResults["inbox"]>, threads: Record<string, TabResults["thread"]> = {}) {
    const visits: string[] = [];
    const deps = {
      store: memoryStore(),
      now: () => NOW,
      tabs: {
        open: async (url) => {
          visits.push(url);
          return 7;
        },
        go: async (_tab, url) => void visits.push(url),
        close: vi.fn(async () => {}),
      },
      next: async (_tab, kind) => {
        await Promise.resolve();
        const [url = "", asked] = visits.at(-1)!.split("#studio-assist-");
        const shown = { inbox: inboxes[url], thread: threads[url.split("/").at(-1)!], restore: { ok: true, results: {} } };
        return (asked === (kind === "restore" ? "restore" : "refresh") && (shown[kind] as never)) || null;
      },
      capture: vi.fn(async (_receipt: number | null, messages: CapturedMessage[]) => ({ recorded: messages.map((m) => m.id), sent: [], notCustom: false })),
      health: vi.fn(async () => {}),
      ready: vi.fn(async () => {}),
      inbox: ETSY,
    } satisfies HourlyDeps;
    return { deps, visits };
  }

  it("captures every conversation, read ones too, and restores the original unread marks", async () => {
    const { deps, visits } = fakeEtsy(
      { [ETSY]: page("11* 12 13*") },
      {
        11: { receipt: RECEIPT, messages: [buyer("1"), seller("s1"), buyer("2")] },
        12: { receipt: RECEIPT, messages: [seller("s2")], historyPending: false },
        13: { receipt: null, messages: [buyer("9")] },
      },
    );

    const result = await runHourly(deps);

    expect(visits).toEqual([refresh(ETSY), thread("11"), thread("12"), thread("13"), restore(ETSY)]);
    expect(deps.health).toHaveBeenCalledWith({ page: "inbox", messages: 0, conversations: 3 });
    expect(deps.capture.mock.calls).toEqual([
      [RECEIPT, [buyer("1"), seller("s1"), buyer("2")], "11", false],
      [RECEIPT, [seller("s2")], "12", true],
      [null, [buyer("9")], "13", false],
    ]);
    expect(await restoreIds(deps.store)).toEqual(["11", "13"]);
    expect(result).toEqual({ at: NOW, unread: 2, opened: 3, replies: 3, restored: true });
    expect(await deps.store.get("lastHourly")).toEqual(result);
    expect(deps.tabs.close).toHaveBeenCalledWith(7);
  });

  it("goes on to a buyer simulator's next inbox page, and restores the marks there", async () => {
    const inbox = "http://localhost:8100/messages";
    const { deps, visits } = fakeEtsy(
      { [inbox]: page("11", `${inbox}?page=2`), [`${inbox}?page=2`]: page("12*", inbox) },
      { 11: { receipt: RECEIPT, messages: [] }, 12: { receipt: RECEIPT, messages: [buyer("2")] } },
    );

    const result = await runHourly({ ...deps, inbox });

    expect(visits).toEqual([
      refresh(inbox),
      refresh(`${inbox}/11`),
      refresh(`${inbox}?page=2`),
      refresh(`${inbox}/12`),
      restore(`${inbox}?page=2`),
    ]);
    expect(result).toMatchObject({ opened: 2, unread: 1, replies: 1, restored: true });
  });

  it("marks the conversations unread again when a capture fails, and carries on", async () => {
    const shown = { receipt: RECEIPT, messages: [buyer("1")] };
    const { deps, visits } = fakeEtsy({ [ETSY]: page("11* 13*") }, { 11: shown, 13: shown });
    deps.capture.mockRejectedValueOnce(new Error("The app isn't reachable"));

    const result = await runHourly(deps);

    expect(visits.at(-1)).toBe(restore(ETSY));
    expect(deps.capture).toHaveBeenCalledTimes(2);
    expect(await restoreIds(deps.store)).toEqual(["11", "13"]);
    expect(result).toMatchObject({ opened: 2, restored: true, error: "The app isn't reachable" });
  });

  it("opens no Etsy tab when the app can't take the check", async () => {
    const { deps, visits } = fakeEtsy({});
    deps.ready.mockRejectedValueOnce(new AppTooOld());

    expect((await runHourly(deps)).error).toMatch(/Update and restart the app/);
    expect(visits).toEqual([]);
    expect(await deps.store.get("hourlyRunning")).toBeUndefined();
  });

  it("reports an inbox that never loaded and closes its tab", async () => {
    const { deps } = fakeEtsy({});
    expect((await runHourly(deps)).error).toBe("The Etsy inbox didn't load: signed out, or Etsy changed its page.");
    expect(deps.tabs.close).toHaveBeenCalledWith(7);
    expect(await deps.store.get("hourlyRunning")).toBe(0);
  });

  describe("after a send the extension couldn't see", () => {
    const sent = { receipt: RECEIPT, messages: [seller("s")], historyPending: false };
    const threads = { 21: sent, 22: sent, 23: sent, 24: sent, 99: sent };

    it("checks only the inbox's newest threads while the order's conversation is unknown", async () => {
      const { deps, visits } = fakeEtsy({ [ETSY]: page("21 22* 23 24 25") }, threads);

      const result = await runSendWatch(deps, { conversations: [], new_conversation: true });

      expect(visits).toEqual([refresh(ETSY), thread("21"), thread("22"), thread("23"), restore(ETSY)]);
      expect(result).toMatchObject({ opened: 3, unread: 1, restored: true });
      expect(await deps.store.get("lastHourly")).toBeUndefined();
    });

    it("checks a known conversation, even one off the inbox's first page", async () => {
      const { deps, visits } = fakeEtsy({ [ETSY]: page("21 22* 23 24 25") }, threads);

      await runSendWatch(deps, { conversations: [24, 99], new_conversation: false });

      expect(visits).toEqual([refresh(ETSY), thread("24"), thread("99")]);
    });

    it("opens nothing when no send is watched, or a check is already running", async () => {
      const { deps, visits } = fakeEtsy({});

      expect(await runSendWatch(deps, { conversations: [], new_conversation: false })).toBeNull();
      await deps.store.set("hourlyRunning", NOW - 1);
      expect(await runSendWatch(deps, { conversations: [5], new_conversation: false })).toMatchObject({
        skipped: "A check is already running",
      });
      expect(visits).toEqual([]);
    });
  });
});
