import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { UseAutosave } from "../../hooks/useAutosave";
import { fakeCalibrator } from "../../test/calibrator";
import { summary } from "../../test/calibratorServer";
import { must } from "../../test/helpers";
import { fakeListings, listingDetail } from "../../test/listings";
import { WithPhoneAddress } from "../../test/phoneAddress";
import { renderAt } from "../../test/router";
import { drag, onPhone, swipeCardOpen } from "../../test/touch";
import type { ListingDetail, MediaEntry } from "../../types";
import { ImagesTab } from "./ImagesTab";
import * as edits from "./mediaEdits";
import { useImageEditorRoute } from "./useImageEditorRoute";

/** The phone's Listing images (interactions.md, *Listing images* and *Image page*): a list with
 * handles, and a tap opening the image's own page. */

const BLACK = { id: "flat-lay-01-black", template: "flat-lay-01", colour: "black" };
const IVORY = { id: "fence-01-ivory", template: "fence-01", colour: "ivory" };
const SPIN = "./spin.mp4";
const SIZES = "./sizes.png";
const MEDIA: MediaEntry[] = [BLACK, SPIN, IVORY, SIZES];

const template = (name: string) =>
  summary({
    name,
    colours: ["black", "ivory", "white"],
    width: 400,
    height: 400,
    renderer: "photo-warp",
  });

function mount(over: Partial<ListingDetail> = {}) {
  const onUpdate = vi.fn();
  const detail = listingDetail({
    colors: ["black", "ivory"],
    design_content_hash: "d1",
    media: MEDIA,
    ...over,
  });
  render(<ImagesTab detail={detail} onUpdate={onUpdate} />);
  return { onUpdate, detail };
}
const swatchOn = (template: string) =>
  ({ etsy: { ...listingDetail().etsy, variation_images: template } }) as Partial<ListingDetail>;

const list = () => screen.getByRole("list", { name: "Listing images" });
const rows = () => within(list()).getAllByRole("listitem");
const row = (index: number) => must(rows()[index]);
const inRow = (index: number) => within(row(index));
const HANDLE = "Drag to reorder";
const removeOf = (index: number, label: string) =>
  inRow(index).getByRole("button", { name: `Remove ${label}` });
/** Whether a row's red Remove is slid into view. */
const shown = (remove: HTMLElement) => !must(remove.parentElement).classList.contains("opacity-0");

const press = (name: string | RegExp, scope: ReturnType<typeof within> = screen) =>
  fireEvent.click(scope.getByRole("button", { name }));
const pressSoon = async (name: string | RegExp) =>
  fireEvent.click(await screen.findByRole("button", { name }));
const page = () => screen.getByRole("dialog", { name: /^Image \d+ of \d+$/ });
const backToImages = () => press("Back to Images", within(page()));
const closed = (name?: string) =>
  vi.waitFor(() => expect(screen.queryByRole("dialog", name ? { name } : {})).toBeNull());

async function openPage(label: string) {
  await pressSoon(`Open ${label}`);
  return within(page());
}
const templateCard = async () =>
  within(await within(page()).findByRole("region", { name: "Mockup template" }));
async function openIvory() {
  await openPage("Fence 01 · Ivory");
  return templateCard();
}

/** Drags row `index`'s handle, rows 80px tall and 10px apart from the top of the page. */
function dragHandle(index: number, from: [number, number], to: [number, number]) {
  vi.useFakeTimers();
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const at = this.tagName === "LI" ? [...(this.parentElement?.children ?? [])].indexOf(this) : 0;
    return new DOMRect(0, at * 90, 390, 80);
  });
  act(() => drag(inRow(index).getByTitle(HANDLE), from, to));
  act(() => vi.advanceTimersByTime(500));
}

