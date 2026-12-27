import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as listingsApi from "../../api/listings";
import { fakeListings } from "../../test/listings";
import type { DesignMap } from "../../types";
import { ArtworkStrip } from "./ArtworkStrip";
import type { SlotTarget } from "./artwork";
import { deferred, must } from "../../test/helpers";

const HIKE = "designs/take-a-hike.png";
const DARK_INK = "designs/take-a-hike-dark-ink.png";
const LIGHT_INK = "designs/take-a-hike-light-ink.png";
const PAIR: DesignMap = { "on-light": DARK_INK, "on-dark": LIGHT_INK };
/** A pair whose light slot is still empty. */
const NO_LIGHT: DesignMap = { "on-light": null, "on-dark": LIGHT_INK };

const DESIGNS = [
  { name: "take-a-hike", file: HIKE },
  { name: "take-a-hike-dark-ink", file: DARK_INK },
  { name: "take-a-hike-light-ink", file: LIGHT_INK },
  { name: "camp-coffee", file: "designs/camp-coffee.png" },
  { name: "trail-mix", file: "designs/trail-mix.png" },
];

const PROFILE = {
  name: "bella-canvas-3001",
  sizes: ["S"],
  color_hex: {},
  colors: {
    black: "dark",
    ivory: "light",
    moss: "dark",
    natural: "light",
    navy: "dark",
  } as Record<string, "light" | "dark">,
};

beforeEach(() => {
  fakeListings().listListingDesigns.mockResolvedValue(DESIGNS);
  fakeListings().listGarmentProfiles.mockResolvedValue([PROFILE]);
});

afterEach(() => vi.restoreAllMocks());

const ALL = ["black", "ivory", "moss", "natural", "navy"];

interface StripOptions {
  colours?: string[];
  open?: SlotTarget | null;
}

/** The strip with its open panel held the way `ListingEditorShell` holds it, once its garment
 * profile has loaded. */
async function renderStrip(first: DesignMap, { colours = ALL, open = null }: StripOptions = {}) {
  const onChange = vi.fn();
  const onPreview = vi.fn();
  function Harness({ design }: { design: DesignMap }) {
    const [target, setTarget] = useState(open);
    return (
      <ArtworkStrip
        design={design}
        colours={colours}
        garmentProfile="bella-canvas-3001"
        open={target}
        onOpen={setTarget}
        onChange={onChange}
        onPreview={onPreview}
      />
    );
  }
  const { rerender } = render(<Harness design={first} />);
  await screen.findAllByText(/^(Prints on|Not used)/);
  return {
    onChange,
    onPreview,
    show: (design: DesignMap) => rerender(<Harness design={design} />),
    changed: (next: DesignMap) => waitFor(() => expect(onChange).toHaveBeenCalledWith(next)),
  };
}

const card = (title: string) => must(screen.getByText(title).closest<HTMLElement>(".design-row"));
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const press = (name: string | RegExp) => fireEvent.click(button(name));
const noDialog = () => expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

const SPLIT = "Use different designs on light & dark shirts";
const JOIN = "Use one design for all shirts";
const WHICH = "Which design should every shirt print?";
const MOSS = "designs/moss.png";

describe("ArtworkStrip reading one design", () => {
  it("shows one selector for all shirts, and no separate dark-shirt selector", async () => {
    await renderStrip({ default: HIKE });
    expect(card("For all shirts")).toHaveTextContent("take-a-hike");
    const colours = within(card("For all shirts")).getByText("Prints on every colour you sell");
    expect(colours).toBeInTheDocument();
    expect(screen.queryByText(/For (dark|light) shirts/)).not.toBeInTheDocument();
    expect(button(SPLIT)).toBeInTheDocument();
  });

  it("names the colours that print their own design, each previewed from its name", async () => {
    const { onPreview } = await renderStrip({ default: HIKE, moss: MOSS, navy: "designs/n.png" });
    expect(screen.getByText("Prints on every colour without its own design")).toBeInTheDocument();
    const line = screen.getByText(/Also printing their own design:/);
    expect(line).toHaveTextContent("Also printing their own design: Moss, Navy");
    press("Moss");
    expect(onPreview).toHaveBeenCalledWith("moss");
  });

  it("offers a choice when there is no design yet", async () => {
    await renderStrip({});
    expect(card("For all shirts")).toHaveTextContent("No design selected");
    expect(card("For all shirts")).toHaveTextContent("Prints on every colour you sell");
    expect(button(/Choose design for all shirts/)).toBeInTheDocument();
  });
});

