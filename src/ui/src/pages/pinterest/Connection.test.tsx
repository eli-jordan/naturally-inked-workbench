import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import * as clipboard from "../../clipboard";
import { must } from "../../test/helpers";
import { serveWeek, pinWeek, sevenPins } from "../../test/pinterest";
import { serveYear } from "../../test/pinterestYear";
import { renderAt } from "../../test/router";
import { PinterestPage } from "./PinterestPage";

type Connection = components["schemas"]["PinterestConnectionView"];

function connection(over: Partial<Connection> = {}): Connection {
  return {
    state: "connected",
    production: { state: "working" },
    sandbox: { state: "working" },
    access: "trial",
    sandbox_shadow_until: null,
    stats_loading: false,
    stats_read_at: null,
    stats_pins: 0,
    ...over,
  };
}

function renderTab(path: string, state: Connection) {
  const server =
    path === "/pinterest"
      ? serveWeek(pinWeek(sevenPins()))
      : serveYear().on("GET", "/api/pinterest/stats", () => ({
          connected: false,
          loading: false,
          error: null,
          read_at: null,
          posted: true,
          tiles: null,
          granularity: "day",
          series: [],
          pending_days: [],
          estimated_days: [],
          top: [],
        }));
  server.on("GET", "/api/pinterest/connection", () => state);
  renderAt(path, {
    "/pinterest": <PinterestPage />,
    "/pinterest/year": <PinterestPage />,
    "/pinterest/stats": <PinterestPage />,
    "/pinterest/settings": <PinterestPage />,
  });
  return server;
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2026, 11, 30, 10, 0));
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("ConnectionAlert", () => {
  it("hides the banner when Pinterest is connected", async () => {
    renderTab("/pinterest", connection({ state: "connected" }));
    await screen.findByRole("heading", { name: "Next week" });
    expect(screen.queryByText(/Pinterest needs you/)).not.toBeInTheDocument();
  });

  it("shows an info banner before the first sign-in and copies the command", async () => {
    const copy = vi.spyOn(clipboard, "copyText").mockResolvedValue(true);
    renderTab(
      "/pinterest",
      connection({
        state: "unconnected",
        production: { state: "missing" },
        sandbox: { state: "missing" },
      }),
    );

    await screen.findByRole("heading", { name: "Next week" });
    const banner = await screen.findByRole("status");
    expect(banner).toHaveClass("alert-info");
    expect(banner).toHaveTextContent("Pinterest needs you:");
    expect(banner).toHaveTextContent("naturally-inked-workbench pinterest auth");
    expect(banner).toHaveTextContent(
      "Until then an approved pin waits if the app hasn't confirmed its board, and the app can't check that pins posted, read Monday's links or load stats, or make test copies.",
    );

    fireEvent.click(within(banner).getByRole("button", { name: "Copy the command" }));
    await waitFor(() =>
      expect(copy).toHaveBeenCalledWith("naturally-inked-workbench pinterest auth"),
    );
    expect(await within(banner).findByRole("button", { name: "Copied" })).toBeInTheDocument();
  });

  it("shows a danger banner after a refresh failure on every Pinterest tab", async () => {
    const failed = connection({
      state: "needs_auth",
      production: { state: "refused", reason: "Refresh refused" },
    });
    for (const path of [
      "/pinterest",
      "/pinterest/year",
      "/pinterest/stats",
      "/pinterest/settings",
    ]) {
      cleanup();
      renderTab(path, failed);
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveClass("alert-danger");
      expect(alert).toHaveTextContent("Pinterest needs you:");
      expect(alert).toHaveTextContent("naturally-inked-workbench pinterest auth");
    }
  });
});

