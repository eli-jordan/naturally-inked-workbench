import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MediaOwner } from "../../media";
import { must } from "../../test/helpers";
import type { ListingDetail, MediaFileSummary, TemplateSummary } from "../../types";
import { MediaLocator } from "./MediaLocator";

/**
 * The locator's *Files* mode: one list, grouped by the two roots a
 * file ref can name -- *This listing ·./* and *Shared · common-media/* --
 * with images and videos mixed, and a video drawn by the browser from its own
 * first frame.
 */

function own(name: string, kind: MediaFileSummary["kind"] = "image"): MediaFileSummary {
  return { name, file: `listings/take-a-hike/${name}`, ref: `./${name}`, kind };
}

function shared(name: string, kind: MediaFileSummary["kind"] = "image"): MediaFileSummary {
  return { name, file: `common-media/${name}`, ref: `common-media/${name}`, kind };
}

const BACK = own("shots/back.png");
const CLOSE_UP = own("close-up.mp4", "video");
const SIZING = shared("size-guide.png");
const GUIDE = shared("videos/size-guide.mp4", "video");

function template(name: string, ...labels: string[]): TemplateSummary {
  return {
    name,
    labels,
    kind: "single",
    colours: [],
    photos: [],
    has_config: true,
    status: "calibrated",
    status_reason: null,
    width: 480,
    height: 576,
  };
}
const CHRISTMAS = "theme:christmas";
const TREE = template("woman-by-tree", CHRISTMAS);
const FIRE = template("fireplace", CHRISTMAS, "shot:flat lay");
const BEACH = template("beach-tree", "theme:summer");
const SCOPE = "listing:take-a-hike";

interface LocatorOptions {
  media?: ListingDetail["media"];
  templates?: TemplateSummary[];
  local?: MediaFileSummary[] | null;
  shared?: MediaFileSummary[];
  owner?: MediaOwner | null;
  scope?: string | null;
}

/** The locator on its Mockup templates half. */
function locator({
  media = [],
  templates = [TREE, BEACH],
  local = [BACK, CLOSE_UP],
  shared: common = [SIZING, GUIDE],
  ...rest
}: LocatorOptions = {}) {
  const onToggleFile = vi.fn();
  const onFocus = vi.fn();
  const detail = {
    name: "take-a-hike",
    media,
    colors: ["black"],
    etsy: { variation_images: null },
  } as unknown as ListingDetail;
  const view = render(
    <MediaLocator
      detail={detail}
      templates={templates}
      local={local}
      shared={common}
      onToggleTemplate={vi.fn()}
      onToggleFile={onToggleFile}
      onAddMissingColours={vi.fn()}
      onToggleSwatchSource={vi.fn()}
      onFocus={onFocus}
      {...rest}
    />,
  );
  return { ...view, onToggleFile, onFocus };
}

const showTab = (name: "Files" | "Mockup templates") =>
  fireEvent.click(screen.getByRole("tab", { name }));

/** The Files half. */
function fileLocator(over: LocatorOptions = {}) {
  const view = locator(over);
  showTab("Files");
  return view;
}

const box = () => screen.getByRole("combobox", { name: /Search templates/ });
const typeInBox = (value: string) => fireEvent.change(box(), { target: { value } });
const searchFiles = (value: string) =>
  fireEvent.change(screen.getByPlaceholderText("Search files…"), { target: { value } });
function pickLabel(label: string) {
  fireEvent.click(box());
  fireEvent.click(screen.getByRole("option", { name: new RegExp(`^${label}`) }));
}
/** The labels whose pills are on. */
const pills = () =>
  screen
    .queryAllByRole("button", { name: /^Remove / })
    .map((pill) => pill.getAttribute("aria-label")?.replace("Remove ", ""));
const shownTemplates = () =>
  [...document.querySelectorAll(".loc-tmpl__name")].map((name) => name.textContent);
const file = (name: string) => screen.getByRole("button", { name });

afterEach(() => {
  vi.restoreAllMocks();
  sessionStorage.clear();
});

