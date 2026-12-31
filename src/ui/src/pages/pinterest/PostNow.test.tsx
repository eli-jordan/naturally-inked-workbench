import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { deferred, must } from "../../test/helpers";
import { atStatus, pinWeek, reviewPin, serveWeek, slotAt, videoPin } from "../../test/pinterest";
import { renderAt } from "../../test/router";
import { onPhone } from "../../test/touch";
import { PinterestPage } from "./PinterestPage";

/** Post now on desktop and phone (D6, ADR-0082; Pinterest API interactions, *Post now*). */

type Connection = components["schemas"]["PinterestConnectionView"];
type Pin = ReturnType<typeof reviewPin>;

const TODAY = new Date(2026, 11, 30, 20, 14);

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

function renderDesktop(pin: Pin, conn: Partial<Connection> = {}) {
  const server = serveWeek(pinWeek([pin]));
  server.on("GET", "/api/pinterest/connection", () => connection(conn));
  renderAt("/pinterest", { "/pinterest": <PinterestPage /> });
  return server;
}

async function openDesktopPin(pin: Pin, conn: Partial<Connection> = {}) {
  const server = renderDesktop(pin, conn);
  fireEvent.click(await screen.findByRole("button", { name: /^Monday Dec 28: / }));
  return { server, panel: () => within(screen.getByRole("complementary")) };
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: TODAY });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("A live post the app can't settle", () => {
  const why = "Pinterest didn't answer when this was posted, and the app can't find it there";
  const pin = reviewPin({
    id: "p1",
    status: "approved",
    state: "uncertain",
    locked: true,
    ask_posted: why,
  });

  it.each([
    ["It's on Pinterest", true],
    ["It isn't there", false],
  ])("asks the seller, who answers %s", async (label, posted) => {
    const { server, panel } = await openDesktopPin(pin, { access: "standard" });
    server.on("POST", "/api/pinterest/pins/{pin}/posted", () => ({ ...pin, ask_posted: null }));
    expect(panel().getByText(`${why}.`)).toBeInTheDocument();
    expect(panel().queryByRole("button", { name: "Post now" })).toBeNull();
    server.on("GET", "/api/pinterest/weeks", () => [pinWeek([{ ...pin, ask_posted: null }])]);

    fireEvent.click(panel().getByRole("button", { name: label }));

    await waitFor(() => expect(panel().queryByText(`${why}.`)).toBeNull());
    const [sent] = server.sent("POST", "/api/pinterest/pins/p1/posted");
    expect(sent?.body).toEqual({ posted });
  });

  it("lets the seller pick which of several pins it is, or paste its address", async () => {
    const candidates = [{ id: "101", created_at: slotAt(1, "15:00") }, { id: "102" }];
    const { server, panel } = await openDesktopPin({ ...pin, candidates }, { access: "standard" });
    server.on("POST", "/api/pinterest/pins/{pin}/posted", () => pin);

    expect(panel().getByRole("link", { name: "Pinned Mon Dec 28 at 3:00 pm ET" })).toHaveAttribute(
      "href",
      "https://www.pinterest.com/pin/101/",
    );
    fireEvent.click(must(panel().getAllByRole("button", { name: "It's this one" })[1]));
    const path = "/api/pinterest/pins/p1/posted";
    const picked = { posted: true, address: "https://www.pinterest.com/pin/102/" };
    await waitFor(() => expect(server.sent("POST", path).map((s) => s.body)).toEqual([picked]));

    const pasted = "https://pinterest.com/pin/103";
    await waitFor(() =>
      expect(panel().getByRole("button", { name: "It's on Pinterest" })).toBeEnabled(),
    );
    fireEvent.change(panel().getByLabelText("The pin's address on Pinterest"), {
      target: { value: pasted },
    });
    fireEvent.click(panel().getByRole("button", { name: "It's on Pinterest" }));
    await waitFor(() =>
      expect(server.sent("POST", path)[1]?.body).toEqual({ posted: true, address: pasted }),
    );
  });
});

