// The worker's side of an approved send (ADR-0080): claim, open the tab, hand the tab its job,
// report and close; and a tab that never reports given up at a later poll.
import { describe, expect, it } from "vitest";
import { CLAIM, RECEIPT, approvedSend as send, fakeApp, seller } from "./fake-app";
import { GAVE_UP, NEVER_LOADED, OUTBOX_TAB_MS, STOPPED, jobFor, outboxDone, outboxPressing, outboxRunning, startOutbox, type OutboxDeps } from "./outbox";
import { ETSY } from "../etsy/send";
import { memoryStore } from "./store";

const TAB = 7;
const NEXT = send({ receipt: 2 });

/** The worker on a clock the test moves, with what it asked of the app and of Chrome in order. */
function setup(overrides: Parameters<typeof fakeApp>[0] = {}) {
  const { app, calls } = fakeApp(overrides);
  const clock = { now: 1_000_000 };
  const deps: OutboxDeps = {
    app,
    store: memoryStore(),
    now: () => clock.now,
    tabs: {
      open: async (url) => {
        calls.push(["open", url]);
        return TAB;
      },
      close: async (tab) => void calls.push(["close", tab]),
    },
    capture: async (...captured) => void calls.push(["capture", captured]),
    etsy: ETSY,
  };
  return { deps, calls, clock };
}

/** The same with a message on its way: claimed, and its tab open. */
async function sending(overrides: Parameters<typeof fakeApp>[0] = {}) {
  const worker = setup(overrides);
  await startOutbox(worker.deps, [send()]);
  worker.calls.length = 0;
  return worker;
}

describe("an approved send", () => {
  it("opens its page once claimed, and goes as the claim answers it, not as the poll listed it", async () => {
    const edited = send({ text: "Hi Hannah, it shipped today." });
    const { deps, calls } = setup({ outboxClaim: async () => ({ send: edited, claim: CLAIM }) });

    expect(await startOutbox(deps, [send()])).toBe(RECEIPT);

    expect(calls).toEqual([["open", `https://www.etsy.com/messages/1489203317#studio-assist-outbox=${RECEIPT}`]]);
    expect(await jobFor(deps, TAB)).toMatchObject({ send: edited, claim: CLAIM, from: "conversation", pressed: false });
  });

  it("goes one at a time, past any the app refuses", async () => {
    const { deps, calls } = setup({
      outboxClaim: async (receipt) => {
        if (receipt === RECEIPT) throw new Error("This order has no approved message due to send.");
        return { send: send({ receipt }), claim: CLAIM };
      },
    });
    const poll = () => startOutbox(deps, [send(), NEXT]);

    expect(await startOutbox(deps, [send()])).toBeNull();
    expect(await Promise.all([poll(), poll()])).toEqual([2, null]);
    expect(calls).toHaveLength(1);
  });

  it("belongs to its own tab and claim, and is marked for a reload once pressed", async () => {
    const { deps, calls } = await sending();

    expect([await jobFor(deps, 8), await jobFor(deps, undefined)]).toEqual([null, null]);
    expect(await outboxPressing(deps, 8, CLAIM)).toBe(false);
    expect(await outboxPressing(deps, TAB, "claim-0")).toBe(false);
    await outboxDone(deps, 8, { ok: true, message: null, messages: [] });
    expect(calls).toEqual([]);

    expect(await jobFor(deps, TAB)).toMatchObject({ claim: CLAIM, pressed: false });
    expect(await outboxPressing(deps, TAB, CLAIM)).toBe(true);
    expect(await jobFor(deps, TAB)).toMatchObject({ claim: CLAIM, pressed: true });
  });

  it("runs in a buyer simulator beside Etsy's own, holding back a reload until both end", async () => {
    const { deps } = await sending();
    const simulator = { ...deps, etsy: "http://localhost:8100" };
    const running = () => outboxRunning(deps.store, deps.now());

    expect(await startOutbox(simulator, [NEXT])).toBe(2);

    expect((await jobFor(deps, TAB))?.send.receipt).toBe(RECEIPT);
    for (const shop of [deps, simulator]) {
      expect(await running()).toBe(true);
      await outboxDone(shop, TAB, { ok: true, message: null, messages: [] });
      expect(await jobFor(shop, TAB)).toBeNull();
    }
    expect(await running()).toBe(false);
  });

  it("reports what the tab read back, and records the thread though the app refuses the report", async () => {
    const heard: unknown[] = [];
    const { deps, calls } = await sending({
      outboxSent: async (receipt, body) => {
        heard.push({ receipt, ...body });
        throw new Error("This send was given up.");
      },
    });
    const message = { ...seller("seller-abc", "Hi Hannah"), at: "2026-12-03T11:58:00.000Z" };

    await outboxDone(deps, TAB, { ok: true, message, messages: [message] }, "1489203317");

    expect(heard).toEqual([{ receipt: RECEIPT, claim: CLAIM, message_id: message.id, text: message.text, at: message.at }]);
    expect(calls).toEqual([["capture", [RECEIPT, [message], "1489203317"]], ["close", TAB]]);
    expect(await startOutbox(deps, [NEXT])).toBe(2);
  });

  it("tells an app that was restarting at the next poll, before the next send", async () => {
    let up = false;
    const heard: unknown[] = [];
    const { deps, calls } = await sending({
      outboxSent: async (receipt, body) => {
        if (!up) throw new TypeError("Failed to fetch");
        heard.push({ receipt, ...body });
      },
    });
    await outboxDone(deps, TAB, { ok: true, message: null, messages: [] });
    expect(calls).toEqual([["close", TAB]]);
    expect(await jobFor(deps, TAB)).toBeNull();
    expect(await startOutbox(deps, [NEXT])).toBeNull();
    up = true;

    expect(await startOutbox(deps, [NEXT])).toBe(2);

    expect(heard).toEqual([{ receipt: RECEIPT, claim: CLAIM, text: "" }]);
  });

  it.each<[string, string, boolean, (deps: OutboxDeps) => Promise<unknown>]>([
    ["maybe sent when its tab pressed", GAVE_UP, true, (deps) => outboxPressing(deps, TAB, CLAIM)],
    ["not sent when its page took the job but never pressed", STOPPED, false, (deps) => jobFor(deps, TAB)],
    ["not sent when its page never asked for the job", NEVER_LOADED, false, async () => {}],
  ])("is given up at a later poll as %s", async (_how, error, maybe_sent, before) => {
    const { deps, calls, clock } = await sending();
    await before(deps);
    clock.now += OUTBOX_TAB_MS;
    expect(await jobFor(deps, TAB)).toBeNull();
    expect(await outboxPressing(deps, TAB, CLAIM)).toBe(false);

    expect(await startOutbox(deps, [])).toBeNull();

    expect(calls.slice(0, 2)).toEqual([["outboxFailed", { receipt: RECEIPT, claim: CLAIM, error, maybe_sent }], ["close", TAB]]);
  });

  it("fails without a press when Chrome won't open the tab", async () => {
    const { deps, calls } = setup();
    deps.tabs.open = async () => {
      throw new Error("no window");
    };

    await startOutbox(deps, [send()]);

    expect(calls.at(-1)).toEqual([
      "outboxFailed",
      { receipt: RECEIPT, claim: CLAIM, error: "Chrome didn't open Etsy: no window", maybe_sent: false },
    ]);
  });
});
