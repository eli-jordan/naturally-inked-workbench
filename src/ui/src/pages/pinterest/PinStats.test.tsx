import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { serveYear } from "../../test/pinterestYear";
import { renderAt } from "../../test/router";
import { PinterestPage } from "./PinterestPage";

type Stats = components["schemas"]["PinStatsView"];
type Bar = components["schemas"]["ClicksBar"];

function bars(count: number, start: string, step = 1): Bar[] {
  const first = Date.parse(`${start}T00:00:00Z`);
  return Array.from({ length: count }, (_, i) => ({
    start: new Date(first + i * step * 86_400_000).toISOString().slice(0, 10),
    app_made: 2,
    scenes: 1,
    videos: 0,
    pending: false,
  }));
}

function stats(over: Partial<Stats> = {}): Stats {
  return {
    connected: true,
    loading: false,
    error: null,
    read_at: "2026-12-30T06:02:00Z",
    posted: true,
    tiles: { pins: 21, impressions: 14382, outbound_clicks: 146, saves: 233 },
    granularity: "day",
    series: bars(30, "2026-12-01"),
    pending_days: [],
    estimated_days: [],
    top: [
      {
        id: "2026-11-30-2",
        week_id: "2026-11-30",
        title: "Starry New Year slideshow",
        pattern: "video",
        clicks: 14,
        image_url: "/api/pinterest/pins/2026-11-30-2/picture?v=1",
      },
      {
        id: "2026-11-30-1",
        week_id: "2026-11-30",
        title: "The Midnight Kiss: Klimt NYE Shirt",
        pattern: "mockup",
        clicks: 11,
        image_url: null,
      },
    ],
    ...over,
  };
}

const NONE: Partial<Stats> = { tiles: null, series: [], top: [], read_at: null };

function serveStats(answer: Stats | (() => Stats) = stats()) {
  return serveYear().on("GET", "/api/pinterest/stats", () =>
    typeof answer === "function" ? answer() : answer,
  );
}

const asked = (server: ReturnType<typeof serveStats>) =>
  server.taken
    .filter((t) => t.path === "/api/pinterest/stats")
    .map((t) => [t.query.get("from"), t.query.get("to")]);

function renderStats() {
  return renderAt("/pinterest/stats", { "/pinterest/stats": <PinterestPage /> });
}

const rangeButton = () => screen.findByRole("button", { name: /^Time range/ });

async function choose(name: RegExp) {
  fireEvent.click(await rangeButton());
  fireEvent.click(screen.getByRole("menuitem", { name }));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-12-30T15:00:00Z"));
});
afterEach(() => vi.useRealTimers());

