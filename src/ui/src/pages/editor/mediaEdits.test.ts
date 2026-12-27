import { describe, expect, it, vi } from "vitest";
import type { Sample } from "../../api/samples";
import { listingDetail } from "../../test/listings";
import type { ListingDetail, MediaEntry } from "../../types";
import * as edits from "./mediaEdits";
import { type MediaState, MAX_IMAGES } from "./mediaEdits";

function state(over: Partial<MediaState> = {}): MediaState {
  return { media: [], colors: ["black", "ivory"], etsy: {}, ...over };
}
const tee = (colour: string | null) => ({ template: "tee", colour });
const old = (colour: string) => ({ template: "old", colour });
const TEES = [tee("black"), tee("ivory")];
const images = (count: number) => Array.from({ length: count }, (_, i) => `${i}.png`);
const FULL = images(MAX_IMAGES);
const MANY = Array.from({ length: 30 }, (_, i) => `colour-${i}`);
const CLIP = "common-media/intro.mp4";
const LOCAL = "./close-up.MOV";

type Edit = (state: MediaState) => { media?: unknown; etsy?: unknown } | null;
const toggle =
  (colour: string | null): Edit =>
  (s) =>
    edits.toggleEntry(s, "tee", colour);
const file =
  (ref: string): Edit =>
  (s) =>
    edits.toggleFile(s, ref);
const remove =
  (at: number): Edit =>
  (s) =>
    edits.removeAt(s, at);
const move =
  (from: number, to: number): Edit =>
  (s) => {
    const patch = edits.reorder(s, from, to);
    expect(edits.canReorder(s.media, from, to)).toBe(patch !== null);
    return patch;
  };
const recolour =
  (at: number, colour: string): Edit =>
  (s) =>
    edits.recolour(s, at, colour);
const add: Edit = (s) => edits.addEntry(s, "tee", "black");
const addMissing: Edit = (s) => edits.addEveryMissingColour(s, "tee");

/* The gallery's rules are `config/listing.py`'s `_check_gallery`'s (ADR-0045): position 1 is an
 * image, any video puts one at position 2, at most two videos, and images and videos have
 * separate caps. An edit that would break one is no edit. */
