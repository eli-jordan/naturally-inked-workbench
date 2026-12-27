import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useLocation } from "react-router-dom";
import type { paths } from "../api/schema";
import type { OrderList, OrderRow } from "../api/orders";
import { nextCard, NOW, orderRow, serveOrders, stepMessage } from "../test/orders";
import { listingDetail, listingEtsy, fakeListings } from "../test/listings";
import { OrdersPage } from "./OrdersPage";
import { renderAt } from "../test/router";
import { type FakeApi, refusal } from "../test/api";
import { must } from "../test/helpers";
import { choiceTexts, filterChoices, pickFilter, removeFilter } from "../test/filters";
import { drag, onPhone, swipeCardOpen } from "../test/touch";

/** A regular order with its shipped note due. */
/** A regular order, its shipped note due unless `overrides` say. */
const regular = (overrides: Partial<OrderRow> = {}) =>
  orderRow({
    receipt: 4238047463,
    custom: false,
    phase: "follow_ups",
    buyer_first_name: "Meagan",
    listing: "Accountant Christmas Shirt",
    variant: "Crimson · M",
    status: null,
    label: "Send shipped note",
    next: "Shipped 2 Dec with UPS",
    answers: {},
    photo: null,
    design: "accountant-christmas",
    ship_by: null,
    follow_up: {
      standing: "due",
      due: "shipped",
      message: "Hi Meagan,",
      conversation_id: null,
      reply_action: null,
      can_prepare_review_request: false,
    },
    ...overrides,
  });
const REGULAR = regular();

/** The shipped note the seller approved, on its way: `says` where it has got to. */
const onItsWay = (says: string): OrderRow["next_step"] => ({
  ...REGULAR.next_step,
  kind: "on_its_way",
  title: "Shipped note on its way to Sam",
  body: "Approved. Chrome sends it on Etsy.",
  primary: null,
  message: stepMessage("wait", { kind: "shipped", says }),
});

/** A custom order's proof to send, reviewed at the order. */
const PROOF_STEP: OrderRow["next_step"] = {
  kind: "custom",
  ...nextCard(),
  message: stepMessage("review", { kind: "proof", review: "Review the proof" }),
};

const LIST: OrderList = {
  needs_you: 2,
  synced_at: "2026-12-02T14:46:00Z",
  extension_alert: null,
  orders: [
    orderRow(),
    orderRow({
      receipt: 4271402275,
      buyer_first_name: "Noor",
      people: { buyer: "Noor", recipient: "Noor" },
      listing: "Metal Pet Tee",
      status: "blocked",
      label: "Blocked",
      next: "Start T3 Code",
      answers: { photo: "photo/1.jpg", name: "Maple" },
    }),
    orderRow({
      receipt: 4269902218,
      buyer_first_name: "Lena",
      people: { buyer: "Lena", recipient: "Lena" },
      status: "proof_sent",
      label: "Proof sent",
      group: "waiting",
      next: "Waiting for Lena to reply",
      answers: {},
    }),
    orderRow({
      receipt: 4268000001,
      buyer_first_name: "Ava",
      status: "shipped",
      label: "Shipped",
      group: "done",
      next: "Shipped",
      answers: {},
    }),
    REGULAR,
  ],
};

/** The order page's stand-in says where in the page it opened. */
function OrderStandIn() {
  return <p>order page{useLocation().hash}</p>;
}

function renderPage(path = "/orders") {
  return renderAt(path, {
    "/orders": <OrdersPage />,
    "/orders/:receipt": <OrderStandIn />,
  });
}

/** The phone's section headings with their counts. */
const headings = () =>
  screen
    .getAllByRole("heading", { level: 2 })
    .filter((heading) => heading.closest("[role=dialog]") === null)
    .map((heading) => heading.textContent);

let server: FakeApi;

const listLoads = () => server.sent("GET", "/api/orders").length;

/** Meagan's order's follow-ups take a write at `route`, answering with no page (a 204), and
 * the list the page loads next shows her order as `after`. */
function moves(route: keyof paths, after: OrderRow) {
  server.on("POST", route, () => {
    server.on("GET", "/api/orders", () => ({ ...LIST, orders: [after] }));
    return new Response(null, { status: 204 });
  });
}

