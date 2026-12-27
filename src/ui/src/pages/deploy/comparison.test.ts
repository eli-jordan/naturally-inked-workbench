import { describe, expect, it } from "vitest";
import { buildComparison, formatPriceRange } from "./comparison";
import type {
  ChangeDTO,
  DriftDTO,
  EtsyListingSnapshot,
  EtsyMediaSnapshot,
  EtsyVideosSnapshot,
  PlanDTO,
  ProductSnapshot,
  StagePlanDTO,
} from "../../types";
import { stagePlan } from "../../test/helpers";

/**
 * Pure: snapshots + changes -> before/after blocks, impact tags, price rows,
 * image badges (docs/features/deploy-20260917/spec.md, Frontend module table; decision 3/4).
 *
 * Every fixture below is shaped exactly like the real DTOs (`core/application/deploy/events.py`,
 * the five stages' own `snapshot()` methods) so a passing test here is a
 * passing test against the wire format, not an invented shorthand.
 */

interface StageFields {
  will_run?: boolean;
  blocked?: string;
  /** Test fixtures supply the snapshot belonging to the selected stage. */
  snapshot?: unknown;
  changes?: ChangeDTO[];
  drift?: DriftDTO[];
}

const stage = (name: StagePlanDTO["stage"], fields: StageFields = {}) =>
  stagePlan(name, fields as never) as StagePlanDTO;

/** What the drawer compares for a plan of `stage_plans`. */
const compare = (stage_plans: StagePlanDTO[], etsy_listing_id: number | null = 1698234512) => {
  const is_live = etsy_listing_id !== null;
  const plan: PlanDTO = {
    listing: "mushroom-club-tee",
    is_live,
    etsy_listing_id,
    publishable: false,
    stage_plans,
  };
  return buildComparison(plan);
};

const priced = (price: string, ...variants: [size: string, colour: string][]) =>
  variants.map(([size, colour]) => ({ size, colour, price }));
const PRODUCT: ProductSnapshot = {
  live: priced("349 NOK", ["S", "black"], ["M", "black"], ["S", "ivory"]),
  desired: priced("379 NOK", ["S", "black"], ["M", "black"], ["S", "ivory"], ["S", "moss"]),
};

const LIVE = {
  title: "Mushroom Club T-Shirt, Cottagecore Mycology Tee, Unisex Soft Cotton",
  description: "A cottagecore tee for the mushroom-obsessed.",
  tags: ["mushroom club", "cottagecore", "mushroom t shirt"],
  materials: ["cotton"],
  shop_section: "Mushrooms",
  shipping_profile: "Norway standard",
};
const DESIRED = {
  ...LIVE,
  title: "Mushroom Club Tee, Cottagecore Mushroom Shirt, Mycology Gift, Unisex",
  description: "A cottagecore tee for the mushroom-obsessed mycology lover.",
  tags: ["mushroom club", "cottagecore", "mycology gift"],
  materials: ["cotton", "polyester"],
};
const LISTING: EtsyListingSnapshot = { live: LIVE, desired: DESIRED };

const [BLACK, IVORY, MOSS] = ["lifestyle-02:black", "flat-lay-01:ivory", "lifestyle-02:moss"];
const CLOSEUP = "closeup-01:black";
/** Two sides of the gallery: each image's rank and ref. */
const media = (live: [number, string][], desired: [number, string][]): EtsyMediaSnapshot => ({
  live: live.map(([rank, ref], i) => ({ rank, ref, image_id: i, url: `https://etsy.cdn/${ref}` })),
  desired: desired.map(([rank, ref]) => ({ rank, ref, file: `.cache/renders/x/${ref}.png` })),
});

const field = (path: string, before: unknown, after: unknown) =>
  ({ kind: "field", path, before, after }) as ChangeDTO;
const list = (path: string, added: string[], removed: string[] = []): ChangeDTO => ({
  kind: "list",
  path,
  added,
  removed,
  reordered: false,
});
const price = (size: string, after = "379 NOK"): ChangeDTO => ({
  kind: "price",
  size,
  before: "349 NOK",
  after,
  color: "black",
});

const TITLE = field("title", LIVE.title, DESIRED.title);

