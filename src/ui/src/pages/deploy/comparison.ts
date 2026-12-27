import {
  stageChanges,
  stageWillRun,
  type BelowCostRow,
  type ChangeDTO,
  type DriftDTO,
  type PlanDTO,
  type StagePlanDTO,
} from "../../types";

/** What Etsy shows of one field now, and what it shows after apply. */
export interface FieldBlock<Before, After = Before> {
  before: Before;
  after: After;
  changed: boolean;
}

export type TextBlock = FieldBlock<string | null, string>;

export interface StringListBlock extends FieldBlock<string[]> {
  added: string[];
  removed: string[];
}

export interface PriceRange {
  min: string;
  max: string;
}

export type PriceBlock = FieldBlock<PriceRange | null>;

export type ImageBadge = "new" | "moved" | "removed" | null;

export interface AfterImageTile {
  rank: number;
  ref: string;
  badge: ImageBadge;
  movedFrom?: number;
  /** The stage reports a re-render as a media change whose ref is the same
   * before and after. Independent of `badge`: a re-rendered image can also move. */
  reRendered: boolean;
}

export interface BeforeImageTile {
  rank: number;
  ref: string | null;
  url: string | null;
  badge: ImageBadge;
  reRendered: boolean;
}

export type ImagesBlock = FieldBlock<BeforeImageTile[], AfterImageTile[]>;

export interface AfterVideoTile {
  ref: string;
  slot: "featured" | "second";
  afterImages: number | null;
  badge: "new" | null;
}

export interface BeforeVideoTile {
  videoId: number;
  ref: string | null;
  url: string | null;
  inactive: boolean;
  badge: "removed" | null;
}

export type VideosBlock = FieldBlock<BeforeVideoTile[], AfterVideoTile[]>;

export interface PriceRow {
  size: string;
  before: string | null;
  after: string | null;
  changed: boolean;
  belowCost: boolean;
}

type DriftSource = "etsy" | "printify";

export interface DriftedField {
  key: `${DriftSource}:${string}`;
  path: string;
  label: string;
  source: DriftSource;
  live: string;
  after: string;
  expandable: boolean;
  /** Set on a pinned design placement moved in Printify: what to pin instead. */
  placement?: { designKey: string; values: Record<string, number> };
}

interface FieldBlocks {
  images: ImagesBlock | null;
  videos: VideosBlock | null;
  title: TextBlock | null;
  description: TextBlock | null;
  price: PriceBlock | null;
  colours: StringListBlock | null;
  tags: StringListBlock | null;
  materials: StringListBlock | null;
}

export interface Comparison extends FieldBlocks {
  impacts: ImpactTag[];
  drifted: DriftedField[];
  hasEtsyListing: boolean;
  priceRows: PriceRow[];
  belowCost: BelowCostRow[];
}

type StageName = StagePlanDTO["stage"];
type StagePlanFor<Name extends StageName> = Extract<StagePlanDTO, { stage: Name }>;

function findStage<Name extends StageName>(
  plan: PlanDTO,
  name: Name,
): StagePlanFor<Name> | undefined {
  return plan.stage_plans.find((stage): stage is StagePlanFor<Name> => stage.stage === name);
}

function findChange(stagePlan: StagePlanDTO | undefined, predicate: (c: ChangeDTO) => boolean) {
  return stagePlan === undefined ? undefined : stageChanges(stagePlan).find(predicate);
}

function asStrings(values: unknown[]): string[] {
  return values.filter((v): v is string => typeof v === "string");
}

function leadingAmount(rendered: string): number {
  return Number.parseFloat(rendered);
}

export function formatPriceRange(range: PriceRange | null): string {
  if (range === null) return "—";
  if (range.min === range.max) return range.min;
  const minAmount = range.min.split(" ")[0] ?? range.min;
  return `${minAmount}–${range.max}`;
}

