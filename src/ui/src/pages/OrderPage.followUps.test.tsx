import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FollowUpRow, FollowUpStep } from "../api/followUps";
import type { OrderPage as Page, Stage } from "../api/orders";
import { refusal } from "../test/api";
import { listingDetail, fakeListings } from "../test/listings";
import { answerOrder, fakeOrderPage, orderLoads, renderOrderPage } from "../test/orderPage";
import { NOW, orderEvent, orderPage, regularPage, timelineEntry } from "../test/orders";
import { onPhone } from "../test/touch";

/** The order page once follow-ups have the order: a regular order's own page, and a shipped
 * custom order whose follow-ups take the Next card's place. The server merges the timeline and
 * says each stage's state; the page only lays them out. */

const RECEIPT = 4238047463;
const THREAD = "https://www.etsy.com/messages/1489203317";
const APPROVAL = "https://printify.com/app/store/123/orders/1?searchKey=123.4";

const NAMES = ["Ordered", "Shipped", "Delivered", "Check-in", "Review"];

function stagesAre(...states: Stage["state"][]): Stage[] {
  return states.map((state, index) => ({ name: NAMES[index] ?? `Stage ${index}`, state }));
}

const ORDERED = timelineEntry(
  "order",
  { id: "follow-up-ordered", who: "Meagan", icon: "etsy", title: "Ordered", detail: "Crimson · M" },
  "2026-11-18T23:09:14Z",
);
const SHIPPED = timelineEntry(
  "status",
  { id: "follow-up-shipped", title: "Shipped with UPS", detail: "1Z999" },
  "2026-12-02T13:00:00Z",
);
const from = {
  seller: { who: "You", icon: "seller" as const },
  buyer: { who: "Meagan", icon: "buyer" as const },
};

function steps(...states: [FollowUpStep["state"], FollowUpStep["state"], FollowUpStep["state"]]) {
  const step = (index: 0 | 1 | 2, kind: FollowUpStep["kind"], title: string, note: string) => ({
    kind,
    title,
    state: states[index],
    note,
    at: index === 0 ? NOW.toISOString() : null,
    skipped: null,
  });
  return [
    step(0, "shipped", "Shipped", "Shipped"),
    step(1, "delivered", "Delivered check-in", "After delivery"),
    step(2, "review-request", "Review request", "If they're happy"),
  ] satisfies FollowUpStep[];
}

type Overrides = Parameters<typeof regularPage>[0];

/** Meagan's regular order, shipped, its shipped note due. */
function followUp(overrides: Overrides = {}): Page {
  return regularPage({
    receipt: RECEIPT,
    steps: steps("now", "todo", "todo"),
    stages: stagesAre("done", "done", "now", "todo", "todo"),
    entries: [ORDERED, SHIPPED],
    timeline: [
      orderEvent("app", { fact: "ordered" }, "2026-11-18T23:09:14Z", "follow-up-ordered"),
      orderEvent("app", { fact: "shipped" }, "2026-12-02T13:00:00Z", "follow-up-shipped"),
    ],
    ...overrides,
  });
}

const REPLY: NonNullable<FollowUpRow["reply"]> = {
  text: "The sleeves are too short",
  at: "2026-12-02T14:00:00Z",
  reading: "unhappy",
  read_by: "ai",
  note: "says the fit is wrong",
  read_error: null,
};

const NOTHING_DUE = { due: null, message: null } satisfies Overrides;
const ON_THE_WAY = {
  ...NOTHING_DUE,
  standing: "on_the_way",
  group: "waiting",
  label: "On the way",
} satisfies Overrides;
const TO_APPROVE = {
  ...NOTHING_DUE,
  shipped_at: null,
  standing: "printify_approval",
  label: "Approve in Printify",
  printify_approval_url: APPROVAL,
} satisfies Overrides;
const CLOSED_ROW = {
  ...NOTHING_DUE,
  standing: "closed",
  group: "done",
  label: "Closed",
  tone: "neutral",
  next: "Meagan's reply isn't happy",
  due_since: null,
  reply: REPLY,
  reply_action: null,
  steps: steps("done", "done", "skipped"),
} satisfies Overrides;
const CLOSED = followUp(CLOSED_ROW);

