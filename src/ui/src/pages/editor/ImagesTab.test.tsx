import { fireEvent, render, screen, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import { describe, expect, it, vi } from "vitest";
import { fakeCalibrator } from "../../test/calibrator";
import { fakeListingTemplates } from "../../test/listingTemplates";
import { must } from "../../test/helpers";
import type { ListingDetail, MediaFileSummary, TemplateSummary } from "../../types";
import { ImagesTab } from "./ImagesTab";
import { listingDetail, fakeListings } from "../../test/listings";
import { refusal } from "../../test/api";

function summary(over: Partial<TemplateSummary> & { name: string }): TemplateSummary {
  return {
    kind: "colour-matrix",
    colours: ["black", "white"],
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

const FLAT_LAY = summary({ name: "flat-lay-01" });
const DETAIL_CHEST = summary({ name: "detail-chest" });
const flatLay = (colour: string) => ({ template: "flat-lay-01", colour });
const BLACK_AND_WHITE = [flatLay("black"), flatLay("white")];
const photo = (colour: string) => `mockup-templates/flat-lay-01/${colour}.png`;
const SWATCHES = { ...listingDetail().etsy, variation_images: "flat-lay-01" };

function mediaFile(directory: string, ref: string): MediaFileSummary {
  const name = must(ref.split("/").at(-1));
  const kind = name.endsWith(".mp4") ? "video" : "image";
  return { name, file: `${directory}/${name}`, ref, kind };
}
const SIZE_GUIDE = mediaFile("common-media", "common-media/size-guide.png");
const CARE = mediaFile("common-media", "common-media/care-instructions.png");
const ownFile = (ref: string) => mediaFile("listings/take-a-hike", ref);

interface TabOptions extends Partial<ComponentProps<typeof ImagesTab>> {
  templates?: TemplateSummary[];
  shared?: MediaFileSummary[];
  own?: MediaFileSummary[];
}

/** The tab over a listing in black and white, with these calibrated templates and files. */
function renderTab(over: Partial<ListingDetail> = {}, options: TabOptions = {}) {
  const { templates = [FLAT_LAY], shared = [], own = [], ...props } = options;
  fakeCalibrator().listTemplates.mockResolvedValue(templates);
  fakeListings().listCommonMedia.mockResolvedValue(shared);
  fakeListings().listListingMediaFiles.mockResolvedValue(own);
  const onUpdate = vi.fn();
  const detail = listingDetail({ design: {}, colors: ["black", "white"], ...over });
  const { unmount } = render(<ImagesTab detail={detail} onUpdate={onUpdate} {...props} />);
  return { onUpdate, unmount };
}

const button = (name: string | RegExp) => screen.getByRole("button", { name });
const findButton = (name: string) => screen.findByRole("button", { name });
const openTemplate = async () => fireEvent.click(await screen.findByText("flat-lay-01"));
const openFiles = () => fireEvent.click(screen.getByRole("tab", { name: "Files" }));

const all = (selector: string) => [...document.querySelectorAll<HTMLElement>(selector)];
const stage = () => within(must(all(".preview-stage")[0]));
const clickStage = () => fireEvent.click(must(all(".preview-stage__open")[0]));
const clickTile = (index: number) => fireEvent.click(must(all(".rtile__face")[index]));

describe("ImagesTab's templates", () => {
  it("lists the calibrated ones, and toggles a colour by its chip", async () => {
    const { onUpdate } = renderTab(
      { media: [flatLay("black")] },
      { templates: [FLAT_LAY, summary({ name: "unfinished", status: "needs-calibration" })] },
    );
    await openTemplate();
    expect(screen.queryByText("unfinished")).not.toBeInTheDocument();
    expect(screen.getByText("1 in listing")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Add all/ })).not.toBeInTheDocument();

    fireEvent.click(button("white"));
    expect(onUpdate).toHaveBeenLastCalledWith({ media: BLACK_AND_WHITE });
    fireEvent.click(button("black"));
    expect(onUpdate).toHaveBeenLastCalledWith({ media: [] });
  });

  it("adds every colour the listing sells but this template is missing, in one click", async () => {
    const { onUpdate } = renderTab(
      { colors: ["black", "white", "moss"], media: [flatLay("black")] },
      { templates: [summary({ name: "flat-lay-01", colours: ["black", "white", "moss"] })] },
    );
    await openTemplate();
    fireEvent.click(button("+ Add all 2 remaining colours"));
    expect(onUpdate).toHaveBeenCalledWith({ media: [...BLACK_AND_WHITE, flatLay("moss")] });
  });

  it("adds one of several colours with a single click, naming its fixed photo", async () => {
    const chart = summary({ name: "colour-chart-01", kind: "multiple", colours: [] });
    const sizes = summary({ name: "sizing-chart", kind: "single", colours: [] });
    const { onUpdate } = renderTab({}, { templates: [chart, sizes] });
    fireEvent.mouseEnter(await screen.findByText("sizing-chart"));
    expect(screen.getByText("mockup-templates/sizing-chart/scene.png")).toBeInTheDocument();
    const head = await screen.findByText("colour-chart-01");
    fireEvent.mouseEnter(head);
    expect(screen.getByText("mockup-templates/colour-chart-01/scene.png")).toBeInTheDocument();
    fireEvent.click(head);
    fireEvent.click(button("+ Add"));
    expect(onUpdate).toHaveBeenCalledWith({
      media: [{ template: "colour-chart-01", colour: null }],
    });
  });

  it("says to pick colours first rather than offering a colourless entry", async () => {
    renderTab({ colors: [] });
    await openTemplate();
    expect(screen.getByText("Pick colours on Variants first.")).toBeInTheDocument();
  });

  describe("as Etsy's colour swatches", () => {
    const toggle = () => screen.queryByRole("switch", { name: /Etsy colour swatches/ });

    it("can't be one the listing doesn't use, which a deploy would refuse", async () => {
      renderTab();
      await openTemplate();
      expect(toggle()).not.toBeInTheDocument();
    });

    it("can be turned on, which adds the colours it lacks", async () => {
      const { onUpdate } = renderTab({ media: [flatLay("black")] });
      await openTemplate();
      fireEvent.click(must(toggle()));
      expect(onUpdate).toHaveBeenCalledWith({
        media: BLACK_AND_WHITE,
        etsy: { variation_images: "flat-lay-01" },
      });
    });

    it("reports the colours it has no image of, and can be turned off", async () => {
      const { onUpdate } = renderTab({ media: [flatLay("black")], etsy: SWATCHES });
      await openTemplate();
      expect(screen.getByText("1 of 2 covered")).toBeInTheDocument();
      expect(screen.getByText(/white has no image here/)).toBeInTheDocument();
      fireEvent.click(must(toggle()));
      expect(onUpdate).toHaveBeenCalledWith({ etsy: { variation_images: null } });
    });
  });
});

describe("ImagesTab's preview", () => {
  it("opens on the reel's first image, then shows what is hovered, to be added", async () => {
    const { onUpdate } = renderTab({ media: [flatLay("white")] });
    expect(await screen.findByText(photo("white"))).toBeInTheDocument();
    await openTemplate();
    fireEvent.mouseEnter(button("black"));

    expect(screen.getByText(photo("black"))).toBeInTheDocument();
    expect(screen.getByAltText("flat-lay-01 · black")).toHaveAttribute(
      "src",
      "/api/files/templates/flat-lay-01/black",
    );
    fireEvent.click(button("+ Add to listing"));
    expect(onUpdate).toHaveBeenCalledWith({ media: [flatLay("white"), flatLay("black")] });
  });

  it.each([
    [
      "the pointer has been over the stage",
      () => fireEvent.pointerOver(must(all(".preview-stage")[0])),
    ],
    ["something in the list was pressed", () => fireEvent.click(screen.getByText("flat-lay-01"))],
  ])("stays on the image it was opened on until %s", async (_until, releases) => {
    const media = [flatLay("black"), { ...flatLay("white"), id: "second" }];
    renderTab({ media }, { opensOn: { image: "second", visit: "one" } });
    const head = await screen.findByText("flat-lay-01");
    fireEvent.mouseEnter(head);
    expect(screen.getByText(photo("white"))).toBeInTheDocument();
    releases();
    fireEvent.mouseEnter(head);
    expect(screen.getByText(photo("black"))).toBeInTheDocument();
  });

  it("comes back after a refresh to the template colour it showed", async () => {
    const { unmount } = renderTab();
    await openTemplate();
    fireEvent.mouseEnter(button("black"));
    unmount();
    renderTab();
    expect(await screen.findByAltText("flat-lay-01 · black")).toBeInTheDocument();
    // The template it was expanded on, too: the chip is still there to hover.
    expect(button("black")).toBeInTheDocument();
  });

  it("comes back after a refresh to a file, on the Files half of the locator", async () => {
    const { unmount } = renderTab({}, { shared: [SIZE_GUIDE] });
    openFiles();
    fireEvent.mouseEnter(await findButton("size-guide.png"));
    unmount();
    renderTab({}, { shared: [SIZE_GUIDE] });
    expect(await screen.findByAltText("size-guide")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Files" })).toHaveAttribute("aria-selected", "true");
  });

  it("is empty, its foot laid out, when the picture it showed has gone since", async () => {
    sessionStorage.setItem(
      "editor-view:listing:take-a-hike:focus",
      JSON.stringify({ kind: "file", ref: "common-media/gone.png" }),
    );
    renderTab();
    await screen.findByText("flat-lay-01");
    expect(screen.getByText("Point at something on the left")).toBeInTheDocument();
    expect(all(".preview-foot")).toHaveLength(1);
  });

  it("remembers nothing for an unnamed draft, which has no files of its own", async () => {
    const { unmount } = renderTab({ name: "" });
    await openTemplate();
    fireEvent.mouseEnter(button("black"));
    unmount();
    renderTab({ name: "" });
    await screen.findByText("flat-lay-01");
    expect(screen.getByText("Point at something on the left")).toBeInTheDocument();
    openFiles();
    expect(screen.queryByRole("group", { name: /This listing/ })).not.toBeInTheDocument();
    expect(fakeListings().listListingMediaFiles).not.toHaveBeenCalled();
  });
});

describe("ImagesTab's files", () => {
  it("shows the shared ones in place of the templates, to add, take out and preview", async () => {
    const { onUpdate } = renderTab({ media: [SIZE_GUIDE.ref] }, { shared: [SIZE_GUIDE, CARE] });
    await screen.findByText("flat-lay-01");
    expect(screen.queryByText("size-guide.png")).not.toBeInTheDocument();
    openFiles();
    fireEvent.mouseEnter(await findButton("care-instructions.png"));
    expect(screen.queryByText("flat-lay-01")).not.toBeInTheDocument();
    expect(screen.getByText("common-media/care-instructions.png")).toBeInTheDocument();
    expect(screen.getByAltText("care-instructions")).toHaveAttribute(
      "src",
      "/api/files/common-media/shop/care-instructions.png",
    );

    fireEvent.click(button("care-instructions.png"));
    expect(onUpdate).toHaveBeenLastCalledWith({ media: [SIZE_GUIDE.ref, CARE.ref] });
    fireEvent.click(button("size-guide.png"));
    expect(onUpdate).toHaveBeenLastCalledWith({ media: [] });
  });

  it("plays each of the listing's own videos afresh, under its own notes", async () => {
    const note = "Etsy strips the sound, so buyers see it silent.";
    const issue = { severity: "info" as const, tab: "images" as const };
    renderTab(
      {
        media: ["a.png", "./close-up.mp4"],
        issues: [
          { ...issue, where: "Listing Images › ./close-up.mp4", message: note },
          { ...issue, where: "Listing Images › a.png", message: "other" },
        ],
      },
      { own: ["./close-up.mp4", "./wide.mp4", "./back.png"].map(ownFile) },
    );
    openFiles();
    fireEvent.mouseEnter(await findButton("close-up.mp4"));
    expect(fakeListings().listListingMediaFiles).toHaveBeenCalledWith("take-a-hike");
    const [first] = all(".preview-stage video");
    expect(first).toHaveAttribute("src", "/api/files/listings/take-a-hike/close-up.mp4");
    expect(first).toHaveAttribute("controls");
    expect(stage().queryByRole("img")).toBeNull();
    expect(all(".preview-foot")[0]).toHaveTextContent(note);
    expect(all(".preview-foot")[0]).not.toHaveTextContent("other");

    fireEvent.mouseEnter(button("wide.mp4"));
    const [second] = all(".preview-stage video");
    expect(second).toHaveAttribute("src", "/api/files/listings/take-a-hike/wide.mp4");
    expect(second).not.toBe(first);

    fireEvent.mouseEnter(button("back.png"));
    expect(all(".preview-stage video")).toEqual([]);
    expect(stage().getByRole("img")).toHaveAttribute(
      "src",
      "/api/files/listings/take-a-hike/back.png",
    );

    clickTile(1);
    expect(all(".preview-stage video")[0]).toHaveAttribute("controls");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("says so when the listing's own can't be loaded", async () => {
    renderTab();
    fakeListings().listListingMediaFiles.mockResolvedValue(refusal(422, "boom"));
    expect(await screen.findByText("failed to load this listing's files")).toBeInTheDocument();
  });
});

describe("ImagesTab's reel", () => {
  const REEL: Partial<ListingDetail> = {
    design: { default: "designs/take-a-hike.png" },
    design_content_hash: "abc123",
    media: [...BLACK_AND_WHITE, SIZE_GUIDE.ref],
  };
  const SCENE = "/api/listings/take-a-hike/scene-preview?template=";
  const shown = () => stage().getByRole("img");

  it("numbers each tile, drawn in its own colour, and marks the thumbnail and swatches", () => {
    const { onUpdate } = renderTab({ media: REEL.media ?? [], etsy: SWATCHES });
    expect(screen.getByText("Etsy thumbnail")).toBeInTheDocument();
    expect(all(".rtile__pos").map((position) => position.textContent)).toEqual(["1", "2", "3"]);
    expect(all(".rtile__swatch")).toHaveLength(2);
    expect(all(".rtile__face img").map((tile) => tile.getAttribute("src"))).toEqual([
      "/api/files/templates/flat-lay-01/black?thumbnail=1",
      "/api/files/templates/flat-lay-01/white?thumbnail=1",
      "/api/files/common-media/shop/size-guide.png?thumbnail=1",
    ]);

    fireEvent.click(button("Remove flat-lay-01 · black"));
    expect(onUpdate).toHaveBeenCalledWith({ media: [flatLay("white"), SIZE_GUIDE.ref] });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("previews a pressed tile's render, in the same picture so it doesn't flash", async () => {
    renderTab(REEL);
    await screen.findByText("flat-lay-01");
    clickTile(0);
    const picture = shown();
    expect(picture).toHaveAttribute("src", `${SCENE}flat-lay-01&colour=black&v=abc123`);
    fireEvent.mouseEnter(must(all(".rtile__face")[1]));
    expect(picture).toHaveAttribute("src", expect.stringContaining("colour=black"));
    clickTile(1);
    expect(shown()).toBe(picture);
    expect(picture).toHaveAttribute("src", expect.stringContaining("colour=white"));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("previews a scene of several colours with the designs on it, not its bare photo", async () => {
    const chart = summary({ name: "colour-chart-01", kind: "multiple", colours: [] });
    renderTab({ ...REEL, media: [{ template: "colour-chart-01" }] }, { templates: [chart] });
    await screen.findAllByText("colour-chart-01");
    clickTile(0);
    expect(shown()).toHaveAttribute("src", `${SCENE}colour-chart-01&v=abc123`);
  });

  it("opens at full size from the stage, and steps by the arrow keys", async () => {
    renderTab(REEL, { shared: [SIZE_GUIDE] });
    await screen.findByText("flat-lay-01");
    clickTile(1);
    clickStage();
    const carousel = screen.getByRole("dialog");
    expect(carousel).toHaveAccessibleName("flat-lay-01 · white, preview 2 of 3");
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(carousel).toHaveAccessibleName("size-guide, preview 3 of 3");

    const image = () => all(".lightbox__image")[0];
    expect(image()).toHaveAttribute("src", "/api/files/common-media/shop/size-guide.png?editor=1");
    fireEvent.click(button("1:1"));
    expect(image()).toHaveAttribute("src", "/api/files/common-media/shop/size-guide.png");
  });

  it("opens nothing from a preview of something not in the listing", async () => {
    renderTab(REEL, { templates: [FLAT_LAY, DETAIL_CHEST] });
    fireEvent.mouseEnter(await screen.findByText("detail-chest"));
    clickStage();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("previews a listing template's with its preview design, beside its own files", async () => {
    const own = fakeListingTemplates().listListingTemplateMediaFiles.mockResolvedValue([]);
    renderTab(
      { ...REEL, name: "heavyweight-tee", design: {} },
      {
        artwork: { testDesign: "bundled-grid" },
        owner: { kind: "listing-template", name: "heavyweight-tee" },
      },
    );
    await screen.findByText("flat-lay-01");
    expect(shown()).toHaveAttribute(
      "src",
      "/api/templates/flat-lay-01/design-preview?test_design=bundled-grid&colour=black",
    );
    expect(own).toHaveBeenCalledWith("heavyweight-tee");
    expect(fakeListings().listListingMediaFiles).not.toHaveBeenCalled();
  });
});
