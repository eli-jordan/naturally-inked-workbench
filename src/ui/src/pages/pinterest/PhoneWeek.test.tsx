import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { deferred, must } from "../../test/helpers";
import {
  atStatus,
  pinWeek,
  reviewPin,
  serveWeek,
  sevenPins,
  slotAt,
  videoPin,
  WEEK_ID,
} from "../../test/pinterest";
import { renderAt } from "../../test/router";
import { drag, onPhone, swipeCardOpen } from "../../test/touch";
import { PinterestPage } from "./PinterestPage";

/** The week on a phone (interactions, *The week on a phone*): a list like the listing editor's
 * phone images list, and each pin's own page over it. */

type Pin = ReturnType<typeof reviewPin>;

const MONDAY = "Mon Dec 28 · 1 of 7";
const HANDLE = "Drag to another day";

/** The week over `pins` at `path`, its server answering an edit with the pin it changed. */
function renderPhone(pins: Pin[] = sevenPins(), path = "/pinterest") {
  const server = serveWeek(pinWeek(pins));
  server.on("PATCH", "/api/pinterest/pins/{pin}", ({ params, body }) => {
    const changed = { ...must(pins.find((p) => p.id === params.pin)), ...(body as object) };
    const removed = (body as { status?: string }).status === "removed";
    return removed ? { ...changed, slot_at: null, locked: true } : changed;
  });
  renderAt(path, {
    "/pinterest": <PinterestPage />,
    "/pinterest/pin/:id": <PinterestPage />,
    "/pinterest/fill/:week/:slot": <PinterestPage />,
  });
  return server;
}
type Server = ReturnType<typeof renderPhone>;

/** Seven pins, some changed by id. */
const pinsWith = (over: Record<string, Partial<Pin>>) =>
  sevenPins().map((p) => ({ ...p, ...over[p.id] }));

const patches = (server: Server, id = "p1") =>
  server.sent("PATCH", `/api/pinterest/pins/${id}`).map((request) => request.body);
const posted = (server: Server, action: string) =>
  server.sent("POST", `/api/pinterest/pins/p1/${action}`).map((request) => request.body);

async function openList(pins?: Pin[]) {
  const server = renderPhone(pins);
  await screen.findByRole("list", { name: "Next week's pins" });
  return server;
}
const rows = () =>
  within(screen.getByRole("list", { name: "Next week's pins" })).getAllByRole("listitem");
const row = (index: number) => must(rows()[index]);
const inRow = (index: number) => within(row(index));
/** A slot's card: what a drag moves, without the slot's day and time. */
const card = (index: number) => must(row(index).querySelector<HTMLElement>(".pl-row"));
const dates = () => rows().map((r) => r.firstChild?.textContent);
const DATES = ["Mon Dec 28", "Tue Dec 29", "Wed Dec 30", "Thu Dec 31", "Fri Jan 1"]
  .concat("Sat Jan 2", "Sun Jan 3")
  .map((day) => `${day} · 8 pm`);

const sheet = async (name: string) => within(await screen.findByRole("dialog", { name }));
const page = () => within(screen.getByRole("dialog", { name: /^\w{3} \w{3} \d+ · \d+ of \d+$/ }));
const openPin = async (id = "p1", pins?: Pin[], title = MONDAY) => {
  const server = renderPhone(pins, `/pinterest/pin/${id}`);
  await sheet(title);
  return server;
};
const closed = (name?: string) =>
  waitFor(() => expect(screen.queryByRole("dialog", name ? { name } : {})).toBeNull());
const press = async (scope: ReturnType<typeof within>, name: string | RegExp) =>
  fireEvent.click(await scope.findByRole("button", { name }));

/** Drags Monday's pin (centre 45) below Wednesday's centre (245), and lets it settle: cards 90px
 * tall, 10px apart, from the top of the page. */
async function dragMondayBelowWednesday() {
  vi.useFakeTimers();
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const slot = this.classList.contains("pl-row") ? this.parentElement : null;
    const top = (slot ? [...(slot.parentElement?.children ?? [])].indexOf(slot) : 0) * 100;
    return new DOMRect(0, top, 390, 90);
  });
  act(() => drag(inRow(0).getByTitle(HANDLE), [20, 45], [20, 260]));
  // The row settles in 160ms, then the list shows the new order before the server answers.
  await act(async () => {
    vi.advanceTimersByTime(500);
    await Promise.resolve();
  });
  vi.useRealTimers();
}

