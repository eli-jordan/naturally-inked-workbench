import { useState } from "react";
import { MutedClip } from "../../components/MutedClip";
import { galleryPicture, pictureFor } from "../../media";
import type { RenderSnapshot } from "../../types";
import {
  formatPriceRange,
  type Comparison as ComparisonData,
  type DriftedField,
  type FieldBlock,
  type ImageBadge,
  type ImagesBlock,
  type StringListBlock,
  type TextBlock,
  type VideosBlock,
} from "./comparison";
import { DriftTextRow, DriftValueRow } from "./DriftRows";
import { BLOCK_LABEL, DIFF } from "./ui";
import { wordDiff } from "./wordDiff";
import { Spinner } from "../../components/ui/Spinner";
import { Chip } from "../../components/ui/Chip";
import { EmptyThumb } from "../../components/ui/EmptyState";

/** A square tile its picture or clip fills; a mark (`--new`, `--gone`) outlines it. */
const THUMB =
  "dv-thumb relative flex max-w-full items-center justify-center overflow-hidden rounded-sm bg-neutral-200 [aspect-ratio:1] [&_img]:block [&_img]:h-full [&_img]:w-full [&_img]:object-cover [&_video]:block [&_video]:h-full [&_video]:w-full [&_video]:object-cover";
const NEW = "dv-thumb--new [outline:2px_solid_var(--color-accent-2)] [outline-offset:-2px]";
const GONE =
  "[outline:2px_solid_var(--color-danger)] [outline-offset:-2px] [&_img]:opacity-35 [&_img]:[filter:grayscale(1)]";
/** A re-rendered image: the after block's green edge, as a red line along the bottom. Drawn
 * over the image, which would cover an inset shadow. */
const REPLACED =
  "dv-thumb--replaced after:pointer-events-none after:absolute after:inset-x-0 after:bottom-0 after:h-[3px] after:bg-danger after:content-['']";
const CAPTION = "mt-[3px] text-2xs leading-[1.25] text-ink-soft";
const BADGE =
  "absolute inset-x-[4px] bottom-[4px] rounded-[3px] text-center text-2xs leading-[16px] font-bold";
const BADGES = {
  new: `${BADGE} dv-thumb__badge--new bg-accent-2-700 text-bg`,
  moved: `${BADGE} dv-thumb__badge--moved bg-neutral-100 text-neutral-800`,
  gone: `${BADGE} dv-thumb__badge--gone bg-danger text-bg`,
};
const GALLERY = "grid grid-cols-[repeat(5,minmax(0,1fr))] gap-[6px]";

const thumb = (...marks: (string | false)[]) => [THUMB, ...marks.filter(Boolean)].join(" ");

export interface ListingMediaContext {
  name: string;
}

/** The scene that shows the `media:` entry `ref` names; `null` for a shared-asset or
 * listing file, which has no scene. */
function sceneOf(renderSnapshot: RenderSnapshot | null, ref: string) {
  return renderSnapshot?.scenes.find((s) => s.entries.includes(ref)) ?? null;
}

/** The entry's layers when it has any: its image is them drawn over the scene. */
function layersOf(renderSnapshot: RenderSnapshot | null, ref: string) {
  return renderSnapshot?.layers.find((l) => l.entry === ref) ?? null;
}

type Side = "before" | "after";

interface TileImage {
  src: string | null;
  pending: boolean;
}

interface MediaContext {
  listing: ListingMediaContext;
  renderSnapshot: RenderSnapshot | null;
  previewsWaiting: ReadonlySet<string>;
  imageUrlForRef: ((ref: string) => string | null) | undefined;
}

/** What `ref` looks like after apply: a file, a scene, or layers drawn over a scene or over
 * the blank canvas. */
function afterTileImage(ref: string, media: MediaContext): TileImage {
  if (media.imageUrlForRef !== undefined) return { src: media.imageUrlForRef(ref), pending: false };
  const scene = sceneOf(media.renderSnapshot, ref);
  const layers = layersOf(media.renderSnapshot, ref);
  if (scene === null && layers === null) return fileTileImage(ref, media.listing);
  // previews_waiting's keys (run_overview.previews_waiting): the entry, or its layer render.
  if (media.previewsWaiting.has(layers === null ? ref : `${ref}+layers`)) {
    return { src: null, pending: true };
  }
  return { src: drawnImage(ref, media.listing.name, scene, layers), pending: false };
}