describe("an edit of the gallery", () => {
  const layered = { id: "a", ...tee("black"), layers: "./layers/a.yaml" };
  const PAIR = ["a.png", CLIP, "b.png", LOCAL];
  const BESIDE = ["a.png", CLIP, LOCAL, ...images(18)];
  it.each<[string, MediaEntry[], Edit, MediaEntry[] | null]>([
    [
      "toggling adds a colour that is not there",
      [tee("ivory")],
      toggle("black"),
      [...TEES].reverse(),
    ],
    ["toggling removes only the colour that is", TEES, toggle("black"), [tee("ivory")]],
    ["toggling matches an entry with no colour", [tee(null)], toggle(null), []],
    ["toggling declines a twenty-first image", FULL, toggle("black"), null],
    [
      "toggling still removes at the ceiling",
      [...images(19), tee("black")],
      toggle("black"),
      images(19),
    ],
    ["a listing's own file is its ./ ref", [], file("./back.png"), ["./back.png"]],
    ["a shared file is its bare ref", [], file("common-media/a.png"), ["common-media/a.png"]],
    ["a file there already is removed", ["common-media/a.png"], file("common-media/a.png"), []],
    ["a file is declined at the ceiling", FULL, file("common-media/a.png"), null],
    ["every missing colour is added", [tee("black")], addMissing, TEES],
    ["none missing changes nothing", TEES, addMissing, null],
    ["adding goes at the end", ["a.png"], add, ["a.png", tee("black")]],
    ["adding never removes, unlike a toggle", TEES, add, null],
    ["adding declines at the ceiling", FULL, add, null],
    ["a tile moves later", images(3), move(0, 2), ["1.png", "2.png", "0.png"]],
    ["a tile moves earlier", images(3), move(2, 0), ["2.png", "0.png", "1.png"]],
    ["a tile dropped on itself stays", images(3), move(1, 1), null],
    ["a drag of nothing changes nothing", images(3), move(9, 0), null],
    ["removing goes by position", ["a.png", "a.png", "b.png"], remove(0), ["a.png", "b.png"]],
    ["a first video goes second", ["a.png", "b.png"], file(CLIP), ["a.png", CLIP, "b.png"]],
    ["a first video goes behind a render", [tee("black")], file(CLIP), [tee("black"), CLIP]],
    ["a second video goes last", ["a.png", CLIP, "b.png"], file(LOCAL), PAIR],
    ["a third video is refused", PAIR, file("./third.mp4"), null],
    ["a video with no image is refused", [], file(CLIP), null],
    ["a video takes no image slot", FULL, file(CLIP), ["0.png", CLIP, ...FULL.slice(1)]],
    ["videos take no mockup's slot", BESIDE, toggle("black"), [...BESIDE, tee("black")]],
    ["nor a file's", BESIDE, file("./back.png"), [...BESIDE, "./back.png"]],
    ["removing the featured video promotes the other", PAIR, file(CLIP), ["a.png", LOCAL, "b.png"]],
    ["removing it by position does too", PAIR, remove(1), ["a.png", LOCAL, "b.png"]],
    ["removing the thumbnail brings the next image", PAIR, remove(0), ["b.png", CLIP, LOCAL]],
    [
      "toggling the thumbnail off does too",
      [tee("black"), CLIP, "a.png"],
      toggle("black"),
      ["a.png", CLIP],
    ],
    ["the last image stays while there is a video", ["a.png", CLIP], file("a.png"), null],
    ["it can't be removed by position either", ["a.png", CLIP], remove(0), null],
    [
      "the second video moves among images",
      [...PAIR.slice(0, 3), "c.png", LOCAL],
      move(4, 2),
      ["a.png", CLIP, LOCAL, "b.png", "c.png"],
    ],
    ["the second video swaps with the featured", PAIR, move(3, 1), ["a.png", LOCAL, CLIP, "b.png"]],
    [
      "another image becomes the thumbnail",
      ["a.png", CLIP, "b.png"],
      move(2, 0),
      ["b.png", CLIP, "a.png"],
    ],
    [
      "the thumbnail moves behind the video",
      ["a.png", CLIP, "b.png", "c.png"],
      move(0, 2),
      ["b.png", CLIP, "a.png", "c.png"],
    ],
    [
      "images move around the video",
      ["a.png", CLIP, "b.png", "c.png"],
      move(3, 2),
      ["a.png", CLIP, "c.png", "b.png"],
    ],
    ["a video can't be the thumbnail", PAIR, move(3, 0), null],
    ["nor can the only image leave it", ["a.png", CLIP, LOCAL], move(0, 2), null],
    ["the thumbnail can't take the featured slot", ["a.png", CLIP, "b.png"], move(0, 1), null],
    ["nor can another image", ["a.png", CLIP, "b.png"], move(2, 1), null],
    ["the featured video can't pass an image", PAIR, move(1, 2), null],
    [
      "recolouring keeps the id and layers, and every other image",
      ["a.png", layered, tee("ivory")],
      recolour(1, "navy"),
      ["a.png", { ...layered, colour: "navy" }, tee("ivory")],
    ],
    ["recolouring declines a colour the template has", TEES, recolour(0, "ivory"), null],
    ["recolouring declines its own colour", TEES, recolour(0, "black"), null],
    ["recolouring declines a file", ["a.png"], recolour(0, "navy"), null],
  ])("%s", (_, media, edit, expected) => {
    expect(edit(state({ media }))).toEqual(expected && { media: expected });
  });

  it("stops at the ceiling, videos taking no image slot", () => {
    expect(edits.roomLeft(images(23))).toBe(0);
    expect(edits.roomLeft(["a.png", CLIP, LOCAL, ...images(18)])).toBe(1);
    expect(addMissing(state({ colors: MANY }))?.media).toHaveLength(MAX_IMAGES);
  });

  it("says where each row lands, so a file held twice keeps its place", () => {
    expect(edits.movedOrder(["a.png", "b.png", "a.png"], 2, 0)).toEqual([2, 0, 1]);
    expect(edits.movedOrder(["a.png", CLIP, "b.png", "a.png"], 3, 0)).toEqual([3, 1, 0, 2]);
  });
});