beforeEach(() => onPhone());

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the week's list on a phone", () => {
  it("shows a row per slot with its day and time over a card of picture and title", async () => {
    await openList(sevenPins().filter((p) => p.id !== "p3"));
    expect(dates()).toEqual(DATES);
    const open = { name: "Open Mon Dec 28 · 8 pm: Pin title 1" };
    const monday = within(inRow(0).getByRole("button", open));
    expect(monday.getByText("Pin title 1")).toBeInTheDocument();
    expect(monday.getByRole("img", { name: "listing-1 pin" })).toBeInTheDocument();
    // The day and time stay in the slot, outside the card a drag moves.
    expect(card(0)).toContainElement(inRow(0).getByTitle(HANDLE));
    expect(card(0)).not.toContainElement(inRow(0).getByText("Mon Dec 28 · 8 pm"));
    const empty = inRow(2).getByRole("button", { name: "Wed Dec 30: no pin, tap to fill" });
    expect(empty).toHaveTextContent("No pin");
    expect(row(2)).toHaveTextContent("Tap to fill");
    // Each pin is approved on its own.
    expect(screen.queryByRole("button", { name: /Approve all/ })).toBeNull();
  });

  it("shows the desktop row's chips on each card", async () => {
    const bestSeller = { reasons: { seasonal: [], units_sold: 4 }, ...atStatus("approved") };
    const pins = pinsWith({
      p3: { pattern: "model", media: { render: "pending" } },
      p4: { board: "Programmer Shirts", new_board: true },
    });
    pins[1] = videoPin({ ...must(pins[1]), pattern: "video", ...bestSeller });
    await openList(pins);
    const chips = (index: number) =>
      [...card(index).querySelectorAll(".pad-chips > *")].map((chip) => chip.textContent);
    // A pin waiting for review has no status chip, as on the desktop.
    expect(chips(0)).toEqual(["Seasonal · New Years Eve", "App-made"]);
    expect(chips(1)).toEqual(["Approved", "Best seller", "App-made video"]);
    expect(chips(2)).toEqual(["Rendering…", "Seasonal · New Years Eve", "AI scene"]);
    // A board the agent proposed, which the first post would create.
    expect(chips(3)).toContain("New board · Programmer Shirts");
  });

  it("gives the pins the slots in order after a handle drag", async () => {
    const pins = sevenPins();
    const server = await openList(pins);
    // Each move swaps the dragged pin with its neighbour, as the server does, once let go.
    const at = new Map(pins.map((p) => [p.id, p.slot_at]));
    const held = deferred<null>();
    server.on("POST", "/api/pinterest/pins/{pin}/move", async ({ params, body }) => {
      await held.promise;
      const target = slotAt((body as { slot: number }).slot);
      const from = at.get(params.pin ?? "") ?? null;
      for (const [id, when] of at) if (when === target) at.set(id, from);
      at.set(params.pin ?? "", target);
      return pinWeek(pins.map((p) => ({ ...p, slot_at: at.get(p.id) ?? null })));
    });
    await dragMondayBelowWednesday();
    const titles = () =>
      [0, 1, 2].map((index) => inRow(index).getByRole("button", { name: /^Open / }).ariaLabel);
    const moved = [
      "Open Mon Dec 28 · 8 pm: Pin title 2",
      "Open Tue Dec 29 · 8 pm: Pin title 3",
      "Open Wed Dec 30 · 8 pm: Pin title 1",
    ];
    expect(titles()).toEqual(moved);
    // The days stayed in their slots; Monday's card now sits under Wednesday.
    expect(dates()).toEqual(DATES);
    expect(within(card(2)).getByText("Pin title 1")).toBeInTheDocument();
    held.resolve(null);
    await waitFor(() => expect(posted(server, "move")).toEqual([{ slot: 2 }, { slot: 3 }]));
    await waitFor(() => expect(titles()).toEqual(moved));
  });

  it("locks a pin gone to Pinterest: no handle, and a drop that would move it is refused", async () => {
    const server = await openList(pinsWith({ p2: { ...atStatus("scheduled"), locked: true } }));
    expect(inRow(1).queryByTitle(HANDLE)).toBeNull();
    expect(inRow(1).getByTitle("Gone to Pinterest: it keeps its day")).toBeInTheDocument();
    expect(inRow(1).queryByRole("button", { name: /^Remove/ })).toBeNull();
    // Monday's pin dropped on Wednesday would push Tuesday's scheduled pin to Monday.
    await dragMondayBelowWednesday();
    expect(posted(server, "move")).toHaveLength(0);
  });

  it("removes a pin swiped left, leaving an empty row that opens Fill", async () => {
    const server = await openList();
    server.on("GET", "/api/pinterest/weeks/{week}/listings", () => []);
    swipeCardOpen(row(1));
    await press(inRow(1), "Remove Pin title 2 from the week");
    await waitFor(() => expect(patches(server, "p2")).toEqual([{ status: "removed" }]));
    await press(inRow(1), "Tue Dec 29: no pin, tap to fill");
    expect(await sheet("Fill Tuesday, Dec 29")).toBeDefined();
  });

  it("fills an empty day from its own page and goes back to the list", async () => {
    const server = renderPhone(sevenPins().filter((p) => p.id !== "p2"));
    const listing = "park-tee";
    const title = "National Park Tee";
    const reasons = { seasonal: [], units_sold: 0 };
    server.on("GET", "/api/pinterest/weeks/{week}/listings", () => [
      { name: listing, title, section: null, shortlisted: false, reasons },
    ]);
    server.on("POST", "/api/pinterest/weeks/{week}/fill", () =>
      reviewPin({ id: "p8", slot_at: slotAt(2), listing_name: listing, title: "Park" }),
    );
    await press(screen, "Tue Dec 29: no pin, tap to fill");
    await press(await sheet("Fill Tuesday, Dec 29"), `Pin ${title}`);
    const filled = () => server.sent("POST", `/api/pinterest/weeks/${WEEK_ID}/fill`);
    await waitFor(() => expect(filled()[0]?.body).toEqual({ slot: 2, listing }));
    await closed();
    const open = await screen.findByRole("button", { name: "Open Tue Dec 29 · 8 pm: Park" });
    expect(open).toBeInTheDocument();
  });
});

