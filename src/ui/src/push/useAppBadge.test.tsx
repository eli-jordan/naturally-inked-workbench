import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fakeApi } from "../test/api";
import { serveOrders } from "../test/orders";
import { type FakePush, installPush } from "../test/push";
import { announcePushChanged } from "./support";
import { useAppBadge } from "./useAppBadge";

const MINUTE = 60_000;

let fake: FakePush;
beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }));
afterEach(() => {
  vi.useRealTimers();
  fake.uninstall();
});

const loads = () => fakeApi().sent("GET", "/api/orders").length;
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const comeBack = () => act(async () => void window.dispatchEvent(new Event("focus")));

it("follows the needs-you count each time the app comes back, clearing it at 0", async () => {
  fake = installPush({ permission: "granted", subscribed: true });
  serveOrders({ needs_you: 4 });
  renderHook(() => useAppBadge());
  await waitFor(() => expect(fake.setAppBadge).toHaveBeenLastCalledWith(4));
  serveOrders({ needs_you: 2 });
  await comeBack();
  await waitFor(() => expect(fake.setAppBadge).toHaveBeenLastCalledWith(2));
  serveOrders({ needs_you: 0 });
  await comeBack();
  await waitFor(() => expect(fake.clearAppBadge).toHaveBeenCalled());
});

it("clears a badge a push set, though the app's own count was 0 all along", async () => {
  fake = installPush({ where: "mac-app", permission: "granted", subscribed: true });
  serveOrders({ needs_you: 0 });
  renderHook(() => useAppBadge());
  await waitFor(() => expect(fake.clearAppBadge).toHaveBeenCalled());
  // The service worker sets the badge to 1 here; the order is dealt with on the phone.
  fake.clearAppBadge.mockClear();
  await comeBack();
  await waitFor(() => expect(fake.clearAppBadge).toHaveBeenCalled());
});

it("waits for the count to load rather than clearing the badge first", async () => {
  fake = installPush({ permission: "granted", subscribed: true });
  fakeApi().on("GET", "/api/orders", () => new Promise<never>(() => undefined));
  renderHook(() => useAppBadge());
  await pass(0);
  expect(fake.clearAppBadge).not.toHaveBeenCalled();
  expect(fake.setAppBadge).not.toHaveBeenCalled();
});

it("sets the badge when push turns on", async () => {
  fake = installPush({ permission: "granted" });
  serveOrders({ needs_you: 3 });
  renderHook(() => useAppBadge());
  await waitFor(() => expect(loads()).toBe(1));
  await pass(0);
  expect(fake.setAppBadge).not.toHaveBeenCalled();
  await fake.subscribe();
  act(() => announcePushChanged());
  await waitFor(() => expect(fake.setAppBadge).toHaveBeenCalledWith(3));
});

it("never touches the badge from a browser tab", async () => {
  fake = installPush({ where: "desktop", permission: "granted", subscribed: true });
  serveOrders({ needs_you: 5 });
  renderHook(() => useAppBadge());
  await pass(MINUTE);
  expect(loads()).toBe(1);
  expect(fake.setAppBadge).not.toHaveBeenCalled();
  expect(fake.clearAppBadge).not.toHaveBeenCalled();
});

describe("while the app stays behind other windows", () => {
  afterEach(() => void vi.restoreAllMocks());

  it("checks every minute in the installed desktop app", async () => {
    fake = installPush({ where: "mac-app", permission: "granted", subscribed: true });
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    serveOrders({ needs_you: 1 });
    renderHook(() => useAppBadge());
    await waitFor(() => expect(fake.setAppBadge).toHaveBeenLastCalledWith(1));
    serveOrders({ needs_you: 0 });
    await pass(MINUTE);
    await waitFor(() => expect(fake.clearAppBadge).toHaveBeenCalled());
  });

  it.each([
    ["on an iPhone, which would spend mobile data", { where: "home-screen", subscribed: true }],
    ["with notifications off", { where: "mac-app", subscribed: false }],
  ] as const)("checks nothing %s", async (_when, device) => {
    fake = installPush({ ...device, permission: "granted" });
    serveOrders({ needs_you: 1 });
    renderHook(() => useAppBadge());
    await waitFor(() => expect(loads()).toBe(1));
    await pass(3 * MINUTE);
    expect(loads()).toBe(1);
  });
});
