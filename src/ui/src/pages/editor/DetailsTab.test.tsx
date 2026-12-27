import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  type FakeAiRuns,
  aiRunSummary,
  fakeAiRuns,
  listingProposal,
  marketEvent,
  phaseEvent,
  proposalEvent,
  queriesEvent,
  stepEvent,
} from "../../test/aiRuns";
import { mockSeoReadiness, runDelivers, seoNotReady } from "../../test/editor";
import { deferred } from "../../test/helpers";
import { fakeListings, listingDetail, listingEtsy } from "../../test/listings";
import { MARKET_QUERIES, marketSnapshot } from "../../test/market";
import { onPhone } from "../../test/touch";
import type { ListingDetail, SeoReadinessResponse } from "../../types";
import { DetailsTab as DetailsTabView } from "./DetailsTab";
import { useAiSeoMode } from "./aiSeo/useAiSeoMode";
import { MarketListingsPanel } from "./market/MarketListingsPanel";

let runs: FakeAiRuns;

beforeEach(() => {
  localStorage.clear();
  runs = fakeAiRuns();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

interface TabProps {
  detail: ListingDetail;
  onUpdate: (patch: Record<string, unknown>) => void;
  onFlush: () => void;
}

/** The tab with AI Mode attached, exactly as `ListingEditorShell` mounts it: the harness
 * supplies the real hook rather than a stub, so the tests exercise what the tab does with it. */
function DetailsTab(props: TabProps) {
  const aiSeo = useAiSeoMode(props.detail, props.onUpdate, props.onFlush);
  return <DetailsTabView {...props} aiSeo={aiSeo} />;
}

const detail = (over: Partial<ListingDetail>) =>
  listingDetail({
    design: {},
    etsy: listingEtsy({ tags: ["Botanical", "Gift"] }),
    pricing_plan_name: "tee-basic",
    resolved_prices: [{ size: "S", amount: "349 NOK" }],
    ...over,
  });
const etsy = (over: Partial<ListingDetail["etsy"]>): Partial<ListingDetail> => ({
  etsy: listingEtsy({ tags: ["Botanical", "Gift"], ...over }),
});
const described = (lead: string, text: string | null, ref: string | null = null) =>
  etsy({ description: { lead, text, ref } });

function renderTab(over: Partial<ListingDetail> = {}) {
  const props = { onUpdate: vi.fn(), onFlush: vi.fn() };
  const { rerender } = render(<DetailsTab detail={detail(over)} {...props} />);
  const show = (next: Partial<ListingDetail>) =>
    rerender(<DetailsTab detail={detail(next)} {...props} />);
  return { ...props, show };
}

function renderTemplate(over: Partial<ListingDetail> = {}) {
  const props = { onUpdate: vi.fn(), onFlush: vi.fn() };
  render(<DetailsTabView kind="listing-template" detail={detail(over)} {...props} />);
  return props;
}

const mockSections = (available: boolean, ...titles: string[]) =>
  fakeListings().listEtsySections.mockResolvedValue({
    available,
    sections: titles.map((title, i) => ({ id: i + 1, title })),
  });
const press = async (name: string | RegExp, role = "button") =>
  userEvent.click(await screen.findByRole(role, { name }));
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

const READY: Partial<ListingDetail> = {
  design: { default: "designs/take-a-hike.png" },
  brief: "A relaxed hiking tee.",
};
const region = (name: string) => screen.queryByRole("region", { name });
const suggestions = (field: string) => region(`${field} AI suggestions`);

/** The tab of a ready listing whose cached proposal was resolved so. */
function withProposal(over: Parameters<typeof listingProposal>[0] = {}, listing = READY) {
  mockSeoReadiness();
  runs.cached.proposal = listingProposal(over);
  return renderTab(listing);
}

/* UI doc §3: Brief, Title, Tags, Description lead and AI Mode are written for each listing in
   a batch, so a listing template has none of them. */
describe("DetailsTab for a listing template", () => {
  it.each(["a laptop", "a phone"])("has none of the design-specific fields on %s", (device) => {
    onPhone({ phone: device === "a phone" });
    mockSections(false);
    const { onUpdate } = renderTemplate(etsy({ section: "Hiking tees" }));

    for (const label of ["Brief", "Title", "Description Lead"])
      expect(screen.queryByLabelText(label)).toBeNull();
    expect(screen.queryByText("Tags")).toBeNull();
    expect(screen.queryByRole("button", { name: /AI Mode/ })).toBeNull();
    expect(region("AI suggestions waiting")).toBeNull();
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(screen.getByText("Description Body")).toBeInTheDocument();
    expect(screen.getByLabelText("Section")).toHaveValue("Hiking tees");
    const lead = "Each listing's own description lead is placed above this body.";
    expect(screen.getByText(lead)).toBeInTheDocument();

    type("Description body", "Cotton.");
    const description = { lead: "", text: "Cotton.", ref: null };
    expect(onUpdate).toHaveBeenCalledWith({ etsy: { description } });
  });
});

describe("DetailsTab", () => {
  /* The limits are Etsy's and the server refuses past them, so the counters are what stop a long
     title being typed blind and rejected on save. */
  it("renders every field, counted against Etsy's limits, with the server's complaints", () => {
    const missing = "'common-copy/missing.md': file not found";
    const issue = { severity: "block", tab: "details", where: "Listing Details › Description" };
    renderTab({
      ...etsy({ title: "Take A Hike Tee" }),
      brief: "A hiking shirt.",
      garment_materials: ["cotton"],
      field_errors: { "etsy.title": "title is too long" },
      issues: [{ ...issue, message: missing } as ListingDetail["issues"][number]],
    });

    expect(screen.getByLabelText("Title")).toHaveValue("Take A Hike Tee");
    expect(screen.getByLabelText("Title").tagName).toBe("INPUT");
    expect(screen.getByLabelText("Brief")).toHaveValue("A hiking shirt.");
    const hint = "Describe the design and include any exact words shown in it.";
    expect(screen.getByLabelText("Brief")).toHaveAttribute("placeholder", hint);
    expect(screen.getByLabelText("Description Lead")).toHaveValue("");
    for (const label of ["Brief", "Description Lead"])
      expect(screen.getByLabelText(label)).toHaveClass("phone:[field-sizing:content]");
    for (const text of ["Botanical", "Gift", "15 / 140", "2 / 13", missing, "title is too long"])
      expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.queryByLabelText("Materials")).toBeNull();
    expect(screen.queryByText("cotton")).toBeNull();
  });

  it("counts an empty title as zero, and says there are no tags yet", () => {
    renderTab(etsy({ tags: [] }));
    expect(screen.getByText("0 / 140")).toBeInTheDocument();
    expect(screen.getByText("No tags yet")).toBeInTheDocument();
  });

  const BOTH = { lead: "A relaxed tee.", text: "Printed to order.", ref: null };
  it.each([
    ["Brief", {}, "A trail shirt.", { brief: "A trail shirt." }],
    ["Title", {}, "Take A Hike Tee", { etsy: { title: "Take A Hike Tee" } }],
    ["Description Lead", described("", BOTH.text), BOTH.lead, { etsy: { description: BOTH } }],
    ["Description body", described(BOTH.lead, ""), BOTH.text, { etsy: { description: BOTH } }],
  ])(
    "saves the %s typed, and flushes on blur so a tab switch keeps it",
    (label, over, value, patch) => {
      const { onUpdate, onFlush } = renderTab(over);
      type(label, value);
      expect(onUpdate).toHaveBeenCalledWith(patch);
      fireEvent.blur(screen.getByLabelText(label));
      expect(onFlush).toHaveBeenCalled();
    },
  );

  it("takes the body from a common-copy file, found by title or summary", async () => {
    const ref = "common-copy/comfort.md";
    fakeListings().listCommonCopy.mockResolvedValue([
      { ref, title: "Comfort Colors", summary: "Care and fit" },
      { ref: "common-copy/shipping.md", title: "Shipping", summary: "Delivery notes" },
    ]);
    const { onUpdate } = renderTab(described("A relaxed tee.", "Printed to order."));
    expect(screen.getByLabelText("Description Body")).toHaveTextContent("Write inline body");
    expect(screen.getByLabelText("Description body")).toHaveValue("Printed to order.");

    await userEvent.click(screen.getByLabelText("Description Body"));
    expect(await screen.findByRole("option", { name: /Shipping/ })).toBeInTheDocument();
    expect(screen.getByText("common-copy/shipping.md")).toBeInTheDocument();
    const search = screen.getByRole("searchbox", { name: "Search description body sources" });
    await userEvent.type(search, "care");
    expect(screen.queryByRole("option", { name: /Shipping/ })).toBeNull();
    expect(screen.getByRole("option", { name: "Write inline body" })).toBeInTheDocument();
    expect(screen.queryByText("Care and fit")).toBeNull();
    await press(/Comfort Colors/, "option");
    const description = { lead: "A relaxed tee.", text: null, ref };
    expect(onUpdate).toHaveBeenCalledWith({ etsy: { description } });
  });

  it("hides the inline body while a common-copy file is selected, until switched back", async () => {
    const ref = "common-copy/comfort-colors.md";
    const summary = "Care and fit notes.";
    fakeListings().listCommonCopy.mockResolvedValue([{ ref, title: "Comfort Colors", summary }]);
    const { onUpdate } = renderTab(described("A relaxed tee.", null, ref));
    await waitFor(() =>
      expect(screen.getByLabelText("Description Body")).toHaveTextContent("Comfort Colors"),
    );
    expect(screen.queryByLabelText("Description body")).toBeNull();
    expect(screen.queryByText(summary)).toBeNull();
    expect(screen.queryByText(ref)).toBeNull();

    await userEvent.click(screen.getByLabelText("Description Body"));
    await press("Write inline body", "option");
    const description = { lead: "A relaxed tee.", text: "", ref: null };
    expect(onUpdate).toHaveBeenCalledWith({ etsy: { description } });
  });

  it("previews the server's composed description, not its own join of lead and body", () => {
    const description_composed = "A relaxed tee. Printed to order. (composed server-side)";
    renderTab({ ...described("A relaxed tee.", "Printed to order."), description_composed });
    const link = screen.getByRole("button", { name: "Description preview" });
    expect(region("Description preview")).toBeNull();
    fireEvent.click(link);
    expect(region("Description preview")).toHaveTextContent(description_composed);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(region("Description preview")).toBeNull();
    expect(link).toHaveFocus();
  });

  it("removes a tag by its ×, and adds tags typed comma-separated on Enter", () => {
    const { onUpdate } = renderTab();
    fireEvent.click(screen.getByText("Botanical").querySelector(".chip__x") as Element);
    expect(onUpdate).toHaveBeenLastCalledWith({ etsy: { tags: ["Gift"] } });
    const draft = screen.getByPlaceholderText(/Type or paste tags/);
    fireEvent.change(draft, { target: { value: "hiking, outdoors" } });
    fireEvent.keyDown(draft, { key: "Enter" });
    const tags = ["Botanical", "Gift", "hiking", "outdoors"];
    expect(onUpdate).toHaveBeenLastCalledWith({ etsy: { tags } });
  });

  it("picks one of the shop's sections, or creates one", async () => {
    mockSections(true, "Tees", "Hoodies");
    const create = fakeListings().createEtsySection;
    create.mockResolvedValue({ id: 3, title: "Trail Gear" });
    const { onUpdate, onFlush } = renderTab(etsy({ section: "Tees" }));
    await screen.findByRole("option", { name: "Hoodies" });
    expect(screen.getByLabelText("Section")).toHaveValue("1");
    type("Section", "2");
    expect(onUpdate).toHaveBeenLastCalledWith({ etsy: { section: "Hoodies" } });

    type("Section", "create");
    type("New section name", "  Trail Gear  ");
    onFlush.mockClear();
    await press("Create section");
    expect(create).toHaveBeenCalledWith("Trail Gear");
    expect(onUpdate).toHaveBeenLastCalledWith({ etsy: { section: "Trail Gear" } });
    expect(onFlush).toHaveBeenCalled();
    expect(screen.queryByLabelText("New section name")).toBeNull();
  });

  it.each([
    ["a text field when no shop sections are available", false, "INPUT"],
    ["a way to create the first section of an empty shop", true, "SELECT"],
  ])("offers %s", async (_, available, tag) => {
    mockSections(available);
    renderTab();
    await waitFor(() => expect(screen.getByLabelText("Section").tagName).toBe(tag));
    const creates = screen.queryAllByRole("option", { name: "Create new section…" });
    expect(creates).toHaveLength(available ? 1 : 0);
  });
});

describe("DetailsTab AI Mode", () => {
  const aiMode = () => screen.getByRole("button", { name: /AI Mode/i });

  it("keeps AI Mode disabled, saying why, when the readiness endpoint says no", async () => {
    const answer = deferred<SeoReadinessResponse>();
    mockSeoReadiness().mockReturnValue(answer.promise);
    renderTab(READY);
    expect(screen.getByRole("tooltip")).toHaveTextContent("Checking AI setup...");
    // Disabled while checking proves nothing; the refusal must have landed.
    await act(async () => answer.resolve(seoNotReady("No AI provider is ready.")));
    const why = "No AI provider is ready.";
    await waitFor(() => expect(screen.getByRole("tooltip")).toHaveTextContent(why));
    expect(aiMode()).toBeDisabled();
  });

  it("opens all three drawers on the first title, saves a pick, and returns focus after the last", async () => {
    mockSeoReadiness();
    const { onUpdate, onFlush } = renderTab(READY);
    await waitFor(() => expect(aiMode()).toBeEnabled());
    await userEvent.click(aiMode());
    await runDelivers(runs, listingProposal());
    await waitFor(() => expect(screen.getByRole("button", { name: /Title A/ })).toHaveFocus());
    for (const field of ["title", "tag", "description lead"])
      expect(suggestions(field)).toBeInTheDocument();

    await press(/Title B/);
    expect(onUpdate).toHaveBeenCalledWith({ etsy: { title: "Title B" } });
    expect(onFlush).toHaveBeenCalled();
    const tags = within(suggestions("tag") as HTMLElement);
    await userEvent.click(tags.getByRole("button", { name: /close/i }));
    await press(/Lead A/);
    await waitFor(() => expect(aiMode()).toHaveFocus());
  });

  it("keeps an out-of-date proposal's choices usable and names what changed", async () => {
    const stale = { is_stale: true, reasons: ["brief edited since"] };
    const { onUpdate } = withProposal({ stale });
    const says = await screen.findAllByText("Out of date: brief edited since. Still usable");
    expect(suggestions("title")).toContainElement(says[0] ?? null);
    await press(/Title B/);
    expect(onUpdate).toHaveBeenCalledWith({ etsy: { title: "Title B" } });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("opens only the sections of the cached proposal the seller has not resolved", async () => {
    withProposal({ resolution: { title: "accepted", tags: "dismissed", lead: "pending" } });
    await waitFor(() => expect(suggestions("description lead")).toBeInTheDocument());
    expect(suggestions("title")).toBeNull();
    expect(suggestions("tag")).toBeNull();
  });

  it("shows a Try again failure state without changing any listing field", async () => {
    mockSeoReadiness();
    const { onUpdate } = renderTab(READY);
    await press(/AI Mode/i);
    await waitFor(() => expect(runs.streams).toHaveLength(1));
    runs.emit(phaseEvent("failed"));
    expect(await screen.findByText(/couldn.t generate/i)).toBeInTheDocument();
    expect(onUpdate).not.toHaveBeenCalled();
  });
});

describe("DetailsTab top listings panel", () => {
  const PANEL = { name: "Similar Etsy Listings" };
  const panel = () => screen.queryByRole("complementary", PANEL);
  const fields = () => screen.getByRole("group", { name: "Listing details" });

  it("shows no panel without a search, then the run's, keeping the seller's place", async () => {
    runs.find.mockResolvedValue(aiRunSummary());
    renderTab(READY);
    await waitFor(() => expect(runs.streams).toHaveLength(1));
    expect(runs.market).toHaveBeenCalledWith("take-a-hike");
    expect(panel()).toBeNull();
    const title = screen.getByLabelText("Title");
    title.focus();

    runs.emit(stepEvent("market", "active"), queriesEvent(MARKET_QUERIES));
    expect(panel()).toHaveTextContent("Searching Etsy for “retro sunset hiking shirt”");
    expect(screen.getByLabelText("Title")).toBe(title);
    expect(title).toHaveFocus();
    runs.emit(marketEvent(marketSnapshot({ found: 31 })), stepEvent("market", "done"));
    expect(panel()).toHaveTextContent("12 scored from 31 found");
  });

  it("shows the last search beside the fields, ticking the phrases pending suggestions use", async () => {
    runs.market.mockResolvedValue(marketSnapshot());
    runs.find.mockResolvedValue(aiRunSummary());
    renderTab(READY);
    const shown = await screen.findByRole("complementary", PANEL);
    expect(shown).toBeVisible();
    expect(fields()).toBeVisible();
    expect(fields()).not.toContainElement(shown);
    await press("Phrases", "tab");
    expect(within(shown).queryByLabelText("In your suggestions")).toBeNull();

    await waitFor(() => expect(runs.streams).toHaveLength(1));
    const suggested = listingProposal();
    const titles = ["Retro Hiking Shirt", "Title B", "Title C"];
    runs.emit(proposalEvent({ ...suggested, proposal: { ...suggested.proposal, titles } }));
    const tick = await within(shown).findByLabelText("In your suggestions");
    const [ticked] = within(shown).getAllByRole("listitem");
    expect(ticked).toHaveTextContent("retro hiking shirt");
    expect(ticked).toContainElement(tick);
  });
});

/* Plan PR 7, spec R9: on a phone, Listing details opens with a summary of what AI Mode left
   waiting, and the market snapshot's listings (Related listings) open a sheet of their tags. */
describe("DetailsTab on a phone", () => {
  beforeEach(() => onPhone());

  const WAITING = "AI suggestions waiting";
  const summary = async () => within(await screen.findByRole("region", { name: WAITING }));
  const related = () => screen.getByRole("complementary", { name: "Related listings" });

  it("wraps the title over as many lines as it takes, still one line of text", () => {
    const { onUpdate } = renderTab(etsy({ title: "Take A Hike Tee" }));
    const title = screen.getByLabelText("Title");
    expect(title.tagName).toBe("TEXTAREA");
    expect(title).toHaveValue("Take A Hike Tee");
    // Return would start a second line, which an Etsy title cannot have.
    expect(fireEvent.keyDown(title, { key: "Enter" })).toBe(false);
    type("Title", "Take A Hike\nTee");
    expect(onUpdate).toHaveBeenCalledWith({ etsy: { title: "Take A Hike Tee" } });
  });

  const PENDING = { title: "pending", tags: "pending", lead: "pending" } as const;
  const TITLE = ["title", "TitlePick 1 of 3"];
  const TAGS = ["tags", "Tags2 of 20 picked"];
  const LEAD = ["lead", "Opening paragraphPick 1 of 3"];
  it.each([
    ["3 suggestions waiting", PENDING, [TITLE, TAGS, LEAD]],
    ["2 suggestions waiting", { ...PENDING, tags: "accepted" }, [TITLE, LEAD]],
    ["1 suggestion waiting", { ...PENDING, title: "accepted", lead: "accepted" }, [TAGS]],
  ] as const)(
    "sums up exactly the fields a proposal leaves: %s",
    async (says, resolution, rows) => {
      withProposal({ resolution }, { ...READY, ...etsy({ tags: ["tag-0", "tag-1", "Gift"] }) });
      const card = await summary();
      expect(card.getByText(says)).toBeInTheDocument();
      const links = card.getAllByRole("button").map((link) => {
        const icon = link.querySelector<HTMLElement>(".ai-row__icon");
        expect(icon?.querySelector("svg")).not.toBeNull();
        return [icon?.dataset.icon, link.textContent];
      });
      expect(links).toEqual(rows);
    },
  );

  it.each([
    ["on the desktop", false, PENDING],
    ["with all answered", true, { title: "accepted", tags: "dismissed", lead: "accepted" }],
  ] as const)("shows no summary %s", async (_, phone, resolution) => {
    onPhone({ phone });
    withProposal({ resolution });
    if (phone) await waitFor(() => expect(runs.loadProposal).toHaveBeenCalled());
    else await waitFor(() => expect(suggestions("title")).toBeInTheDocument());
    expect(region(WAITING)).toBeNull();
  });

  it("scrolls to the field a link names, or the related listings with this one's rank", async () => {
    runs.market.mockResolvedValue(marketSnapshot({ edit: { 2: { own_shop: true } } }));
    withProposal();
    const card = await summary();
    const scroll = vi.mocked(Element.prototype.scrollIntoView);
    const follow = async (name: RegExp) => {
      const link = await card.findByRole("button", { name });
      scroll.mockClear();
      await userEvent.click(link);
      return scroll.mock.contexts;
    };
    const tags = screen.getByLabelText("Tags", { selector: "input" });
    expect(await follow(/Tags/)).toEqual([tags.closest(".field")]);
    const lead = screen.getByLabelText("Description Lead");
    expect(await follow(/Opening paragraph/)).toEqual([lead.closest(".field")]);
    const compared = /Related listings.*12 on Etsy compared · you rank #2/;
    expect(await follow(compared)).toEqual([related()]);
  });

  /** The first related listing's sheet, over a listing with `tags`. */
  async function openSheet(relatedTags: string[], tags?: string[]) {
    runs.market.mockResolvedValue(marketSnapshot({ edit: { 1: { tags: relatedTags } } }));
    const view = renderTab({ ...READY, ...(tags && etsy({ tags })) });
    await userEvent.click(await screen.findByText("Retro Sunset Hiking Shirt 1"));
    return { ...view, sheet: screen.getByRole("dialog", { name: "#1 on Etsy" }) };
  }

  it("opens a related listing's tags in a sheet, and adds one through the tags field", async () => {
    const { sheet, onUpdate, show } = await openSheet(["hiking shirt", "Gift", "retro sunset"]);
    expect(sheet).toHaveTextContent("Retro Sunset Hiking Shirt 1");
    expect(sheet).toHaveTextContent("1 shared with yours");
    expect(within(sheet).getByText("Gift").closest(".chip")).toHaveClass("chip--on");
    expect(screen.queryByRole("button", { name: "Add Gift" })).toBeNull();
    expect(screen.getByRole("button", { name: "Add retro sunset" })).toBeEnabled();

    await press("Add hiking shirt");
    const tags = ["Botanical", "Gift", "hiking shirt"];
    expect(onUpdate).toHaveBeenCalledWith({ etsy: { tags } });
    show({ ...READY, ...etsy({ tags }) });
    expect(sheet).toHaveTextContent("2 shared with yours");
    expect(screen.queryByRole("button", { name: "Add hiking shirt" })).toBeNull();
  });

  it("refuses a tag past Etsy's limits: 13 tags, 20 characters each", async () => {
    const LONG = { name: "Add a tag of twenty-one c" };
    const both = ["hiking shirt", "a tag of twenty-one c"];
    const { sheet, show } = await openSheet(both);
    expect(screen.getByRole("button", { name: "Add hiking shirt" })).toBeEnabled();
    expect(screen.getByRole("button", LONG)).toBeDisabled();
    const why = "Etsy allows 20 characters in a tag";
    expect(screen.getByRole("button", LONG)).toHaveAttribute("title", why);

    show({ ...READY, ...etsy({ tags: Array.from({ length: 13 }, (_, i) => `tag ${i}`) }) });
    expect(screen.getByRole("button", { name: "Add hiking shirt" })).toBeDisabled();
    expect(sheet).toHaveTextContent("You have 13 tags: remove one to add another.");
  });

  it("shows the search under way, and an empty search", async () => {
    runs.find.mockResolvedValue(aiRunSummary());
    renderTab(READY);
    await waitFor(() => expect(runs.streams).toHaveLength(1));
    runs.emit(stepEvent("market", "active"), queriesEvent(MARKET_QUERIES));
    expect(related()).toHaveTextContent("Searching Etsy for “retro sunset hiking shirt”");
    const none = marketEvent(marketSnapshot({ scored: 0, listings: [] }));
    runs.emit(none, stepEvent("market", "done"));
    expect(related()).toHaveTextContent("No comparable listings found");
  });

  it("says when the market search failed", () => {
    const state = { kind: "failed", reason: "Etsy is down" } as const;
    render(<MarketListingsPanel state={state} proposal={null} tags={null} />);
    expect(related()).toHaveTextContent("Etsy market search failed");
    expect(related()).toHaveTextContent("Etsy is down. Nothing changed.");
  });
});