describe("ConnectionAlert for the sandbox alone", () => {
  it("names its own command and what still works", async () => {
    const copy = vi.spyOn(clipboard, "copyText").mockResolvedValue(true);
    renderTab("/pinterest", connection({ state: "needs_auth", sandbox: { state: "refused" } }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "run naturally-inked-workbench pinterest auth --sandbox-only on the PC.",
    );
    expect(alert).toHaveTextContent(
      "Until then the app can't make test copies in Pinterest's sandbox, and an approved pin waits if the app hasn't confirmed its board. Checks and stats still work.",
    );
    fireEvent.click(within(alert).getByRole("button", { name: "Copy the command" }));
    await waitFor(() =>
      expect(copy).toHaveBeenCalledWith("naturally-inked-workbench pinterest auth --sandbox-only"),
    );
  });
});

describe("Settings: ConnectionSection", () => {
  it("says until when the app waits before it calls Pinterest again", async () => {
    const until = new Date(2026, 11, 30, 15, 12).toISOString();
    renderTab(
      "/pinterest/settings",
      connection({ production: { state: "working", paused_until: until } }),
    );

    const section = await screen.findByRole("region", { name: "Pinterest connection" });
    expect(section).toHaveTextContent("Waiting until 3:12 pm before it calls Pinterest again");
  });

  it("shows Connected, Trial shadow window, read stats and the disconnect hint", async () => {
    const today = new Date(2026, 11, 30, 6, 2).toISOString();
    renderTab(
      "/pinterest/settings",
      connection({
        state: "connected",
        access: "trial",
        sandbox_shadow_until: "2027-01-13",
        stats_read_at: today,
        stats_pins: 87,
        shadow_clean_days: 2,
      }),
    );

    const section = await screen.findByRole("region", { name: "Pinterest connection" });
    expect(within(section).getByText("Connected")).toBeInTheDocument();
    expect(
      within(section).getByText("Trial: pins post by bulk CSV; sandbox tests until Jan 13"),
    ).toBeInTheDocument();
    expect(within(section).getByText("Read today at 6:02 am · 87 pins")).toBeInTheDocument();
    expect(within(section).getByText("2 of 3")).toBeInTheDocument();
    expect(section).toHaveTextContent(
      "Disconnect with naturally-inked-workbench pinterest disconnect. It deletes the sign-in, the stats and the pins' Pinterest links.",
    );
  });

  it.each([
    [{ shadow_clean_days: 5 }, "3 of 3"],
    [
      { shadow_clean_days: 0, shadow_latest_day: "2026-12-29", shadow_latest: "broken" },
      "0 of 3 · Dec 29: A copy was late or failed",
    ],
    [
      { shadow_clean_days: 1, shadow_latest_day: "2026-12-29", shadow_latest: "manual" },
      "1 of 3 · Dec 29: No automatic copies that day",
    ],
  ] as const)(
    "counts the clean days and says why the latest added none: %o",
    async (over, text) => {
      renderTab("/pinterest/settings", connection(over));

      const section = await screen.findByRole("region", { name: "Pinterest connection" });
      expect(within(section).getByText(text)).toBeInTheDocument();
    },
  );

  it("lists how each of the trial's copies went", async () => {
    const server = renderTab("/pinterest/settings", connection({ shadow_clean_days: 0 }));
    const copy = { pin: "p1", title: "Trail Tee", slot_at: "2026-12-29T01:00:00Z" };
    server.on("GET", "/api/pinterest/shadow-history", () => [
      { ...copy, outcome: "late", late_minutes: 194, reason: "Pinterest is down" },
      {
        ...copy,
        pin: "p2",
        title: "Hike Tee",
        outcome: "on_time",
        late_minutes: null,
        reason: null,
      },
    ]);

    const history = must((await screen.findByText("Shadow test history (2)")).parentElement);
    const [late, onTime] = within(history).getAllByRole("listitem", { hidden: true });
    expect(late).toHaveTextContent(
      "Trail TeeMon Dec 28, 8:00 pm ET · Made 3 h late: Pinterest is down",
    );
    expect(onTime).toHaveTextContent("Made on time");
  });

  it("formats a stats read from an earlier day and singular pin count", async () => {
    const earlier = new Date(2026, 11, 29, 18, 5).toISOString();
    renderTab(
      "/pinterest/settings",
      connection({
        state: "connected",
        stats_read_at: earlier,
        stats_pins: 1,
      }),
    );

    const section = await screen.findByRole("region", { name: "Pinterest connection" });
    expect(within(section).getByText("Read Dec 29 at 6:05 pm · 1 pin")).toBeInTheDocument();
  });

  it("shows Needs you with the command, Standard access and Loading stats", async () => {
    renderTab(
      "/pinterest/settings",
      connection({
        state: "needs_auth",
        access: "standard",
        stats_loading: true,
        production: { state: "refused", reason: "Expired" },
      }),
    );

    const section = await screen.findByRole("region", { name: "Pinterest connection" });
    expect(within(section).getByText("Needs you")).toBeInTheDocument();
    expect(
      within(section).getByText("naturally-inked-workbench pinterest auth"),
    ).toBeInTheDocument();
    expect(within(section).getByText("Standard")).toBeInTheDocument();
    expect(within(section).getByText("Loading…")).toBeInTheDocument();
  });

  it("shows plain Trial and Not read yet before shadow posting or a stats read", async () => {
    renderTab(
      "/pinterest/settings",
      connection({
        state: "connected",
        access: "trial",
        sandbox_shadow_until: null,
        stats_loading: false,
        stats_read_at: null,
      }),
    );

    const section = await screen.findByRole("region", { name: "Pinterest connection" });
    expect(within(section).getByText("Trial: pins post by bulk CSV")).toBeInTheDocument();
    expect(within(section).getByText("Not read yet")).toBeInTheDocument();
  });
});