function priceRange(rows: readonly { price: string }[]): PriceRange | null {
  const [first, ...rest] = rows;
  if (first === undefined) return null;
  let min = first;
  let max = first;
  for (const row of rest) {
    if (leadingAmount(row.price) < leadingAmount(min.price)) min = row;
    if (leadingAmount(row.price) > leadingAmount(max.price)) max = row;
  }
  return { min: min.price, max: max.price };
}

function buildText(
  stagePlan: StagePlanFor<"etsy_listing"> | undefined,
  field: "title" | "description",
): TextBlock | null {
  const snapshot = stagePlan?.snapshot;
  if (!snapshot) return null;
  return {
    before: snapshot.live?.[field] ?? null,
    after: snapshot.desired[field] ?? "",
    changed: findChange(stagePlan, (c) => c.kind === "field" && c.path === field) !== undefined,
  };
}

function listBlock(
  stagePlan: StagePlanDTO | undefined,
  path: string,
  before: string[],
  after: string[],
): StringListBlock {
  const change = findChange(stagePlan, (c) => c.kind === "list" && c.path === path);
  const { added, removed } = change?.kind === "list" ? change : { added: [], removed: [] };
  return {
    before,
    after,
    added: asStrings(added),
    removed: asStrings(removed),
    changed: change !== undefined,
  };
}

function buildStringList(
  stagePlan: StagePlanFor<"etsy_listing"> | undefined,
  field: "tags" | "materials",
): StringListBlock | null {
  const snapshot = stagePlan?.snapshot;
  if (!snapshot) return null;
  return listBlock(stagePlan, field, snapshot.live?.[field] ?? [], snapshot.desired[field]);
}

function buildColours(
  stagePlan: StagePlanFor<"printify_product"> | undefined,
): StringListBlock | null {
  const snapshot = stagePlan?.snapshot;
  if (!snapshot) return null;
  const colours = (variants: readonly { colour: string }[]) =>
    [...new Set(variants.map((variant) => variant.colour))].sort();
  return listBlock(stagePlan, "colors", colours(snapshot.live), colours(snapshot.desired));
}

function buildPrice(stagePlan: StagePlanFor<"printify_product"> | undefined): PriceBlock | null {
  const snapshot = stagePlan?.snapshot;
  if (!snapshot) return null;
  return {
    before: priceRange(snapshot.live),
    after: priceRange(snapshot.desired),
    changed: stagePlan !== undefined && stageChanges(stagePlan).some((c) => c.kind === "price"),
  };
}

function buildPriceRows(
  stagePlan: StagePlanFor<"printify_product"> | undefined,
  belowCost: BelowCostRow[],
): PriceRow[] {
  const rows = new Map<string, PriceRow>();
  for (const change of stagePlan === undefined ? [] : stageChanges(stagePlan)) {
    if (change.kind !== "price") continue;
    if (rows.has(change.size)) continue;
    const isBelowCost = belowCost.some(
      (row) => row.size === change.size && (change.color === null || row.colour === change.color),
    );
    rows.set(change.size, {
      size: change.size,
      before: change.before,
      after: change.after,
      changed: true,
      belowCost: isBelowCost,
    });
  }
  return [...rows.values()];
}

function buildImages(stagePlan: StagePlanFor<"etsy_media"> | undefined): ImagesBlock | null {
  const snapshot = stagePlan?.snapshot;
  if (stagePlan === undefined || !snapshot) return null;

  const wasRankByRef = new Map<string, number>();
  for (const image of snapshot.live) {
    if (image.ref != null) wasRankByRef.set(image.ref, image.rank ?? 0);
  }
  const willBeUsed = new Set(snapshot.desired.map((entry) => entry.ref));
  const mediaChanges = stageChanges(stagePlan).filter((c) => c.kind === "media");
  const replaced = new Set(
    mediaChanges.flatMap((c) => (c.before !== null && c.before === c.after ? [c.after] : [])),
  );

  const after: AfterImageTile[] = snapshot.desired.map((entry) => {
    const previousRank = wasRankByRef.get(entry.ref);
    const tile = { rank: entry.rank, ref: entry.ref, reRendered: replaced.has(entry.ref) };
    if (previousRank === undefined) {
      return { ...tile, badge: "new", reRendered: false };
    }
    if (previousRank !== entry.rank) {
      return { ...tile, badge: "moved", movedFrom: previousRank };
    }
    return { ...tile, badge: null };
  });

  const before: BeforeImageTile[] = snapshot.live.map((image) => {
    const ref = image.ref ?? null;
    const used = ref !== null && willBeUsed.has(ref);
    return {
      rank: image.rank ?? 0,
      ref,
      url: image.url ?? null,
      badge: ref !== null && !used ? "removed" : null,
      reRendered: used && replaced.has(ref),
    };
  });

  return { before, after, changed: mediaChanges.length > 0 };
}