/** The writes Meagan's order's follow-ups took at `route`, with their bodies. */
const taken = (route: string) =>
  server.sent("POST", `/api/follow-ups/4238047463/${route}`).map((request) => request.body);

const WAITING_FOR_REPLY = {
  standing: "waiting_for_reply",
  due: null,
  message: null,
  conversation_id: 1489203317,
  reply_action: null,
  can_prepare_review_request: true,
} as const;

function group(name: string) {
  return screen.getByRole("region", { name });
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true, now: NOW });
  server = serveOrders(LIST);
  fakeListings().getListing.mockResolvedValue(listingDetail({ media: ["common-media/cover.png"] }));
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const show = (...orders: OrderRow[]) => {
  serveOrders({ ...LIST, orders });
  renderPage();
};
const reply = (follow_up: Partial<NonNullable<OrderRow["follow_up"]>>) =>
  regular({ follow_up: { ...WAITING_FOR_REPLY, can_prepare_review_request: false, ...follow_up } });
const UNREAD = reply({ standing: "reply_to_read", conversation_id: null, reply_action: "read" });
const button = (name: string) => screen.getByRole("button", { name });
const press = (name: string) => userEvent.click(button(name));
const seen = (receipt: number) => screen.queryByText(`#${receipt}`) !== null;
const [HANNAH, NOOR, LENA, AVA, MEAGAN] = LIST.orders.map((order) => order.receipt) as [
  number,
  number,
  number,
  number,
  number,
];
/** The receipts of `LIST` the page shows. */
const shown = () => LIST.orders.map((order) => order.receipt).filter(seen);
const rowOf = async (receipt: number) =>
  must((await screen.findByText(`#${receipt}`)).closest("tr"));
const picture = (row: HTMLElement) => row.querySelector("img");