describe("Post now on desktop (Trial)", () => {
  it.each(["pending", "skipped", "uploading", "scheduled", "posted", "dropped"] as const)(
    "doesn't show on a %s pin",
    async (status) => {
      const { panel } = await openDesktopPin(reviewPin({ id: "p1", status }));

      expect(panel().queryByRole("button", { name: "Post now" })).toBeNull();
    },
  );

  it("shows on an approved pin with the Trial hint, Posting… while busy, and the made line", async () => {
    const pin = reviewPin({ id: "p1", status: "approved", slot_at: slotAt(1) });
    const { server, panel } = await openDesktopPin(pin);
    const gate = deferred<Pin>();
    server.on("POST", "/api/pinterest/pins/{pin}/post-now", () => gate.promise);

    const button = await panel().findByRole("button", { name: "Post now" });
    expect(button).toBeEnabled();
    expect(
      panel().getByText(
        "Trial: makes a private test copy in Pinterest's sandbox. The real pin still posts Mon Dec 28, 8:00 pm ET.",
      ),
    ).toBeInTheDocument();

    fireEvent.click(button);

    // Accessible name stays "Post now" while visible text is "Posting…" (interactions, *Accessibility*).
    const busy = await panel().findByRole("button", { name: "Post now" });
    expect(busy).toBeDisabled();
    expect(busy).toHaveAttribute("aria-busy", "true");
    expect(busy).toHaveTextContent("Posting…");

    gate.resolve({
      ...pin,
      sandbox: { status: "made", at: TODAY.toISOString(), error: null },
    });

    expect(await panel().findByText("Sandbox test made 8:14 pm")).toBeInTheDocument();
    expect(panel().getByText("Approved · Mon Dec 28")).toBeInTheDocument();
    const ready = panel().getByRole("button", { name: "Post now" });
    expect(ready).toBeEnabled();
    expect(ready).not.toHaveAttribute("aria-busy");
    expect(server.sent("POST", "/api/pinterest/pins/p1/post-now")).toHaveLength(1);
  });

  it("formats a sandbox test made on an earlier day with its date", async () => {
    const earlier = new Date(2026, 11, 29, 20, 14).toISOString();
    const pin = reviewPin({
      id: "p1",
      status: "approved",
      sandbox: { status: "made", at: earlier, error: null },
    });
    const { panel } = await openDesktopPin(pin);

    expect(await panel().findByText("Sandbox test made Dec 29, 8:14 pm")).toBeInTheDocument();
  });

  it("shows an error under the button when the sandbox refuses, and re-enables it", async () => {
    const pin = reviewPin({ id: "p1", status: "approved" });
    const { server, panel } = await openDesktopPin(pin);
    server.on("POST", "/api/pinterest/pins/{pin}/post-now", () => ({
      ...pin,
      sandbox: { status: "failed", at: TODAY.toISOString(), error: "board name too long" },
    }));

    fireEvent.click(await panel().findByRole("button", { name: "Post now" }));

    const alert = await panel().findByRole("alert");
    expect(alert).toHaveTextContent("The sandbox refused it: board name too long");
    expect(panel().getByRole("button", { name: "Post now" })).toBeEnabled();
  });

  it("shows an error under the button when the server refuses the request", async () => {
    const pin = reviewPin({ id: "p1", status: "approved" });
    const { server, panel } = await openDesktopPin(pin);
    server.on("POST", "/api/pinterest/pins/{pin}/post-now", () =>
      Response.json(
        {
          detail: "Pinterest needs you: run `naturally-inked-workbench pinterest auth` on the PC.",
        },
        { status: 422 },
      ),
    );

    fireEvent.click(await panel().findByRole("button", { name: "Post now" }));

    const alert = await panel().findByRole("alert");
    expect(alert).toHaveTextContent("naturally-inked-workbench pinterest auth");
    expect(panel().getByRole("button", { name: "Post now" })).toBeEnabled();
  });

  it("disables Post now on a video pin with its hint", async () => {
    const pin = videoPin({ id: "p1", status: "approved" });
    const { panel } = await openDesktopPin(pin);

    const button = await panel().findByRole("button", { name: "Post now" });
    expect(button).toBeDisabled();
    expect(panel().getByText("Videos can't be tested in the sandbox.")).toBeInTheDocument();
  });

  it("disables Post now before the first sign-in", async () => {
    const pin = reviewPin({ id: "p1", status: "approved" });
    const { panel } = await openDesktopPin(pin, {
      state: "unconnected",
      production: { state: "missing" },
      sandbox: { state: "missing" },
    });

    const button = await panel().findByRole("button", { name: "Post now" });
    expect(button).toBeDisabled();
    expect(panel().getByText(/Connect Pinterest first: run/)).toHaveTextContent(
      "Connect Pinterest first: run naturally-inked-workbench pinterest auth.",
    );
  });

  it.each<[string, Partial<Connection>]>([
    ["is missing", { state: "unconnected", sandbox: { state: "missing" } }],
    ["is refused", { state: "needs_auth", sandbox: { state: "refused", reason: "Expired" } }],
  ])("asks for the sandbox sign-in alone when only it %s", async (_how, conn) => {
    const pin = reviewPin({ id: "p1", status: "approved" });
    const { panel } = await openDesktopPin(pin, conn);

    const button = await panel().findByRole("button", { name: "Post now" });
    expect(button).toBeDisabled();
    expect(panel().getByText(/Sign in to Pinterest's sandbox first: run/)).toHaveTextContent(
      "Sign in to Pinterest's sandbox first: run naturally-inked-workbench pinterest auth --sandbox-only.",
    );
  });
});

describe("Post now with Standard access", () => {
  const standard = { access: "standard" as const };

  it("hides the Trial hint, confirms before posting, and shows Posted early afterwards", async () => {
    const pin = reviewPin({
      id: "p1",
      status: "approved",
      board: "Programmer Shirts",
      slot_at: slotAt(1),
    });
    const { server, panel } = await openDesktopPin(pin, standard);
    server.on("POST", "/api/pinterest/pins/{pin}/post-now", () => ({
      ...pin,
      ...atStatus("posted"),
      posted_early: true,
      locked: true,
      pinterest_id: "9001",
      url: "https://www.pinterest.com/pin/9001/",
    }));

    const button = await panel().findByRole("button", { name: "Post now" });
    expect(panel().queryByText(/Trial:/)).toBeNull();

    // Pressing Post now opens the confirm dialog without calling the server yet.
    fireEvent.click(button);
    const dialog = await screen.findByRole("dialog", { name: "Post this pin now?" });
    expect(dialog.parentElement).toBe(document.body);
    expect(dialog).toHaveTextContent(
      "It goes on Pinterest at once, on the board Programmer Shirts, and won't post again Mon Dec 28 at 8:00 pm ET.",
    );
    expect(server.sent("POST", "/api/pinterest/pins/p1/post-now")).toHaveLength(0);

    // Cancel closes without posting.
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog", { name: "Post this pin now?" })).toBeNull();
    expect(server.sent("POST", "/api/pinterest/pins/p1/post-now")).toHaveLength(0);

    // Confirm posts and updates the pin to Posted early with its link.
    fireEvent.click(button);
    const confirm = await screen.findByRole("dialog", { name: "Post this pin now?" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Post now" }));

    await waitFor(() =>
      expect(server.sent("POST", "/api/pinterest/pins/p1/post-now")).toHaveLength(1),
    );
    expect(await panel().findByText("Posted · Mon Dec 28")).toBeInTheDocument();
    expect(panel().queryByRole("button", { name: "Post now" })).toBeNull();

    fireEvent.click(panel().getByRole("tab", { name: "Details" }));
    expect(panel().getByText("Posted early")).toBeInTheDocument();
    expect(panel().getByRole("link", { name: "On Pinterest ↗" })).toHaveAttribute(
      "href",
      "https://www.pinterest.com/pin/9001/",
    );
  });
});

describe("Post now on a phone pin page", () => {
  beforeEach(() => onPhone());

  it("sits under the status chip on an approved pin and makes a sandbox copy", async () => {
    const pin = reviewPin({ id: "p1", status: "approved", slot_at: slotAt(1) });
    const server = serveWeek(pinWeek([pin]));
    server.on("POST", "/api/pinterest/pins/{pin}/post-now", () => ({
      ...pin,
      sandbox: { status: "made", at: TODAY.toISOString(), error: null },
    }));
    renderAt("/pinterest/pin/p1", {
      "/pinterest": <PinterestPage />,
      "/pinterest/pin/:id": <PinterestPage />,
    });

    const page = within(await screen.findByRole("dialog", { name: "Mon Dec 28 · 1 of 1" }));
    const button = await page.findByRole("button", { name: "Post now" });
    // Directly under the status chip and above the details.
    const status = page.getByText("Approved · Mon Dec 28");
    const details = page.getByText("Why this pin");
    expect(status.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(button.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    fireEvent.click(button);
    expect(await page.findByText("Sandbox test made 8:14 pm")).toBeInTheDocument();
    expect(must(server.sent("POST", "/api/pinterest/pins/p1/post-now")[0]).method).toBe("POST");
  });
});