describe("MediaLocator's template search", () => {
  const all = [TREE, FIRE, BEACH];
  const count = () => screen.getByRole("status").textContent;

  it("opens on every template, each with its labels in place of its kind", () => {
    locator({ templates: [FIRE, template("plain")] });
    expect(shownTemplates()).toEqual(["fireplace", "plain"]);
    expect(count()).toBe("2 of 2 templates");
    expect(screen.getByText("theme:christmas · shot:flat lay")).toBeInTheDocument();
    expect(screen.getByText("No labels")).toBeInTheDocument();
    expect(screen.queryByText(/one fixed photo/)).not.toBeInTheDocument();
  });

  it("lists only what holds every pill, and says how many that leaves", () => {
    locator({ templates: all });
    pickLabel(CHRISTMAS);
    expect(shownTemplates()).toEqual(["woman-by-tree", "fireplace"]);
    expect(count()).toBe("2 of 3 templates");
    pickLabel("shot:flat lay");
    expect(shownTemplates()).toEqual(["fireplace"]);
    expect(count()).toBe("1 of 3 templates");
  });

  it("narrows what the pills leave by title, not by label or among every template", () => {
    locator({ templates: all });
    pickLabel(CHRISTMAS);
    typeInBox(" TREE ");
    expect(shownTemplates()).toEqual(["woman-by-tree"]);
    typeInBox("christmas");
    expect(shownTemplates()).toEqual([]);
    expect(screen.getByText("No template matches.")).toBeInTheDocument();
  });

  it("counts only the calibrated templates it lists", () => {
    const draft = template("uncalibrated", CHRISTMAS, "theme:easter");
    locator({ templates: [...all, { ...draft, status: "needs-calibration" }] });
    expect(count()).toBe("3 of 3 templates");
    fireEvent.click(box());
    expect(screen.getByRole("option", { name: /^theme:christmas/ })).toHaveTextContent(/2$/);
    expect(screen.queryByRole("option", { name: /theme:easter/ })).not.toBeInTheDocument();
  });

  it("reads right with one template", () => {
    locator({ templates: [TREE] });
    expect(count()).toBe("1 of 1 template");
  });
});

describe("MediaLocator's label pills in view memory", () => {
  /** Picks the Christmas pill on this listing, then leaves the tab. */
  function pickChristmasThenLeave() {
    const first = locator({ scope: SCOPE });
    pickLabel(CHRISTMAS);
    first.unmount();
  }

  it("keeps the pills through a remount, as a move to Pricing and back causes", () => {
    pickChristmasThenLeave();
    const second = locator({ scope: SCOPE });
    expect(pills()).toEqual([CHRISTMAS]);
    expect(shownTemplates()).toEqual(["woman-by-tree"]);
    fireEvent.click(screen.getByRole("button", { name: `Remove ${CHRISTMAS}` }));
    second.unmount();
    locator({ scope: SCOPE });
    expect(shownTemplates()).toEqual(["woman-by-tree", "beach-tree"]);
  });

  it.each(["listing:santa-cookie-crew", "listing-template:take-a-hike"])(
    "keeps a listing's pills apart from %s's",
    (other) => {
      pickChristmasThenLeave();
      const second = locator({ scope: other });
      expect(pills()).toEqual([]);
      pickLabel("theme:summer");
      second.unmount();
      locator({ scope: SCOPE });
      expect(pills()).toEqual([CHRISTMAS]);
    },
  );

  it.each([
    ["a string", '"theme:christmas"'],
    ["a list holding something else", '["theme:christmas", 3]'],
    ["an object", '{"on": ["theme:christmas"]}'],
    ["null", "null"],
    ["text that is not JSON", "theme:christmas"],
  ])("ignores %s left by an older build", (_name, stored) => {
    sessionStorage.setItem(`editor-view:${SCOPE}:locator-labels`, stored);
    locator({ scope: SCOPE });
    expect(pills()).toEqual([]);
    expect(shownTemplates()).toEqual(["woman-by-tree", "beach-tree"]);
  });

  it("keeps a pill no template holds any more, so the seller can see why the list is empty", () => {
    pickChristmasThenLeave();
    locator({ templates: [BEACH], scope: SCOPE });
    expect(pills()).toEqual([CHRISTMAS]);
    expect(screen.getByRole("status")).toHaveTextContent("0 of 1 template");
    expect(screen.getByText("No template matches.")).toBeInTheDocument();
  });
});

describe("MediaLocator's switch to Files", () => {
  it("keeps the pills for the templates and clears each half's text", () => {
    locator();
    pickLabel(CHRISTMAS);
    typeInBox("tree");
    showTab("Files");
    // Files has its plain search, with no pills, labels or result line.
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(pills()).toEqual([]);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(file("shots/back.png")).toBeInTheDocument();
    searchFiles("back");
    showTab("Mockup templates");
    expect(pills()).toEqual([CHRISTMAS]);
    expect(box()).toHaveValue("");
    expect(shownTemplates()).toEqual(["woman-by-tree"]);
  });

  it("comes back to Files with the pills still waiting after a remount", () => {
    const first = locator({ scope: SCOPE });
    pickLabel(CHRISTMAS);
    showTab("Files");
    first.unmount();
    locator({ scope: SCOPE });
    expect(screen.getByPlaceholderText("Search files…")).toBeInTheDocument();
    showTab("Mockup templates");
    expect(shownTemplates()).toEqual(["woman-by-tree"]);
  });
});