describe("ArtworkStrip reading light and dark designs", () => {
  it("names each slot's file and the colours it prints on", async () => {
    await renderStrip(PAIR);
    expect(card("For light shirts")).toHaveTextContent("take-a-hike-dark-ink");
    expect(card("For light shirts")).toHaveTextContent("Prints on Ivory and Natural");
    expect(card("For dark shirts")).toHaveTextContent("take-a-hike-light-ink");
    expect(card("For dark shirts")).toHaveTextContent("Prints on Black, Moss and Navy");
    expect(button(JOIN)).toBeInTheDocument();
  });

  it("marks an empty slot a colour needs as missing, and opens the panel asked for", async () => {
    await renderStrip(NO_LIGHT, { open: { kind: "slot", tone: "light" } });
    const light = card("For light shirts");
    expect(light).toHaveClass("design-row--missing", "design-row--open");
    expect(light).toHaveTextContent("Choose the design for light shirts");
    const choose = { name: /Choose design for light shirts/ };
    expect(within(light).getByRole("button", choose)).toBeInTheDocument();
    expect(screen.getByText("Recent designs for light shirts")).toBeInTheDocument();
  });

  it("says a slot no colour needs is not used", async () => {
    await renderStrip(NO_LIGHT, { colours: ["black", "navy"] });
    const light = card("For light shirts");
    expect(light).toHaveTextContent("Not used — no colour you sell needs it");
    expect(light).not.toHaveClass("design-row--missing");
  });
});

describe("ArtworkStrip's §3 transitions", () => {
  it.each<[string, DesignMap, string, DesignMap]>([
    [
      "splitting puts the current file in both slots",
      { default: HIKE, moss: MOSS },
      SPLIT,
      { "on-light": HIKE, "on-dark": HIKE, moss: MOSS },
    ],
    [
      "splitting an empty draft records the mode with two nulls",
      {},
      SPLIT,
      { "on-light": null, "on-dark": null },
    ],
    [
      "going back to one design keeps the one distinct file without asking",
      NO_LIGHT,
      JOIN,
      { default: LIGHT_INK },
    ],
  ])("%s", async (_, design, name, next) => {
    const { onChange } = await renderStrip(design);
    press(name);
    expect(onChange).toHaveBeenCalledWith(next);
    noDialog();
  });

  it("changes the design for all shirts from the Recent designs panel", async () => {
    const { onChange } = await renderStrip({ default: HIKE });
    press(/Change design for all shirts/);
    const title = screen.getByText("Recent designs for all shirts");
    const recent = within(must(title.closest<HTMLElement>(".add-panel")));
    expect(await recent.findAllByRole("button", { name: /designs\// })).toHaveLength(4);
    const current = recent.getByRole("button", {
      name: /take-a-hike\b.*designs\/take-a-hike\.png/,
    });
    expect(current).toHaveClass("template-card--active");
    press(/camp-coffee/);
    expect(onChange).toHaveBeenCalledWith({ default: "designs/camp-coffee.png" });
    expect(title).not.toBeInTheDocument();
  });

  it("a dark-shirt pick asked for elsewhere splits, light keeping the old file", async () => {
    const { onChange } = await renderStrip(
      { default: HIKE },
      { open: { kind: "slot", tone: "dark" } },
    );
    expect(screen.getByText("Recent designs for dark shirts")).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: /take-a-hike-light-ink/ }));
    expect(onChange).toHaveBeenCalledWith({ "on-light": HIKE, "on-dark": LIGHT_INK });
  });

  it("picks for one slot of a light and dark pair", async () => {
    const { onChange } = await renderStrip(NO_LIGHT);
    press(/Choose design for light shirts/);
    fireEvent.click(await screen.findByRole("button", { name: /take-a-hike-dark-ink/ }));
    expect(onChange).toHaveBeenCalledWith(PAIR);
  });

  it("going back to one design with two files asks which to keep, and Cancel changes nothing", async () => {
    const { onChange } = await renderStrip({ ...PAIR, moss: MOSS });
    press(JOIN);
    expect(screen.getByRole("dialog", { name: WHICH })).toHaveTextContent(
      "Moss keeps its own design.",
    );
    press("Cancel");
    noDialog();
    expect(onChange).not.toHaveBeenCalled();
    press(JOIN);
    fireEvent.click(screen.getByRole("radio", { name: /take-a-hike-light-ink/ }));
    press("Use one design");
    expect(onChange).toHaveBeenCalledWith({ default: LIGHT_INK, moss: MOSS });
    noDialog();
  });
});