describe("OrdersPage", () => {
  it("groups the orders by what they need next", async () => {
    renderPage();
    const needsYou = await screen.findByRole("region", { name: "Needs you" });
    expect(within(needsYou).getByText(`#${HANNAH}`)).toBeInTheDocument();
    expect(within(needsYou).getByText(`#${NOOR}`)).toBeInTheDocument();
    expect(within(group("Waiting")).getByText(`#${LENA}`)).toBeInTheDocument();
    expect(within(group("Done")).getByText(`#${AVA}`)).toBeInTheDocument();
    expect(screen.getByText("Synced with Etsy 14 minutes ago")).toBeInTheDocument();
  });

  it("shows each row's kind, listing, variant, status, stages, next step and ship-by date", async () => {
    renderPage();
    const row = await rowOf(HANNAH);
    for (const text of ["Custom", "Pick a proof", "Pick the design for Hannah's proof"])
      expect(within(row).getByText(text)).toBeInTheDocument();
    expect(within(row).getByText(/^Western Pet Portrait Tee · Ivory · L/)).toBeInTheDocument();
    expect(within(row).getByText("In 7 days")).toBeInTheDocument();
    expect(within(row).getByText(/ · Yesterday$/)).toBeInTheDocument();
    const chain = within(row).getByRole("list", { name: "Order progress" });
    expect(within(chain).getByLabelText("Proof: Your move")).toBeInTheDocument();
    expect(within(await rowOf(MEAGAN)).getByText("Regular")).toBeInTheDocument();
  });

  const crimson = (template: string) => ({ template, colour: "crimson" });
  it.each([
    [
      "its first Etsy image",
      "https://i.etsystatic.com/il_570xN.123.jpg",
      { listing_image_url: "https://i.etsystatic.com/il_570xN.123.jpg" },
      {},
    ],
    [
      "the purchased colour's variation mockup",
      "template=folded&colour=crimson",
      {},
      {
        etsy: listingEtsy({ variation_images: "folded" }),
        media: [{ template: "cover", colour: "ivory" }, crimson("cover"), crimson("folded")],
      },
    ],
    ["the listing's cover", "/api/files/common-media/shop/cover.png?thumbnail=1", {}, {}],
  ])("pictures a regular order with %s", async (_, src, order, listing) => {
    const media = ["common-media/cover.png"];
    fakeListings().getListing.mockResolvedValue(listingDetail({ media, ...listing }));
    show(regular(order));
    const row = await rowOf(MEAGAN);
    await waitFor(() => expect(picture(row)?.getAttribute("src")).toContain(src));
  });

  it("searches by order, buyer and pet", async () => {
    renderPage();
    const search = await screen.findByPlaceholderText("Search by order, buyer, item or pet…");
    for (const [text, receipt] of [
      ["maple", NOOR],
      ["lena", LENA],
      ["42710933", HANNAH],
    ] as const) {
      fireEvent.change(search, { target: { value: text } });
      expect(shown()).toEqual([receipt]);
    }
    expect(screen.queryByRole("region", { name: "Waiting" })).not.toBeInTheDocument();
  });

  it("filters to custom or regular orders, one custom listing, or a status", async () => {
    renderPage();
    await screen.findByText(`#${HANNAH}`);
    expect(choiceTexts("Custom listing").map((text) => text.replace(/\d/g, ""))).toEqual([
      "Any",
      "Metal Pet Tee",
      "Western Pet Portrait Tee",
    ]);
    pickFilter("Custom listing", "Metal Pet Tee");
    expect(shown()).toEqual([NOOR]);
    removeFilter("listing:Metal Pet Tee");
    pickFilter("Type", "Regular");
    expect(shown()).toEqual([MEAGAN]);
    pickFilter("Type", "Custom");
    expect(shown()).toEqual([HANNAH, NOOR, LENA, AVA]);
    pickFilter("Status", "Waiting");
    expect(shown()).toEqual([LENA]);
    expect(group("Waiting")).toBeInTheDocument();
  });

  it("opens on the listing the Listings page's orders link names", async () => {
    renderPage("/orders?listing=Metal+Pet+Tee");
    await screen.findByRole("button", { name: "Remove listing:Metal Pet Tee" });
    expect(shown()).toEqual([NOOR]);
  });

  it.each([
    ["a message due", REGULAR, ["Send Meagan the shipped note", "Hi Meagan,"]],
    [
      "a custom order's proof",
      orderRow({ next_step: PROOF_STEP }),
      ["Pick a version and check the mockup."],
    ],
  ])("opens the order at %s to send it", async (_, order, says) => {
    show(order);
    for (const text of says) expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Send on Etsy|Copy/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("link", { name: "Review & send" }));
    expect(screen.getByText("order page#outgoing")).toBeInTheDocument();
  });

  it("says how a message the seller approved is going, in place of its send button", async () => {
    show({ ...REGULAR, next_step: onItsWay("Sending…") });
    expect(await screen.findByText("Shipped note on its way to Sam")).toBeInTheDocument();
    expect(screen.getByText("Sending…")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Review & send" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Mark as sent" })).not.toBeInTheDocument();
  });

  it.each(["standing", "reply", "review_request"] as const)(
    "says a message didn't send on a %s row, whose step sends nothing",
    async (kind) => {
      const message = stepMessage("settle", { kind: "shipped", says: "Not sent: open the order" });
      show({ ...REGULAR, next_step: { ...REGULAR.next_step, kind, primary: null, message } });
      expect(await screen.findByText("Not sent: open the order")).toHaveClass("text-danger");
    },
  );

  it.each([
    [
      "Mark as sent",
      "sent",
      { kind: "shipped" },
      REGULAR,
      regular({ next: "Delivery expected 6 Dec", follow_up: reply({}).follow_up }),
      "Delivery expected 6 Dec",
    ],
    [
      "They're happy",
      "reading",
      { reading: "happy" },
      UNREAD,
      reply({ can_prepare_review_request: true }),
      "Prepare review request",
    ],
    [
      "Prepare review request",
      "prepare-review-request",
      undefined,
      reply({ can_prepare_review_request: true }),
      reply({ standing: "due", due: "review-request", message: "Would you leave a review?" }),
      "Would you leave a review?",
    ],
  ] as const)(
    "%s acts from the row, then loads the list again",
    async (name, route, body, before, after, then) => {
      show(before);
      moves(`/api/follow-ups/{receipt}/${route}`, after);
      await userEvent.click(await screen.findByRole("button", { name }));
      expect(await screen.findByText(then)).toBeInTheDocument();
      expect(taken(route)).toEqual([body]);
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
      expect(screen.queryByText("order page")).not.toBeInTheDocument();
    },
  );

  it("folds away all but the latest finished orders", async () => {
    show(...Array.from({ length: 10 }, (_, i) => orderRow({ receipt: 1 + i, group: "done" })));
    const finished = await screen.findByRole("region", { name: "Done" });
    expect(within(finished).getAllByRole("row")).toHaveLength(9);
    await press("Show all 10 finished");
    expect(within(finished).getAllByRole("row")).toHaveLength(11);
  });

  it("switches to the follow-up messages", async () => {
    renderPage();
    await screen.findByText(`#${HANNAH}`);
    expect(screen.getByRole("tab", { name: /Orders/ })).toHaveTextContent("Orders2");
    const messages = screen.getByRole("tab", { name: "Follow-up messages" });
    await userEvent.click(messages);
    expect(messages).toHaveAttribute("aria-selected", "true");
    expect(shown()).toEqual([]);
  });

  it("opens an order from anywhere on its row", async () => {
    renderPage();
    fireEvent.click(await screen.findByText("Pick the design for Hannah's proof"));
    expect(await screen.findByText("order page")).toBeInTheDocument();
  });

  it("syncs with Etsy now and shows what came in", async () => {
    const orders = [orderRow({ receipt: 4272000000 })];
    server.on("POST", "/api/orders/sync", () => ({
      ...LIST,
      synced_at: NOW.toISOString(),
      orders,
    }));
    renderPage();
    await screen.findByText(`#${HANNAH}`);
    const loads = listLoads();
    await press("Sync orders");
    expect(await screen.findByText("#4272000000")).toBeInTheDocument();
    // The synced list is the one every list reads, the nav's count included: none loads again.
    expect(listLoads()).toBe(loads);
    expect(screen.getByText("Synced with Etsy a moment ago")).toBeInTheDocument();
  });

  it.each([false, true])("says why a sync failed (phone: %s)", async (phone) => {
    if (phone) onPhone();
    server.on("POST", "/api/orders/sync", () => refusal(502, "Etsy didn't answer."));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Sync orders" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Etsy didn't answer.");
  });

  it("loads the orders again when the window regains focus", async () => {
    renderPage();
    await screen.findByText(`#${HANNAH}`);
    serveOrders({ ...LIST, orders: [orderRow({ receipt: 4273000000 })] });
    act(() => void window.dispatchEvent(new Event("focus")));
    expect(await screen.findByText("#4273000000")).toBeInTheDocument();
  });

  it.each([
    [{ sync_error: "Printify deliveries: down" }, /finish everything: Printify deliveries: down/],
    [{ extension_alert: "The extension found no messages." }, /The extension found no messages/],
  ])("shows %o", async (alert, says) => {
    serveOrders({ ...LIST, ...alert });
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent(says);
  });

  it("shows the intake alert with Sync now, which clears it once a sync works", async () => {
    const intake_alert = "The last 3 order syncs with Etsy failed: Etsy is down";
    serveOrders({ ...LIST, intake_alert });
    server.on("POST", "/api/orders/sync", () => ({ ...LIST, intake_alert: null }));
    renderPage();
    await screen.findByText(intake_alert);
    await press("Sync now");
    await waitFor(() => expect(screen.queryByText(intake_alert)).toBeNull());
  });

  it("explains an empty page", async () => {
    serveOrders({ orders: [], needs_you: 0, synced_at: null, extension_alert: null });
    renderPage();
    expect(await screen.findByText("No orders yet")).toBeInTheDocument();
    expect(screen.getByText("Not synced with Etsy yet")).toBeInTheDocument();
  });
});