function fileTileImage(ref: string, listing: ListingMediaContext): TileImage {
  // An entry id has no slash or dot; a file ref always has one.
  const file = ref.includes("/") || ref.includes(".");
  return { src: file ? pictureFor(ref, null, "tile", listing.name || null) : null, pending: false };
}

function drawnImage(
  ref: string,
  name: string,
  scene: RenderSnapshot["scenes"][number] | null,
  layers: RenderSnapshot["layers"][number] | null,
): string | null {
  if (layers !== null && layers.state !== "cached") {
    return layerPreviewUrl(name, ref, layers.layers_hash);
  }
  if (layers === null && scene !== null && scene.state !== "cached") {
    return previewUrl(name, scene.template, scene.colour, scene.scene_hash);
  }
  const versions = { scene: scene?.scene_hash ?? "", layered: layers?.layers_hash ?? null };
  const picture = scene
    ? { id: ref, template: scene.template, colour: scene.colour }
    : { id: ref, canvas: "square" as const };
  return galleryPicture({ name, picture_versions: { [ref]: versions } }, picture, { size: "tile" });
}

function layerPreviewUrl(listing: string, entry: string, layersHash: string): string {
  return `/api/listings/${encodeURIComponent(listing)}/layer-previews/${encodeURIComponent(entry)}?hash=${encodeURIComponent(layersHash)}&scale=tile`;
}

/** Without `hash` the server re-plans the listing to find the preview. */
function previewUrl(
  listing: string,
  template: string,
  colour: string | null,
  sceneHash: string,
): string {
  const base = `/api/listings/${encodeURIComponent(listing)}/previews/${encodeURIComponent(template)}`;
  const path = colour !== null ? `${base}/${encodeURIComponent(colour)}` : base;
  return `${path}?hash=${encodeURIComponent(sceneHash)}&scale=tile`;
}

function Tile({
  tile: { badge, reRendered = false, movedFrom },
  caption,
  children,
}: {
  tile: { badge: ImageBadge; reRendered?: boolean; movedFrom?: number };
  caption?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <figure className="m-0">
      <div
        className={thumb(
          badge === "new" && NEW,
          badge === "removed" && GONE,
          reRendered && REPLACED,
        )}
        title={reRendered ? "Changed" : undefined}
      >
        {children}
        {badge === "new" && <span className={BADGES.new}>New</span>}
        {badge === "moved" && <span className={BADGES.moved}>was {movedFrom}</span>}
        {badge === "removed" && <span className={BADGES.gone}>Removed</span>}
      </div>
      {caption !== undefined && <figcaption className={CAPTION}>{caption}</figcaption>}
    </figure>
  );
}

function AfterImage({ entry, media }: { entry: string; media: MediaContext }) {
  const { src, pending } = afterTileImage(entry, media);
  return pending ? <Spinner /> : <img alt={entry} src={src ?? undefined} />;
}

function EtsyImage({ url, alt }: { url: string | null; alt: string }) {
  return url !== null ? <img alt={alt} src={url} /> : <EmptyThumb className="size-full" />;
}

function imageTiles({ before, after }: ImagesBlock, side: Side, media: MediaContext) {
  if (side === "before") {
    return before.map((tile) => (
      <Tile key={tile.rank} tile={tile}>
        <EtsyImage url={tile.url} alt={tile.ref ?? "listing image"} />
      </Tile>
    ));
  }
  return after.map((tile) => (
    <Tile key={tile.rank} tile={tile}>
      <AfterImage entry={tile.ref} media={media} />
    </Tile>
  ));
}

function videoTiles({ before, after }: VideosBlock, side: Side, listing: string) {
  if (side === "before") {
    return before.map((tile) => (
      <Tile
        key={tile.videoId}
        tile={tile}
        caption={
          <>
            {tile.ref === null ? "Not uploaded by this tool" : tile.ref.split("/").pop()}
            {tile.inactive && " · Not playing on Etsy"}
          </>
        }
      >
        <EtsyImage url={tile.url} alt={tile.ref ?? "listing video"} />
      </Tile>
    ));
  }
  return after.map((tile) => (
    <Tile
      key={tile.ref}
      tile={tile}
      caption={
        tile.slot === "featured" ? "Featured · 2nd" : `After ${tile.afterImages ?? 0} images`
      }
    >
      <MutedClip src={pictureFor(tile.ref, null, "full", listing || null)} label={tile.ref} />
    </Tile>
  ));
}

