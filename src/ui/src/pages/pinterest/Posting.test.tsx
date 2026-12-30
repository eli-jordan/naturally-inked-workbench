import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { must } from "../../test/helpers";
import { pinWeek, reviewPin, serveWeek, sevenPins, slotAt } from "../../test/pinterest";
import { renderAt } from "../../test/router";
import { onPhone } from "../../test/touch";
import { PinterestPage } from "./PinterestPage";

/** The posting states (interactions, *States and failures*): Uploading, Scheduled, Posted,
 * Didn't post with Try again, Missed, and the posting-needs-you banner. */

function renderWeek(path = "/pinterest") {
  return renderAt(path, {
    "/pinterest": <PinterestPage />,
    "/pinterest/pin/:id": <PinterestPage />,
  });
}

const posting = () =>
  sevenPins().map((p) => {
    const states: Record<string, Partial<typeof p>> = {
      p1: { status: "posted", locked: true },
      p2: { status: "scheduled", locked: true },
      p3: { status: "uploading", locked: true },
      p4: { status: "approved", error: "Pinterest couldn't fetch the image" },
      p5: { status: "dropped", locked: true, error: "Its time passed before it was approved" },
    };
    return { ...p, ...states[p.id] };
  });

const card = (day: string) => screen.findByRole("button", { name: new RegExp(`^${day}: `) });

afterEach(() => vi.unstubAllGlobals());

describe("Posting states on the desktop week", () => {
  it("shows each pin's posting status in its row", async () => {
    serveWeek(pinWeek(posting(), { status: "running" }));
    renderWeek();

    expect(within(await card("Monday Dec 28")).getByText("Posted")).toBeInTheDocument();
    expect(within(await card("Tuesday Dec 29")).getByText("Scheduled")).toBeInTheDocument();
    expect(within(await card("Wednesday Dec 30")).getByText("Uploading")).toBeInTheDocument();
    expect(within(await card("Thursday Dec 31")).getByText("Didn't post")).toBeInTheDocument();
    const missed = await card("Friday Jan 1");
    expect(within(missed).getByText("Missed")).toBeInTheDocument();
    expect(missed).toHaveClass("is-dropped");
  });

  it("gives a pin that didn't post its reason and Try again", async () => {
    const server = serveWeek(pinWeek(posting(), { status: "running" }));
    const retried: string[] = [];
    server.on("POST", "/api/pinterest/pins/{pin}/retry", ({ params }) => {
      retried.push(params.pin ?? "");
      return reviewPin({ id: "p4", slot_at: slotAt(4), status: "approved", error: null });
    });
    renderWeek();

    fireEvent.click(await card("Thursday Dec 31"));
    const panel = screen.getByRole("complementary");
    expect(within(panel).getByText("Pinterest couldn't fetch the image")).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(retried).toEqual(["p4"]));
    await waitFor(() =>
      expect(within(screen.getByRole("complementary")).getByText(/^Approved/)).toBeInTheDocument(),
    );
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  async function details(over: Partial<ReturnType<typeof posting>[number]>) {
    const pins = posting().map((p) => (p.id === "p1" ? { ...p, ...over } : p));
    serveWeek(pinWeek(pins, { status: "running" }));
    renderWeek();
    fireEvent.click(await card("Monday Dec 28"));
    fireEvent.click(
      within(screen.getByRole("complementary")).getByRole("tab", { name: "Details" }),
    );
    return within(screen.getByRole("complementary"));
  }

  const counts = { impressions: 1240, saves: 9, pin_clicks: 14, outbound_clicks: 6 };

  it("links a posted pin on Pinterest with its last 90 days' numbers", async () => {
    const panel = await details({
      url: "https://www.pinterest.com/pin/101/",
      stats: { state: "ready", ...counts },
    });

    expect(panel.getByRole("link", { name: "On Pinterest ↗" })).toHaveAttribute(
      "href",
      "https://www.pinterest.com/pin/101/",
    );
    expect(
      panel.getByText("1,240 impressions · 9 saves · 14 pin clicks · 6 outbound clicks"),
    ).toBeInTheDocument();
  });

  it.each([
    ["loading", "Loading Pinterest stats…"],
    ["too_old", "Stats only go back 90 days."],
  ] as const)("says why a posted pin has no numbers: %s", async (state, text) => {
    const panel = await details({ stats: { ...counts, state } });

    expect(panel.getByText(text)).toBeInTheDocument();
    expect(panel.queryByText(/impressions/)).not.toBeInTheDocument();
  });

  it("says a posted pin's link arrives with Monday's read-back", async () => {
    serveWeek(pinWeek(posting(), { status: "running" }));
    renderWeek();

    fireEvent.click(await card("Monday Dec 28"));
    fireEvent.click(
      within(screen.getByRole("complementary")).getByRole("tab", { name: "Details" }),
    );

    expect(
      within(screen.getByRole("complementary")).getByText("Link arrives with Monday's read-back"),
    ).toBeInTheDocument();
  });

  it("says why a missed pin was missed", async () => {
    serveWeek(pinWeek(posting(), { status: "running" }));
    renderWeek();

    fireEvent.click(await card("Friday Jan 1"));

    expect(
      within(screen.getByRole("complementary")).getByText("Its time passed before it was approved"),
    ).toBeInTheDocument();
  });

  it("shows why posting needs the seller, and Try again clears it", async () => {
    const week = pinWeek(posting(), {
      status: "running",
      needs_you: "Chrome isn't signed in to Pinterest",
    });
    const server = serveWeek(week);
    let retries = 0;
    server.on("POST", "/api/pinterest/weeks/{week}/retry", () => {
      retries += 1;
      return { ...week, needs_you: null };
    });
    renderWeek();

    const banner = await screen.findByText("Chrome isn't signed in to Pinterest");
    expect(screen.getByText("Pinterest posting needs you")).toBeInTheDocument();
    fireEvent.click(
      within(must(banner.closest<HTMLElement>("[role]"))).getByRole("button", {
        name: "Try again",
      }),
    );

    await waitFor(() => expect(retries).toBe(1));
    await waitFor(() =>
      expect(screen.queryByText("Chrome isn't signed in to Pinterest")).not.toBeInTheDocument(),
    );
  });
});

describe("Posting states on a phone", () => {
  it("offers Try again on a pin that didn't post, from its page", async () => {
    onPhone();
    const server = serveWeek(pinWeek(posting(), { status: "running" }));
    const retried: string[] = [];
    server.on("POST", "/api/pinterest/pins/{pin}/retry", ({ params }) => {
      retried.push(params.pin ?? "");
      return reviewPin({ id: "p4", slot_at: slotAt(4), status: "approved", error: null });
    });
    renderWeek("/pinterest/pin/p4");

    expect(await screen.findByText("Pinterest couldn't fetch the image")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(retried).toEqual(["p4"]));
  });
});
