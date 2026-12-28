import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type FakeApi, fakeApi, refusal } from "../../test/api";
import { AppFilesSection } from "./AppFilesSection";

// The files themselves, and the reload once they are here, are tested in a real browser
// (tests/browser/test_app_files_browser.py): jsdom has neither a service worker nor its caches.

let server: FakeApi;
/** What the worker answers the page's request with. */
let answer: { ok: boolean };

beforeEach(() => {
  server = fakeApi();
  server.on("POST", "/api/app-files/clear", () => new Response(null, { status: 204 }));
  answer = { ok: false };
  const active = {
    postMessage: (_message: unknown, [port]: MessagePort[]) => port?.postMessage(answer),
  };
  vi.stubGlobal("navigator", {
    userAgent: "iPhone",
    serviceWorker: { getRegistration: async () => ({ active }) },
  });
});
afterEach(() => vi.unstubAllGlobals());

const press = () =>
  userEvent.click(screen.getByRole("button", { name: "Clear and download again" }));

describe("clearing the app's files", () => {
  it("says so when the download stops, and can be pressed again", async () => {
    render(<AppFilesSection />);
    await press();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The download didn't finish. The app still works, and downloads what it needs as you go.",
    );
    expect(server.taken.map(({ method, path }) => `${method} ${path}`)).toEqual([
      "POST /api/app-files/clear",
    ]);
    expect(screen.getByRole("button", { name: "Clear and download again" })).toBeEnabled();
  });

  it("says why when the server refuses", async () => {
    server.on("POST", "/api/app-files/clear", () => refusal(503, "The server is stopping."));
    render(<AppFilesSection />);
    await press();

    expect(await screen.findByRole("alert")).toHaveTextContent("The server is stopping.");
  });
});

describe("when the app was last downloaded", () => {
  const page = (date: string) => new Response("", { headers: { Date: date } });

  it("goes by the newest version that arrived whole", async () => {
    const versions: Record<string, Response | undefined> = {
      "app-old": page("Sun, 27 Dec 2026 09:00:00 GMT"),
      "app-new": page("Mon, 28 Dec 2026 10:41:00 GMT"),
      "app-part": undefined,
      another: page("Tue, 29 Dec 2026 10:00:00 GMT"),
    };
    vi.stubGlobal("caches", {
      keys: async () => Object.keys(versions),
      open: async (name: string) => ({ match: async () => versions[name] }),
    });
    render(<AppFilesSection />);

    expect(
      await screen.findByText(/^This iPhone's copy was downloaded on 28 Dec at /),
    ).toBeVisible();
  });

  it("isn't told where the browser keeps nothing", async () => {
    render(<AppFilesSection />);
    await screen.findByRole("button");

    expect(screen.queryByText(/was downloaded on/)).toBeNull();
  });
});