/** A field this plan changes: red under what goes, green with an edge on what comes. */
const BLOCK_TINT = {
  before: "bg-[color-mix(in_srgb,var(--color-danger)_5%,transparent)]",
  after:
    "bg-[color-mix(in_srgb,var(--color-accent-2)_13%,transparent)] [box-shadow:inset_3px_0_0_var(--color-accent-2)]",
};

function Block({
  label,
  changed,
  side,
  children,
}: {
  label: string;
  changed: boolean;
  side: Side;
  children: React.ReactNode;
}) {
  const tint = changed ? ` ${BLOCK_TINT[side]}` : "";
  return (
    <div className={`dv-block mx-[-10px] grid gap-[6px] rounded-sm px-[10px] py-[8px]${tint}`}>
      <div className={BLOCK_LABEL}>
        <span className="eyebrow">{label}</span>
        {changed && (
          <span
            className={`text-2xs font-bold tracking-[0.06em] uppercase ${side === "before" ? "text-danger-700" : "text-accent-2-700"}`}
          >
            {side === "after" ? "Changes" : "Replaced"}
          </span>
        )}
      </div>
      {children}
    </div>
  );
}

function StringList({ block, side }: { block: StringListBlock; side: Side }) {
  const marked = side === "after" ? block.added : block.removed;
  const mark = side === "after" ? "dv-chip--add" : "dv-chip--rm";
  return (
    <div className="flex flex-wrap gap-[5px]">
      {block[side].map((value) => (
        <Chip key={value} className={marked.includes(value) ? mark : ""}>
          {value}
        </Chip>
      ))}
    </div>
  );
}

function Colours({ block, side }: { block: StringListBlock; side: Side }) {
  return (
    <div className="flex flex-wrap gap-y-[8px] gap-x-[12px]">
      {block[side].map((colour) => {
        const isNew = side === "after" && block.added.includes(colour);
        return (
          <span
            key={colour}
            className={`flex items-center gap-[6px] text-sm${isNew ? " font-bold text-accent-2-800" : ""}`}
          >
            {colour}
            {isNew && " · new"}
          </span>
        );
      })}
    </div>
  );
}

function TextDiff({ field, side }: { field: TextBlock; side: Side }) {
  if (side === "before") return field.before ?? "—";
  if (!field.changed) return field.after;
  return wordDiff(field.before ?? "", field.after).map((token, index) => (
    <span key={index} className={token.type === "same" ? undefined : DIFF[token.type]}>
      {token.text}{" "}
    </span>
  ));
}

interface FieldRow {
  key: string;
  cell: (side: Side) => React.ReactNode;
  drift: DriftedField | undefined;
}

/** The row of a field the plan reads, or none; `body` fills either side. */
function fieldRow<Field extends FieldBlock<unknown>>(
  label: string,
  block: Field | null,
  body: (block: Field, side: Side) => React.ReactNode,
  drift?: DriftedField,
): FieldRow[] {
  if (block === null) return [];
  const cell = (side: Side) => (
    <Block label={label} changed={block.changed} side={side}>
      {body(block, side)}
    </Block>
  );
  return [{ key: label, cell, drift }];
}

