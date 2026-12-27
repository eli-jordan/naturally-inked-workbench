import { describe, expect, it } from "vitest";
import {
  galleryPicture,
  isInMedia,
  mediaKind,
  mediaLabel,
  missingColours,
  ownedTile,
  pictureFor,
  refName,
  scenePath,
  sceneSource,
  templatePicture,
} from "./media";
import { listingDetail } from "./test/listings";
import type { MediaEntry, TemplateSummary } from "./types";

/**
 * What `media:` holds, and what it looks like.
 *
 * These answers used to be spread across whichever tab first needed them --
 * three regexes for "strip the directory and the extension", and two
 * `design ? preview: photo` branches with different fallback orders. The
 * `pictureFor` cases below are what a single owner buys: one place to state
 * which endpoint answers which question.
 */

const FLAT_LAY: TemplateSummary = {
  name: "flat-lay-01",
  kind: "colour-matrix",
  colours: ["black", "ivory"],
  photos: [
    { colour: "black", file: "mockup-templates/flat-lay-01/flat-lay-01-black.png" },
    { colour: "ivory", file: "mockup-templates/flat-lay-01/ivory.png" },
  ],
  has_config: true,
  labels: [],
  status: "calibrated",
  status_reason: null,
};

const BLACK = { template: "flat-lay-01", colour: "black" };
const RACK = { template: "rack-shot", colour: null };
const SIZING = "common-media/sizing.png";
const SAVED = { listing: "take-a-hike", version: "abc123" };
const TEE = { kind: "listing-template" as const, name: "tee" };

describe("refName", () => {
  it.each([
    ["the stem of a ref", "common-media/sizing-chart.png", "sizing-chart"],
    ["the stem of a bare filename", "sizing-chart.png", "sizing-chart"],
    ["a name with no extension", "common-media/README", "README"],
    ["a dotted name but for its last extension", "designs/take-a-hike.v2.png", "take-a-hike.v2"],
  ])("takes %s", (_, ref, name) => {
    expect(refName(ref)).toBe(name);
  });
});

describe("sceneSource", () => {
  it("renders a saved listing's scenes, keyed by its saved design, and nothing else's", () => {
    expect(sceneSource("take-a-hike", "abc123")).toEqual(SAVED);
    // An unnamed draft, and a listing with no design.
    expect(sceneSource("", "abc123")).toBeNull();
    expect(sceneSource("take-a-hike", null)).toBeNull();
    expect(sceneSource("take-a-hike", undefined)).toBeNull();
  });
});

describe("mediaLabel", () => {
  it.each<[string, MediaEntry, string]>([
    ["a colour-matrix entry by its template and colour", BLACK, "flat-lay-01 · black"],
    ["a fixed scene by its template alone", RACK, "rack-shot"],
    ["a shared asset by its filename", SIZING, "sizing"],
    ["a canvas by its number", { id: "canvas-2", canvas: "square" }, "Canvas 2"],
    ["the first canvas without one", { id: "canvas", canvas: "square" }, "Canvas"],
  ])("names %s", (_, entry, label) => {
    expect(mediaLabel(entry)).toBe(label);
  });
});

describe("isInMedia", () => {
  const media: MediaEntry[] = [SIZING, BLACK, RACK, { template: "shelf" }];
  it.each([
    ["finds a template/colour pair", "flat-lay-01", "black", true],
    ["does not match a different colour of the same template", "flat-lay-01", "ivory", false],
    ["matches a fixed scene by a null colour", "rack-shot", null, true],
    ["matches a fixed scene whose entry leaves the colour out", "shelf", null, true],
    ["never matches a shared asset", SIZING, null, false],
  ])("%s", (_, template, colour, found) => {
    expect(isInMedia(media, template, colour)).toBe(found);
  });
});

describe("missingColours", () => {
  it("is driven by what the listing sells, not by the template's photos", () => {
    const missing = missingColours([BLACK], ["black", "ivory", "moss"], "flat-lay-01");
    expect(missing).toEqual(["ivory", "moss"]);
  });
});