/** Orders on a phone (interactions, *Phone*): one card per order, swiped for what its Next
 * step can do from the list. */
describe("Orders on a phone", () => {
  beforeEach(() => onPhone());

  const cards = async (status = "Needs you") =>
    within(await screen.findByRole("list", { name: `${status} orders` })).getAllByRole("listitem");
  const search = async (text: string) => {
    await userEvent.click(await screen.findByRole("button", { name: /^Search and filter/ }));
    await userEvent.type(screen.getByRole("searchbox", { name: "Search orders" }), text);
  };

  it("opens on what needs you, one card per order with its status, item, next step and ship-by", async () => {
    renderPage();
    const [hannah, noor, ...others] = await cards();
    expect(others).toHaveLength(1);
    const card = within(must(hannah));
    expect(card.getAllByText("Pick a proof")).toHaveLength(1);
    expect(card.getByText("Western Pet Portrait Tee")).toBeInTheDocument();
    expect(card.getByText("· Ivory · L")).toBeInTheDocument();
    expect(card.getByTitle(/^Etsy's ship-by date/)).toHaveTextContent("Due in 7 days");
    expect(within(must(noor)).getByText("Start T3 Code")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("link", { name: /Hannah/ }));
    expect(screen.getByText("order page")).toBeInTheDocument();
  });

  const unsent = stepMessage("settle", { kind: "shipped", review: "Review the note" });
  it.each([
    ["a due message", REGULAR, "Review & send", "order page#outgoing"],
    [
      "a proof to send",
      orderRow({ next_step: PROOF_STEP }),
      "Review & send",
      "order page#outgoing",
    ],
    [
      "a message that didn't send",
      { ...REGULAR, next_step: { ...REGULAR.next_step, message: unsent } },
      "Open the order",
      "order page",
    ],
  ])("swipes %s to the order", async (_, order, action, opens) => {
    show(order);
    swipeCardOpen(must((await cards())[0]));
    await press(action);
    expect(screen.getByText(opens)).toBeInTheDocument();
  });

  it("swipes an unread reply's card to Happy or Not happy", async () => {
    show(UNREAD);
    moves("/api/follow-ups/{receipt}/reading", regular({ group: "waiting", label: "Asked" }));
    swipeCardOpen(must((await cards())[0]));
    expect(button("Not happy")).toBeInTheDocument();
    await press("They're happy");
    expect(await screen.findByText("Asked")).toBeInTheDocument();
    expect(taken("reading")).toEqual([{ reading: "happy" }]);
  });

  it("has no swipe on an order with nothing to do", async () => {
    show(orderRow({ group: "done" }));
    const card = must((await cards("Done"))[0]);
    swipeCardOpen(card);
    expect(within(card).queryAllByRole("button", { name: /Open|Retry|Send/ })).toHaveLength(0);
  });

  it("filters by status in a sheet, each with its count", async () => {
    renderPage();
    await cards();
    const needsYou = filterChoices("Status").getByRole("radio", { name: /^Needs you/ });
    expect(needsYou).toBeChecked();
    expect(needsYou).toHaveTextContent("Needs you3");
    pickFilter("Status", "Any");
    expect(screen.getByRole("status")).toHaveTextContent("Showing 5 of 5 orders");
    expect(headings()).toEqual(["Needs you 3", "Waiting 1", "Done 1"]);
    pickFilter("Status", "Waiting");
    expect(headings()).toEqual(["Waiting 1"]);
  });

  it("opens all orders when none needs you", async () => {
    show(...LIST.orders.filter((row) => row.group !== "needs_you"));
    await cards("Waiting");
    expect(headings()).toEqual(["Waiting 1", "Done 1"]);
    expect(button("Search and filter orders")).toBeInTheDocument();
  });

  it("searches every status from the button's sheet, and clears it from the list", async () => {
    renderPage();
    await search("lena{Enter}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(headings()).toEqual(["Waiting 1"]);
    await press("Clear the search");
    expect(headings()).toEqual(["Needs you 3"]);
  });

  it("keeps a search to the status the seller picked, and clears both when nothing matches", async () => {
    renderPage("/orders?status=done");
    await search("lena{Enter}");
    expect(screen.getByText("No orders match.")).toBeInTheDocument();
    await press("Clear search and filters");
    expect(headings()).toEqual(["Needs you 3"]);
  });

  it("puts late orders first, then the ones that need a look", async () => {
    const people = (name: string) => ({ people: { buyer: name, recipient: name } });
    show(
      orderRow({ receipt: 1, ...people("Plain") }),
      orderRow({ receipt: 2, ...people("Stuck"), tone: "error" }),
      orderRow({ receipt: 3, ...people("Late"), ship_by_risk: "It's still on hold in Printify" }),
    );
    const names = (await cards()).map((card) => within(card).getByText(/^(Plain|Stuck|Late)$/));
    expect(names.map((name) => name.textContent)).toEqual(["Late", "Stuck", "Plain"]);
  });

  it("switches to the follow-up messages from its title, without the orders' search", async () => {
    renderPage();
    await screen.findByRole("button", { name: /^Search and filter/ });
    await userEvent.click(screen.getByRole("tab", { name: "Follow-ups" }));
    expect(screen.queryByRole("button", { name: /^Search and filter/ })).toBeNull();
    expect(button("Sync orders")).toBeInTheDocument();
  });

  it("syncs orders from the round button, which says how long ago it last did", async () => {
    server.on("POST", "/api/orders/sync", () => LIST);
    renderPage();
    expect(await screen.findByText("14m ago")).toBeInTheDocument();
    await press("Sync orders");
    await waitFor(() => expect(server.sent("POST", "/api/orders/sync")).toHaveLength(1));
  });

  it("shows the listing the Listings page opened it on, which can be cleared", async () => {
    renderPage("/orders?listing=Metal%20Pet%20Tee");
    expect(await cards()).toHaveLength(1);
    removeFilter("Metal Pet Tee");
    expect(await cards()).toHaveLength(3);
  });
});

describe("an order's menu", () => {
  const ORDER = orderRow();
  const item = (name: string) => screen.getByRole("menuitem", { name });

  async function rightClick(row = ORDER) {
    show(row);
    const link = await screen.findByRole("link", { name: `#${row.receipt}` });
    fireEvent.contextMenu(link, { clientX: 300, clientY: 200 });
    return link;
  }

  it("opens the order on Etsy or in Printify from a right click", async () => {
    await rightClick();
    expect(item("Open on Etsy")).toHaveFocus();
    expect(item("Open on Etsy")).toHaveAttribute(
      "href",
      `https://www.etsy.com/your/orders/sold?order_id=${ORDER.receipt}`,
    );
    expect(item("Open in Printify")).toHaveAttribute(
      "href",
      "https://printify.com/app/store/123/orders/1?searchKey=123.4",
    );
    expect(item("Open in Printify")).toHaveAttribute("target", "_blank");
  });

  it("moves by arrow key and closes on Escape or a press outside, opening nothing", async () => {
    const link = await rightClick();
    await userEvent.keyboard("{ArrowDown}");
    expect(item("Open in Printify")).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    fireEvent.contextMenu(link);
    fireEvent.mouseDown(must(screen.getByRole("menu").parentElement?.parentElement));
    expect(screen.queryByRole("menu")).toBeNull();
    expect(screen.queryByText("order page")).toBeNull();
  });

  it("says when Printify has no order yet", async () => {
    await rightClick({ ...ORDER, printify_url: null });
    expect(item("Not in Printify yet")).toBeDisabled();
  });

  async function hold(move = 0) {
    onPhone();
    show(ORDER);
    const card = await screen.findByRole("link", { name: /^Hannah/ });
    act(() => drag(card, [100, 100], [100, 100 + move], { lift: false }));
    act(() => vi.advanceTimersByTime(600));
  }

  it.each([
    ["iPhone", `shortcuts://run-shortcut?name=OpenPrintifyOrder&input=text&text=${ORDER.receipt}`],
    ["Android", "package=com.printify.printify"],
  ])("opens the apps from a long press on %s", async (platform, href) => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue(platform);
    await hold();
    expect(item("Open in Printify").getAttribute("href")).toContain(href);
    expect(item("Open in Printify")).not.toHaveAttribute("target");
  });

  it("takes a moving finger for a scroll", async () => {
    await hold(40);
    expect(screen.queryByRole("menu")).toBeNull();
  });
});

describe("ship-by dates and recipients in the list", () => {
  const LATE = orderRow({
    receipt: 4271500001,
    buyer_first_name: "Sarah",
    people: { buyer: "Sarah Miller", recipient: "Dana Price" },
    ship_by: "2026-12-21T12:00:00Z",
    ship_by_risk: "Printify expects to ship it Sat 26 Dec",
    printify_ships_at: "2026-12-26T12:00:00Z",
    next: "",
    next_step: { kind: "ship_by", ...nextCard({ title: "Ship-by date at risk", primary: null }) },
  });
  const EXTEND = `/orders/${LATE.receipt}?extend`;
  const DUE = "Etsy's ship-by date: Mon 21 Dec";

  it("names both people, and finds the order by either", async () => {
    show(LATE, REGULAR, { ...LATE, receipt: 1, people: { buyer: "Judy", recipient: null } });
    const row = await rowOf(LATE.receipt);
    expect(row).toHaveTextContent("Etsy buyer Sarah Miller");
    expect(row).toHaveTextContent("Recipient Dana Price");
    expect(await rowOf(1)).toHaveTextContent("Recipient name not known");
    for (const value of ["dana", "miller"]) {
      fireEvent.change(screen.getByRole("searchbox"), { target: { value } });
      expect([LATE.receipt, MEAGAN, 1].filter(seen)).toEqual([LATE.receipt]);
    }
  });

  it("says how the message on its way is going, in place of Extend", async () => {
    const message = stepMessage("wait", { kind: "proof", says: "Not sent yet, trying again" });
    show({ ...LATE, next_step: { ...LATE.next_step, message } });
    expect(await screen.findByText("Not sent yet, trying again")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Extend ship-by date" })).toBeNull();
  });

  it("marks a date at risk beside Printify's, and opens the order to extend it", async () => {
    show(LATE);
    await screen.findByRole("img", { name: "At risk: Printify expects to ship it Sat 26 Dec" });
    expect(screen.getByTitle(DUE)).toHaveTextContent("In 19 days");
    expect(screen.getByTitle("Printify expects to ship it: Sat 26 Dec")).toHaveTextContent(
      "In 24 days",
    );
    expect(screen.getByRole("link", { name: "Extend ship-by date" })).toHaveAttribute(
      "href",
      EXTEND,
    );
    await userEvent.click(screen.getByRole("link", { name: /5 days late/ }));
    expect(await screen.findByText("order page")).toBeInTheDocument();
  });

  it.each([
    [{ ship_by_risk: null }, "5 days late", true],
    [{ ship_by_risk: null, printify_ships_at: "2026-12-19T12:00:00Z" }, "2 days early", false],
    [{ ship_by_risk: "On hold", printify_ships_at: "2026-12-19T12:00:00Z" }, "At risk", true],
    [{ ship_by_risk: "No date given", printify_ships_at: null }, "At risk", true],
    [{ shipped_at: "2026-12-20T12:00:00Z" }, "1 day early", false],
    [{ shipped_at: "2026-12-21T12:00:00Z" }, "On time", false],
    [{ shipped_at: "2026-12-23T12:00:00Z" }, "2 days late", false],
  ])("reads %o as %s", async (dates, words, extends_) => {
    show({ ...LATE, ...dates });
    const verdict = await screen.findByText(words);
    expect(verdict.closest("a")?.getAttribute("href")).toBe(extends_ ? EXTEND : undefined);
    expect(screen.getByTitle(DUE)).toBeInTheDocument();
    if ("shipped_at" in dates)
      expect(screen.getByTitle(/^Shipped/)).toHaveTextContent(
        `${dates.shipped_at.slice(8, 10)} Dec`,
      );
    expect(screen.queryAllByText(/days? late|days? early|On time|At risk/)).toHaveLength(1);
    expect(screen.queryAllByText("No date")).toHaveLength(
      "printify_ships_at" in dates && dates.printify_ships_at === null ? 1 : 0,
    );
  });

  it("names both people and the way to extend on a phone's card, and one person once", async () => {
    onPhone();
    const people = { buyer: "Al", recipient: "Al" };
    show(LATE, { ...LATE, receipt: 1, people });
    expect(await screen.findAllByText("Etsy buyer")).toHaveLength(1);
    expect(screen.getAllByText("Recipient")).toHaveLength(1);
    expect(screen.getAllByText("Al")).toHaveLength(1);
    expect(screen.getAllByRole("link", { name: /: Extend ship-by date$/ })).toHaveLength(2);
    expect(screen.getAllByRole("link", { name: "5 days late" })[0]).toHaveAttribute("href", EXTEND);
  });

  it("says when a shipped order went and who carries it, once, with no verdict without a date", async () => {
    onPhone();
    const shipped = { shipped_at: "2026-12-20T12:00:00Z", ship_by: null, ship_by_risk: null };
    show({ ...LATE, ...shipped, next: "Shipped 20 Dec with UPS" });
    expect(await screen.findByTitle("Shipped: Sun 20 Dec")).toHaveTextContent(
      "Shipped 20 Dec, UPS",
    );
    expect(screen.queryByText(/with UPS|early|late$|On time/i)).toBeNull();
  });
});