describe("a pin's page on a phone", () => {
  it("opens from a tap on its row, counting the pin among the week's", async () => {
    renderPhone();
    await press(screen, /^Open Wed Dec 30/);
    await sheet("Wed Dec 30 · 3 of 7");
    expect(page().getByText(/^Plain mockup · App-made/)).toBeInTheDocument();
    expect(page().getByText("Why this pin")).toBeInTheDocument();
    const listing = page().getByRole("link", { name: "Listing title 3" });
    expect(listing).toHaveAttribute("href", "/listings/listing-3");
    await press(page(), "Back to The week");
    await closed();
    expect(rows()).toHaveLength(7);
  });

  it("plays a slideshow inline with a button that pauses it", async () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
    await openPin("p1", [videoPin({ id: "p1" }), ...sevenPins().slice(1)]);
    const clip = must(screen.getByRole("dialog").querySelector("video"));
    expect(clip).toHaveAttribute("src", "/api/pinterest/pins/p1/media?v=1");
    expect(clip.muted).toBe(true);
    Object.defineProperty(clip, "paused", { value: false, configurable: true });
    await press(page(), "Pause video");
    expect(pause).toHaveBeenCalledTimes(1);
  });

  it("swipes the picture to the next or previous pin without deciding", async () => {
    onPhone({ reducedMotion: true });
    const server = await openPin("p2", undefined, "Tue Dec 29 · 2 of 7");
    const swipe = (from: number, to: number) => {
      const picture = must(page().getByRole("img", { name: /pin$/ }).closest(".pd-pic"));
      act(() => drag(picture, [from, 200], [to, 200]));
    };
    swipe(300, 60);
    expect(await sheet("Wed Dec 30 · 3 of 7")).toBeDefined();
    swipe(60, 300);
    swipe(60, 300);
    expect(await sheet(MONDAY)).toBeDefined();
    expect(server.taken.filter((t) => t.method !== "GET")).toHaveLength(0);
  });

  it("approves and moves on to the next pin to review, then back to the list after the last", async () => {
    // Only Monday and Wednesday wait for review.
    const approved = atStatus("approved");
    const others = { p2: approved, p4: approved, p5: approved, p6: approved, p7: approved };
    const server = renderPhone(pinsWith(others));
    await press(screen, /^Open Wed Dec 30/);
    await sheet("Wed Dec 30 · 3 of 7");
    await press(page(), "Approve");
    // On past the week's end to the first pin still waiting.
    await sheet(MONDAY);
    expect(patches(server, "p3")).toEqual([{ status: "approved" }]);
    await press(page(), "Skip");
    await closed();
    expect(patches(server)).toEqual([{ status: "skipped" }]);
    expect(rows()).toHaveLength(7);
  });

  it("can't approve a pin whose picture failed to render", async () => {
    await openPin("p1", pinsWith({ p1: { media: { render: "failed" } } }));
    expect(page().getByRole("button", { name: "Approve" })).toBeDisabled();
    expect(page().getByRole("img", { name: "The image didn't render" })).toBeInTheDocument();
  });

  it("offers no decision and no ⋯ on a pin gone to Pinterest", async () => {
    await openPin("p1", pinsWith({ p1: { ...atStatus("scheduled"), locked: true } }));
    expect(page().queryByRole("button", { name: "Approve" })).toBeNull();
    expect(page().queryByRole("button", { name: "More actions" })).toBeNull();
  });
});

