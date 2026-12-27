import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { type ComponentProps, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { delivered } from "../../test/api";
import { fakeCalibrator } from "../../test/calibrator";
import { deferred, must } from "../../test/helpers";
import { fakeListings, listingDetail } from "../../test/listings";
import { drag, onPhone } from "../../test/touch";
import type { GarmentProfileSummary, ListingDetail, TemplateSummary } from "../../types";
import { VariantsTab as VariantsTabView } from "./VariantsTab";

type ShellProps = Omit<ComponentProps<typeof VariantsTabView>, "previewed" | "onPreview">;

/** The previewed colour is the shell's state, so the strip's own-design line
 * can preview a colour too; this stands in for the shell. */
function VariantsTab(props: ShellProps) {
  const [previewed, setPreviewed] = useState<string | null>(null);
  return <VariantsTabView {...props} previewed={previewed} onPreview={setPreviewed} />;
}

function template(over: Partial<TemplateSummary> & { name: string }): TemplateSummary {
  return {
    kind: "colour-matrix",
    colours: ["black", "ivory"],
    photos: [],
    has_config: true,
    labels: [],
    status: "calibrated",
    status_reason: null,
    width: 480,
    height: 576,
    ...over,
  };
}

const FLAT_LAY = template({ name: "flat-lay-01" });
const TONES = { black: "dark", ivory: "light", moss: "dark", navy: "dark" } as const;

function profile(over: Partial<GarmentProfileSummary> = {}): GarmentProfileSummary {
  return {
    name: "comfort-colors-1717",
    sizes: ["S"],
    colors: TONES,
    color_hex: {},
    preview_template: "flat-lay-01",
    ...over,
  };
}

const DARK_INK = "designs/dark-ink.png";
const LIGHT_INK = "designs/light-ink.png";
const MOSS_SPECIAL = "designs/moss-special.png";
const PAIR = { "on-light": DARK_INK, "on-dark": LIGHT_INK };
const NO_LIGHT = { "on-light": null, "on-dark": LIGHT_INK };

type TabOptions = { profiles?: GarmentProfileSummary[]; templates?: TemplateSummary[] };

/** The tab over a listing selling black and ivory, on the server's `profiles` and `templates`. */
function renderTab(
  over: Partial<ListingDetail> = {},
  { profiles = [profile()], templates = [FLAT_LAY] }: TabOptions = {},
) {
  fakeListings().listGarmentProfiles.mockResolvedValue(profiles);
  fakeCalibrator().listTemplates.mockResolvedValue(templates);
  return mount(over);
}

function mount(over: Partial<ListingDetail>) {
  const detail = listingDetail({ design: {}, colors: ["black", "ivory"], media: [], ...over });
  const props = { detail, onUpdate: vi.fn(), onChooseSlot: vi.fn() };
  return { ...render(<VariantsTab {...props} />), ...props };
}

const press = async (name: string | RegExp, role = "button") =>
  fireEvent.click(await screen.findByRole(role, { name }));
const toggle = (colour: string) => press(colour, "switch");
const previewColour = (colour: string) => press(`Preview ${colour}`);

const stage = (colour = "black") => screen.findByAltText(`${colour} on flat-lay-01`);
const photo = (colour = "black") => `/api/files/templates/flat-lay-01/${colour}`;
const scene = (colour: string) =>
  `/api/listings/take-a-hike/scene-preview?template=flat-lay-01&colour=${colour}&scale=editor&v=abc`;
const thumb = (design: string) => `/api/files/designs/shop/${design}?thumbnail=1`;
const row = (colour: string) => must(screen.getByText(colour).closest<HTMLElement>(".color-row"));
const printsCard = () => document.querySelector<HTMLElement>(".color-prints");
const prints = () => within(must(printsCard()));

/** The pictures the tab fetches ahead; the client's own requests (a `Request`) still go to the
 * fake server. */
function preloads() {
  fakeListings();
  const server = globalThis.fetch;
  const urls: string[] = [];
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    if (typeof input !== "string") return server(input, init);
    urls.push(input);
    return Promise.resolve(new Response("webp"));
  });
  return urls;
}

