import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { must } from "../../test/helpers";
import { renderAt } from "../../test/router";
import type { components } from "../../api/schema";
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
import { PinterestPage } from "./PinterestPage";
import type { Pattern } from "./week";

type Pin = ReturnType<typeof reviewPin>;

/** Next week's page over `week`: seven pins to review, unless said otherwise. */
function renderWeek(week = pinWeek(sevenPins())) {
  const server = serveWeek(week);
  renderAt("/pinterest", {
    "/pinterest": <PinterestPage />,
    "/pinterest/year": <PinterestPage />,
  });
  return server;
}

/** Seven pins, `id`'s one changed. */
const pinsWith = (id: string, over: Partial<Pin>) =>
  sevenPins().map((p) => (p.id === id ? { ...p, ...over } : p));

const card = (day: string) => screen.findByRole("button", { name: new RegExp(`^${day}: `) });
const [MON, TUE, WED, THU, FRI] = [
  "Monday Dec 28",
  "Tuesday Dec 29",
  "Wednesday Dec 30",
  "Thursday Dec 31",
  "Friday Jan 1",
];
const slotOf = (row: HTMLElement) => must(row.closest("li"));
const panel = () => screen.getByRole("complementary");
const inPanel = () => within(panel());

async function panelTabRow() {
  const tabs = await within(await screen.findByRole("complementary")).findByRole("tablist", {
    name: "Pin",
  });
  return within(must(tabs.parentElement));
}

/** The page over `week`, its panel on Details. */
async function openDetails(week?: Parameters<typeof renderWeek>[0]) {
  const server = renderWeek(week);
  fireEvent.click((await panelTabRow()).getByRole("tab", { name: "Details" }));
  return server;
}

const press = async (scope: ReturnType<typeof within>, name: string, role = "button") =>
  fireEvent.click(await scope.findByRole(role, { name }));

const dataTransfer = {
  setData: () => undefined,
  getData: () => "",
  dropEffect: "",
  effectAllowed: "",
};

/** Drags the pin of `day` over `onto`, to be dropped there. */
async function dragOver(day: string, onto: HTMLElement) {
  fireEvent.dragStart(await card(day), { dataTransfer });
  fireEvent.dragOver(slotOf(onto), { dataTransfer });
}

type Server = ReturnType<typeof renderWeek>;
/** What the page asked to change of the first pin. */
const patches = (server: Server) =>
  server.sent("PATCH", "/api/pinterest/pins/p1").map((request) => request.body);
const posted = (server: Server, action: string) =>
  server.sent("POST", `/api/pinterest/pins/p1/${action}`).map((request) => request.body);

const version = (n: number, used_at: string | null = null) => ({
  id: `v${n}`,
  title: `Version ${n}`,
  description: "Words",
  keywords: [],
  created_at: "2026-12-01T09:00:00Z",
  used_at,
});
const offersVersions = (server: Server, ...variants: ReturnType<typeof version>[]) =>
  server.on("GET", "/api/pinterest/options/{pin}", () => ({
    mockups: [],
    colours: [],
    artwork: false,
    variants,
    boards: [],
  }));

const fillListing = (
  name: string,
  title: string,
  shortlisted: boolean,
): components["schemas"]["FillListing"] => ({
  name,
  title,
  section: null,
  shortlisted,
  reasons: { seasonal: [], units_sold: 0 },
});

afterEach(() => vi.useRealTimers());