describe("a pin page's ⋯ on a phone", () => {
  /** Monday's pin, `action` chosen from its ⋯. */
  async function choose(action: string) {
    const server = await openPin();
    await press(page(), "More actions");
    await press(await sheet("Listing title 1"), action);
    return server;
  }

  it("changes the image from a sheet of the listing's mockups", async () => {
    const server = await choose("Change image");
    server.on("POST", "/api/pinterest/pins/{pin}/image", () =>
      reviewPin({ id: "p1", media: { render: "pending" } }),
    );
    await press(await sheet("Change image"), "Mockup 2");
    const mockup = "listings/a/mockups/2.jpg";
    await waitFor(() => expect(posted(server, "image")).toEqual([{ pattern: "mockup", mockup }]));
    await closed("Change image");
    expect(await page().findByRole("status")).toHaveTextContent("Rendering…");
  });

  it("asks for an AI flat lay through Edit prompt in the Change image sheet", async () => {
    const server = await choose("Change image");
    const remaking = { pattern: "flatlay", prompt: "", sent_at: "2026-12-26T10:00:00Z" } as const;
    server.on("POST", "/api/pinterest/pins/{pin}/remake", () => reviewPin({ id: "p1", remaking }));
    const change = await sheet("Change image");
    await press(change, /AI flat lay/);
    fireEvent.change(change.getByLabelText("Props"), { target: { value: "a pine cone" } });
    await press(change, "Make it");
    const prompt = { setting: "", person: "", props: "a pine cone", mood: "" };
    await waitFor(() => expect(posted(server, "remake")).toEqual([{ pattern: "flatlay", prompt }]));
    await closed("Change image");
    expect(await page().findByRole("status")).toHaveTextContent("Remaking…");
    expect(page().getByRole("button", { name: "Approve" })).toBeDisabled();
  });

  it("edits the text in a sheet, with its counters", async () => {
    const server = await choose("Edit text");
    const edit = await sheet("Edit text");
    const title = "Midnight Kiss";
    fireEvent.change(edit.getByLabelText("Title"), { target: { value: title } });
    expect(edit.getByText("13 / 100")).toBeInTheDocument();
    await press(edit, "Save text");
    const description = "A neon line-art take on Klimt's The Kiss.";
    await waitFor(() => expect(patches(server)).toEqual([{ title, description }]));
    await closed("Edit text");
  });

  it("moves the pin to another day from a sheet of day chips", async () => {
    const server = await choose("Move to another day");
    server.on("POST", "/api/pinterest/pins/{pin}/move", () =>
      pinWeek(pinsWith({ p1: { slot_at: slotAt(4) }, p4: { slot_at: slotAt(1) } })),
    );
    await press(await sheet("Move to another day"), "Thu Dec 31");
    await waitFor(() => expect(posted(server, "move")).toEqual([{ slot: 4 }]));
    expect(await sheet("Thu Dec 31 · 4 of 7")).toBeDefined();
  });

  it("removes the pin and goes back to the list", async () => {
    const server = await choose("Remove");
    await waitFor(() => expect(patches(server)).toEqual([{ status: "removed" }]));
    await closed();
    const empty = { name: "Mon Dec 28: no pin, tap to fill" };
    expect(await screen.findByRole("button", empty)).toBeInTheDocument();
  });
});