function fieldRows(comparison: ComparisonData, media: MediaContext): FieldRow[] {
  const drift = (key: string) => comparison.drifted.find((field) => field.key === key);
  const list = (block: StringListBlock, side: Side) => <StringList block={block} side={side} />;
  const copy = (name: string) => (field: TextBlock, side: Side) => (
    <div className={`dv-${name}`}>
      <TextDiff field={field} side={side} />
    </div>
  );
  return [
    ...fieldRow("Images", comparison.images, (images, side) => (
      <div
        className={`${GALLERY} [&>:first-child]:[grid-column:span_2] [&>:first-child]:[grid-row:span_2]`}
      >
        {imageTiles(images, side, media)}
      </div>
    )),
    ...fieldRow("Videos", comparison.videos, (videos, side) => (
      <div className={GALLERY}>{videoTiles(videos, side, media.listing.name)}</div>
    )),
    ...fieldRow("Title", comparison.title, copy("title"), drift("etsy:title")),
    ...fieldRow(
      "Description",
      comparison.description,
      copy("description"),
      drift("etsy:description"),
    ),
    ...fieldRow("Price", comparison.price, (price, side) => (
      <div className="text-lg font-bold tabular-nums">{formatPriceRange(price[side])}</div>
    )),
    ...fieldRow("Colours", comparison.colours, (colours, side) => (
      <Colours block={colours} side={side} />
    )),
    ...fieldRow("Tags", comparison.tags, list),
    ...fieldRow("Materials", comparison.materials, list),
  ];
}

const hasOwnRow = (field: DriftedField) =>
  field.key === "etsy:title" || field.key === "etsy:description";

function PlainRow({ row, sides }: { row: FieldRow; sides: Side[] }) {
  return (
    <div className="dv-row">
      {sides.map((side) => (
        <div key={side} className="dv-cell" data-side={side}>
          {row.cell(side)}
        </div>
      ))}
    </div>
  );
}

function ColumnHeads({ sides, idLabel }: { sides: Side[]; idLabel: string }) {
  return (
    <div className="dv-row dv-row--head">
      {sides.map((side) => (
        <div key={side} className="dv-cell">
          <div className="dv-col__head flex flex-wrap items-baseline justify-between gap-[8px] [&_h3]:m-0 [&_h3]:text-base phone:grid phone:gap-[2px] phone:[&_.eyebrow]:[overflow-wrap:anywhere]">
            <h3>{side === "after" ? "After apply" : "On Etsy now"}</h3>
            <span className="eyebrow">{side === "after" ? "from this plan" : idLabel}</span>
          </div>
        </div>
      ))}
    </div>
  );
}

export function ComparisonView({
  comparison,
  listing,
  renderSnapshot,
  previewsWaiting,
  etsyListingId,
  imageUrlForRef,
  openDrift,
  onOpenDriftChange,
}: {
  comparison: ComparisonData;
  listing: ListingMediaContext;
  renderSnapshot: RenderSnapshot | null;
  previewsWaiting: ReadonlySet<string>;
  etsyListingId: number | null;
  /** Optional fixture resolver for canvases and component galleries. The app
   * normally derives these URLs from the listing's media refs. */
  imageUrlForRef?: (ref: string) => string | null;
  openDrift?: string | null;
  onOpenDriftChange?: (key: string | null) => void;
}) {
  const [ownOpenDrift, setOwnOpenDrift] = useState<string | null>(null);
  const open = onOpenDriftChange ? (openDrift ?? null) : ownOpenDrift;
  const setOpen = onOpenDriftChange ?? setOwnOpenDrift;

  const single = !comparison.hasEtsyListing;
  const sides: Side[] = single ? ["after"] : ["before", "after"];
  const rows = fieldRows(comparison, {
    listing,
    renderSnapshot,
    previewsWaiting,
    imageUrlForRef,
  });
  const extraDrift = single ? [] : comparison.drifted.filter((field) => !hasOwnRow(field));

  const driftRow = (field: DriftedField) =>
    field.expandable ? (
      <DriftTextRow
        key={field.key}
        field={field}
        open={open === field.key}
        onToggle={() => setOpen(open === field.key ? null : field.key)}
      />
    ) : (
      <DriftValueRow key={field.key} field={field} />
    );

  return (
    <div className={single ? "dv-compare dv-compare--single" : "dv-compare"}>
      <ColumnHeads
        sides={sides}
        idLabel={etsyListingId !== null ? `listing ${etsyListingId}` : ""}
      />
      {rows.map((row) =>
        row.drift && !single ? (
          driftRow(row.drift)
        ) : (
          <PlainRow key={row.key} row={row} sides={sides} />
        ),
      )}
      {extraDrift.map(driftRow)}
      {single && <p className="m-0 text-sm italic text-ink-soft">Not on Etsy yet.</p>}
    </div>
  );
}