const layered = (colour: string) => {
  const id = `flat-lay-01-${colour}`;
  return { id, template: "flat-lay-01", colour, layers: `./layers/${id}.yaml` };
};

afterEach(() => vi.unstubAllGlobals());

describe("VariantsTab's preview", () => {
  it("previews the first colour on sale, then whichever was clicked, marking its row", async () => {
    fakeCalibrator().getTemplateSwatch.mockResolvedValue("#112233");
    const { container } = renderTab();
    const selected = () =>
      [...container.querySelectorAll(".color-row--selected")].map((el) => el === row("ivory"));
    expect(await stage()).toHaveAttribute("src", photo());
    expect(selected()).toEqual([false]);
    expect(row("black")).not.toHaveClass("color-row--off");
    expect(row("navy")).toHaveClass("color-row--off");
    // The colour is in the image's alt and the marked row already.
    expect(screen.queryByText(/^Preview$/)).toBeNull();
    await waitFor(() =>
      expect(container.querySelector(".color-row__swatch")).toHaveStyle({ background: "#112233" }),
    );

    await previewColour("ivory");
    expect(await stage("ivory")).toHaveAttribute("src", photo("ivory"));
    expect(selected()).toEqual([true]);
  });

  /* GET /api/templates can lag (it measures every photo), and is only consulted to refuse a
     preview_template that is not colour-matrix. */
  it("does not wait for the templates list before using preview_template", async () => {
    fakeListings().listGarmentProfiles.mockResolvedValue([profile()]);
    fakeCalibrator().listTemplates.mockReturnValue(new Promise(() => undefined));
    mount({});
    expect(await stage()).toHaveAttribute("src", photo());
  });

  /* Spec, *Previews*: the server resolves each colour's own file, so a light/dark pair is
     never a bare photo; the URL only names the colour. */
  it("renders a saved listing's scene by its design, fetching the other colours' ahead", async () => {
    const ahead = preloads();
    renderTab({ design: PAIR, design_content_hash: "abc" });
    expect(await stage()).toHaveAttribute("src", scene("black"));
    await waitFor(() => expect(ahead).toEqual(["ivory", "moss", "navy"].map(scene)));
    await previewColour("ivory");
    expect(await stage("ivory")).toHaveAttribute("src", scene("ivory"));
  });

  it("shows the bare photo for an unnamed draft, which has no saved listing", async () => {
    renderTab({ design: PAIR, design_content_hash: "abc", name: "" });
    expect(await stage()).toHaveAttribute("src", photo());
  });

  it.each([null, "colour-chart-01"])("explains a preview_template of %s", async (preview) => {
    renderTab(
      { media: [{ template: "flat-lay-01", colour: "black" }] },
      {
        profiles: [profile({ preview_template: preview })],
        templates: [FLAT_LAY, template({ name: "colour-chart-01", kind: "multiple" })],
      },
    );
    await waitFor(() => expect(fakeCalibrator().listTemplates).toHaveBeenCalled());
    await delivered();
    expect(screen.getByText(/Set preview_template on the garment profile/)).toBeInTheDocument();
    // The gallery's own colour-matrix is no stand-in: preview must not wait on the Images tab.
    expect(screen.queryByAltText("black on flat-lay-01")).toBeNull();
  });
});