describe("the swatch template", () => {
  const on = (template: string) => ({ etsy: { variation_images: template } });
  const toggleSource: Edit = (s) => edits.toggleSwatchSource(s, "tee");
  const choose: Edit = (s) => edits.chooseSwatchTemplate(s, "tee");
  const layered = { ...old("black"), layers: "./layers/a.yaml" };
  const sample = { id: "s1", proof: "p1" };
  it.each<[string, Partial<MediaState>, Edit, object | null]>([
    ["toggled on fills in its colours", {}, toggleSource, { media: TEES, ...on("tee") }],
    [
      "toggled off keeps the images",
      { media: TEES, ...on("tee") },
      toggleSource,
      { etsy: { variation_images: null } },
    ],
    [
      "toggled on replaces another",
      { media: TEES, ...on("old") },
      toggleSource,
      { media: TEES, ...on("tee") },
    ],
    [
      "chosen fills in what it lacks",
      { media: [tee("black")] },
      choose,
      { media: TEES, ...on("tee") },
    ],
    [
      "chosen replaces the old one's photos",
      { media: ["a.png", old("black"), old("ivory")], ...on("old") },
      choose,
      { media: ["a.png", ...TEES], ...on("tee") },
    ],
    [
      "chosen keeps an old photo with layers",
      { media: [layered, old("ivory")], ...on("old") },
      choose,
      { media: [layered, ...TEES], ...on("tee") },
    ],
    [
      "chosen prints a custom listing's sample",
      { newSample: sample, colors: ["black"] },
      choose,
      { media: [{ ...tee("black"), sample }], ...on("tee") },
    ],
    ["chosen again changes nothing", on("tee"), choose, null],
    ["that doesn't fit is refused", { media: images(19) }, choose, null],
    [
      "turned off keeps every photo",
      { media: TEES, ...on("tee") },
      edits.turnOffSwatches,
      { etsy: { variation_images: null } },
    ],
    ["off already changes nothing", {}, edits.turnOffSwatches, null],
  ])("%s", (_, over, edit, expected) => {
    expect(edit(state(over))).toEqual(expected);
  });

  it("counts the places it needs and has, the old one's photos giving theirs up", () => {
    expect(toggleSource(state({ colors: MANY }))?.media).toHaveLength(MAX_IMAGES);
    expect(edits.swatchFit(state({ media: images(19) }), "tee")).toEqual({ needs: 2, left: 1 });
    const media = [...images(18), old("black"), old("ivory")];
    expect(edits.swatchFit(state({ media, ...on("old") }), "tee")).toEqual({ needs: 2, left: 2 });
  });
});

describe("the gallery's edits bound to a listing", () => {
  const detail = (over: Partial<ListingDetail> = {}) =>
    listingDetail({ colors: ["black"], media: [], ...over } as Partial<ListingDetail>);

  it("hands a change to update, and nothing when a rule changes nothing", () => {
    const update = vi.fn();
    const bound = edits.galleryEdits(detail({ media: ["./a.png"] }), null, update);
    bound.reorder(0, 0);
    expect(update).not.toHaveBeenCalled();
    bound.removeAt(0);
    expect(update).toHaveBeenCalledExactlyOnceWith({ media: [] });
  });

  it("gives a custom listing's new mockup its newest proof, and a stock listing's none", () => {
    const made_at = "2026-12-01T10:00:00Z";
    const proofs = [{ id: "v1", model: "gpt-image-2", made_at }];
    const samples = [{ id: "s1", label: "Frenchie", answers: {}, saved_at: made_at, proofs }];
    const update = vi.fn();
    for (const kind of ["custom", "stock"] as const)
      edits
        .galleryEdits(detail({ kind }), samples as unknown as Sample[], update)
        .addEntry("tee", "black");
    expect(update.mock.calls).toEqual([
      [{ media: [{ ...tee("black"), sample: { id: "s1", proof: "v1" } }] }],
      [{ media: [tee("black")] }],
    ]);
  });
});
