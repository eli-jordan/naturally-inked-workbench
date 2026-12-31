import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { must } from "../../test/helpers";
import { atStatus, pinWeek, reviewPin, serveWeek, sevenPins, slotAt } from "../../test/pinterest";
import { renderAt } from "../../test/router";
import { onPhone } from "../../test/touch";
import { PinterestPage } from "./PinterestPage";

/** The posting states (interactions, *States and failures*; Pinterest API interactions,
 * *Scheduled, then Posted*): Uploading, Scheduled, Checking Pinterest…, Posted, Didn't post with
 * Try again or Check again, Missed, and the posting-needs-you banner. */

function renderWeek(path = "/pinterest") {
  return renderAt(path, {
    "/pinterest": <PinterestPage />,
    "/pinterest/pin/:id": <PinterestPage />,
  });
}

const posting = () =>
  sevenPins().map((p) => {
    const states: Record<string, Partial<typeof p>> = {
      p1: { ...atStatus("posted"), locked: true },
      p2: { ...atStatus("scheduled", p.slot_at), locked: true },
      p3: { ...atStatus("uploading"), locked: true },
      p4: { status: "approved", state: "didnt_post", why: "Pinterest couldn't fetch the image" },
      p5: { ...atStatus("dropped"), locked: true, why: "Its time passed before it was approved" },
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

  it("says why a pin on its way to Pinterest can't change", async () => {
    const reason = "It's being uploaded to Pinterest";
    const sent = { state: "sending", why: reason, locked: true, locked_reason: reason } as const;
    const pins = posting().map((p) => (p.id === "p4" ? { ...p, ...sent } : p));
    serveWeek(pinWeek(pins, { status: "running" }));
    renderWeek();

    fireEvent.click(await card("Thursday Dec 31"));

    const panel = within(screen.getByRole("complementary"));
    expect(panel.getByText(`${reason}, so it can't change now.`)).toBeInTheDocument();
    fireEvent.click(panel.getByRole("tab", { name: "Details" }));
    expect(panel.queryByRole("button", { name: "Edit text" })).not.toBeInTheDocument();
  });

  it("doesn't say a refused pin didn't post once it has been sent again", async () => {
    const reason = "It may be on Pinterest already";
    const error = "Pinterest couldn't fetch the image";
    const sent = {
      state: "uncertain",
      why: reason,
      error,
      locked: true,
      locked_reason: reason,
    } as const;
    const pins = posting().map((p) => (p.id === "p4" ? { ...p, ...sent } : p));
    serveWeek(pinWeek(pins, { status: "running" }));
    renderWeek();

    expect(within(await card("Thursday Dec 31")).queryByText(/Didn't post/)).toBeNull();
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

  it("promises no link for a posted pin the app has none for", async () => {
    const panel = await details({ url: null, stats: null });

    expect(panel.getByText("Mon Dec 28, 8:00 pm ET")).toBeInTheDocument();
    expect(panel.queryByText("Pinterest")).not.toBeInTheDocument();
    expect(panel.queryByText(/read-back/)).not.toBeInTheDocument();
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

describe("Posting that waits for the seller", () => {
  const why = "The app can't tell whether the board Trail Shirts is yours or the sandbox's";

  it("says which approved pins can't go up, why, and by when", async () => {
    const held = { status: "approved", state: "held", why } as const;
    const pins = sevenPins().map((p) => (p.id === "p4" ? { ...p, ...held } : p));
    serveWeek(pinWeek(pins, { held: [{ why, pins: 1, upload_by: slotAt(4, "17:00") }] }));
    renderWeek();

    fireEvent.click(await card("Thursday Dec 31"));

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      `1 approved pin can't go up yet${why}. Pinterest needs the upload by Thu Dec 31 at 5:00 pm ET.`,
    );
    const panel = within(screen.getByRole("complementary"));
    expect(panel.getByText("Approved, waiting · Thu Dec 31")).toBeInTheDocument();
    expect(panel.getByText(`${why}.`)).toBeInTheDocument();
  });

  const upload = {
    upload: "a1",
    sent_at: slotAt(1, "15:05"),
    pins: [
      { id: "p2", title: "Pin title 2" },
      { id: "p3", title: "Pin title 3" },
    ],
  };

  it.each([
    ["They're scheduled there", true],
    ["None is there: upload again", false],
  ])("keeps an upload nobody answered for apart from a failure: %s", async (label, uploaded) => {
    const week = pinWeek(sevenPins(), { needs_you: "Chrome is signed out", unanswered: [upload] });
    const server = serveWeek(week);
    server.on("POST", "/api/pinterest/weeks/{week}/unanswered", () => week);
    renderWeek();

    const asked = must((await screen.findByText(/^Upload of 2 pins/)).closest("[role]"));
    expect(asked).toHaveTextContent(
      "Upload of 2 pins on Mon Dec 28 at 3:05 pm ET may already be on Pinterest: check your scheduled pins, then confirm.",
    );
    expect(asked).toHaveTextContent("Pin title 2");
    expect(screen.getByText("Chrome is signed out")).toBeInTheDocument();
    server.on("GET", "/api/pinterest/weeks", () => [{ ...week, unanswered: [] }]);
    fireEvent.click(screen.getByRole("button", { name: label }));

    await waitFor(() => expect(screen.queryByText(/^Upload of 2 pins/)).toBeNull());
    const [sent] = server.sent("POST", `/api/pinterest/weeks/${week.id}/unanswered`);
    expect(sent?.body).toEqual({ upload: "a1", pins: ["p2", "p3"], uploaded });
  });
});

describe("Looking for a pin on Pinterest", () => {
  beforeEach(() =>
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-29T21:14:00-05:00") }),
  );
  afterEach(() => vi.useRealTimers());

  const missing = {
    p2: {
      state: "didnt_post",
      why: "Didn't post: not on Pinterest 2 hours after its time",
      due_at: null,
    },
  } as const;
  const week = (over: Record<string, Partial<ReturnType<typeof posting>[number]>> = {}) =>
    pinWeek(
      posting().map((p) => ({ ...p, ...over[p.id] })),
      { status: "running", didnt_post: over.p2?.state === "didnt_post" ? 2 : 1 },
    );
  const panel = () => within(screen.getByRole("complementary"));

  async function openTuesday(over = {}, connection = {}) {
    const server = serveWeek(week(over), 11, connection);
    renderWeek();
    fireEvent.click(await card("Tuesday Dec 29"));
    return server;
  }

  it("says it is checking once a scheduled pin's time has passed", async () => {
    await openTuesday();

    expect(panel().getByText("Scheduled · Tue Dec 29")).toBeInTheDocument();
    expect(panel().getByText("Checking Pinterest…")).toBeInTheDocument();
    expect(panel().queryByRole("button", { name: "Check again" })).not.toBeInTheDocument();
  });

  it("says it waits for the sign-in while the app can't look", async () => {
    const refused = { state: "refused", reason: "expired" };
    await openTuesday({}, { state: "needs_auth", production: refused });

    expect(
      await panel().findByText("Waiting for you to sign in to Pinterest."),
    ).toBeInTheDocument();
    expect(panel().queryByText("Checking Pinterest…")).not.toBeInTheDocument();
  });

  it("reads an idle page again at the pin's time, and shows it posted", async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ shouldAdvanceTime: true, now: new Date("2026-12-29T19:50:00-05:00") });
    const done = { p4: { ...atStatus("posted"), why: null } };
    let shown = week(done);
    const server = serveWeek(shown);
    server.on("GET", "/api/pinterest/weeks", () => [shown]);
    const reads = () => server.taken.filter((t) => t.path === "/api/pinterest/weeks").length;
    renderWeek();
    fireEvent.click(await card("Tuesday Dec 29"));
    shown = week({ ...done, p2: atStatus("posted") });
    await act(() => vi.advanceTimersByTimeAsync(9 * 60_000));
    expect(reads()).toBe(1);

    await act(() => vi.advanceTimersByTimeAsync(2 * 60_000));

    expect(await panel().findByText("Posted · Tue Dec 29")).toBeInTheDocument();
  });

  it("doesn't before its time", async () => {
    vi.setSystemTime(new Date("2026-12-29T19:59:00-05:00"));
    await openTuesday();

    expect(panel().getByText("Scheduled · Tue Dec 29")).toBeInTheDocument();
    expect(panel().queryByText("Checking Pinterest…")).not.toBeInTheDocument();
  });

  it("checks again for a pin that didn't post, busy meanwhile, and shows it posted", async () => {
    const server = await openTuesday(missing);
    let answer = () => {};
    const waiting = new Promise<void>((resolve) => (answer = resolve));
    server.on("POST", "/api/pinterest/pins/{pin}/check", async () => {
      await waiting;
      const url = "https://www.pinterest.com/pin/102/";
      return reviewPin({ id: "p2", slot_at: slotAt(2), status: "posted", locked: true, url });
    });

    expect(panel().getByText("Didn't post · Tue Dec 29")).toBeInTheDocument();
    expect(panel().getByText("Not on Pinterest 2 hours after its time.")).toBeInTheDocument();
    expect(panel().queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    fireEvent.click(panel().getByRole("button", { name: "Check again" }));

    const busy = await panel().findByRole("button", { name: "Checking…" });
    expect(busy).toHaveAttribute("aria-busy", "true");
    expect(busy).toBeDisabled();
    expect(screen.getByText(/ approved · 2 need you$/)).toBeInTheDocument();
    answer();
    expect(await panel().findByText("Posted · Tue Dec 29")).toBeInTheDocument();
    expect(screen.getByText(/ approved · 1 needs you$/)).toBeInTheDocument();
    fireEvent.click(panel().getByRole("tab", { name: "Details" }));
    expect(panel().getByRole("link", { name: "On Pinterest ↗" })).toHaveAttribute(
      "href",
      "https://www.pinterest.com/pin/102/",
    );
  });

  it("says when it looked and still didn't find it", async () => {
    const server = await openTuesday(missing);
    const looked = new Date("2026-12-29T21:14:00-05:00");
    server.on("POST", "/api/pinterest/pins/{pin}/check", () =>
      reviewPin({
        id: "p2",
        slot_at: slotAt(2),
        status: "scheduled",
        locked: true,
        ...missing.p2,
        checked_again_at: looked.toISOString(),
      }),
    );

    fireEvent.click(panel().getByRole("button", { name: "Check again" }));

    const at = looked.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
    expect(
      await panel().findByText(`Still not on Pinterest at ${at.toLowerCase()}.`),
    ).toBeInTheDocument();
    expect(panel().getByText("Not on Pinterest 2 hours after its time.")).toBeInTheDocument();
    expect(panel().getByRole("button", { name: "Check again" })).toBeEnabled();
  });

  it("can't check again before Pinterest takes calls again", async () => {
    const until = new Date(2099, 0, 5, 15, 12).toISOString();
    await openTuesday(missing, { production: { state: "working", paused_until: until } });

    expect(
      await panel().findByText(/^Pinterest is busy\. Check again after .*3:12 pm\.$/),
    ).toBeInTheDocument();
    expect(panel().getByRole("button", { name: "Check again" })).toBeDisabled();
  });

  const unsure = "The app can't tell whether it posted: Pinterest lists a pin like it";
  const uncertain = {
    state: "uncertain",
    why: unsure,
  } as const;

  it("never says that a pin it can't tell of didn't post", async () => {
    const server = await openTuesday({ p2: uncertain });
    const looked = new Date("2026-12-29T21:14:00-05:00");
    server.on("POST", "/api/pinterest/pins/{pin}/check", () =>
      reviewPin({
        id: "p2",
        slot_at: slotAt(2),
        status: "scheduled",
        locked: true,
        ...uncertain,
        checked_again_at: looked.toISOString(),
      }),
    );

    expect(panel().getByText("Not sure · Tue Dec 29")).toBeInTheDocument();
    expect(panel().getByText(`${unsure}.`)).toBeInTheDocument();
    fireEvent.click(panel().getByRole("button", { name: "Check again" }));

    expect(await panel().findByText(/^Still not sure at /)).toBeInTheDocument();
    expect(panel().queryByText(/Didn't post|not on Pinterest/)).not.toBeInTheDocument();
  });

  it("counts them apart in the week's heading", async () => {
    serveWeek({ ...week({ p2: uncertain }), uncertain: 1 });
    renderWeek();

    expect(await screen.findByText(/ approved · 1 needs you · 1 not sure$/)).toBeInTheDocument();
  });

  it("counts the pins that need the seller in the week's heading", async () => {
    serveWeek({ ...week(missing), didnt_post: 2 });
    renderWeek();

    expect(await screen.findByText(/ approved · 2 need you$/)).toBeInTheDocument();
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