describe("buildComparison", () => {
  it("carries both sides of every part a full plan touches, and what changed", () => {
    const comparison = compare([
      stage("render", { will_run: true }),
      stage("printify_product", {
        snapshot: PRODUCT,
        changes: [list("colors", ["moss"]), field("variants", 18, 24), price("S"), price("M")],
      }),
      stage("publish", { will_run: true }),
      stage("etsy_listing", {
        snapshot: LISTING,
        changes: [
          TITLE,
          field("description", LIVE.description, DESIRED.description),
          list("tags", ["mycology gift"], ["mushroom t shirt"]),
          list("materials", ["polyester"]),
        ],
      }),
      stage("etsy_media", {
        snapshot: media(
          [
            [1, BLACK],
            [2, IVORY],
            [3, CLOSEUP],
          ],
          [
            [1, MOSS],
            [2, BLACK],
            [3, IVORY],
          ],
        ),
        changes: [
          { kind: "media", rank: 1, before: BLACK, after: MOSS },
          { kind: "media", rank: 3, before: CLOSEUP, after: IVORY },
        ],
      }),
    ]);

    const text = (key: "title" | "description") => ({
      before: LIVE[key],
      after: DESIRED[key],
      changed: true,
    });
    const shown = (rank: number, ref: string, badge: string | null) => ({
      rank,
      ref,
      url: `https://etsy.cdn/${ref}`,
      badge,
      reRendered: false,
    });
    const row = { before: "349 NOK", after: "379 NOK", changed: true, belowCost: false };
    expect(comparison).toEqual({
      impacts: ["Images", "Title", "Description", "Prices", "Colours", "Tags", "Materials"],
      title: text("title"),
      description: text("description"),
      tags: {
        before: LIVE.tags,
        after: DESIRED.tags,
        added: ["mycology gift"],
        removed: ["mushroom t shirt"],
        changed: true,
      },
      materials: {
        before: LIVE.materials,
        after: DESIRED.materials,
        added: ["polyester"],
        removed: [],
        changed: true,
      },
      colours: {
        before: ["black", "ivory"],
        after: ["black", "ivory", "moss"],
        added: ["moss"],
        removed: [],
        changed: true,
      },
      price: {
        before: { min: "349 NOK", max: "349 NOK" },
        after: { min: "379 NOK", max: "379 NOK" },
        changed: true,
      },
      priceRows: [
        { size: "S", ...row },
        { size: "M", ...row },
      ],
      belowCost: [],
      images: {
        before: [shown(1, BLACK, null), shown(2, IVORY, null), shown(3, CLOSEUP, "removed")],
        after: [
          { rank: 1, ref: MOSS, badge: "new", reRendered: false },
          { rank: 2, ref: BLACK, badge: "moved", movedFrom: 1, reRendered: false },
          { rank: 3, ref: IVORY, badge: "moved", movedFrom: 2, reRendered: false },
        ],
        changed: true,
      },
      videos: null,
      drifted: [],
      hasEtsyListing: true,
    });
  });

  it("names no impact when nothing will run, and no listing when the plan carries no id", () => {
    const listing = stage("etsy_listing", { snapshot: { desired: DESIRED, live: null } });
    const clean = compare(
      [
        stage("render"),
        stage("printify_product", { snapshot: { desired: [], live: [] } }),
        stage("publish"),
        listing,
        stage("etsy_media", { snapshot: media([], []) }),
      ],
      null,
    );
    expect(clean).toMatchObject({ impacts: [], hasEtsyListing: false });
  });

  it("has no title or images where the stage never produced a snapshot", () => {
    const blocked = "no shop configured";
    const stages = [stage("etsy_listing", { blocked }), stage("etsy_media", { blocked })];
    expect(compare(stages)).toMatchObject({ title: null, images: null });
  });

  it("does not flag the description for a pending edit to some other field", () => {
    const { title, description } = compare([
      stage("etsy_listing", { snapshot: LISTING, changes: [TITLE] }),
    ]);
    expect([title?.changed, description?.changed]).toEqual([true, false]);
  });

  it("marks below cost from the publish snapshot, not by comparing itself", () => {
    const below = { colour: "black", price: "159 NOK", cost: "17.20 USD" };
    // XXXL's price is no change, and still below cost.
    const below_cost = [
      { size: "S", ...below },
      { size: "XXXL", ...below },
    ];
    const { belowCost, priceRows } = compare([
      stage("printify_product", {
        snapshot: PRODUCT,
        changes: [price("S", "159 NOK"), price("M")],
      }),
      stage("publish", { blocked: "S at 159 NOK is below cost", snapshot: { below_cost } }),
    ]);
    expect(belowCost).toEqual(below_cost);
    expect(priceRows.map((row) => row.belowCost)).toEqual([true, false]);
  });

  it("marks a re-rendered image replaced on both sides, even when it also moved", () => {
    const desired: [number, string][] = [
      [1, BLACK],
      [2, IVORY],
    ];
    const { images, impacts } = compare([
      stage("etsy_media", {
        // Etsy ranks its images from 0 here, so the re-rendered one also
        // reads as moved -- the replacement must not depend on rank.
        snapshot: media(
          [
            [0, BLACK],
            [2, IVORY],
          ],
          desired,
        ),
        changes: [{ kind: "media", rank: 1, before: BLACK, after: BLACK }],
      }),
    ]);
    expect(images?.after.map((t) => [t.reRendered, t.badge])).toEqual([
      [true, "moved"],
      [false, null],
    ]);
    expect(images?.before.map((t) => t.reRendered)).toEqual([true, false]);
    expect(images?.changed).toBe(true);
    expect(impacts).toEqual(["Images"]);
  });
});