const stream = fakeOrderPage();

const nextStep = async () => within(await screen.findByRole("region", { name: "Next step" }));
const press = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));
const hrefOf = async (name: string) =>
  (await screen.findByRole("link", { name })).getAttribute("href");
/** What the page asked of `action` on the order's follow-ups. */
const asked = (server: ReturnType<typeof renderOrderPage>, action: string) =>
  server.sent("POST", `/api/follow-ups/${RECEIPT}/${action}`).map((request) => request.body);
const reconnect = () => act(() => vi.advanceTimersByTimeAsync(3000));
const stages = () =>
  within(screen.getByRole("list", { name: "Order progress" })).getAllByRole("listitem");
const containing = (names: string[]) => names.map((name) => expect.stringContaining(name));

describe("a regular order", () => {
  it("shows what was bought, the message due, the three messages and the timeline", async () => {
    const server = renderOrderPage(followUp());
    expect(await screen.findByRole("heading", { name: `#${RECEIPT}` })).toBeInTheDocument();
    expect(screen.getAllByText("Send shipped note")[0]).toHaveClass("co-state");
    expect(await hrefOf("Accountant Christmas Shirt, Funny CPA Tee")).toBe(
      "/listings/accountant-christmas",
    );
    const item = screen.getByRole("region", { name: "What they bought" });
    const photo = "https://i.etsystatic.com/il_570xN.123.jpg";
    expect(item.querySelector("img")).toHaveAttribute("src", photo);
    const next = await nextStep();
    expect(next.getByRole("heading", { name: "Send Meagan the shipped note" })).toBeInTheDocument();
    expect(next.getByText(/Your shirt is on its way!/)).toBeInTheDocument();
    expect(stages().map((s) => s.textContent)).toEqual(containing(NAMES));
    expect(stages()[1]).toHaveClass("stage-chain__step--done");
    expect(stages()[2]).toHaveAttribute("aria-current", "step");
    expect(screen.getByText("Shipped with UPS")).toBeInTheDocument();
    expect(orderLoads(server, RECEIPT)).toBe(1);

    await press("Send on Etsy");
    expect(screen.getByRole("status")).toHaveTextContent(
      "use the Listings extension to insert the message",
    );
  });

  it("loads again when its log streams a new fact, and follows on from it", async () => {
    const server = renderOrderPage(followUp());
    await nextStep();
    await waitFor(() => expect(stream.opened).toBe(1));
    expect(stream.lastEventId).toBe(2);
    const at = "2026-12-05T10:00:00Z";
    const delivered = orderEvent("app", { fact: "delivered" }, at, "follow-up-delivered");
    const timeline = [...followUp().timeline, delivered];
    const label = "Check-in on 8 Dec";
    answerOrder(server, followUp({ label, standing: "check_in_scheduled", timeline }));
    act(() => stream.send({ ...delivered, seq: 3 }));
    expect((await screen.findAllByText(label))[0]).toHaveClass("co-state");
    act(() => stream.drop());
    await reconnect();
    await waitFor(() => expect(stream.opened).toBe(2));
    expect(stream.lastEventId).toBe(3);
  });

  it("stops following a cancelled order once its stream ends", async () => {
    renderOrderPage(followUp({ standing: "cancelled", ended: true }));
    await nextStep();
    await waitFor(() => expect(stream.opened).toBe(1));
    act(() => stream.end());
    await reconnect();
    expect(stream.opened).toBe(1);
  });

  it("shows the workspace listing's image without an Etsy photo, of the colour bought if it can", async () => {
    const bought = (listing: string, variant: string) => {
      const etsy =
        listing === "accountant-christmas" ? {} : { listing_image_url: "https://etsy.cdn/1.jpg" };
      return { title: "Shirt", variant, quantity: 1, listing, ...etsy };
    };
    fakeListings().getListing.mockImplementation(async (name) =>
      listingDetail({
        name,
        media:
          name === "accountant-christmas"
            ? ["./intro.mp4", { template: "cover", colour: "white" }, "./second.png"]
            : [
                { template: "cover", colour: "ivory" },
                { template: "folded", colour: "blue-jean" },
                { template: "folded", colour: "grey" },
              ],
      }),
    );
    const items = [
      bought("accountant-christmas", "White"),
      bought("tee", "Blue Jean · S"),
      bought("tee", "3XL · Grey"),
    ];
    renderOrderPage(followUp({ items }));
    const region = await screen.findByRole("region", { name: "What they bought" });
    await waitFor(() =>
      expect([...region.querySelectorAll("img")].map((image) => image.getAttribute("src"))).toEqual(
        containing([
          "/api/listings/accountant-christmas/scene-preview?template=cover&colour=white",
          "template=folded&colour=blue-jean",
          "template=folded&colour=grey",
        ]),
      ),
    );
  });

  it("links separately to the Etsy order and buyer conversation", async () => {
    renderOrderPage(followUp({ conversation_id: 1489203317 }));
    await press("Open in");
    expect(screen.getByRole("menuitem", { name: "Etsy" })).toHaveAttribute(
      "href",
      `https://www.etsy.com/your/orders/sold?order_id=${RECEIPT}`,
    );
    expect(await hrefOf("Open conversation on Etsy")).toBe(THREAD);
  });

  const T3 = "http://localhost:3773/t/abc";
  const TRACKED = "Sent tracking 9400 (USPS) to Etsy, which emailed the buyer.";
  const USPS = "https://tools.usps.com/go/TrackConfirmAction?tLabels=9400";
  it.each<[string, Overrides, string, string]>([
    ["the held order from the Next card", TO_APPROVE, "Approve in Printify", APPROVAL],
    [
      "the parcel on its way",
      ON_THE_WAY,
      "Track on UPS",
      "https://www.ups.com/track?tracknum=1Z999",
    ],
    [
      "the tracking page from the tracking update",
      {
        entries: [
          timelineEntry("app", { title: TRACKED, title_link: USPS }, "2026-12-02T14:00:00Z"),
        ],
      },
      TRACKED,
      USPS,
    ],
    [
      "the T3 Code thread a reply is being read in",
      { ...ON_THE_WAY, standing: "reading", thread_link: T3 },
      "Open the order's thread in T3 Code",
      T3,
    ],
  ])("links %s", async (_, over, name, href) => {
    renderOrderPage(followUp(over));
    expect(await hrefOf(name)).toBe(href);
  });

  it("prepares the next message and opens the buyer's conversation for sending", async () => {
    const conversation_id = 1489203317;
    const message = "Would you leave a review?";
    const server = renderOrderPage(
      followUp({ ...ON_THE_WAY, conversation_id, can_prepare_review_request: true }),
    ).on("POST", "/api/follow-ups/{receipt}/prepare-review-request", () =>
      followUp({ conversation_id, due: "review-request", message }),
    );
    await press("Prepare review request");
    expect(asked(server, "prepare-review-request")).toHaveLength(1);
    expect(await screen.findByText(message)).toBeInTheDocument();
    await press("Send on Etsy");
    expect(screen.getByRole("status")).toHaveTextContent(
      "Opened the conversation with Meagan. Use the Listings extension to insert the message",
    );
  });

  it("says why a skip was refused, then marks the message sent and shows the answer", async () => {
    const server = renderOrderPage(followUp())
      .on("POST", "/api/follow-ups/{receipt}/skip", () => refusal(409, "It wasn't skipped."))
      .on("POST", "/api/follow-ups/{receipt}/sent", () => followUp(ON_THE_WAY));
    await press("Skip this message");
    const next = await nextStep();
    expect(await next.findByRole("alert")).toHaveTextContent("It wasn't skipped.");
    expect(asked(server, "skip")).toHaveLength(1);
    await press("Mark as sent");
    expect(asked(server, "sent")).toEqual([{ kind: "shipped" }]);
    expect(await screen.findByRole("heading", { name: "On the way" })).toBeInTheDocument();
    expect(asked(server, "skip")).toHaveLength(1);
  });

  it("asks whether a reply the app couldn't read is happy, and takes the seller's later word", async () => {
    const unread = { reading: null, read_by: null, note: null, read_error: "no provider" };
    const server = renderOrderPage(
      followUp({
        ...CLOSED_ROW,
        standing: "reply_to_read",
        group: "needs_you",
        label: "Read Meagan's reply",
        reply_action: "read",
        reply: { ...REPLY, ...unread },
      }),
    ).on("POST", "/api/follow-ups/{receipt}/reading", () => CLOSED);
    expect(await screen.findByRole("heading", { name: "Is Meagan happy?" })).toBeInTheDocument();
    expect(screen.getByText(/no provider/)).toBeInTheDocument();
    await press("Not happy");

    expect(await screen.findByRole("heading", { name: "Closed" })).toBeInTheDocument();
    const next = await nextStep();
    expect(next.getByText("“The sleeves are too short”")).toBeInTheDocument();
    expect(next.getByText("Not happy")).toBeInTheDocument();
    expect(next.queryByRole("link", { name: "Reply on Etsy" })).not.toBeInTheDocument();
    await press("They're happy after all");
    const readings = [{ reading: "unhappy" }, { reading: "happy" }];
    await waitFor(() => expect(asked(server, "reading")).toEqual(readings));
  });

  it("shows the messages and replies in the server's order, each reply with how it reads", async () => {
    const note = { ...from.seller, tag: "Shipped note", message: "On its way", time_known: false };
    const love = "Love it, thanks!";
    const happy = { reply_reading: "happy" as const, detail: "says they love it", link: T3 };
    const entries = [
      timelineEntry("seller_message", { id: "a", ...note }, "2026-12-01T14:00:00Z"),
      timelineEntry(
        "buyer_message",
        { id: "b", ...from.buyer, message: love, ...happy },
        "2026-12-02T14:00:00Z",
      ),
      timelineEntry(
        "seller_message",
        { id: "c", ...from.seller, message: "Third" },
        "2026-12-01T14:00:00Z",
      ),
    ];
    renderOrderPage(followUp({ entries }));
    const timeline = within(await screen.findByTestId("timeline-scroll"));
    const messages = timeline.getAllByText(/^(On its way|Love it, thanks!|Third)$/);
    expect(messages.map((message) => message.textContent)).toEqual(["On its way", love, "Third"]);
    for (const message of messages) expect(message).toHaveClass("ox-tl__msg");
    expect(timeline.getByText("Time unavailable")).toBeInTheDocument();
    expect(timeline.getByText("Shipped note")).toHaveClass("tag");
    expect(timeline.getByText("Happy")).toHaveClass("ox-chip");
    expect(timeline.getByText("→ Ask for a review")).toBeInTheDocument();
    expect(await hrefOf("Open agent session")).toBe(T3);
  });

  it("shows where a finished order stands, its review and an undo for a skip", async () => {
    const [shipped, ...rest] = steps("skipped", "done", "done");
    const server = renderOrderPage(
      followUp({
        ...NOTHING_DUE,
        standing: "reviewed",
        group: "done",
        label: "Reviewed",
        tone: "ok",
        next: "Left 5 stars on 4 Dec",
        review: { rating: 5, text: "Love it", at: "2026-12-04T10:00:00Z" },
        steps: [{ ...shipped, skipped: "seller" }, ...rest] as FollowUpStep[],
      }),
    ).on("POST", "/api/follow-ups/{receipt}/unskip", () => followUp());
    expect(await screen.findByRole("heading", { name: "Reviewed" })).toBeInTheDocument();
    expect(screen.getByLabelText("5 stars")).toBeInTheDocument();
    expect(screen.getByText("“Love it”")).toBeInTheDocument();
    await press("Undo skipping the shipped message");
    await waitFor(() => expect(asked(server, "unskip")).toEqual([{ kind: "shipped" }]));
  });
});

