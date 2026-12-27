import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { fakeApi, refusal } from "../test/api";
import type { NextCard, CustomOrderPage as Page } from "../api/orders";
import { answerOrder, fakeOrderPage, orderLoads, renderOrderPage } from "../test/orderPage";
import {
  nextCard,
  orderEvent,
  orderPage,
  presentation,
  timelineEntry,
  TWO_VERSIONS,
  choosingPage,
} from "../test/orders";
import { renderAt } from "../test/router";
import { orderPageQuery } from "../api/queries";
import { queryClient } from "../shell/query";
import { must } from "../test/helpers";
import { onPhone } from "../test/touch";
import { OrderPage } from "./OrderPage";

const RECEIPT = 4271093384;

const stream = fakeOrderPage();

function withCard(card: Partial<NextCard>, order: Parameters<typeof orderPage>[0] = {}): Page {
  const page = orderPage(order);
  return orderPage(order, { presentation: { ...page.custom.presentation, next: nextCard(card) } });
}

const heading = (name: string) => screen.findByRole("heading", { name });
const region = async (name: string) => within(await screen.findByRole("region", { name }));
const press = async (name: string | RegExp, role = "button") =>
  userEvent.click(await screen.findByRole(role, { name }));
const src = (img: HTMLElement | undefined) => img?.getAttribute("src") ?? "";
/** The answers of `server` to one of the order's own POSTs. */
const posts = (server: ReturnType<typeof renderOrderPage>, action: string) =>
  server.sent("POST", `/api/orders/${RECEIPT}/${action}`);