beforeEach(() => {
  onPhone();
  fakeCalibrator().listTemplates.mockResolvedValue([template("flat-lay-01"), template("fence-01")]);
  fakeListings();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the images list on a phone", () => {
  it("lists the gallery in order, each row with its name, marks and handle", () => {
    const issues = [{ severity: "block", message: "Image 3: a layer has no value", where: "" }];
    mount({ ...swatchOn("fence-01"), issues } as Partial<ListingDetail>);
    const marks = rows().map((r) => {
      const inside = within(r);
      return [
        inside.getByRole("button", { name: /^Open / }).getAttribute("aria-label"),
        inside.queryByText("Swatch") !== null,
        inside.queryByTitle("Has problems to fix") !== null,
        r.querySelector(".video-mark") !== null,
        inside.queryByTitle(HANDLE) !== null,
      ];
    });
    // The video has no handle, since it stays second.
    expect(marks).toEqual([
      ["Open Flat Lay 01 · Black", false, false, false, true],
      ["Open Spin", false, false, true, false],
      ["Open Fence 01 · Ivory", true, true, false, true],
      ["Open Sizes", false, false, false, true],
    ]);
    expect(row(0)).toHaveTextContent("Etsy thumbnail");
    expect(row(1)).toHaveTextContent("Featured · shown 2nd");
  });

  it("opens the add-media sheet from its accented Add image while the gallery has room", () => {
    mount();
    expect(screen.queryByText(/Drag ⋮⋮ to reorder/)).toBeNull();
    expect(screen.getByText(/^3 of 20 images · 1 of \d+ videos$/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add image" })).toHaveClass("btn-primary");
    press("Add image");
    expect(screen.getByRole("dialog", { name: "Add media" })).toBeInTheDocument();
  });

  it("keeps Add image quiet and disabled once the gallery holds 20 images", () => {
    mount({ media: Array.from({ length: edits.MAX_IMAGES }, (_, i) => `./${i}.png`) });
    const add = screen.getByRole("button", { name: "Add image" });
    expect(add).toBeDisabled();
    expect(add).toHaveClass("btn-quiet");
    expect(add).not.toHaveClass("btn-primary");
    const limit = "At Etsy's 20-image limit — remove one before adding another";
    expect(screen.getByText(limit)).toBeInTheDocument();
  });

  it("commits a handle drag through reorder, the video staying second", () => {
    const { onUpdate, detail } = mount();
    // The size chart (row 4, centre 310) dragged above the first row's centre.
    dragHandle(3, [20, 310], [20, 10]);
    expect(onUpdate).toHaveBeenCalledWith(edits.reorder(detail, 3, 0));
    expect(onUpdate).toHaveBeenCalledWith({ media: [SIZES, SPIN, BLACK, IVORY] });
  });

  it.each<[string, [number, number]]>([
    // Row 3 (centre 220) dropped between the first row and the video, the video's place.
    ["after a drop the gallery refuses", [20, 90]],
    ["and the row closed after a sideways drag of the handle", [300, 220]],
  ])("leaves the order alone %s", (_, to) => {
    const { onUpdate } = mount();
    dragHandle(2, [20, 220], to);
    expect(onUpdate).not.toHaveBeenCalled();
    expect(shown(removeOf(2, "Fence 01 · Ivory"))).toBe(false);
  });

  it("removes a row swiped left from its red Remove, one row open at a time", () => {
    const { onUpdate, detail } = mount();
    const second = removeOf(2, "Fence 01 · Ivory");
    expect(shown(second)).toBe(false);
    swipeCardOpen(row(0));
    const first = removeOf(0, "Flat Lay 01 · Black");
    expect(shown(first)).toBe(true);
    expect(first.firstElementChild).toHaveClass("bg-danger");
    swipeCardOpen(row(2));
    expect(shown(first)).toBe(false);
    fireEvent.click(second);
    expect(onUpdate).toHaveBeenCalledWith(edits.removeAt(detail, 2));
  });

  it("closes an open row on a press elsewhere, or a tap on it, without opening the image", () => {
    mount();
    const remove = removeOf(3, "Sizes");
    swipeCardOpen(row(3));
    fireEvent.pointerDown(screen.getByRole("button", { name: "Add image" }));
    expect(shown(remove)).toBe(false);
    swipeCardOpen(row(3));
    const open = inRow(3).getByRole("button", { name: "Open Sizes" });
    fireEvent.pointerDown(open);
    fireEvent.click(open);
    expect(shown(remove)).toBe(false);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("slides a row open when its Remove takes the keyboard's focus", () => {
    mount();
    const remove = removeOf(2, "Fence 01 · Ivory");
    act(() => remove.focus());
    expect(shown(remove)).toBe(true);
    act(() => remove.blur());
    expect(shown(remove)).toBe(false);
  });
});

describe("the image page on a phone", () => {
  it("heads the page like a section: the pinned round Back, the bar's title, then ⋯", async () => {
    mount();
    const opened = await openPage("Fence 01 · Ivory");
    expect(opened.getByRole("button", { name: "Back to Images" })).toHaveClass(
      "phone:phone-pin-left",
    );
    const title = opened.getByRole("heading", { name: "Image 3 of 4" });
    expect(title).toHaveClass("font-body", "text-base", "font-semibold");
    const more = opened.getByRole("button", { name: "More actions" });
    expect(more).toHaveClass("glass-clear", "size-[44px]");
    // The list reorders, so the page has no Place in the gallery.
    for (const name of [
      "Previous image",
      "Next image",
      "Full screen",
      "Remove image",
      "Move earlier",
    ])
      expect(opened.queryByRole("button", { name })).toBeNull();
    expect(opened.queryByRole("region", { name: "Place in the gallery" })).toBeNull();
  });

  it("swipes the picture to the neighbouring image, and goes back to the list", async () => {
    onPhone({ reducedMotion: true });
    mount();
    const swipe = (from: number, to: number) => {
      const picture = must(within(page()).getByRole("img").parentElement);
      act(() => drag(picture, [from, 200], [to, 200]));
    };
    await openPage("Fence 01 · Ivory");
    swipe(300, 60);
    expect(page()).toHaveAccessibleName("Image 4 of 4");
    // Past the last image the picture resists, and the page stays.
    swipe(300, 60);
    expect(page()).toHaveAccessibleName("Image 4 of 4");
    swipe(60, 300);
    expect(page()).toHaveAccessibleName("Image 3 of 4");
    backToImages();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("removes the image from its ⋯ and closes", async () => {
    const { onUpdate, detail } = mount();
    press("More actions", await openPage("Fence 01 · Ivory"));
    const menu = within(await screen.findByRole("dialog", { name: "Fence 01 · Ivory" }));
    expect(menu.getByRole("button", { name: "Remove image" })).toHaveClass("btn-quiet--danger");
    press("Remove image", menu);
    expect(onUpdate).toHaveBeenCalledWith(edits.removeAt(detail, 2));
    await closed();
  });

  it.each([
    ["a tap on its picture", "Fence 01 · Ivory", "img", "Fence 01 · Ivory", "3 / 4"],
    ["a button a keyboard reaches", "Spin", "button", "Open Spin in the slideshow", "2 / 4"],
  ])("opens the Lightbox at the image from %s", async (_, image, role, name, place) => {
    mount();
    fireEvent.click((await openPage(image)).getByRole(role, { name }));
    expect(await screen.findByText(place)).toBeInTheDocument();
  });

  it("draws the template card as the phone's, and changes the image's colour in its place", async () => {
    const { onUpdate, detail } = mount();
    const card = await openIvory();
    const colour = within(card.getByRole("radiogroup", { name: "Colour" }));
    const [black, ivory] = ["black", "ivory"].map((name) => colour.getByRole("radio", { name }));
    expect(ivory).toBeChecked();
    expect(black).not.toBeChecked();
    const note = "Adjust position applies to every colour of this template.";
    expect(card.getByText(note)).toBeVisible();
    expect(card.queryByRole("button", { name: /remaining colours/ })).toBeNull();
    expect(card.queryByRole("switch")).toBeNull();
    fireEvent.click(must(ivory));
    expect(onUpdate).not.toHaveBeenCalled();
    fireEvent.click(must(black));
    expect(onUpdate).toHaveBeenLastCalledWith(edits.recolour(detail, 2, "black"));
    const media = [BLACK, SPIN, { ...IVORY, colour: "black" }, SIZES];
    expect(onUpdate).toHaveBeenLastCalledWith(expect.objectContaining({ media }));
  });

  it("draws each colour as a swatch of its cloth, the image's ringed and named", async () => {
    const garment = {
      name: "comfort-colors-1717",
      sizes: ["S"],
      colors: { black: "dark", ivory: "light" },
      color_hex: {},
      preview_template: "flat-lay-01",
    } as const;
    fakeListings().listGarmentProfiles.mockResolvedValue([{ ...garment, sizes: ["S"] }]);
    fakeCalibrator().getTemplateSwatch.mockImplementation((_template, colour) =>
      Promise.resolve(colour === "black" ? "#111111" : "#eeeedd"),
    );
    mount({ garment_profile: garment.name });
    const card = await openIvory();
    const radio = (name: string) => card.getByRole("radio", { name });
    const shade = (name: string) =>
      must(radio(name).querySelector<HTMLElement>(".color-row__swatch")).style.background;
    await vi.waitFor(() => expect(shade("black")).toBe("rgb(17, 17, 17)"));
    expect(shade("ivory")).toBe("rgb(238, 238, 221)");
    expect(radio("ivory")).toHaveClass(/inset_0_0_0_2px/);
    expect(radio("black")).not.toHaveClass(/inset_0_0_0_2px/);
    // The circles carry no words, so the picked colour is named beside the label.
    expect(card.getByText("ivory")).toBeVisible();
  });

  it("marks a colour the template already has its own image in, which can't be picked", async () => {
    const { onUpdate } = mount({ media: [...MEDIA, { template: "fence-01", colour: "black" }] });
    const card = await openIvory();
    const taken = card.getByRole("radio", { name: "black, already in the gallery" });
    expect(taken).toBeDisabled();
    fireEvent.click(taken);
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it("locks a swatch photo's colour, with no swatch switch", async () => {
    const { onUpdate } = mount(swatchOn("fence-01"));
    const card = await openIvory();
    expect(card.getByText("A colour swatch stays ivory")).toBeVisible();
    expect(card.queryByRole("radio", { name: "black" })).toBeNull();
    expect(card.queryByRole("switch")).toBeNull();
    const ivory = card.getByRole("radio", { name: "ivory" });
    expect(ivory).toBeDisabled();
    fireEvent.click(ivory);
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it("has no template card for a plain file", async () => {
    mount();
    const opened = await openPage("Sizes");
    expect(opened.queryByRole("region", { name: "Mockup template" })).toBeNull();
  });
});

/** The tab under the listing's route, as the listing page mounts it. */
function Routed({ initial }: { initial: ListingDetail }) {
  const [detail, setDetail] = useState(initial);
  const update = (patch: Record<string, unknown>) =>
    setDetail((now) => ({ ...now, ...patch }) as ListingDetail);
  const editor = useImageEditorRoute({
    detail,
    update,
    flush: vi.fn(),
    samples: null,
    autosave: { save: vi.fn(), refresh: vi.fn() } as unknown as UseAutosave,
    showImages: () => undefined,
  });
  return (
    <WithPhoneAddress media={detail.media}>
      <ImagesTab detail={detail} onUpdate={update} {...editor.edit} />
    </WithPhoneAddress>
  );
}

const LISTING = "/listings/take-a-hike";
/** The routed tab opened at `path`; resolves once the address is `path` under the listing. */
function openAt(path = LISTING) {
  const initial = listingDetail({
    name: "take-a-hike",
    colors: ["black", "ivory"],
    design_content_hash: "d1",
    media: MEDIA,
  });
  const { router } = renderAt(path, { "/listings/:name/*": <Routed initial={initial} /> });
  return (under: string) =>
    vi.waitFor(() => expect(router.state.location.pathname).toBe(LISTING + under));
}

describe("the image page's address", () => {
  it("is the image's entry id, kept when its colour changes, and Images goes back", async () => {
    const isAt = openAt();
    const card = await openIvory();
    await isAt("/images/fence-01-ivory");
    fireEvent.click(card.getByRole("radio", { name: "black" }));
    expect(await within(page()).findByRole("heading", { name: "Fence 01 · Black" })).toBeVisible();
    expect(page()).toHaveAccessibleName("Image 3 of 4");
    await isAt("/images/fence-01-ivory");
    backToImages();
    await isAt("");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("is the gallery position for an image with no id, and steps in place", async () => {
    onPhone({ reducedMotion: true });
    const isAt = openAt();
    const video = (await openPage("Spin")).getByLabelText("Spin", { selector: "video" });
    await isAt("/images/@2");
    act(() => drag(must(video.parentElement), [300, 200], [60, 200]));
    await isAt("/images/fence-01-ivory");
    expect(page()).toHaveAccessibleName("Image 3 of 4");
  });

  it("opens from a link, and goes back to the listing's images section", async () => {
    const isAt = openAt(`${LISTING}/images/@4`);
    expect(await screen.findByRole("dialog", { name: "Image 4 of 4" })).toBeInTheDocument();
    backToImages();
    await isAt("/images");
  });
});

describe("adding an image from a mockup template on a phone", () => {
  const addScreen = () => within(screen.getByRole("dialog", { name: "Add image" }));

  async function pickTemplate(name: string) {
    await pressSoon("Add image");
    fireEvent.click(await screen.findByText(name));
  }

  it("previews the first colour the gallery lacks on a screen of its own, and goes back", async () => {
    const isAt = openAt();
    await pickTemplate("fence-01");
    await isAt("/images/+fence-01");
    const add = addScreen();
    expect(add.getByRole("heading", { name: "Fence 01 · Black" })).toBeInTheDocument();
    expect(add.getByRole("radio", { name: "black" })).toBeChecked();
    expect(add.getByRole("radio", { name: "ivory, already in the gallery" })).toBeDisabled();
    expect(add.getByRole("img")).toHaveAttribute("src", expect.stringContaining("colour=black"));
    expect(screen.queryByRole("dialog", { name: "Add media" })).toBeNull();
    press("Back to Images", add);
    await closed();
    expect(rows()).toHaveLength(4);
  });

  it("adds the one image and opens its page, whose Back goes to the list", async () => {
    const isAt = openAt();
    await pickTemplate("flat-lay-01");
    fireEvent.click(await addScreen().findByRole("radio", { name: "ivory" }));
    press("Add to gallery", addScreen());
    expect(await screen.findByRole("dialog", { name: "Image 5 of 5" })).toBeInTheDocument();
    await isAt("/images/@5");
    expect(within(page()).getByRole("heading", { name: "Flat Lay 01 · Ivory" })).toBeVisible();
    backToImages();
    await closed();
    expect(rows()).toHaveLength(5);
  });
});

describe("colour swatches on a phone", () => {
  const PICKER = "Choose a swatch template";
  const ENABLE = /Enable colour swatches/;
  const pick = async (name: string) => {
    const picker = within(screen.getByRole("dialog", { name: PICKER }));
    fireEvent.click(await picker.findByText(name));
    return picker;
  };

  beforeEach(() => {
    fakeCalibrator().listTemplates.mockResolvedValue([
      template("flat-lay-01"),
      template("fence-01"),
      { ...template("group-01"), kind: "multiple" },
    ]);
  });

  it("offers to enable them while they're off, from the colour templates only", async () => {
    const { onUpdate, detail } = mount();
    const offer = "A photo beside each colour a buyer picks";
    expect(screen.getByRole("button", { name: ENABLE })).toHaveTextContent(offer);
    press(ENABLE);
    const picker = within(screen.getByRole("dialog", { name: PICKER }));
    expect(await picker.findByText("flat-lay-01")).toBeInTheDocument();
    expect(picker.queryByText("group-01")).toBeNull();
    await pick("flat-lay-01");
    const chosen = edits.chooseSwatchTemplate({ ...detail, newSample: null }, "flat-lay-01");
    expect(onUpdate).toHaveBeenLastCalledWith(chosen);
    await closed(PICKER);
  });

  it("disables a template whose photos don't fit under Etsy's limit, saying why", async () => {
    const media: MediaEntry[] = [BLACK, ...Array.from({ length: 18 }, (_, i) => `./${i}.png`)];
    const { onUpdate } = mount({ media });
    press(ENABLE);
    expect(await screen.findByText("needs 2 places, 1 left")).toBeInTheDocument();
    const picker = await pick("fence-01");
    expect(onUpdate).not.toHaveBeenCalled();
    expect(picker.getByText("fence-01")).toBeInTheDocument();
  });

  it("can't be enabled before the listing sells a colour", () => {
    mount({ colors: [] });
    const enable = screen.getByRole("button", { name: ENABLE });
    expect(enable).toBeDisabled();
    expect(enable).toHaveTextContent("Pick colours on Variants first");
  });

  it("names the template, counts its photos, and changes or turns it off from ⋯", async () => {
    const { onUpdate, detail } = mount(swatchOn("fence-01"));
    expect(screen.getByText("Colour swatches · Fence 01")).toBeInTheDocument();
    expect(screen.getByText("1 photo · black has none")).toBeInTheDocument();
    press("Colour swatch actions");
    await pressSoon("Change template");
    expect(await screen.findByText("In use")).toBeInTheDocument();
    await pick("flat-lay-01");
    const chosen = edits.chooseSwatchTemplate({ ...detail, newSample: null }, "flat-lay-01");
    expect(onUpdate).toHaveBeenLastCalledWith(chosen);
    await closed(PICKER);
    press("Colour swatch actions");
    await pressSoon("Turn off colour swatches");
    // Every photo stays.
    expect(onUpdate).toHaveBeenLastCalledWith({ etsy: { variation_images: null } });
  });

  it("goes back to the list with a ◆ row for each new photo", async () => {
    openAt();
    await pressSoon(ENABLE);
    await pick("fence-01");
    await closed(PICKER);
    const swatches = rows().map((r) => within(r).queryByText("Swatch") !== null);
    expect(swatches).toEqual([false, false, true, false, true]);
    expect(screen.getByText("Colour swatches · Fence 01")).toBeInTheDocument();
  });
});