describe("on a phone", () => {
  beforeEach(() => onPhone());

  it("passes a regular order's Etsy receipt to the Printify shortcut on iPhone", async () => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("iPhone");
    renderOrderPage(followUp(TO_APPROVE));
    expect(await hrefOf("Approve in Printify")).toBe(
      `shortcuts://run-shortcut?name=OpenPrintifyOrder&input=text&text=${RECEIPT}`,
    );
    expect(await hrefOf("Open in browser")).toBe(APPROVAL);
  });

  it("copies the message and opens the conversation in the Sell on Etsy app", async () => {
    const execCommand = vi.fn().mockReturnValue(true);
    Object.defineProperty(document, "execCommand", { value: execCommand, configurable: true });
    renderOrderPage(followUp({ conversation_id: 1489203317 }));
    const open = await screen.findByRole("link", { name: "Copy & open in Etsy" });
    expect(open).toHaveAttribute("href", THREAD);
    open.addEventListener("click", (event) => event.preventDefault());
    await userEvent.click(open);
    expect(execCommand).toHaveBeenCalledWith("copy");
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Copied."));
    expect(screen.queryByRole("button", { name: "Send on Etsy" })).not.toBeInTheDocument();
  });
});

describe("a custom order", () => {
  it("keeps its own Next card until it ships", async () => {
    renderOrderPage(orderPage({ receipt: RECEIPT }, { follow_up: followUp().follow_up }));
    const own = await screen.findByRole("button", { name: "Send proof for approval" });
    expect(own).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send on Etsy" })).not.toBeInTheDocument();
  });

  it("hands its Next card to the follow-ups once shipped, whose actions answer with the page", async () => {
    const own = ["Photo", "Proof", "Buyer approval", "Printing", "Shipped"];
    const carried = [
      ...own.map((name) => ({ name, state: "done" as const })),
      ...stagesAre("done", "done", "now", "todo", "todo").slice(2),
    ];
    const by = (message: string, at: string, more = {}) =>
      timelineEntry("seller_message", { ...from.seller, id: at, message, ...more }, at);
    const text = "The sleeves are too short";
    const reply = { ...from.buyer, message: text, reply_reading: "unhappy" as const };
    const entries = [
      by("On its way", "2026-12-02T13:31:00Z", { title: "Message sent", tag: "Shipped note" }),
      timelineEntry("buyer_message", reply, "2026-12-05T09:00:00Z"),
    ];
    const shipped = (row: Overrides, more: typeof entries) =>
      orderPage(
        { receipt: RECEIPT, status: "shipped" },
        {
          phase: "follow_ups",
          stages: carried,
          entries: [...entries, ...more],
          follow_up: followUp(row).follow_up,
        },
      );
    const marked = by("Marked as sent by hand", "2026-12-05T10:00:00Z");
    const server = renderOrderPage(shipped({}, [])).on(
      "POST",
      "/api/follow-ups/{receipt}/sent",
      () => shipped({ due: null }, [marked]),
    );

    expect(await screen.findByRole("button", { name: "Send on Etsy" })).toBeInTheDocument();
    expect(stages().map((s) => s.textContent)).toEqual(containing([...own, ...NAMES.slice(2)]));
    expect(screen.getAllByText("Send shipped note")[0]).toHaveClass("co-state");
    const timeline = within(screen.getByTestId("timeline-scroll"));
    expect(timeline.getAllByText("On its way")).toHaveLength(1);
    expect(timeline.getByText("Message sent")).toBeInTheDocument();
    expect(timeline.getByText("Shipped note")).toHaveClass("tag");
    expect(timeline.getAllByText(text)).toHaveLength(1);
    expect(timeline.getByText("→ Order closed, no review request")).toBeInTheDocument();
    const loads = orderLoads(server, RECEIPT);
    await press("Mark as sent");
    expect(await timeline.findByText("Marked as sent by hand")).toBeInTheDocument();
    expect(orderLoads(server, RECEIPT)).toBe(loads);
  });
});