describe("the head", () => {
  it("names the order, its status, listing and variant, the buyer and its stages", async () => {
    renderOrderPage();
    expect(await heading("#4271093384")).toBeInTheDocument();
    expect(screen.getAllByText("Pick a proof")[0]).toHaveClass("co-state");
    expect(screen.getByText("Western Pet Portrait Tee · Ivory · L")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Buyer and ship dates" })).toHaveTextContent(
      "Hannah Etsy buyer",
    );
    expect(screen.getByRole("link", { name: "Orders" })).toHaveAttribute("href", "/orders");

    const progress = within(screen.getByRole("list", { name: "Order progress" }));
    const [done, now, todo] = progress.getAllByRole("listitem");
    expect(done).toHaveClass("stage-chain__step--done");
    expect(now).toHaveAttribute("aria-current", "step");
    expect(now).toHaveClass("stage-chain__step--now");
    expect(todo).toHaveClass("stage-chain__step--todo");
  });

  it("opens the order elsewhere: on Etsy while its conversation is unknown, and in Printify", async () => {
    const printify_url = "https://printify.com/app/order/1/5d39b411749d0a000f30e0f4";
    renderOrderPage(orderPage({}, { printify_url }));
    await press("Open in");
    expect(screen.getByRole("menuitem", { name: "Etsy" })).toHaveAttribute(
      "href",
      "https://www.etsy.com/your/orders/sold?order_id=4271093384",
    );
    expect(screen.queryByRole("link", { name: "Open conversation on Etsy" })).toBeNull();
    const printify = screen.getByRole("menuitem", { name: "Printify" });
    expect(printify).toHaveAttribute("href", printify_url);
    fireEvent.click(printify);
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("says so in the Open in menu when the order isn't in Printify", async () => {
    renderOrderPage(orderPage({}, { printify_url: null }));
    await press("Open in");
    expect(screen.getByRole("menuitem", { name: "Not in Printify yet" })).toBeDisabled();
  });
});

describe("the Next card", () => {
  const etsy = (label: string) => ({ label, does: "etsy" as const });
  it.each<[string, NonNullable<NextCard["primary"]> | null, string[]]>([
    [
      "Pick a proof",
      { ...etsy("Send proof for approval"), message: "proof" },
      ["Refine design", "Adjust mockup"],
    ],
    ["Proof sent", etsy("Send a reminder now"), []],
    ["Review revision", etsy("Send the revision for approval"), ["Edit again"]],
    ["Needs a clearer photo", etsy("Ask for a new photo"), ["Generate anyway"]],
    ["Buyer asked a question", etsy("Answer on Etsy"), ["Edit again"]],
    ["Approve in Printify", { label: "Approve in Printify", does: "printify" }, []],
    ["Shipped", { label: "Track on UPS", does: "track" }, []],
    ["Blocked", { label: "Retry now", does: "retry" }, []],
    ["In production", null, []],
    ["Cancelled", null, []],
  ])("shows %s's main button, if any, and its tools", async (title, primary, tools) => {
    const secondary = tools.map((label) => ({ label, tool: "design" as const }));
    renderOrderPage(withCard({ title, body: `${title} body.`, primary, secondary }));
    const card = await region("Next step");
    expect(card.getByRole("heading", { name: title })).toBeInTheDocument();
    expect(card.getByText(`${title} body.`)).toBeInTheDocument();
    const buttons = card.queryAllByRole("button");
    expect(buttons.map((button) => button.textContent)).toEqual([
      ...(primary ? [expect.stringContaining(primary.label)] : []),
      ...tools,
    ]);
    for (const button of buttons) expect(button).toBeEnabled();
  });

  it.each([
    ["Generating…", "The design agent is working", {}],
    ["Preparing print…", "Approved: making the print file", { status: "finishing" as const }],
  ])("shows %s as a disabled wait", async (label, title, order) => {
    renderOrderPage(withCard({ title, primary: { label, does: "wait" }, secondary: [] }, order));
    expect(await screen.findByRole("button", { name: label })).toBeDisabled();
  });

  it("offers Reply with price and makes an extra revision anyway on the server", async () => {
    const primary = {
      label: "Reply with price",
      does: "etsy",
      message: "extra-revision-price",
    } as const;
    const title = "Hannah asked for an extra revision";
    const extra = withCard(
      { title, primary, secondary: [], make_anyway: true },
      { status: "extra_revision_requested", revisions_used: 3 },
    );
    const back = withCard({ title: "The design agent is working", make_anyway: false });
    const server = renderOrderPage(extra).on(
      "POST",
      "/api/orders/{receipt}/extra-revision",
      () => back,
    );
    expect(await screen.findByRole("button", { name: primary.label })).toBeEnabled();
    await press("Make it anyway");
    // The server starts the edit on the stored change notes, as an automatic revision does.
    expect(posts(server, "extra-revision")).toHaveLength(1);
    expect(await heading("The design agent is working")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Make it anyway" })).not.toBeInTheDocument();
  });

  it("hands a send off to Etsy, and says what happens next", async () => {
    renderOrderPage();
    await press("Send proof for approval");
    expect(screen.getByText(/Opened the order on Etsy in a new tab/)).toBeInTheDocument();
  });

  const APPROVE = { label: "Approve in Printify", does: "printify" } as const;
  const ORDER_URL =
    "https://printify.com/app/store/28877318/orders/1?sort=-created_at&searchKey=28877318.6";
  const parcels = [{ number: "1Z999", carrier: "UPS" }];
  it.each<[string, NonNullable<NextCard["primary"]>, string]>([
    ["the order in Printify", { ...APPROVE, url: ORDER_URL }, ORDER_URL],
    [
      "Printify's order list when the card names no order link",
      APPROVE,
      "https://printify.com/app/orders",
    ],
    [
      "the parcel at its carrier",
      { label: "Track on UPS", does: "track" },
      "https://www.ups.com/track?tracknum=1Z999",
    ],
  ])("opens %s", async (_, primary, opens) => {
    renderOrderPage(withCard({ primary }, { status: "shipped", parcels }));
    await press(primary.label);
    expect(window.open).toHaveBeenCalledWith(opens, "_blank", "noopener");
  });

  it("retries a blocked order now, saying why it was refused, or where it went", async () => {
    const primary = { label: "Retry now", does: "retry" } as const;
    const blocked = withCard({ title: "Start T3 Code", primary }, { status: "blocked" });
    const back = withCard({ title: "Checking the photo" });
    const refused = () => refusal(409, "order 4271093384 isn't blocked");
    const server = renderOrderPage(blocked).on("POST", "/api/orders/{receipt}/retry", refused);
    await press("Retry now");
    const next = await region("Next step");
    expect(await next.findByRole("alert")).toHaveTextContent("isn't blocked");

    server.on("POST", "/api/orders/{receipt}/retry", () => back);
    await press("Retry now");
    expect(posts(server, "retry")).toHaveLength(2);
    expect(await heading("Checking the photo")).toBeInTheDocument();
  });

  it("offers the print file fixes and prints anyway once the seller confirms the checks", async () => {
    const problem = "3.1% of it is semi-transparent.";
    const blocked = withCard(
      {
        title: "The print file needs fixing",
        primary: { label: "Retry now", does: "retry" },
        secondary: [],
        print_file: { problems: [problem] },
      },
      { status: "blocked" },
    );
    const back = withCard({ title: "Creating the Printify order", print_file: null });
    const server = renderOrderPage(blocked)
      .on("POST", "/api/orders/{receipt}/print-file", () => refusal(422, "still too small"))
      .on("POST", "/api/orders/{receipt}/print-file-run", () => blocked)
      .on("POST", "/api/orders/{receipt}/print-anyway", () => back);

    const file = new File(["png"], "print.png", { type: "image/png" });
    await userEvent.upload(await screen.findByLabelText("Print file"), file);
    expect(await screen.findByRole("alert")).toHaveTextContent("still too small");
    expect(posts(server, "print-file")).toHaveLength(1);
    await press("Fix with an agent");
    expect(posts(server, "print-file-run")).toHaveLength(1);

    await press("Print anyway");
    const dialog = within(await screen.findByRole("dialog", { name: "Print the file anyway?" }));
    expect(dialog.getByText(problem)).toBeInTheDocument();
    expect(posts(server, "print-anyway")).toHaveLength(0);
    await userEvent.click(dialog.getByRole("button", { name: "Print anyway" }));
    expect(posts(server, "print-anyway")).toHaveLength(1);
    expect(await heading("Creating the Printify order")).toBeInTheDocument();
  });

  it("finishes a design run that carried on in its T3 thread after asking", async () => {
    const run = {
      id: `${RECEIPT}-2`,
      receipt: RECEIPT,
      job: "generate" as const,
      notes: "",
      state: "asking" as const,
      queued_at: "2026-12-02T13:00:00Z",
      resumed_at: "2026-12-02T14:30:00Z",
      link: "t3://thread/abc",
      log: [],
      versions: ["v1"],
      messages: [],
    };
    const server = renderOrderPage(orderPage({}, { runs: [run] })).on(
      "POST",
      "/api/orders/{receipt}/runs/{run}/finish",
      () => orderPage(),
    );
    await press("Finish the run");
    await waitFor(() => expect(posts(server, `runs/${run.id}/finish`)).toHaveLength(1));
  });
});

describe("design and versions", () => {
  it("shows the design beside its mockup on the ordered colour, each full size in the lightbox", async () => {
    renderOrderPage();
    const full = "/api/files/orders/4271093384/versions%2Fv1.png";
    const small = `${full}?editor=1&v=2026-12-02T14%3A10%3A00Z`;
    expect(await screen.findByRole("img", { name: "Candidate A" })).toHaveAttribute("src", small);
    const mockup = (img: HTMLElement | undefined) => new URL(src(img), "https://app.test");
    const { pathname, searchParams } = mockup(
      screen.getByRole("img", { name: "Candidate A on the Ivory mockup" }),
    );
    expect(pathname).toBe("/api/mockup-preview");
    expect(Object.fromEntries(searchParams)).toMatchObject({
      design: "orders/4271093384/versions/v1.png",
      template: "flat-lay-01",
      colour: "ivory",
      scale: "editor",
      v: "2026-12-02T14:10:00Z",
    });
    expect(screen.getByText("Ivory · L · listing's mockup")).toBeInTheDocument();

    await press("View Candidate A full size");
    const dialog = within(screen.getByRole("dialog"));
    const shown = () => dialog.getAllByRole("img")[0];
    expect(dialog.getByText("Candidate A · design")).toBeInTheDocument();
    expect(src(shown())).toBe(small);
    await press("1:1");
    expect(src(shown())).toBe(full);
    await userEvent.keyboard("{ArrowRight}");
    expect(dialog.getByText("Candidate A · Ivory mockup")).toBeInTheDocument();
    expect(mockup(shown()).searchParams.get("scale")).toBeNull();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    const open = { name: "View Candidate A on the Ivory mockup full size" };
    expect(screen.getByRole("button", open)).toBeInTheDocument();
  });

  it("warns about a failed check in the strip, and under the design when it is current", async () => {
    renderOrderPage(orderPage({ versions: TWO_VERSIONS, current_version: "v2" }));
    const strip = await screen.findByRole("radiogroup", { name: "Versions" });
    expect(within(strip).getByLabelText("Failed a check")).toBeInTheDocument();
    expect(screen.getByText("Stray text in the corner")).toBeInTheDocument();
  });

  it("keeps the strip read-only once the proof is sent", async () => {
    const sent = { presentation: presentation({ tools: { can_pick: false } }) };
    renderOrderPage(orderPage({ status: "proof_sent", versions: TWO_VERSIONS }, sent));
    expect(await screen.findByRole("radio", { name: /Candidate B/ })).toBeDisabled();
  });

  it("names the versions as the server does, and the version the buyer saw", async () => {
    const version = (id: string, role: "sent" | "candidate") => ({
      id,
      model: "gpt-image-2",
      made_at: "2026-12-02T14:10:00Z",
      role,
    });
    const version_labels = { v1: "Revision 0", v2: "Candidate B", v3: "Revision 1" };
    renderOrderPage(
      orderPage(
        {
          status: "proof_ready",
          proofs_sent: [{ at: "2026-12-02T14:20:00Z", version: "v1" }],
          versions: [version("v1", "sent"), version("v2", "candidate"), version("v3", "candidate")],
          current_version: "v3",
        },
        { presentation: presentation({ version_labels }) },
      ),
    );
    const radio = (name: RegExp) => screen.findByRole("radio", { name });
    expect(await radio(/Revision 0.*Buyer saw this/)).toBeInTheDocument();
    expect(await radio(/Revision 1/)).toBeChecked();
    expect(await radio(/Candidate B/)).toBeInTheDocument();
  });

  it("shows the buyer's photo and the problem when it needs a clearer photo", async () => {
    const photo_problem = "Too dark.";
    renderOrderPage(
      orderPage({ status: "needs_photo", versions: [], current_version: null, photo_problem }),
    );
    expect(await screen.findByRole("img", { name: "The buyer's photo" })).toBeInTheDocument();
    expect(screen.getByText(/Too dark\. Nothing was generated\./)).toBeInTheDocument();
  });

  it("says nothing was generated while blocked", async () => {
    const detail = "T3 Code isn't running.";
    renderOrderPage(
      orderPage({
        status: "blocked",
        versions: [],
        current_version: null,
        blocked_reason: { cause: "t3_not_running", detail, resume: "photo_check", problems: [] },
      }),
    );
    const says =
      "Nothing generated yet: the design agent couldn't start because T3 Code isn't running.";
    expect(await screen.findByText(says)).toBeInTheDocument();
  });

  it.each([
    ["the answer", { name: "Biscuit" }, "Biscuit"],
    ["when it went unanswered", {}, "None given"],
  ])("lists the buyer's questions under the listing's labels: %s", async (_, answers, says) => {
    renderOrderPage(orderPage({ answers: { photo: "photo/1.jpg", ...answers } }));
    const buyer = await region("From the buyer");
    expect(buyer.getByText("Name on shirt")).toBeInTheDocument();
    expect(buyer.getByText(says)).toBeInTheDocument();
    expect(buyer.getByText("Ivory · L")).toBeInTheDocument();
    expect(buyer.getByRole("link", { name: "Western Pet Portrait Tee" })).toHaveAttribute(
      "href",
      "/listings/Western%20Pet%20Portrait%20Tee",
    );
  });
});

const RUN = "Design agent run · 2 versions";
/** The timeline as the server presents it: Etsy's order line, the buyer's checkout note, a
 * finished run and the seller's reply. */
const TIMELINE = [
  timelineEntry(
    "order",
    { who: "Etsy", icon: "etsy", title: "Order placed", detail: "Ivory · L · 1 photo" },
    "2026-12-01T10:00:00Z",
  ),
  timelineEntry(
    "buyer_message",
    { who: "Hannah", icon: "buyer", message: "Can his ears stay floppy?", at_checkout: true },
    "2026-12-01T10:00:00Z",
  ),
  timelineEntry(
    "agent_run",
    {
      title: RUN,
      detail: "Two versions; one regenerated for stray text. · $0.11",
      link: "https://t3.example/thread/abc",
      versions: ["v1", "v2"],
    },
    "2026-12-02T14:17:00Z",
  ),
  timelineEntry(
    "seller_message",
    { who: "You", icon: "seller", message: "Thanks Hannah!" },
    "2026-12-02T15:02:00Z",
  ),
];

/** The stored log behind `TIMELINE`, whose messages are the conversation's: the stream counts
 * its lines. */
const LOG = TIMELINE.flatMap((e) =>
  e.kind === "buyer_message" || e.kind === "seller_message"
    ? []
    : [orderEvent(e.kind, {}, e.at, e.id)],
);

describe("the timeline", () => {
  it.each([
    ["scrolled to the newest entry, with older ones above", -400],
    ["with no older entries offered when every entry fits", 16],
  ])("opens %s", async (_, top) => {
    const height = vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(900);
    /** The first day's heading `top` px from the scroll area's top edge. */
    const rect = vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (
      this: Element,
    ) {
      return { top: this.classList.contains("ox-tl__date") ? top : 0 } as DOMRect;
    });
    renderOrderPage(orderPage({}, { entries: TIMELINE }));
    const scroller = await screen.findByTestId("timeline-scroll");
    await waitFor(() => expect(scroller.scrollTop).toBe(900));
    expect(screen.queryAllByText("Scroll up for older")).toHaveLength(top < 0 ? 1 : 0);
    height.mockRestore();
    rect.mockRestore();
  });

  it("shows messages and the app's steps by day, and only the one or the other once filtered", async () => {
    renderOrderPage(orderPage({}, { entries: TIMELINE }));
    expect(await screen.findByText("Order placed")).toBeInTheDocument();
    const time = new Date("2026-12-02T15:02:00Z").toLocaleTimeString("en-GB", {
      hour: "2-digit",
      minute: "2-digit",
    });
    for (const text of [
      ...["Can his ears stay floppy?", "Before the order", "Ivory · L · 1 photo", RUN],
      ...["Two versions; one regenerated for stray text. · $0.11", "Thanks Hannah!", time],
      ...["Tue 1 Dec", "Wed 2 Dec"],
    ])
      expect(screen.getByText(text)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Open agent session" });
    expect(link).toHaveAttribute("href", "https://t3.example/thread/abc");
    expect(link).toHaveAttribute("target", "_blank");

    await press("Messages", "radio");
    expect(screen.getByText("Thanks Hannah!")).toBeInTheDocument();
    expect(screen.queryByText("Order placed")).not.toBeInTheDocument();
    await press("App", "radio");
    expect(screen.getByText("Order placed")).toBeInTheDocument();
    expect(screen.queryByText("Thanks Hannah!")).not.toBeInTheDocument();
  });

  it("shows the photos an entry carries, full size in the lightbox, and no hidden entry", async () => {
    const photos = [
      { path: "photo/message-1.jpg", alt: "The photo the buyer sent" },
      { path: "photo/1.jpg", alt: "The photo it replaced" },
    ];
    const entries = [
      timelineEntry("app", { title: "A new photo.", photos }, "2026-12-02T15:00:00Z"),
      timelineEntry("changed", { title: "mockup", hidden: true }, "2026-12-02T15:01:00Z"),
      timelineEntry("app", { title: "Checking likeness", hidden: true }, "2026-12-02T15:02:00Z"),
    ];
    renderOrderPage(orderPage({}, { entries }));
    const sent = await screen.findByRole("img", { name: "The photo the buyer sent" });
    expect(src(sent)).toContain("photo%2Fmessage-1.jpg");
    expect(screen.getByRole("img", { name: "The photo it replaced" })).toBeInTheDocument();
    expect(screen.queryByText("mockup")).toBeNull();
    expect(screen.queryByText("Checking likeness")).toBeNull();

    await press("View The photo the buyer sent full size");
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByText("The photo the buyer sent")).toBeInTheDocument();
    expect(src(dialog.getAllByRole("img")[0])).toMatch(/photo%2Fmessage-1\.jpg\?editor=1$/);
    await press("1:1");
    expect(src(dialog.getAllByRole("img")[0])).toMatch(/photo%2Fmessage-1\.jpg$/);
  });

  it("shows how a buyer message reads, and a sent proof's design beside its message", async () => {
    const action = "Uses 1 of 2 free revisions: the design agent edits it";
    const entries = [
      timelineEntry(
        "buyer_message",
        {
          who: "Hannah",
          icon: "buyer",
          message: "Could his collar be red?",
          reading: { classification: "changes", action },
        },
        "2026-12-02T14:30:00Z",
      ),
      timelineEntry(
        "seller_message",
        { who: "You", icon: "seller", message: "Here is your proof", versions: ["v1"] },
        "2026-12-02T14:40:00Z",
      ),
    ];
    renderOrderPage(orderPage({}, { entries }));
    expect(await screen.findByText("Changes requested")).toBeInTheDocument();
    expect(screen.getByText(`→ ${action}`)).toBeInTheDocument();
    const sent = must(screen.getByText("Here is your proof").closest("li"));
    expect(src(must(sent.querySelector("img")))).toContain("versions%2Fv1.png");
  });

  it("calls the versions beside an entry what the design calls them", async () => {
    const versions = ["v1", "v2"];
    const run = timelineEntry("agent_run", { title: RUN, versions }, "2026-12-02T14:17:00Z");
    renderOrderPage({ ...choosingPage(), entries: [run] });
    const entry = must((await screen.findByText(RUN)).closest("li"));
    const pictures = within(entry).getAllByRole("button");
    expect(pictures.map((picture) => picture.getAttribute("aria-label"))).toEqual([
      "View Candidate A full size",
      "View Candidate B full size",
    ]);
  });
});

describe("live updates", () => {
  it("follows the order's stream from the last event the page holds, again after it drops", async () => {
    renderOrderPage(orderPage({}, { timeline: LOG, entries: TIMELINE }));
    await screen.findByText("Order placed");
    await waitFor(() => expect(stream.opened).toBe(1));
    expect(stream.lastEventId).toBe(LOG.length);
    act(() => stream.drop());
    await act(() => vi.advanceTimersByTimeAsync(3000));
    await waitFor(() => expect(stream.opened).toBe(2));
    expect(stream.lastEventId).toBe(LOG.length);
  });

  it("loads the order again when the window regains focus, or its status changes", async () => {
    const server = renderOrderPage();
    await heading("Pick the design for Hannah's proof");
    act(() => void window.dispatchEvent(new Event("focus")));
    await waitFor(() => expect(orderLoads(server, RECEIPT)).toBe(2));

    const next = nextCard({ title: "Waiting for Hannah to reply", primary: null, secondary: [] });
    const moved = {
      label: "Proof sent",
      tone: "neutral",
      group: "waiting",
      stage: 2,
      next,
    } as const;
    answerOrder(server, orderPage({ status: "proof_sent" }, { presentation: presentation(moved) }));
    const status = { from: "proof_ready", to: "proof_sent", trigger: "proof_sent" };
    act(() => stream.send({ ...orderEvent("status", status), seq: 1 }));
    expect(await heading("Waiting for Hannah to reply")).toBeInTheDocument();
    expect(screen.getAllByText("Proof sent")[0]).toHaveClass("co-state");
  });
});

it("loads an order it already holds again when it opens from another page", async () => {
  const [held, now] = ["Held", "Now"].map((title) => withCard({ title }));
  queryClient.setQueryData(orderPageQuery(RECEIPT).queryKey, must(held));
  renderOrderPage(must(now));
  expect(screen.getByRole("heading", { name: "Held" })).toBeInTheDocument();
  expect(await heading("Now")).toBeInTheDocument();
});

it("says when the order cannot be loaded", async () => {
  fakeApi().on("GET", "/api/orders/{receipt}", () => refusal(404, "No such custom order"));
  renderAt("/orders/1", { "/orders/:receipt": <OrderPage /> });
  expect(await screen.findByRole("alert")).toHaveTextContent("No such custom order");
});

describe("an order cleared by retention", () => {
  // Technical design, *Retention and backups*: 90 days after delivery the photo, the
  // versions and the proofs are deleted, so the page asks for none of them.
  // The server leaves a cleared order's entries without thumbnails.
  const cleared = (status: Page["custom"]["order"]["status"] = "closed") =>
    orderPage(
      { status, buyer_data_deleted_at: "2027-03-10T09:00:00Z" },
      { entries: TIMELINE.map((e) => ({ ...e, versions: [] })) },
    );

  it.each([
    ["on a desktop", null],
    ["on a phone held upright", false],
    ["on a phone held on its side", true],
  ])(
    "shows a placeholder where the design, the mockup and the photo were, %s",
    async (_, sideways) => {
      if (sideways !== null) onPhone({ sideways });
      renderOrderPage(cleared());
      const stage = await screen.findByRole("region", { name: "Design" });
      expect(stage).toHaveTextContent("Removed 90 days after delivery");
      expect(stage).toHaveTextContent("The print file is kept for reprints.");
      expect(screen.getByRole("region", { name: "From the buyer" })).toHaveTextContent(
        "Photo removed 90 days after delivery",
      );
      expect(screen.queryByRole("radiogroup", { name: "Versions" })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Edit design" })).not.toBeInTheDocument();
      // On a phone the Next card leads; on the desktop the design keeps the left column.
      const next = screen.getByRole("region", { name: "Next step" });
      const leads = sideways === null ? [stage, next] : [next, stage];
      expect(must(leads[0]).compareDocumentPosition(must(leads[1]))).toBe(
        Node.DOCUMENT_POSITION_FOLLOWING,
      );
    },
  );

  it("requests no deleted picture, and says a cancelled order's data went after cancellation", async () => {
    renderOrderPage(cleared("cancelled"));
    await screen.findByRole("link", { name: "Open agent session" });
    const pictures = [...document.querySelectorAll("img")].map(src);
    const deleted = pictures.filter(
      (url) => url.includes(`/api/orders/${RECEIPT}/`) || url.includes("/api/mockup-previews"),
    );
    expect(deleted).toEqual([]);
    const stage = screen.getByRole("region", { name: "Design" });
    expect(stage).toHaveTextContent("Removed 90 days after cancellation");
  });
});
