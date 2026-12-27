import { fireEvent, render, screen } from "@testing-library/react";
import type { ComponentProps } from "react";
import { describe, expect, it } from "vitest";
import { ComparisonView } from "./ComparisonView";
import { buildComparison } from "./comparison";
import type { ChangeDTO, DriftDTO, StagePlanDTO } from "../../types";
import { must, stagePlan } from "../../test/helpers";

interface StageFields {
  snapshot: unknown;
  changes?: ChangeDTO[];
  drift?: DriftDTO[];
}

type ViewProps = ComponentProps<typeof ComparisonView>;

/** The view of one stage of a plan for take-a-hike, live as listing 1698234512 unless `props`
 * say otherwise. */
function show(
  name: StagePlanDTO["stage"],
  fields: StageFields,
  props: Partial<Omit<ViewProps, "comparison">> = {},
) {
  const { etsyListingId = 1698234512 } = props;
  const comparison = buildComparison({
    listing: "take-a-hike",
    is_live: etsyListingId !== null,
    etsy_listing_id: etsyListingId,
    publishable: false,
    stage_plans: [stagePlan(name, fields as never) as StagePlanDTO],
  });
  render(
    <ComparisonView
      comparison={comparison}
      listing={{ name: "take-a-hike" }}
      renderSnapshot={null}
      previewsWaiting={new Set()}
      {...props}
      etsyListingId={etsyListingId}
    />,
  );
}

const copy = (title: string, description: string, tags: string[]) => ({
  title,
  description,
  tags,
  materials: ["cotton"],
  shop_section: null,
  shipping_profile: null,
});
const LIVE = copy("Old Title", "Old description.", ["a"]);
const DESIRED = copy("New Title", "New description.", ["a", "b"]);

const PREVIEWS = "/api/listings/take-a-hike/previews";

describe("ComparisonView", () => {
  it("shows a single 'Not on Etsy yet' column when the plan has no listing id", () => {
    show("etsy_listing", { snapshot: { desired: DESIRED, live: null } }, { etsyListingId: null });
    expect(screen.getByText("Not on Etsy yet.")).toBeInTheDocument();
    expect(screen.getByText("New Title")).toBeInTheDocument();
  });

  it("shows both columns with word-level title changes when there is a listing to compare against", () => {
    const { title: before } = LIVE;
    show("etsy_listing", {
      snapshot: { live: LIVE, desired: DESIRED },
      changes: [{ kind: "field", path: "title", before, after: DESIRED.title }],
    });
    expect(screen.getByText("On Etsy now")).toBeInTheDocument();
    expect(screen.getByText("After apply")).toBeInTheDocument();
    expect(screen.getByText("Old Title")).toBeInTheDocument();
  });
});

describe("ComparisonView's drifted fields", () => {
  const drifted = (days: number) =>
    `First paragraph.\n\nGuaranteed for ${days} days.\n\nLast paragraph.`;

  it("marks each, and opens a text to show only the characters that differ, folding the rest", () => {
    show("etsy_listing", {
      snapshot: {
        live: { ...LIVE, description: drifted(30) },
        desired: { ...DESIRED, description: drifted(14) },
      },
      drift: [
        { path: "description", last_applied: drifted(14), live: drifted(30) },
        {
          path: "shipping_profile_id",
          last_applied: 19283,
          live: 20011,
          last_applied_label: "Norway standard",
          live_label: "Printify default",
        },
      ],
    });
    expect(screen.getAllByText("Changed on Etsy")).toHaveLength(2);
    // A setting with no block of its own has a row showing both named values.
    expect(screen.getAllByText("Shipping profile")).toHaveLength(2);
    expect(screen.getByText("Printify default")).toHaveClass("dv-setting");
    expect(screen.getByText("Norway standard")).toHaveClass("dv-setting");
    expect(screen.queryByText("20011")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Compare Description" }));
    const lens = screen.getByRole("region", { name: "Description compared with this plan" });
    expect(lens).toHaveTextContent("The wording was edited on Etsy.");
    const texts = (found: string) => [...lens.querySelectorAll(found)].map((e) => e.textContent);
    expect([texts(".dv-del"), texts(".dv-ins")]).toEqual([["30"], ["14"]]);
    expect(lens).not.toHaveTextContent("Last paragraph.");
    const folds = () => screen.queryAllByRole("button", { name: /1 identical paragraph/ });
    fireEvent.click(must(folds()[0]));
    expect(lens).toHaveTextContent("Last paragraph.");
    expect(folds()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /Close/ }));
    expect(screen.getByRole("button", { name: "Compare Description" })).toBeInTheDocument();
  });
});