describe("buildComparison: drifted fields", () => {
  const TITLE_DRIFT = { path: "title", last_applied: "Ours", live: "Theirs" };
  const MOVED = { x: 0.5, y: 0.42, scale: 0.9, angle: 0 };
  const etsy = (drift: DriftDTO, over: StageFields = {}) => [
    stage("etsy_listing", { drift: [drift], ...over }),
  ];
  const printify = (drift: DriftDTO) => stage("printify_product", { drift: [drift] });

  it.each<[string, StagePlanDTO[], object]>([
    [
      "names a setting by its labels and carries the plan's value as the after",
      etsy(
        {
          path: "shipping_profile_id",
          last_applied: 19283,
          live: 20011,
          last_applied_label: "Norway standard",
          live_label: "Printify default",
        },
        { snapshot: { live: LIVE, desired: { ...DESIRED, shipping_profile: "Norway express" } } },
      ),
      {
        key: "etsy:shipping_profile_id",
        path: "shipping_profile_id",
        label: "Shipping profile",
        source: "etsy",
        live: "Printify default",
        after: "Norway express",
        expandable: false,
      },
    ],
    [
      "re-asserts the last-applied value when the plan has no change of its own",
      etsy(TITLE_DRIFT),
      { after: "Ours", expandable: true },
    ],
    [
      "prefers the plan's own edit to the last-applied value",
      etsy(TITLE_DRIFT, { changes: [field("title", "Ours", "Edited here")] }),
      { after: "Edited here" },
    ],
    [
      "reads a yes-or-no setting in words",
      etsy({ path: "should_auto_renew", last_applied: false, live: true }),
      { label: "Auto-renew", live: "Yes", after: "No" },
    ],
    [
      "shows one edit seen in both stages once, as Etsy's",
      [printify(TITLE_DRIFT), ...etsy(TITLE_DRIFT)],
      { key: "etsy:title" },
    ],
    [
      "carries a moved design placement's values so they can be pinned",
      [
        printify({
          path: "placement.on-dark",
          last_applied: { x: 0.5, y: 0.35, scale: 0.8, angle: 0 },
          live: MOVED,
          last_applied_label: "x 0.500, y 0.350, scale 0.800",
          live_label: "x 0.500, y 0.420, scale 0.900",
        }),
      ],
      {
        label: "Design placement (on-dark) in Printify",
        live: "x 0.500, y 0.420, scale 0.900",
        placement: { designKey: "on-dark", values: MOVED },
      },
    ],
    [
      "labels Printify-only drift as Printify's",
      [printify(TITLE_DRIFT)],
      { key: "printify:title", label: "Title in Printify", source: "printify" },
    ],
  ])("%s", (_, plans, expected) => {
    expect(compare(plans).drifted).toEqual([expect.objectContaining(expected)]);
  });

  it("counts drifted Etsy copy as an impact, in reading order", () => {
    const drift = ["description", "title"].map((path) => ({ path, last_applied: "A", live: "B" }));
    const { impacts, title } = compare([stage("etsy_listing", { snapshot: LISTING, drift })]);
    expect(impacts).toEqual(["Title", "Description"]);
    expect(title?.changed).toBe(false);
  });
});