describe("VariantsTab", () => {
  it("lists the profile's sizes, its colours by tone and the listing's own colours", async () => {
    renderTab({ colors: ["black", "heather"] }, { profiles: [profile({ sizes: ["S", "M"] })] });
    await stage();
    for (const size of ["S", "M"]) expect(screen.getByText(size)).toBeInTheDocument();
    within(row("ivory")).getByText("light");
    within(row("navy")).getByText("dark");
    expect(row("heather").querySelector(".tag.tag-dirty")).toHaveTextContent("no tone");
  });

  /* Sending `colors` alone would leave keys that fail `listing.yaml`'s own validator, which
     answers 200 with the listing unchanged: the switch would snap straight back. */
  it("dropping a colour also drops what referenced it, and says so of images", async () => {
    const black = { template: "flat-lay-01", colour: "black" };
    const { onUpdate } = renderTab({
      media: [black, { template: "flat-lay-01", colour: "ivory" }, "common-media/size-guide.png"],
      design: { default: "designs/a.png", ivory: "designs/w.png" },
      price_overrides: { ivory: { S: "399 NOK" } },
    });
    await toggle("ivory");
    expect(onUpdate).toHaveBeenCalledWith({
      colors: ["black"],
      media: [black, "common-media/size-guide.png"],
      design: { default: "designs/a.png" },
      price_overrides: {},
    });
    expect(screen.getByText(/Removed 1 listing image/)).toBeInTheDocument();
  });

  it("adding a colour leaves the colour-keyed fields alone", async () => {
    const { onUpdate } = renderTab({ media: [{ template: "flat-lay-01", colour: "black" }] });
    await toggle("navy");
    expect(onUpdate).toHaveBeenCalledWith({ colors: ["black", "ivory", "navy"] });
  });

  it("takes the last colour off sale too", async () => {
    const { onUpdate } = renderTab({ colors: ["black"] });
    await toggle("black");
    expect(onUpdate).toHaveBeenCalledWith({ colors: [] });
  });

  it("asks before a colour change deletes an image with layers", async () => {
    const { onUpdate } = renderTab({ media: [layered("ivory")] });
    await toggle("ivory");
    const dialog = screen.getByRole("dialog", { name: "Remove an image with layers?" });
    expect(dialog).toHaveTextContent("flat-lay-01 · ivory");
    await press("Cancel");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onUpdate).not.toHaveBeenCalled();

    await toggle("ivory");
    await press("Remove image");
    expect(onUpdate).toHaveBeenCalledWith(
      expect.objectContaining({ colors: ["black"], media: [] }),
    );
  });

  it.each([
    ["Dark", ["ivory", "heather"], ["black", "moss", "navy"]],
    ["Light", ["black", "heather"], ["ivory"]],
  ])("%s sells that tone's colours alone", async (button, before, colors) => {
    const { onUpdate } = renderTab({ colors: before });
    await press(button);
    expect(onUpdate).toHaveBeenCalledWith(expect.objectContaining({ colors }));
  });

  it("offers no tones without a garment profile, and names the empty choice", async () => {
    renderTab({ garment_profile: "" }, { profiles: [] });
    expect(await screen.findByText("Select a garment profile…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Dark" })).toBeNull();
  });

  it("offers no tones while the listing's garment profile isn't among the shop's", async () => {
    renderTab({}, { profiles: [] });
    await screen.findByText("black");
    expect(screen.queryByRole("button", { name: "Dark" })).toBeNull();
  });

  it.each([
    ["a new listing leaves every colour off", "", [], []],
    [
      "another keeps on the colours it also offers",
      "bella-canvas-3001",
      ["black", "navy"],
      ["black"],
    ],
  ])("picking a garment profile: %s", async (_, garment_profile, before, colors) => {
    const gildan = profile({ name: "gildan-5000", colors: { black: "dark", white: "light" } });
    const { onUpdate } = renderTab(
      { garment_profile, colors: before },
      { profiles: [profile(), gildan] },
    );
    await screen.findByRole("option", { name: "gildan-5000" });
    const picker = screen.getByLabelText("Garment profile");
    fireEvent.change(picker, { target: { value: "gildan-5000" } });
    expect(onUpdate).toHaveBeenCalledWith({ garment_profile: "gildan-5000", colors });
  });
});

/* Interactions Part 1 §8 and Part 2 §5-§6: the card under the stage says in words which file
   the previewed colour prints and why. */