describe("MediaLocator's file list", () => {
  /** Each group with the names of the files in it. */
  const groups = () =>
    screen.queryAllByRole("group").map((g) => [
      g.getAttribute("aria-label"),
      ...within(g)
        .getAllByRole("button")
        .map((row) => row.getAttribute("aria-label") ?? row.textContent),
    ]);
  const SHARED = ["Shared", "size-guide.png", "videos/size-guide.mp4"];

  it("groups the listing's own files before the shared ones, and searches both by name", () => {
    fileLocator();
    expect(groups()).toEqual([["This listing", "shots/back.png", "close-up.mp4"], SHARED]);
    searchFiles("size");
    expect(groups()).toEqual([SHARED]);
    searchFiles("zzz");
    expect(screen.getByText("No file matches that search.")).toBeInTheDocument();
  });

  it("omits an empty group, and This listing for a draft, which has no directory yet", () => {
    const draft = fileLocator({ local: null });
    expect(groups()).toEqual([SHARED]);
    draft.unmount();
    fileLocator({ local: [], shared: [] });
    expect(document.querySelectorAll(".loc-group")).toHaveLength(0);
  });

  it("calls a listing template's own files This template, drawn from its directory", () => {
    const name = "assets/shots/back.png";
    const asset = { ...BACK, ref: `./${name}`, name };
    fileLocator({ local: [asset], owner: { kind: "listing-template", name: "tee" } });
    expect(groups()).toEqual([["This template", name], SHARED]);
    const src = "/api/files/listing-templates/tee/assets%2Fshots%2Fback.png?thumbnail=1";
    expect(file(name).querySelector("img")).toHaveAttribute("src", src);
  });

  it("adds a file as the ref it is stored under, marking what is already in the listing", () => {
    const { onToggleFile, onFocus } = fileLocator({ media: ["common-media/size-guide.png"] });
    fireEvent.click(file("close-up.mp4"));
    fireEvent.click(file("size-guide.png"));
    expect(onToggleFile.mock.calls).toEqual([["./close-up.mp4"], ["common-media/size-guide.png"]]);
    expect(file("size-guide.png")).toHaveAttribute("aria-pressed", "true");
    expect(file("shots/back.png")).toHaveAttribute("aria-pressed", "false");
    fireEvent.mouseEnter(file("shots/back.png"));
    expect(onFocus).toHaveBeenCalledWith({ kind: "file", asset: BACK });
  });

  it.each([
    ["shots/back.png", "/api/files/listings/take-a-hike/shots%2Fback.png?thumbnail=1"],
    ["size-guide.png", "/api/files/common-media/shop/size-guide.png?thumbnail=1"],
  ])("draws %s from its thumbnail, under the directory it lives in", (name, src) => {
    fileLocator();
    expect(file(name).querySelector("img")).toHaveAttribute("src", src);
  });
});

describe("MediaLocator's video rows", () => {
  const CLIP = "close-up.mp4";
  const video = (name = CLIP) => must(file(name).querySelector("video"));

  it("draws a video's first frame with a muted, metadata-only <video>", () => {
    fileLocator();
    expect(video()).toHaveAttribute("src", `/api/files/listings/take-a-hike/${CLIP}#t=0.5`);
    expect(video()).toHaveAttribute("preload", "metadata");
    expect(video().muted).toBe(true);
    expect(file(CLIP).querySelector("img")).toBeNull();
  });

  it.each([
    [6.2, "▶ 0:06"],
    [75, "▶ 1:15"],
  ])("shows a clip of %s seconds as %s once the browser has read it", (value, length) => {
    fileLocator();
    expect(within(file(CLIP)).getByText("▶")).toBeInTheDocument();
    Object.defineProperty(video(), "duration", { value, configurable: true });
    fireEvent.loadedMetadata(video());
    expect(within(file(CLIP)).getByText(length)).toBeInTheDocument();
  });

  it("plays muted from the start on hover, and goes back to its poster frame after", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
    fileLocator();
    fireEvent.mouseEnter(file(CLIP));
    expect(play).toHaveBeenCalledTimes(1);
    expect(video().currentTime).toBe(0);
    fireEvent.mouseLeave(file(CLIP));
    expect(pause).toHaveBeenCalledTimes(1);
    expect(video().currentTime).toBe(0.5);
  });

  it("survives a browser that refuses to play", () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockRejectedValue(new Error("NotAllowedError"));
    fileLocator();
    expect(() => fireEvent.mouseEnter(file(CLIP))).not.toThrow();
  });

  it("disables and explains an unselected third clip without trapping selected clips", () => {
    const media = ["a.png", CLOSE_UP.ref, "b.png", "./second.mp4"];
    const { onToggleFile } = fileLocator({ media });
    const limit = "2-video limit reached — remove one before adding another.";
    const explanation = screen.getByText(limit);
    expect(explanation).toBeVisible();
    expect(file(CLIP)).toBeEnabled();
    fireEvent.click(file(CLIP));
    expect(onToggleFile).toHaveBeenCalledWith(CLOSE_UP.ref);
    const third = file("videos/size-guide.mp4");
    expect(third).toBeDisabled();
    expect(third).toHaveAttribute("aria-describedby", explanation.id);
    expect(third).toHaveAttribute("title", "Etsy allows at most 2 videos per listing");
    fireEvent.click(third);
    expect(onToggleFile).toHaveBeenCalledTimes(1);
  });
});