describe("ArtworkStrip's full design list (interactions §4)", () => {
  /** The full design list, from the Recent designs panel the button named `opener` opens. */
  async function findADesign(opener: RegExp, name: string) {
    press(opener);
    press("Find a design…");
    const element = screen.getByRole("dialog", { name });
    const list = within(element);
    await list.findByRole("button", { name: /trail-mix/ });
    const search = (value: string) =>
      fireEvent.change(list.getByPlaceholderText("Search your designs…"), { target: { value } });
    return { ...list, element, search };
  }

  it("is titled for the slot, hints who prints it and marks the current file", async () => {
    const { onChange } = await renderStrip(PAIR);
    const list = await findADesign(/Change design for light shirts/, "Design for light shirts");
    expect(list.element).toHaveTextContent("Prints on Ivory and Natural.");
    const current = list.getByRole("button", { name: /take-a-hike-dark-ink/ });
    expect(current).toHaveTextContent("Current");
    list.search("TRAIL");
    expect(list.queryByRole("button", { name: /camp-coffee/ })).not.toBeInTheDocument();
    fireEvent.click(list.getByRole("button", { name: /trail-mix/ }));
    expect(onChange).toHaveBeenCalledWith({ ...PAIR, "on-light": "designs/trail-mix.png" });
    noDialog();
  });

  it("says so when no colour uses the slot, and when nothing matches", async () => {
    await renderStrip(NO_LIGHT, { colours: ["black"] });
    const list = await findADesign(/Choose design for light shirts/, "Design for light shirts");
    expect(list.element).toHaveTextContent("No colour you sell uses it right now.");
    list.search("zzz");
    expect(list.getByText("No designs match your search")).toBeInTheDocument();
    press("Close");
    noDialog();
  });

  it("is the design for all shirts on one design", async () => {
    await renderStrip({ default: HIKE });
    const list = await findADesign(/Change design for all shirts/, "Design for all shirts");
    const hint = "Every colour prints it, apart from any with their own design.";
    expect(list.element).toHaveTextContent(hint);
  });
});

describe("ArtworkStrip taking a dropped file", () => {
  const dataTransfer = { files: [] as File[], types: ["Files"] };
  const targets = () => document.querySelectorAll(".design-row--target");
  const png = (name: string) =>
    new File([new Uint8Array([137, 80, 78, 71])], name, { type: "image/png" });
  /** The upload answering with the design file `name` became. */
  const uploads = (name: string) =>
    vi
      .spyOn(listingsApi, "uploadListingDesign")
      .mockResolvedValue({ name, file: `designs/${name}.png` });

  /** The file `name` dragged over the card titled `title` and dropped on it. */
  function drop(title: string, name: string) {
    const carrying = { dataTransfer: { ...dataTransfer, files: [png(name)] } };
    fireEvent.dragEnter(card(title), carrying);
    fireEvent.dragOver(card(title), carrying);
    fireEvent.drop(card(title), carrying);
  }

  it("uploads a file dropped on the one design, and picks it into the design it lands in", async () => {
    const landed = deferred<{ name: string; file: string }>();
    const upload = uploads("").mockReturnValue(landed.promise);
    const { show, changed } = await renderStrip({ default: HIKE });
    drop("For all shirts", "sunset.png");
    expect(upload).toHaveBeenCalledWith(expect.objectContaining({ name: "sunset.png" }));
    expect(document.querySelector(".design-strip__card--holding")).toBeNull();
    show({ default: HIKE, moss: MOSS });
    landed.resolve({ name: "sunset", file: "designs/sunset.png" });
    await changed({ default: "designs/sunset.png", moss: MOSS });
  });

  it("drops onto one tone of a light and dark pair without touching the other", async () => {
    uploads("night-ink");
    const { changed } = await renderStrip(PAIR);
    drop("For dark shirts", "night-ink.png");
    await changed({ ...PAIR, "on-dark": "designs/night-ink.png" });
  });

  it("uploads from the Recent designs panel for the slot it is open for", async () => {
    uploads("sunset");
    const { changed } = await renderStrip(PAIR);
    press(/Change design for light shirts/);
    const files = [png("sunset.png")];
    fireEvent.change(screen.getByLabelText("Upload a PNG…"), { target: { files } });
    await changed({ ...PAIR, "on-light": "designs/sunset.png" });
  });

  it("says why an upload was refused and leaves the design alone", async () => {
    const reason = "designs must be PNG files, and photo.jpg is a JPEG image";
    uploads("").mockRejectedValue(new Error(reason));
    const { onChange } = await renderStrip({ default: HIKE });
    drop("For all shirts", "photo.jpg");
    const said = await screen.findByRole("alert");
    expect(said).toHaveTextContent(`Couldn't upload photo.jpg: ${reason}`);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("lights only the selectors on show, while the drag passes over a child of the card", async () => {
    await renderStrip({ default: HIKE });
    const all = card("For all shirts");
    const child = must(all.querySelector("button"));
    fireEvent.dragEnter(all, { dataTransfer });
    expect(targets()).toHaveLength(1);
    fireEvent.dragEnter(child, { dataTransfer });
    fireEvent.dragLeave(child, { dataTransfer });
    expect(targets()).toHaveLength(1);
    expect(all).toHaveTextContent("Drop to upload and use on all shirts");
    expect(screen.queryByText(/use on (light|dark) shirts/)).not.toBeInTheDocument();
    fireEvent.dragLeave(all, { dataTransfer });
    expect(targets()).toHaveLength(0);
  });

  it("takes a file dropped between the targets, so the browser does not open it", async () => {
    await renderStrip({ default: HIKE });
    const foot = must(document.querySelector<HTMLElement>(".design-strip__foot"));
    expect(fireEvent.dragOver(foot, { dataTransfer })).toBe(false);
    expect(fireEvent.drop(foot, { dataTransfer })).toBe(false);
  });
});