describe("PinterestPage: the desktop week", () => {
  it("heads the week with its dates, posting days and how many are approved", async () => {
    renderWeek(pinWeek(pinsWith("p2", atStatus("approved"))));
    const heading = "Dec 28 – Jan 3 · Every day, 8 pm ET · 1 of 7 approved";
    expect(await screen.findByText(heading)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Next week" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Pins" })).toHaveAttribute("aria-selected", "true");
  });

  it("names the posting days for three a week", async () => {
    const slots = [1, 3, 5].map((day, i) => ({
      slot: i + 1,
      at: slotAt(day),
      pin: reviewPin({ id: `p${i + 1}`, slot_at: slotAt(day) }),
    }));
    renderWeek({ ...pinWeek([], {}, 0), slots });
    const heading = "Dec 28 – Jan 3 · Mon, Wed, Fri, 8 pm ET · 0 of 3 approved";
    expect(await screen.findByText(heading)).toBeInTheDocument();
  });

  it("selects the first pin to review on load, and another when its card is clicked", async () => {
    renderWeek(pinWeek(pinsWith("p1", atStatus("approved"))));
    expect(await card(TUE)).toHaveAttribute("aria-current", "true");
    expect(panel()).toHaveAccessibleName("Tuesday pin");
    fireEvent.click(await card(THU));
    expect(await card(THU)).toHaveClass("is-sel");
    expect(panel()).toHaveAccessibleName("Thursday pin");
  });

  it("approves, skips and undoes a pin from its row, with no Approve all", async () => {
    const server = renderWeek();
    server.on("PATCH", "/api/pinterest/pins/{pin}", ({ body }) =>
      reviewPin({ id: "p1", slot_at: slotAt(1), ...(body as object) }),
    );
    const monday = within(await card(MON));
    expect(screen.queryByRole("button", { name: /Approve all/ })).not.toBeInTheDocument();
    await press(monday, "Approve");
    expect(await monday.findByText("Approved")).toBeInTheDocument();
    expect(await screen.findByText(/1 of 7 approved/)).toBeInTheDocument();
    await press(monday, "Undo");
    await press(monday, "Skip");
    expect(await monday.findByText("Skipped")).toBeInTheDocument();
    const statuses = ["approved", "pending", "skipped"].map((status) => ({ status }));
    await waitFor(() => expect(patches(server)).toEqual(statuses));
  });

  it("swaps two pins by dragging one card onto another, landing once the answer is in", async () => {
    const server = renderWeek();
    const swapped: Record<string, string> = { p1: slotAt(3), p3: slotAt(1) };
    // Slower than the landing: it must still play on the cards in their new places.
    server.on("POST", "/api/pinterest/pins/{pin}/move", async () => {
      await new Promise((done) => setTimeout(done, 600));
      return pinWeek(sevenPins().map((p) => ({ ...p, slot_at: swapped[p.id] ?? p.slot_at })));
    });
    const wednesday = await card(WED);
    await dragOver(MON, wednesday);
    expect(wednesday).toHaveClass("is-leaving");
    expect(slotOf(wednesday)).toHaveClass("is-target");
    fireEvent.drop(slotOf(wednesday), { dataTransfer });
    await waitFor(() => expect(posted(server, "move")).toEqual([{ slot: 3 }]));
    await waitFor(() =>
      expect(card(WED)).resolves.toHaveAccessibleName("Wednesday Dec 30: listing-1"),
    );
    expect(await card(WED)).toHaveClass("is-landed");
    expect(await card(MON)).toHaveClass("is-landed");
  });

  it("moves a pin to an empty slot it is dropped on", async () => {
    const pins = sevenPins().filter((p) => p.id !== "p5");
    const server = renderWeek(pinWeek(pins));
    server.on("POST", "/api/pinterest/pins/{pin}/move", () =>
      pinWeek(pins.map((p) => (p.id === "p1" ? { ...p, slot_at: slotAt(5) } : p))),
    );
    const friday = await card(FRI);
    expect(friday).toHaveAccessibleName("Friday Jan 1: no pin");
    await dragOver(MON, friday);
    fireEvent.drop(slotOf(friday), { dataTransfer });
    await waitFor(() => expect(posted(server, "move")).toEqual([{ slot: 5 }]));
    const moved = await screen.findByRole("button", { name: "Friday Jan 1: listing-1" });
    expect(moved).toBeInTheDocument();
    expect(await card(MON)).toHaveAccessibleName("Monday Dec 28: no pin");
  });

  it("gives a pin gone to Pinterest no handle and takes no drop on it", async () => {
    const server = renderWeek(pinWeek(pinsWith("p2", { ...atStatus("scheduled"), locked: true })));
    const tuesday = await card(TUE);
    expect(tuesday).not.toHaveAttribute("draggable", "true");
    expect(within(tuesday).getByText("Scheduled")).toBeInTheDocument();
    expect(within(tuesday).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    await dragOver(MON, tuesday);
    expect(tuesday).not.toHaveClass("is-leaving");
    fireEvent.drop(slotOf(tuesday), { dataTransfer });
    expect(posted(server, "move")).toHaveLength(0);
  });

  it("heads the panel with Pin and Details, the status chip with its day, and Remove", async () => {
    renderWeek();
    const row = await panelTabRow();
    expect(row.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Pin", "Details"]);
    expect(row.getByText("To review · Mon Dec 28")).toBeInTheDocument();
    expect(row.getByRole("button", { name: "Remove" })).toBeInTheDocument();
    expect(inPanel().getByRole("img", { name: "listing-1 pin" })).toBeInTheDocument();

    await press(row, "Details", "tab");
    expect(await inPanel().findByText("Seasonal · New Years Eve in 3 days")).toBeInTheDocument();
    expect(inPanel().getByText("Mon Dec 28, 8:00 pm ET")).toBeInTheDocument();
    for (const [name, href] of [
      ["Listing title 1", "/listings/listing-1"],
      ["Etsy ↗", "https://naturallyinkedstudio.etsy.com/listing/111"],
    ] as const)
      expect(inPanel().getByRole("link", { name })).toHaveAttribute("href", href);
  });

  it("says why a pin posting after its occasion began, with one version", async () => {
    const server = renderWeek();
    offersVersions(server, version(7));
    fireEvent.click(await card("Sunday Jan 3"));
    await press(await panelTabRow(), "Details", "tab");
    const why = "Seasonal · New Years Eve since Dec 31";
    expect(await inPanel().findByText(why)).toBeInTheDocument();
    expect(inPanel().getByText("Title and description · 1 version")).toBeInTheDocument();
  });

  it("re-renders a pin with another mockup, its image spinning until the new one is ready", async () => {
    let week = pinWeek(sevenPins());
    const server = await openDetails();
    server.on("GET", "/api/pinterest/weeks", () => [week]);
    server.on("POST", "/api/pinterest/pins/{pin}/image", ({ body }) => {
      const { mockup } = body as { mockup: string };
      const media = { render: "pending" as const };
      const listing_name = "listing-1";
      const changed = reviewPin({
        id: "p1",
        listing_name,
        source: { mockup },
        media,
        media_url: null,
      });
      week = pinWeek([changed, ...sevenPins().slice(1)]);
      return changed;
    });
    await press(inPanel(), "Change image");
    await press(screen, "Mockup 2", "menuitem");
    const mockup = "listings/a/mockups/2.jpg";
    await waitFor(() => expect(posted(server, "image")).toEqual([{ pattern: "mockup", mockup }]));
    const monday = within(await card(MON));
    expect(await monday.findByText("Rendering…")).toBeInTheDocument();
    expect(inPanel().getByRole("button", { name: "Rendering…" })).toBeDisabled();
    expect(monday.getByRole("button", { name: "Approve" })).toBeDisabled();
    week = pinWeek(sevenPins());
    await waitFor(
      () => expect(inPanel().getByRole("button", { name: "Change image" })).toBeEnabled(),
      { timeout: 4000 },
    );
  });

  it("offers artwork alone on each colour", async () => {
    const server = await openDetails();
    server.on("POST", "/api/pinterest/pins/{pin}/image", () => reviewPin({ id: "p1" }));
    await press(inPanel(), "Change image");
    await press(screen, "Artwork on Navy", "menuitem");
    const artwork = { pattern: "artwork", colour: "#1f2a44" };
    await waitFor(() => expect(posted(server, "image")).toEqual([artwork]));
  });

  it("edits the text with its counters, and shows the hand version as Edited", async () => {
    const server = await openDetails();
    server.on("PATCH", "/api/pinterest/pins/{pin}", ({ body }) =>
      reviewPin({ id: "p1", listing_name: "listing-1", variant_id: null, ...(body as object) }),
    );
    expect(await inPanel().findByText("Title and description · 2 versions")).toBeInTheDocument();
    await press(inPanel(), "Edit text");
    expect(inPanel().getByText("11 / 100")).toBeInTheDocument();
    expect(inPanel().getByText("41 / 500")).toBeInTheDocument();
    const title = inPanel().getByLabelText("Title");
    fireEvent.change(title, { target: { value: "My title" } });
    expect(inPanel().getByText("8 / 100")).toBeInTheDocument();
    expect(title).toHaveAttribute("maxLength", "100");
    expect(inPanel().getByLabelText("Description")).toHaveAttribute("maxLength", "500");
    await press(inPanel(), "Save text");
    const description = "A neon line-art take on Klimt's The Kiss.";
    await waitFor(() => expect(patches(server)).toEqual([{ title: "My title", description }]));
    expect(await inPanel().findByText("Title and description · 3 versions")).toBeInTheDocument();
    expect(inPanel().getByRole("radio", { name: /My title/ })).toBeChecked();
    expect(inPanel().getByText("Edited")).toBeInTheDocument();
  });

  it("lists every stored version, a used one marked Used, and picks another", async () => {
    const server = renderWeek();
    offersVersions(server, version(1), version(2, "2026-12-08T20:00:00Z"), version(3));
    server.on("PATCH", "/api/pinterest/pins/{pin}", () =>
      reviewPin({ id: "p1", variant_id: "v2" }),
    );
    await press(await panelTabRow(), "Details", "tab");
    expect(await inPanel().findByText("Title and description · 3 versions")).toBeInTheDocument();
    const radio = (name: RegExp) => inPanel().getByRole("radio", { name });
    expect(radio(/Version 2/).closest("label")).toHaveTextContent("Used");
    expect(radio(/Version 3/).closest("label")).not.toHaveTextContent("Used");
    fireEvent.click(radio(/Version 2/));
    await waitFor(() => expect(patches(server)).toEqual([{ variant_id: "v2" }]));
  });

  it("changes the board, or names a new one with New board…", async () => {
    const server = await openDetails();
    server.on("PATCH", "/api/pinterest/pins/{pin}", ({ body }) => {
      const { board } = body as { board: string };
      return reviewPin({ id: "p1", board, new_board: board === "Valentines Shirts" });
    });
    const select = await inPanel().findByRole("combobox", { name: "Board" });
    const boards = ["Art Lover Shirts", "New Years Eve Shirts", "New board…"];
    await waitFor(() =>
      expect([...select.querySelectorAll("option")].map((o) => o.textContent)).toEqual(boards),
    );
    fireEvent.change(select, { target: { value: "Art Lover Shirts" } });
    await waitFor(() => expect(select).toHaveValue("Art Lover Shirts"));
    fireEvent.change(select, { target: { value: "__new" } });
    expect(inPanel().queryByRole("combobox", { name: "Board" })).not.toBeInTheDocument();
    const named = { target: { value: "Valentines Shirts" } };
    fireEvent.change(inPanel().getByLabelText("New board name"), named);
    await press(inPanel(), "Use");
    const asked = [{ board: "Art Lover Shirts" }, { board: "Valentines Shirts" }];
    await waitFor(() => expect(patches(server)).toEqual(asked));
    expect(await inPanel().findByText("New board")).toBeInTheDocument();
    expect(inPanel().getByRole("combobox", { name: "Board" })).toHaveValue("Valentines Shirts");
  });

  it("moves a pin to another day with the day chips", async () => {
    const server = await openDetails();
    server.on("POST", "/api/pinterest/pins/{pin}/move", () => pinWeek(sevenPins()));
    const own = inPanel().getByRole("button", { name: "Mon Dec 28" });
    expect(own).toHaveAttribute("aria-pressed", "true");
    await press(inPanel(), "Thu Dec 31");
    await waitFor(() => expect(posted(server, "move")).toEqual([{ slot: 4 }]));
  });

  it("removes a pin, leaving its slot to fill", async () => {
    const server = renderWeek();
    server.on("PATCH", "/api/pinterest/pins/{pin}", () =>
      reviewPin({ id: "p1", status: "removed", slot_at: null, locked: true }),
    );
    await press(await panelTabRow(), "Remove");
    await waitFor(() => expect(patches(server)).toEqual([{ status: "removed" }]));
    expect(await screen.findByRole("heading", { name: "No pin on Monday" })).toBeInTheDocument();
    expect(await card(MON)).toHaveAccessibleName("Monday Dec 28: no pin");
    expect(inPanel().getByRole("button", { name: "Fill" })).toBeInTheDocument();
  });

  it("fills an empty slot with a listing found by search, shortlisted ones first", async () => {
    const server = renderWeek(pinWeek(sevenPins().filter((p) => p.id !== "p2")));
    server.on("GET", "/api/pinterest/weeks/{week}/listings", ({ query }) =>
      [
        fillListing("cheers-2027", "Cheers to 2027 Shirt", true),
        fillListing("park-tee", "National Park Tee", false),
      ].filter((l) => l.title.toLowerCase().includes(query.get("q") ?? "")),
    );
    const listing = "park-tee";
    const reasons = { seasonal: [], units_sold: 0 };
    server.on("POST", "/api/pinterest/weeks/{week}/fill", () =>
      reviewPin({ id: "p8", slot_at: slotAt(2), listing_name: listing, reasons }),
    );
    await press(within(await card(TUE)), "Fill");
    const fill = within(await screen.findByRole("complementary", { name: "Fill Tuesday, Dec 29" }));
    expect(await fill.findByText("On the week's shortlist")).toBeInTheDocument();
    fireEvent.change(fill.getByLabelText("Search listings"), { target: { value: "park" } });
    await waitFor(() => expect(fill.queryByText("Cheers to 2027 Shirt")).not.toBeInTheDocument());
    await press(fill, "Pin National Park Tee");
    const sent = () => server.sent("POST", `/api/pinterest/weeks/${WEEK_ID}/fill`);
    await waitFor(() => expect(sent()[0]?.body).toEqual({ slot: 2, listing }));
    expect(await card(TUE)).toHaveAccessibleName("Tuesday Dec 29: park-tee");
    expect(within(await card(TUE)).getByText("Your pick")).toBeInTheDocument();
  });

  it.each([
    [
      "days have no pin after a timeout",
      pinWeek(sevenPins().slice(0, 5), { timed_out: true }),
      "2 days have no pin. Fill them or leave them empty.",
    ],
    [
      "the agent is still building it, showing the pins added so far",
      pinWeek(sevenPins().slice(0, 2), { status: "building" }),
      "Preparing next week's pins…",
    ],
  ])("says when %s", async (_, week, says) => {
    renderWeek(week);
    expect(await screen.findByText(says)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Next week" })).toBeInTheDocument();
    expect(await card(MON)).toHaveAccessibleName("Monday Dec 28: listing-1");
  });

  it("heads a running week This week, with every pin on show while it is alone", async () => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date(slotAt(4)) });
    renderWeek(pinWeek(sevenPins(), { status: "running" }));
    expect(await screen.findByRole("heading", { name: "This week" })).toBeInTheDocument();
    expect(await card(MON)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /earlier/ })).not.toBeInTheDocument();
  });

  it("says when there is no pin week yet", async () => {
    renderWeek().on("GET", "/api/pinterest/weeks", () => []);
    expect(await screen.findByRole("heading", { name: "No pin week yet" })).toBeInTheDocument();
  });

  it("shows a failed render as a broken picture that can't be approved", async () => {
    const media = { render: "failed" as const, render_error: "No mockup" };
    await openDetails(pinWeek(pinsWith("p1", { media })));
    const monday = within(await card(MON));
    expect(monday.getByRole("img", { name: "The image didn't render" })).toBeInTheDocument();
    expect(monday.getByRole("button", { name: "Approve" })).toBeDisabled();
    expect(inPanel().getByRole("button", { name: "Change image" })).toBeEnabled();
  });

  it("plays a slideshow muted and looping in the Pin tab, paused and played by its button", async () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
    renderWeek(pinWeek([videoPin({ id: "p1" }), ...sevenPins().slice(1)]));
    const cover = "/api/pinterest/pins/p1/cover?v=1";
    const small = "/api/pinterest/pins/p1/picture?v=1";
    expect((await card(MON)).querySelector(`img[src='${small}']`)).not.toBeNull();
    const clip = must(panel().querySelector("video"));
    expect(clip).toHaveAttribute("src", "/api/pinterest/pins/p1/media?v=1");
    expect(clip).toHaveAttribute("poster", cover);
    expect(clip).toMatchObject({ muted: true, loop: true });
    expect(clip).toHaveAttribute("playsinline");

    const paused = (value: boolean) =>
      Object.defineProperty(clip, "paused", { value, configurable: true });
    paused(false);
    await press(inPanel(), "Pause video");
    expect(pause).toHaveBeenCalledTimes(1);
    paused(true);
    fireEvent.pause(clip);
    await press(inPanel(), "Play video");
    expect(play).toHaveBeenCalledTimes(1);
    fireEvent.play(clip);
    expect(inPanel().getByRole("button", { name: "Pause video" })).toBeInTheDocument();
  });

  it("frames a plain mockup and a slideshow square, an AI scene and artwork alone 2:3", async () => {
    const patterns: Pattern[] = ["mockup", "model", "flatlay", "artwork"];
    const pins = sevenPins().map((p, i) => ({ ...p, pattern: patterns[i] ?? "mockup" }));
    pins[4] = videoPin({ id: "p5", slot_at: slotAt(5) });
    renderWeek(pinWeek(pins));
    const days = await Promise.all([MON, TUE, WED, THU, FRI].map((day) => card(day)));
    const square = days.map((day) => must(day.querySelector("figure")).matches(".pp-img--square"));
    expect(square).toEqual([true, false, false, false, true]);
  });

  it("opens This Year from its tab", async () => {
    renderWeek().on("GET", "/api/pinterest/occasions", () => ({
      revision: "r1",
      occasions: [],
      sections: [],
    }));
    await card(MON);
    await press(screen, "This Year", "tab");
    expect(await screen.findByRole("button", { name: "Add occasion" })).toBeInTheDocument();
  });
});