describe("VariantsTab's card under the stage", () => {
  it("waits for the garment profile, lest every colour read as no tone", async () => {
    const profiles = deferred<GarmentProfileSummary[]>();
    fakeListings().listGarmentProfiles.mockReturnValue(profiles.promise);
    fakeCalibrator().listTemplates.mockResolvedValue([]);
    mount({ design: { default: LIGHT_INK } });
    await screen.findByText("black");
    expect(printsCard()).toBeNull();
    profiles.resolve([profile()]);
    await waitFor(() => expect(must(printsCard())).not.toHaveTextContent(/no tone/i));
  });

  const DIFFERENT = "Select different design";
  it.each([
    [
      "the one design for all shirts",
      { design: { default: LIGHT_INK } },
      "Black prints light-ink",
      "Automatic: the one design for all shirts.",
      [DIFFERENT],
    ],
    [
      "a base slot by the colour's tone",
      { design: PAIR },
      "Black prints light-ink",
      "Automatic: the design for dark shirts, because comfort-colors-1717 marks black dark.",
      [DIFFERENT],
    ],
    [
      "an empty slot",
      { design: NO_LIGHT, colors: ["ivory"] },
      "Ivory has nothing to print",
      "It’s a light shirt, and no design for light shirts is chosen yet.",
      ["Choose design for light shirts", "Select different design for Ivory"],
    ],
    [
      "a colour with no tone, which blocks",
      { design: PAIR, colors: ["heather"] },
      "Heather can’t pick a design yet",
      "The comfort-colors-1717 garment profile doesn’t say whether heather is a light or dark shirt. Mark it in garment-profiles/comfort-colors-1717.yaml — this listing can’t decide it.",
      [],
    ],
    ["no design at all", {}, "Black has nothing to print", "Choose a design above.", []],
    [
      "a colour's own design beside a pair",
      { design: { ...PAIR, moss: MOSS_SPECIAL }, colors: ["moss"] },
      "Moss prints moss-special",
      "Its own design, for Moss only. Back on automatic it would print light-ink, the design for dark shirts.",
      ["Change", "Use automatic design"],
    ],
    [
      "a colour's own design beside one for all",
      { design: { default: DARK_INK, moss: MOSS_SPECIAL }, colors: ["moss"] },
      "Moss prints moss-special",
      "Its own design, for Moss only. Back on automatic it would print dark-ink.",
      ["Change", "Use automatic design"],
    ],
  ])("explains %s", async (_, over, title, why, offers) => {
    renderTab(over);
    await waitFor(() => expect(printsCard()).not.toBeNull());
    expect(prints().getByText(title)).toBeInTheDocument();
    expect(prints().getByText(why)).toBeInTheDocument();
    expect(
      prints()
        .queryAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(offers);
    const [, file] = title.split(" prints ");
    expect(printsCard()?.querySelector("img")?.getAttribute("src")).toBe(file && thumb(file));
    const shared = "Listing Images and Printify use this same file.";
    expect(prints().queryAllByText(shared)).toHaveLength(file ? 1 : 0);
    const blocked = printsCard()?.classList.contains("color-prints--blocked");
    expect(blocked).toBe(title.startsWith("Heather"));
  });

  it("offers to fill the empty slot the previewed colour needs", async () => {
    const { onChooseSlot } = renderTab({ design: NO_LIGHT });
    await previewColour("ivory");
    await press("Choose design for light shirts");
    expect(onChooseSlot).toHaveBeenCalledWith("light");
  });

  it("says a colour that is switched off is not sold, instead of a card", async () => {
    renderTab({ design: { default: LIGHT_INK } });
    await previewColour("navy");
    expect(printsCard()).toBeNull();
    const says = "Navy isn’t sold on this listing. Switch it on to choose what it prints.";
    expect(screen.getByText(says)).toBeInTheDocument();
  });
});

/* A colour's own design: the row's chip and tag, the picker the chip and the card open, and
   the card's way back to automatic. */
describe("VariantsTab's colour designs (interactions §5-§7)", () => {
  function renderDesigns(over: Partial<ListingDetail> = {}) {
    fakeListings().listListingDesigns.mockResolvedValue(
      [DARK_INK, LIGHT_INK, MOSS_SPECIAL].map((file) => ({ name: file.slice(8, -4), file })),
    );
    fakeCalibrator().getTemplateSwatch.mockImplementation(async (_t, colour) =>
      colour === "black" ? "#5b6b3a" : "#101010",
    );
    return renderTab({ design: PAIR, colors: ["black", "ivory", "moss"], ...over });
  }
  const chip = (colour: string) =>
    within(row(colour)).getByRole("button", { name: /Select different/ });
  const picker = (colour: string) => screen.findByRole("dialog", { name: `Design for ${colour}` });

  it("gives every colour on sale a chip of the file it prints, on the colour's swatch", async () => {
    renderDesigns({ design: { ...NO_LIGHT, moss: MOSS_SPECIAL } });
    await stage();
    expect(chip("black")).toHaveAccessibleName("Select different design for Black");
    expect(chip("black")).toHaveAttribute("title", "Select different design");
    expect(chip("black").querySelector("img")).toHaveAttribute("src", thumb("light-ink"));
    await waitFor(() => expect(chip("black")).toHaveStyle({ background: "#5b6b3a" }));
    expect(within(row("black")).queryByText("own design")).toBeNull();

    expect(within(row("moss")).getByText("own design")).toHaveClass("tag");
    expect(chip("moss")).toHaveClass("color-row__chip--own");
    expect(chip("moss").querySelector("img")).toHaveAttribute("src", thumb("moss-special"));
    expect(chip("ivory")).toHaveClass("color-row__chip--empty");
    expect(chip("ivory").querySelector("img")).toBeNull();
    expect(within(row("navy")).queryByRole("button", { name: /Select different/ })).toBeNull();
  });

  /* A colour key without a base key is a malformed write (spec: *Saving, blockers and
     warnings*). */
  it("offers no chip before the listing has a base design to sit beside", async () => {
    renderDesigns({ design: {} });
    await stage();
    expect(screen.queryByRole("button", { name: /Select different/ })).toBeNull();
  });

  it("picks a colour's own design from its chip, naming who else is unaffected", async () => {
    const { onUpdate } = renderDesigns({ colors: ["black", "ivory", "moss", "navy"] });
    await stage();
    fireEvent.click(chip("moss"));
    const dialog = await picker("Moss");
    const hint = "Only Moss changes. Black and Navy keep the design for dark shirts.";
    expect(dialog).toHaveTextContent(hint);
    const current = await within(dialog).findByRole("button", { name: /light-ink/ });
    expect(current).toHaveTextContent("Current");
    await waitFor(() =>
      expect(current.querySelector(".design-tile")).toHaveStyle({ background: "#101010" }),
    );

    await press(/moss-special/);
    expect(onUpdate).toHaveBeenCalledWith({ design: { ...PAIR, moss: MOSS_SPECIAL } });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(row("moss")).toHaveClass("color-row--selected");
  });

  it("names the design for all shirts in the hint while linked", async () => {
    renderDesigns({ colors: ["black", "moss"], design: { default: DARK_INK } });
    await stage();
    fireEvent.click(chip("moss"));
    expect(await picker("Moss")).toHaveTextContent(
      "Only Moss changes. Black keeps the design for all shirts.",
    );
  });

  it.each([
    ["an automatic colour", PAIR, "black", "Select different design"],
    ["an empty slot's colour", NO_LIGHT, "ivory", "Select different design for Ivory"],
    ["a colour's own design", { ...PAIR, moss: MOSS_SPECIAL }, "moss", "Change"],
  ])("opens the picker from the card of %s", async (_, design, colour, button) => {
    renderDesigns({ design });
    await previewColour(colour);
    fireEvent.click(prints().getByRole("button", { name: button }));
    expect(await screen.findByRole("dialog")).toHaveAccessibleName(
      new RegExp(`^Design for ${colour}$`, "i"),
    );
  });

  it.each([
    ["a light/dark pair", { "on-light": DARK_INK, "on-dark": null }],
    ["one design for all shirts", { default: DARK_INK }],
  ])("returns a colour to automatic by removing its key, in %s", async (_, left) => {
    const { onUpdate } = renderDesigns({ design: { ...left, moss: MOSS_SPECIAL } });
    await previewColour("moss");
    await press("Use automatic design");
    expect(onUpdate).toHaveBeenCalledWith({ design: left });
  });
});

/* Interactions, *Variants*, as the seller's review of the prototype laid it out: the slide at
   the top, with the colour filter above it and a rail of every colour under it, a frosted bar
   over the photo naming the colour, then the shirt, its sizes and the shade buttons as phone
   rows. The rail is the one colour picker: a tap shows a colour, a tap on the colour shown puts
   it on or off sale. Plan P1: phone only. */
describe("VariantsTab on a phone: the colour slideshow (spec R7)", () => {
  const colors = { black: "dark", ivory: "light", navy: "dark" } as const;

  beforeEach(() => onPhone({ reducedMotion: true }));

  const renderPhone = (over: Partial<ListingDetail> = {}, tones = profile({ colors })) =>
    renderTab(over, { profiles: [tones] });
  const slide = (colour: string) =>
    screen.findByRole("group", { name: new RegExp(`^${colour}, \\d+ of \\d+$`) });
  const rail = () => screen.getByRole("group", { name: "Every colour" });
  const swatches = () => within(rail()).getAllByRole("button");
  const attributes = (name: string) => swatches().map((swatch) => swatch.getAttribute(name));
  const filters = () => {
    const group = within(screen.getByRole("radiogroup", { name: "Show colours" }));
    return group.getAllByRole("radio").map((option) => option.textContent);
  };
  const filter = (name: string) => press(name, "radio");

  it("shows one slide per colour, in order, over a rail marking the one shown and those on sale", async () => {
    const { container } = renderPhone();
    const first = await slide("black");
    expect(first).toHaveAccessibleName("black, 1 of 3");
    expect(within(first).getByAltText("black on flat-lay-01")).toBeInTheDocument();
    // The slideshow replaces the colour rows and the sticky stage.
    expect(container.querySelector(".color-row")).toBeNull();
    expect(screen.getByText("1 / 3 · tap black again to take it off sale")).toBeInTheDocument();
    expect(attributes("aria-label")).toEqual([
      "black, on sale",
      "ivory, on sale",
      "navy, not on sale",
    ]);
    expect(attributes("aria-pressed")).toEqual(["true", "true", "false"]);
    expect(attributes("aria-current")).toEqual(["true", null, null]);
    // A colour off sale keeps its full shade: the tick alone marks the ones on sale.
    expect(swatches().map((s) => s.querySelector("svg") !== null)).toEqual([true, true, false]);
    expect(rail().querySelector(".opacity-45")).toBeNull();

    act(() => drag(first, [300, 100], [100, 100]));
    const second = await slide("ivory");
    expect(second).toHaveAccessibleName("ivory, 2 of 3");
    expect(within(second).getByAltText("ivory on flat-lay-01")).toBeInTheDocument();
    expect(attributes("aria-current")).toEqual([null, "true", null]);
  });

  it("shows a tapped colour without scrolling the rail, then sells it on a second tap", async () => {
    const scrollTo = vi.fn();
    const own = { value: scrollTo, configurable: true };
    Object.defineProperty(HTMLElement.prototype, "scrollTo", own);
    const { onUpdate } = renderPhone();
    await slide("black");
    await press("navy, not on sale");
    expect(await slide("navy")).toHaveAccessibleName("navy, 3 of 3");
    expect(scrollTo).not.toHaveBeenCalled();
    Reflect.deleteProperty(HTMLElement.prototype, "scrollTo");
    expect(rail()).toHaveClass("grid");
    // Nothing sits over the photo: the line over the rail says what a second tap does, and the
    // rail is the one switch.
    expect(screen.queryByText(/^Not on sale$|Switch it on to choose what it prints/)).toBeNull();
    expect(screen.getByText("3 / 3 · tap navy again to put it on sale")).toBeInTheDocument();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(onUpdate).not.toHaveBeenCalled();

    await press("navy, not on sale");
    expect(onUpdate).toHaveBeenCalledWith({ colors: ["black", "ivory", "navy"] });
  });

  it("takes the colour shown off sale from its swatch, asking before an image with layers goes", async () => {
    const { onUpdate } = renderPhone({ media: [layered("black")] });
    await slide("black");
    await press("black, on sale");
    expect(onUpdate).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toHaveAccessibleName("Remove an image with layers?");
    await press("Remove image");
    expect(onUpdate).toHaveBeenCalledWith(
      expect.objectContaining({ colors: ["ivory"], media: [] }),
    );
  });

  it("filters the slides and the rail to dark, light or on-sale colours, changing none", async () => {
    const { onUpdate } = renderPhone();
    await slide("black");
    expect(filters()).toEqual(["All 3", "Dark", "Light", "On 2"]);
    expect(screen.queryByRole("group", { name: /^On sale/ })).toBeNull();

    await filter("Dark");
    expect(await slide("black")).toHaveAccessibleName("black, 1 of 2");
    expect(swatches()).toHaveLength(2);
    // The shown colour isn't light, so the filter shows its first light one.
    await filter("Light");
    expect(await slide("ivory")).toHaveAccessibleName("ivory, 1 of 1");
    await filter("On 2");
    expect(await slide("ivory")).toHaveAccessibleName("ivory, 2 of 2");
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it("offers only All and On when the garment gives its colours no shade", async () => {
    renderPhone({}, profile({ colors: {} }));
    await slide("black");
    expect(filters()).toEqual(["All 2", "On 2"]);
  });

  it("says so when a filter leaves no colour, and keeps the rest of the section", async () => {
    renderPhone({ colors: [] });
    await slide("black");
    await filter("On 0");
    expect(await screen.findByText("No colours here.")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: /, \d+ of \d+$/ })).toBeNull();
    expect(screen.getByLabelText("Shirt")).toBeInTheDocument();
  });

  it("puts the slide first, then the rail, then phone rows whose buttons sell one shade", async () => {
    const { container, onUpdate } = renderPhone();
    const order = [
      await screen.findByRole("radiogroup", { name: "Show colours" }),
      await slide("black"),
      rail(),
      screen.getByLabelText("Shirt"),
      screen.getByRole("group", { name: "Sizes" }),
      screen.getByRole("button", { name: "All dark" }),
    ];
    const inPage = [...container.querySelectorAll<HTMLElement>("*")];
    expect(order.map((el) => inPage.indexOf(el))).toEqual(
      order.map((el) => inPage.indexOf(el)).sort((a, b) => a - b),
    );
    // Phone rows, not the desktop's titled box.
    expect(container.querySelector("fieldset")).toBeNull();
    expect(screen.getByLabelText("Shirt").tagName).toBe("SELECT");

    await press("All dark");
    const dark = expect.objectContaining({ colors: ["black", "navy"] });
    expect(onUpdate).toHaveBeenLastCalledWith(dark);
    await press("All light");
    expect(onUpdate).toHaveBeenLastCalledWith(expect.objectContaining({ colors: ["ivory"] }));
  });

  it("fetches only the neighbouring slides' pictures ahead, to spare mobile data", async () => {
    const ahead = preloads();
    renderPhone({ colors: ["ivory"] }, profile());
    await slide("ivory");
    await waitFor(() => expect(ahead).toEqual([photo("black"), photo("moss")]));
  });
});