describe("pictureFor", () => {
  const COMMON = "/api/files/common-media/shop";
  const TEMPLATES = "/api/files/templates";
  const SCENE = "/api/listings/take-a-hike/scene-preview?template";
  it.each<[string, Parameters<typeof pictureFor>, string]>([
    [
      "renders a template with the saved listing's resolved artwork at full size",
      [BLACK, SAVED],
      `${SCENE}=flat-lay-01&colour=black&v=abc123`,
    ],
    [
      "renders a multi-colour scene the same way, with no colour of its own",
      [{ template: "colour-chart-01", colour: null }, SAVED],
      `${SCENE}=colour-chart-01&v=abc123`,
    ],
    [
      "falls back to the bare photo when there is no saved listing to resolve from",
      [BLACK, null],
      `${TEMPLATES}/flat-lay-01/black`,
    ],
    [
      // Without its colour, a reel of one set draws eight identical pictures.
      "uses the thumbnail of its colour for a tile, never a render",
      [BLACK, SAVED, "tile"],
      `${TEMPLATES}/flat-lay-01/black?thumbnail=1`,
    ],
    ["omits the colour for a fixed-scene template", [RACK, null], `${TEMPLATES}/rack-shot/`],
    [
      "encodes a name that would otherwise break the path",
      [{ template: "a/b", colour: null }, null],
      `${TEMPLATES}/a%2Fb/`,
    ],
    [
      "serves a shared asset as-is at full size -- it is already what Etsy gets",
      [SIZING, SAVED],
      `${COMMON}/sizing.png`,
    ],
    [
      /* A shared file may be a JPEG, and may sit in a subdirectory:
         the stem alone cannot say which file it is. */
      "addresses a shared asset by its full path under common-media/, extension and all",
      ["common-media/charts/care.jpg", null],
      `${COMMON}/charts%2Fcare.jpg`,
    ],
    [
      "escapes each segment of a shared asset's path, but not the slashes between",
      ["common-media/a b/c#d.png", null, "tile"],
      `${COMMON}/a%20b%2Fc%23d.png?thumbnail=1`,
    ],
    [
      "serves a video's file even for a tile -- the browser draws its poster, there is no thumbnail",
      ["common-media/videos/intro.mp4", null, "tile"],
      `${COMMON}/videos%2Fintro.mp4`,
    ],
    [
      "addresses a ./ ref under the listing it belongs to",
      ["./shots/back.png", null, "tile", "take-a-hike"],
      "/api/files/listings/take-a-hike/shots%2Fback.png?thumbnail=1",
    ],
    [
      "escapes the name of that listing",
      ["./close-up.MOV", null, "full", "take a hike"],
      "/api/files/listings/take%20a%20hike/close-up.MOV",
    ],
    [
      /* The editor's unnamed draft: a `./` ref names nothing yet. */
      "has no picture for a ./ ref when there is no listing directory to find it in",
      ["./close-up.mp4", null],
      "",
    ],
    /* UI doc §3: a listing template has no artwork, so its previews are
       rendered with a calibrator test design, and its `./` files are its own. */
    [
      "renders a listing template's entry with a calibrator test design",
      [BLACK, { testDesign: "bundled-grid" }],
      "/api/templates/flat-lay-01/design-preview?test_design=bundled-grid&colour=black",
    ],
    [
      "serves a listing template's own file at full size",
      ["./assets/shots/back.png", null, "full", TEE],
      "/api/files/listing-templates/tee/assets%2Fshots%2Fback.png",
    ],
    [
      /* The *name it* state: `./assets/…` is only a plan until the save
         copies it. */
      "draws an unsaved template's file from where its source still keeps it",
      [
        "./assets/shots/back.png",
        null,
        "tile",
        {
          kind: "listing",
          name: "take-a-hike",
          copies: { "./assets/shots/back.png": "./shots/back.png" },
        },
      ],
      "/api/files/listings/take-a-hike/shots%2Fback.png?thumbnail=1",
    ],
  ])("%s", (_, asked, url) => {
    expect(pictureFor(...asked)).toBe(url);
  });

  it("gives a template a new URL once a position save for it lands, and no other", () => {
    const saved = (position: string) =>
      sceneSource("take-a-hike", "abc123", { "flat-lay-01": position });
    expect(pictureFor(BLACK, saved("p2"))).not.toBe(pictureFor(BLACK, saved("p1")));
    expect(pictureFor(RACK, saved("p2"))).toBe(pictureFor(RACK, SAVED));
  });

  it.each(["tile", "full"] as const)("draws each saved entry at %s size", (size) => {
    const picture_versions = { first: { scene: "a" }, second: { scene: "b" } };
    const gallery = { name: "pet-tee", picture_versions };
    const source = { listing: "pet-tee", version: "saved", gallery };
    const urls = ["first", "second"].map((id) => pictureFor({ ...BLACK, id }, source, size));
    for (const url of urls) expect(url).toContain("/api/listings/pet-tee/scene-preview?");
    expect(urls[0]).toContain("entry=first");
    expect(urls[1]).toContain("entry=second");
  });
});

describe("mediaKind", () => {
  it("calls a file ref a video by its extension, in any case, and all else an image", () => {
    const kinds = ["common-media/intro.mp4", "./IMG_1234.MOV", SIZING, "./back.JPEG", BLACK];
    expect(kinds.map(mediaKind)).toEqual(["video", "video", "image", "image", "image"]);
  });
});

describe("templatePicture", () => {
  it("answers for a template the locator is offering, as pictureFor does for one taken", () => {
    const offered = templatePicture("flat-lay-01", "moss", null);
    expect(offered).toBe("/api/files/templates/flat-lay-01/moss");
    expect(templatePicture("flat-lay-01", "black", SAVED)).toBe(pictureFor(BLACK, SAVED));
  });
});

describe("scenePath", () => {
  it.each([
    [
      "reports the file the server resolved, not one derived from the convention",
      FLAT_LAY,
      "black",
      "flat-lay-01-black.png",
    ],
    ["names the file the template would need for a colour", FLAT_LAY, "moss", "moss.png"],
    ["falls back to the convention for a template not loaded", undefined, "black", "black.png"],
    ["names scene.png for a fixed-scene template", undefined, null, "scene.png"],
  ])("%s", (_, template, colour, file) => {
    const path = `mockup-templates/flat-lay-01/${file}`;
    expect(scenePath(template, "flat-lay-01", colour)).toBe(path);
  });
});