describe("ComparisonView's images", () => {
  type Render = NonNullable<ViewProps["renderSnapshot"]>;
  type Scene = Render["scenes"][number];
  const HASH = "c".repeat(64);
  const REF = "flat-lay-black";
  const sceneOf = (over: Partial<Scene> = {}): Scene => ({
    scene: "flat-lay/black",
    template: "flat-lay",
    colour: "black",
    entries: [REF],
    state: "missing",
    preview: true,
    scene_hash: HASH,
    ...over,
  });
  const layered = (state: "stale" | "cached"): Render["layers"][number] => ({
    entry: REF,
    scene: "flat-lay/black",
    state,
    preview: state === "stale",
    layers_hash: "f".repeat(64),
  });

  /** The gallery after apply is `refs`, drawn from the plan's `scenes` and `layers`. */
  function gallery(refs: string[], snapshot: Partial<Render>, waiting: string[] = []) {
    const desired = refs.map((ref, i) => ({ rank: i + 1, ref, file: `${ref}.png` }));
    show(
      "etsy_media",
      { snapshot: { desired, live: [] } },
      {
        previewsWaiting: new Set(waiting),
        renderSnapshot: { scenes: [], layers: [], ...snapshot },
      },
    );
  }
  const srcOf = (ref: string) => screen.getByAltText(ref).getAttribute("src") ?? "";

  it("shows Etsy's image replaced beside this plan's preview of it when re-rendered in place", () => {
    const live = [{ rank: 1, ref: REF, image_id: 1, url: "https://etsy.cdn/1.jpg" }];
    const desired = [{ rank: 1, ref: REF, file: ".cache/renders/x/flat-lay/black.png" }];
    show(
      "etsy_media",
      {
        snapshot: { live, desired },
        changes: [{ kind: "media", rank: 1, before: REF, after: REF }],
      },
      { renderSnapshot: { layers: [], scenes: [sceneOf({ state: "stale" })] } },
    );
    const images = screen.getAllByAltText(REF);
    for (const image of images) expect(image.parentElement).toHaveClass("dv-thumb--replaced");
    expect(images.map((image) => image.getAttribute("src"))).toEqual([
      "https://etsy.cdn/1.jpg",
      `${PREVIEWS}/flat-lay/black?hash=${HASH}&scale=tile`,
    ]);
  });

  it("draws the listing's own file from under it, and each entry's own scene by the plan's hash", () => {
    // Two samples on one template and colour.
    const second = `${REF}-2`;
    const other = "b".repeat(64);
    gallery(["./shots/back.png", REF, second], {
      scenes: [
        sceneOf({ scene: "flat-lay/black/s1-p1" }),
        sceneOf({ scene: "flat-lay/black/s2-p1", entries: [second], scene_hash: other }),
      ],
    });
    const own = "/api/files/listings/take-a-hike/shots%2Fback.png?thumbnail=1";
    expect(document.querySelector(`img[src="${own}"]`)).not.toBeNull();
    expect(srcOf(REF)).toBe(`${PREVIEWS}/flat-lay/black?hash=${HASH}&scale=tile`);
    expect(srcOf(second)).toBe(`${PREVIEWS}/flat-lay/black?hash=${other}&scale=tile`);
  });

  it("shows the plan's layer render, not the bare scene", () => {
    gallery([REF], { scenes: [sceneOf()], layers: [layered("stale")] });
    const render = `/api/listings/take-a-hike/layer-previews/${REF}`;
    expect(srcOf(REF)).toBe(`${render}?hash=${"f".repeat(64)}&scale=tile`);
  });

  it.each([
    ["scene through its entry's own scene preview", [], null],
    ["layered image with its layers drawn", [layered("cached")], "1"],
  ])("shows an unchanged %s", (_, layers, drawn) => {
    const scene = sceneOf({ scene: "flat-lay/black/s2-p1", state: "cached", preview: false });
    gallery([REF], { scenes: [scene], layers });
    const [path, query] = srcOf(REF).split("?");
    expect(path).toBe("/api/listings/take-a-hike/scene-preview");
    const params = new URLSearchParams(query);
    expect([params.get("entry"), params.get("colour")]).toEqual([REF, "black"]);
    expect(params.get("layers")).toBe(drawn);
    if (drawn === null) expect(params.get("v")).toBe(HASH);
  });

  it.each([
    ["a scene whose preview the server is still rendering", [sceneOf({ preview: false })], [], REF],
    [
      "a layer render, even when the scene's preview is ready",
      [sceneOf()],
      [layered("stale")],
      `${REF}+layers`,
    ],
  ])("shows a spinner for %s", (_, scenes, layers, waiting) => {
    gallery([REF], { scenes, layers }, [waiting]);
    expect(screen.queryByAltText(REF)).toBeNull();
    expect(document.querySelector(".dv-thumb .spinner")).not.toBeNull();
  });
});