/**
 * The `etsy_videos` block. Its badges come from the stage's own
 * changes -- a slot change names the ref before and after -- never from
 * comparing the snapshot's two sides here.
 */
describe("buildComparison: videos", () => {
  const FEATURED = "common-media/size-guide.mp4";
  const SECOND = "./how-it-fits.mp4";
  const OLD = "./old.mp4";
  const live = (video_id: number, ref: string | null, state = "active") => ({
    video_id,
    state,
    ref,
    thumbnail_url: ref && `https://etsy.cdn/v${video_id}.jpg`,
  });
  const SNAPSHOT: EtsyVideosSnapshot = {
    desired: [
      { ref: FEATURED, file: FEATURED, after_images: null },
      { ref: SECOND, file: "listings/x/how-it-fits.mp4", after_images: 2 },
    ],
    live: [live(11, OLD), live(12, FEATURED)],
  };
  const videosOf = (changes: ChangeDTO[], snapshot = SNAPSHOT) =>
    compare([stage("etsy_videos", { snapshot, changes })]);

  it("lays out the desired videos by slot and the live ones by Etsy's thumbnail", () => {
    const { videos } = videosOf([]);
    expect(videos?.after).toEqual([
      { ref: FEATURED, slot: "featured", afterImages: null, badge: null },
      { ref: SECOND, slot: "second", afterImages: 2, badge: null },
    ]);
    expect(videos?.before.map((t) => [t.videoId, t.url, t.badge])).toEqual([
      [11, "https://etsy.cdn/v11.jpg", null],
      [12, "https://etsy.cdn/v12.jpg", null],
    ]);
    expect(videos?.changed).toBe(false);
  });

  type Badges = (string | null)[];
  it.each<[string, ChangeDTO[], Badges, Badges]>([
    [
      "a video new, and the one it replaces removed, from the slot change's refs",
      [field("videos.second", OLD, SECOND)],
      ["removed", null],
      [null, "new"],
    ],
    [
      "nothing for a swap, where both refs only change slot",
      [field("videos.featured", SECOND, FEATURED), field("videos.second", FEATURED, SECOND)],
      [null, null],
      [null, null],
    ],
    [
      "a file with new bytes new, and its upload on Etsy removed",
      [field("videos.featured.contents", "sha256:aaa", "sha256:bbb")],
      [null, "removed"],
      ["new", null],
    ],
    [
      "nothing for the second video moved among the images",
      [field("videos.second.after_images", 1, 2)],
      [null, null],
      [null, null],
    ],
  ])("marks %s", (_, changes, before, after) => {
    const { videos, impacts } = videosOf(changes);
    expect(videos?.before.map((t) => t.badge)).toEqual(before);
    expect(videos?.after.map((t) => t.badge)).toEqual(after);
    expect(videos?.changed).toBe(true);
    expect(impacts).toEqual(["Videos"]);
  });

  it("marks a foreign video removed when the stage runs, since the run sweeps it", () => {
    const foreign = { ...SNAPSHOT, live: [live(9, null, "inactive")] };
    const running = videosOf([field("videos.featured", null, FEATURED)], foreign);
    expect(running.videos?.before).toEqual([
      { videoId: 9, ref: null, url: null, inactive: true, badge: "removed" },
    ]);
    expect(videosOf([], foreign).videos?.before.map((t) => t.badge)).toEqual([null]);
  });

  it("is null for a listing with no video on either side", () => {
    expect(videosOf([], { desired: [], live: [] }).videos).toBeNull();
  });
});

describe("formatPriceRange", () => {
  it("shows one price alone, and a range as the low amount then the high price", () => {
    expect(formatPriceRange({ min: "349 NOK", max: "349 NOK" })).toBe("349 NOK");
    expect(formatPriceRange({ min: "349 NOK", max: "399 NOK" })).toBe("349–399 NOK");
    expect(formatPriceRange(null)).toBe("—");
  });
});