describe("galleryPicture", () => {
  const ENTRY = {
    ...BLACK,
    id: "one",
    layers: "./layers/one.yaml",
    sample: { id: "s1", proof: "p1" },
  };
  const CANVAS = { id: "canvas-2", canvas: "square" as const, layers: "./layers/canvas-2.yaml" };
  const VERSIONS = {
    one: { scene: "s1", layered: "l1" },
    two: { scene: "s2" },
    "canvas-2": { scene: "c1", layered: "l1" },
  };
  const LISTING = listingDetail({
    name: "pet-tee",
    media: [ENTRY, CANVAS],
    picture_versions: VERSIONS,
  });
  const versions = (over: Partial<Record<string, { scene: string; layered?: string }>>) => ({
    ...LISTING,
    picture_versions: { ...VERSIONS, ...over } as typeof LISTING.picture_versions,
  });
  const ADDRESS = "/api/listings/pet-tee/scene-preview?template=flat-lay-01&colour=black";
  const BARE = `${ADDRESS}&scale=editor&v=s1&entry=one`;
  const BLANK = "/api/listings/pet-tee/canvas-preview?entry=canvas-2&scale=editor";
  const UNSAVED = `${ADDRESS}&scale=editor&v=`;

  it.each<[string, Parameters<typeof galleryPicture>, string]>([
    [
      "draws the layers of an image that has them",
      [LISTING, ENTRY],
      `${ADDRESS}&scale=editor&v=l1&entry=one&layers=1`,
    ],
    [
      "draws them at full size",
      [LISTING, ENTRY, { size: "full" }],
      `${ADDRESS}&v=l1&entry=one&layers=1`,
    ],
    ["draws the bare mockup when asked", [LISTING, ENTRY, { layers: false }], BARE],
    [
      "draws the bare mockup of an image with no layers",
      [versions({ one: { scene: "s1" } }), ENTRY],
      BARE,
    ],
    [
      // The page's own edits to an entry are not in the saved picture.
      "keeps the address of an entry whose edits are unsaved",
      [versions({ one: { scene: "s1" } }), { ...ENTRY, sample: { id: "s2", proof: "p1" } }],
      BARE,
    ],
    ["draws an entry with no id", [LISTING, BLACK], UNSAVED],
    ["names no entry the server hasn't saved", [LISTING, { ...BLACK, id: "new" }], UNSAVED],
    [
      "serves a file as an editor preview by default",
      [LISTING, SIZING],
      "/api/files/common-media/shop/sizing.png?editor=1",
    ],
    [
      "serves the listing's own file likewise",
      [LISTING, "./back.png"],
      "/api/files/listings/pet-tee/back.png?editor=1",
    ],
    [
      "serves a file as-is at full size",
      [LISTING, "./back.png", { size: "full" }],
      "/api/files/listings/pet-tee/back.png",
    ],
    ["draws a canvas's layers over it", [LISTING, CANVAS], `${BLANK}&v=l1`],
    [
      "draws the blank canvas alone for the image editor",
      [LISTING, CANVAS, { layers: false }],
      `${BLANK}&v=c1&layers=0`,
    ],
  ])("%s", (_, asked, url) => {
    expect(galleryPicture(...asked)).toBe(url);
  });

  it.each([
    ["the layers changed", versions({ one: { scene: "s1", layered: "l2" } }), true, false],
    [
      "the mockup under them changed",
      versions({ one: { scene: "s3", layered: "l3" } }),
      true,
      true,
    ],
    ["another image changed", versions({ two: { scene: "s9" } }), false, false],
    ["the listing was saved", { ...LISTING, modified_at: "2027-01-01T00:00:00Z" }, false, false],
    ["its design hash changed", { ...LISTING, design_content_hash: "other" }, false, false],
  ])("has a new address only for what the picture shows: %s", (_what, saved, layered, bare) => {
    const moved = (options?: { layers: boolean }) =>
      galleryPicture(saved, ENTRY, options) !== galleryPicture(LISTING, ENTRY, options);
    expect([moved(), moved({ layers: false })]).toEqual([layered, bare]);
  });
});

describe("ownedTile", () => {
  /* A card's picture of one gallery entry, whoever's `./` files it names: a
     listing's while Save as listing template is still a draft, a listing
     template's own once it is saved. */
  it("draws a listing template's entries, its local files from its own directory", () => {
    const tiles = [BLACK, "./assets/shots/back.png", "common-media/chart.png"];
    expect(tiles.map((entry) => ownedTile(entry, TEE))).toEqual([
      "/api/files/templates/flat-lay-01/black?thumbnail=1",
      "/api/files/listing-templates/tee/assets%2Fshots%2Fback.png?thumbnail=1",
      "/api/files/common-media/shop/chart.png?thumbnail=1",
    ]);
  });
});