describe("ComparisonView's videos", () => {
  const FEATURED = "common-media/size-guide.mp4";
  const SECOND = "./how-it-fits.mp4";
  const OLD = "./old.mp4";

  const block = (side: "before" | "after") => {
    const labels = document.querySelectorAll(`.dv-cell[data-side="${side}"] .eyebrow`);
    const label = [...labels].find((e) => e.textContent === "Videos");
    return must(label?.closest<HTMLElement>(".dv-block"));
  };

  it("draws the files this run places by slot, a new one marked, beside Etsy's and what goes", () => {
    show("etsy_videos", {
      snapshot: {
        desired: [
          { ref: FEATURED, file: FEATURED, after_images: null },
          { ref: SECOND, file: "listings/take-a-hike/how-it-fits.mp4", after_images: 2 },
        ],
        live: [
          { video_id: 11, state: "active", ref: OLD, thumbnail_url: "https://etsy/11.jpg" },
          { video_id: 12, state: "inactive", ref: null, thumbnail_url: null },
        ],
      },
      changes: [{ kind: "field", path: "videos.second", before: OLD, after: SECOND }],
    });
    const after = block("after");
    const clips = (found: string) =>
      [...after.querySelectorAll(found)].map((clip) => clip.getAttribute("src"));
    const placed = "/api/files/listings/take-a-hike/how-it-fits.mp4#t=0.5";
    const guide = "/api/files/common-media/shop/size-guide.mp4#t=0.5";
    expect(clips("video")).toEqual([guide, placed]);
    expect(clips(".dv-thumb--new video")).toEqual([placed]);
    expect(after.querySelectorAll(".dv-thumb__badge--new")).toHaveLength(1);
    expect(after).toHaveTextContent("Featured · 2nd");
    expect(after).toHaveTextContent("After 2 images");

    const before = block("before");
    expect(before.querySelector("img")).toHaveAttribute("src", "https://etsy/11.jpg");
    expect(before.querySelectorAll(".dv-thumb__badge--gone")).toHaveLength(2);
    expect(before).toHaveTextContent("Not playing on Etsy");
  });
});