const VIDEO_SLOTS = ["videos.featured", "videos.second"] as const;

function buildVideos(stagePlan: StagePlanFor<"etsy_videos"> | undefined): VideosBlock | null {
  const snapshot = stagePlan?.snapshot;
  if (!stagePlan || !snapshot) return null;
  if (snapshot.desired.length === 0 && snapshot.live.length === 0) return null;

  const changes = stageChanges(stagePlan).filter(
    (c): c is Extract<ChangeDTO, { kind: "field" }> =>
      c.kind === "field" && c.path.startsWith("videos."),
  );
  const slotRefs = (side: "before" | "after") =>
    new Set(
      changes
        .filter((c) => (VIDEO_SLOTS as readonly string[]).includes(c.path))
        .map((c) => c[side])
        .filter((ref): ref is string => typeof ref === "string"),
    );
  const arriving = slotRefs("after");
  const leaving = slotRefs("before");
  const replaced = new Set(
    VIDEO_SLOTS.flatMap((slot, index) =>
      changes.some((c) => c.path === `${slot}.contents`) ? [snapshot.desired[index]?.ref] : [],
    ).filter((ref): ref is string => ref !== undefined),
  );
  const sweeps = stageWillRun(stagePlan);

  return {
    after: snapshot.desired.map((video, index) => ({
      ref: video.ref,
      slot: index === 0 ? "featured" : "second",
      afterImages: video.after_images ?? null,
      badge:
        (arriving.has(video.ref) && !leaving.has(video.ref)) || replaced.has(video.ref)
          ? "new"
          : null,
    })),
    before: snapshot.live.map((video) => {
      const ref = video.ref ?? null;
      const removed =
        ref === null ? sweeps : (leaving.has(ref) && !arriving.has(ref)) || replaced.has(ref);
      return {
        videoId: video.video_id,
        ref,
        url: video.thumbnail_url ?? null,
        inactive: video.state !== "active",
        badge: removed ? "removed" : null,
      };
    }),
    changed: changes.length > 0,
  };
}

const DRIFT_LABELS: Record<string, string> = {
  is_supply: "Supply item",
  should_auto_renew: "Auto-renew",
  production_partner_ids: "Production partners",
  external: "Published on Etsy",
};

const NAMED_SETTINGS: Partial<Record<string, "shop_section" | "shipping_profile">> = {
  shop_section_id: "shop_section",
  shipping_profile_id: "shipping_profile",
};

function driftLabel(path: string, source: DriftedField["source"]): string {
  const words = path.replace(/_ids?$/, "").replace(/_/g, " ");
  const label = DRIFT_LABELS[path] ?? `${words.charAt(0).toUpperCase()}${words.slice(1)}`;
  return source === "printify" ? `${label} in Printify` : label;
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return Array.isArray(value) ? value.join(", ") : String(value);
}

function driftAfter(drift: DriftDTO, stagePlan: StagePlanDTO): string {
  const desired = stagePlan.stage === "etsy_listing" ? stagePlan.snapshot?.desired : undefined;
  const setting = NAMED_SETTINGS[drift.path];
  const named = setting && desired?.[setting];
  if (named) return named;
  const change = findChange(stagePlan, (c) => c.kind === "field" && c.path === drift.path);
  if (change?.kind === "field") return displayValue(change.after);
  return drift.last_applied_label ?? displayValue(drift.last_applied);
}