describe("Pin stats", () => {
  it("asks for the last 30 days and shows the tiles in order", async () => {
    const server = serveStats();
    renderStats();

    const tiles = await screen.findByRole("list", { name: "Totals" });
    expect(
      within(tiles)
        .getAllByRole("listitem")
        .map((t) => t.textContent),
    ).toEqual(["21pins posted", "14,382impressions", "146outbound clicks", "233saves"]);
    expect(asked(server)).toEqual([["2026-12-01", "2026-12-30"]]);
    expect(await rangeButton()).toHaveTextContent("Last 30 days · Dec 1 – Dec 30, 2026");
  });

  it("offers the last 7, 30 and 90 days and custom dates, each with what it covers", async () => {
    const server = serveStats();
    renderStats();

    fireEvent.click(await rangeButton());
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      "Last 7 daysDec 24 – Dec 30",
      "Last 30 daysDec 1 – Dec 30",
      "Last 90 daysOct 2 – Dec 30",
      "Custom dates…Within the last 90 days",
    ]);

    fireEvent.click(screen.getByRole("menuitem", { name: /Last 7 days/ }));
    await waitFor(() => expect(asked(server)).toContainEqual(["2026-12-24", "2026-12-30"]));
    await choose(/Last 90 days/);
    await waitFor(() => expect(asked(server)).toContainEqual(["2026-10-02", "2026-12-30"]));
  });

  it("lets custom dates pick only from 89 days ago to today, and never asks outside them", async () => {
    const server = serveStats();
    renderStats();

    await choose(/Custom dates/);
    for (const name of ["From", "To"]) {
      const picker = screen.getByLabelText(name);
      expect(picker).toHaveAttribute("min", "2026-10-02");
      expect(picker).toHaveAttribute("max", "2026-12-30");
    }

    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-11-02" } });
    await waitFor(() => expect(asked(server)).toContainEqual(["2026-11-02", "2026-12-30"]));
    // Typed past the picker's own limit.
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-09-01" } });
    await waitFor(() => expect(asked(server)).toContainEqual(["2026-10-02", "2026-12-30"]));
  });

  it("counts days in UTC, as Pinterest does", async () => {
    // Still December 30 in New York.
    vi.setSystemTime(new Date("2026-12-31T03:30:00Z"));
    const server = serveStats();
    renderStats();

    await waitFor(() => expect(asked(server)).toEqual([["2026-12-02", "2026-12-31"]]));
  });

  it("says which days Pinterest only estimated, apart from those it is still counting", async () => {
    serveStats(stats({ estimated_days: ["2026-12-20"], pending_days: [] }));
    renderStats();

    expect(
      await screen.findByText("Includes 1 day Pinterest has only estimated."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/still counting/)).not.toBeInTheDocument();
    expect(screen.queryByText("Pending")).not.toBeInTheDocument();
  });

  it("draws a bar a day for 31 days and a bar a week for 32", async () => {
    serveStats(stats({ series: bars(31, "2026-11-30") }));
    const first = renderStats();
    const daily = await screen.findByRole("figure", { name: /one bar a day/ });
    expect(within(daily).getAllByTitle(/clicks$/)).toHaveLength(31);
    expect(within(daily).getByTitle("Dec 14: 3 clicks")).toBeInTheDocument();
    expect(screen.queryByText("Pending")).not.toBeInTheDocument();
    first.unmount();

    serveStats(stats({ granularity: "week", series: bars(5, "2026-11-23", 7) }));
    renderStats();
    await choose(/Last 90 days/);
    const weekly = await screen.findByRole("figure", { name: /one bar a week/ });
    expect(within(weekly).getAllByTitle(/clicks$/)).toHaveLength(5);
    expect(within(weekly).getByTitle("Week of Dec 21: 3 clicks")).toBeInTheDocument();
  });

  it("marks the days Pinterest is still counting in words as well as hatching", async () => {
    const series = bars(30, "2026-12-01").map((bar, i) => ({ ...bar, pending: i >= 27 }));
    const pending_days = ["2026-12-28", "2026-12-29", "2026-12-30"];
    serveStats(stats({ series, pending_days }));
    renderStats();

    expect(
      await screen.findByText("Includes 3 days Pinterest is still counting."),
    ).toBeInTheDocument();
    const chart = screen.getByRole("figure");
    expect(within(chart).getByText("Pending")).toBeInTheDocument();
    expect(within(chart).getAllByTitle(/ · Pending$/)).toHaveLength(3);
    expect(within(chart).getByTitle("Dec 28: 3 clicks · Pending")).toBeInTheDocument();
  });

  it("insets the top pins with their clicks over the chart", async () => {
    serveStats();
    renderStats();

    const inset = await screen.findByRole("complementary", { name: "Clicks per pin" });
    expect(within(inset).getByText("Clicks per pin · Dec 1 – Dec 30")).toBeInTheDocument();
    const rows = within(inset).getAllByRole("listitem");
    expect(rows.map((r) => r.textContent)).toEqual([
      "Starry New Year slideshow14",
      "The Midnight Kiss: Klimt NYE Shirt11",
    ]);
    expect(
      within(rows[0] as HTMLElement).getByAltText("Starry New Year slideshow"),
    ).toHaveAttribute("src", "/api/pinterest/pins/2026-11-30-2/picture?v=1");
  });

  it("marks each top pin with its type's colour in the chart", async () => {
    serveStats();
    renderStats();

    const inset = within(await screen.findByRole("complementary", { name: "Clicks per pin" }));
    const keys = inset
      .getAllByRole("listitem")
      .map((row) => within(row).getByRole("img", { name: /^(Video|App-made|AI scene)$/ }));
    expect(keys.map((key) => key.getAttribute("aria-label"))).toEqual(["Video", "App-made"]);
    expect(keys[0]).toHaveClass("pp-chart__key--video");
    expect(keys[1]).toHaveClass("pp-chart__key--app");
  });

  it("says it is loading under the range menu, and fills in when the read ends", async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ shouldAdvanceTime: true, now: new Date("2026-12-30T15:00:00Z") });
    let answer = stats({ ...NONE, loading: true });
    serveStats(() => answer);
    renderStats();

    expect(await rangeButton()).toBeInTheDocument();
    expect(screen.getByText("Loading Pinterest stats…")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Totals" })).not.toBeInTheDocument();

    answer = stats();
    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(await screen.findByRole("list", { name: "Totals" })).toBeInTheDocument();
  });

  it.each([
    ["not connected", { ...NONE, connected: false }, "Stats load once Pinterest is connected."],
    ["no pin posted", { posted: false }, "No pins posted in the last 90 days."],
    [
      "the read failed",
      { ...NONE, error: "Pinterest refused the request with 503: busy." },
      "Couldn't load Pinterest stats: Pinterest refused the request with 503: busy. The app tries again in 30 minutes.",
    ],
  ])("explains itself when %s", async (_state, over, text) => {
    serveStats(stats(over));
    renderStats();

    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Totals" })).not.toBeInTheDocument();
  });
});