/** Printify republishes linked copy onto Etsy, so one external edit can drift in both stages. */
function uniqueDrifts(plan: PlanDTO): { drift: DriftDTO; stagePlan: StagePlanDTO }[] {
  const found = new Map<string, { drift: DriftDTO; stagePlan: StagePlanDTO }>();
  for (const stagePlan of plan.stage_plans) {
    for (const drift of stagePlan.drift) {
      const key = JSON.stringify([
        drift.path,
        drift.last_applied,
        drift.live,
        drift.last_applied_label,
        drift.live_label,
      ]);
      const previous = found.get(key);
      if (previous === undefined || previous.stagePlan.stage === "printify_product") {
        found.set(key, { drift, stagePlan });
      }
    }
  }
  return [...found.values()];
}

const PLACEMENT_PREFIX = "placement.";

function placementOf(drift: DriftDTO): DriftedField["placement"] {
  if (!drift.path.startsWith(PLACEMENT_PREFIX)) return undefined;
  return {
    designKey: drift.path.slice(PLACEMENT_PREFIX.length),
    values: drift.live as Record<string, number>,
  };
}

function placementLabel(designKey: string): string {
  return designKey === "default"
    ? "Design placement in Printify"
    : `Design placement (${designKey}) in Printify`;
}

function buildDrifted(plan: PlanDTO): DriftedField[] {
  return uniqueDrifts(plan).map(({ drift, stagePlan }) => {
    const source = stagePlan.stage === "printify_product" ? "printify" : "etsy";
    const placement = source === "printify" ? placementOf(drift) : undefined;
    return {
      key: `${source}:${drift.path}`,
      path: drift.path,
      label: placement ? placementLabel(placement.designKey) : driftLabel(drift.path, source),
      source,
      live: drift.live_label ?? displayValue(drift.live),
      after: driftAfter(drift, stagePlan),
      expandable: drift.path === "title" || drift.path === "description",
      ...(placement ? { placement } : {}),
    };
  });
}

/** What the plan says it changes, in the order the drawer lists it. */
const IMPACTS = [
  ["images", "Images"],
  ["videos", "Videos"],
  ["title", "Title"],
  ["description", "Description"],
  ["price", "Prices"],
  ["colours", "Colours"],
  ["tags", "Tags"],
  ["materials", "Materials"],
] as const;
type ImpactTag = (typeof IMPACTS)[number][1];

/** Text edited on Etsy counts as changed too: apply writes over it. */
function impactsOf(blocks: FieldBlocks, drifted: DriftedField[]): ImpactTag[] {
  const overwrites = (key: string) => drifted.some((d) => d.expandable && d.key === `etsy:${key}`);
  return IMPACTS.filter(([key]) => {
    const block = blocks[key];
    return block !== null && (block.changed || overwrites(key));
  }).map(([, label]) => label);
}

export function buildComparison(plan: PlanDTO): Comparison {
  const productPlan = findStage(plan, "printify_product");
  const etsyListingPlan = findStage(plan, "etsy_listing");
  const belowCost = findStage(plan, "publish")?.snapshot?.below_cost ?? [];
  const drifted = buildDrifted(plan);
  const blocks: FieldBlocks = {
    images: buildImages(findStage(plan, "etsy_media")),
    videos: buildVideos(findStage(plan, "etsy_videos")),
    title: buildText(etsyListingPlan, "title"),
    description: buildText(etsyListingPlan, "description"),
    price: buildPrice(productPlan),
    colours: buildColours(productPlan),
    tags: buildStringList(etsyListingPlan, "tags"),
    materials: buildStringList(etsyListingPlan, "materials"),
  };
  return {
    ...blocks,
    impacts: impactsOf(blocks, drifted),
    drifted,
    hasEtsyListing: plan.etsy_listing_id !== null,
    priceRows: buildPriceRows(productPlan, belowCost),
    belowCost,
  };
}
