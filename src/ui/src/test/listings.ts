import { vi } from "vitest";
import type {
  CommonCopySummary,
  CreateListingRequest,
  EtsySectionSummary,
  EtsySectionsResponse,
  GarmentProfileSummary,
  ListingDesignSummary,
  ListingDetail,
  ListingSummary,
  MediaFileSummary,
  PricingPlanSummary,
  WorkspaceSummary,
} from "../types";
import { type FakeApi, fakeApi, refusal } from "./api";

type EtsyBlock = ListingDetail["etsy"];

/** An empty Etsy block: no title, lead, tags, section or profiles. Scenarios
 * name the fields they depend on. */
export function listingEtsy(over: Partial<EtsyBlock> = {}): EtsyBlock {
  return {
    title: "",
    description: { lead: "", text: null, ref: null },
    tags: [],
    variation_images: null,
    renewal: null,
    section: null,
    shipping_profile: null,
    ...over,
  };
}

/** A saved, never-deployed `take-a-hike` draft on one black Comfort Colors
 * 1717 with a default design and nothing else filled in.
 *
 * Each test file wraps this with the facts its scenarios share (a pricing
 * plan, a brief, deployed ids), so the overrides stay visible beside the
 * cases that rely on them. */
export function listingDetail(over: Partial<ListingDetail> = {}): ListingDetail {
  return {
    garment_profile: "comfort-colors-1717",
    design: { default: "designs/take-a-hike.png" },
    printify_placement: {},
    fields: {},
    colors: ["black"],
    brief: "",
    kind: "stock",
    kind_locked: false,
    prices: {},
    price_overrides: {},
    pricing_plan: null,
    etsy: listingEtsy(),
    media: [],
    media_version: "v1",
    picture_versions: {},
    name: "take-a-hike",
    modified_at: "2026-09-17T10:00:00Z",
    status: "draft",
    issues: [],
    field_errors: {},
    etsy_listing_id: null,
    printify_product_id: null,
    pricing_plan_name: null,
    resolved_prices: [],
    gestures: [],
    description_composed: "",
    ...over,
  };
}

/** A stock `take-a-hike` draft in two colours of Comfort Colors 1717, as the listings list
 * shows it, with no issues. */
export function listingSummary(over: Partial<ListingSummary> = {}): ListingSummary {
  return {
    name: "take-a-hike",
    garment_profile: "comfort-colors-1717",
    design: "take-a-hike",
    colour_count: 2,
    kind: "stock",
    status: "draft",
    issue_counts: { block: 0, warn: 0 },
    issues: [],
    gestures: [],
    ...over,
  };
}

type Document = Record<string, unknown>;
type Named = [name: string];
type Answers<T, Asked extends unknown[] = []> = (...asked: Asked) => Promise<T | Response>;

const none = async () => [];
const gone = async () => refusal(404, "no listing given");

/** The listings routes on `server`, each answered by a handle a test changes or reads, in the
 * shape the client sent it. */
function serveListings(server: FakeApi) {
  const l = {
    listListings: vi.fn<Answers<ListingSummary[]>>(none),
    getListing: vi.fn<Answers<ListingDetail, Named>>(gone),
    patchListing: vi.fn<Answers<ListingDetail, [...Named, patch: Document]>>(gone),
    getListingDraft: vi.fn<Answers<ListingDetail, [kind: string]>>(gone),
    describeListingDraft: vi.fn<Answers<ListingDetail, [document: Document]>>(gone),
    createListing: vi.fn<Answers<ListingDetail, [body: CreateListingRequest]>>(gone),
    /** Gone (a 204) unless it answers the summary that stays. */
    deleteListing: vi.fn<Answers<ListingSummary | null, Named>>(async () => null),
    renameListing: vi.fn<Answers<ListingDetail, [...Named, newName: string]>>(gone),
    relinkDeletedListing: vi.fn<Answers<undefined, [...Named, choice: string]>>(
      async () => undefined,
    ),
    listGarmentProfiles: vi.fn<Answers<GarmentProfileSummary[]>>(none),
    listPricingPlans: vi.fn<Answers<PricingPlanSummary[], [garmentProfile: string]>>(none),
    listCommonMedia: vi.fn<Answers<MediaFileSummary[]>>(none),
    listListingMediaFiles: vi.fn<Answers<MediaFileSummary[], Named>>(none),
    listCommonCopy: vi.fn<Answers<CommonCopySummary[]>>(none),
    getWorkspace: vi.fn<Answers<WorkspaceSummary>>(gone),
    listListingDesigns: vi.fn<Answers<ListingDesignSummary[]>>(none),
    listEtsySections: vi.fn(async (): Promise<EtsySectionsResponse | Response> => ({
      available: false,
      sections: [],
    })),
    createEtsySection: vi.fn<Answers<EtsySectionSummary, [title: string]>>(gone),
  };
  const name = (params: Record<string, string | undefined>) => params.name ?? "";
  const field = (body: unknown, key: string) => String((body as Document)[key]);
  server
    .on("GET", "/api/listings", () => l.listListings())
    .on("POST", "/api/listings", ({ body }) => l.createListing(body as CreateListingRequest))
    .on("GET", "/api/listings/{name}", ({ params }) => l.getListing(name(params)))
    .on("PATCH", "/api/listings/{name}", ({ params, body }) =>
      l.patchListing(name(params), body as Document),
    )
    .on("DELETE", "/api/listings/{name}", async ({ params }) => {
      return (await l.deleteListing(name(params))) ?? new Response(null, { status: 204 });
    })
    .on("POST", "/api/listings/{name}/rename", ({ params, body }) =>
      l.renameListing(name(params), field(body, "new_name")),
    )
    .on("POST", "/api/listings/{name}/deleted-on-etsy", async ({ params, body }) => {
      return (await l.relinkDeletedListing(name(params), field(body, "choice"))) ?? {};
    })
    .on("GET", "/api/listing-draft", ({ query }) => l.getListingDraft(query.get("kind") ?? ""))
    .on("POST", "/api/listing-draft", ({ body }) =>
      l.describeListingDraft((body as { document: Document }).document),
    )
    .on("GET", "/api/garment-profiles", () => l.listGarmentProfiles())
    .on("GET", "/api/pricing-plans", ({ query }) =>
      l.listPricingPlans(query.get("garment_profile") ?? ""),
    )
    .on("GET", "/api/common-media", () => l.listCommonMedia())
    .on("GET", "/api/listings/{listing}/media-files", ({ params }) =>
      l.listListingMediaFiles(params.listing ?? ""),
    )
    .on("GET", "/api/common-copy", () => l.listCommonCopy())
    .on("GET", "/api/workspace", () => l.getWorkspace())
    .on("GET", "/api/listing-designs", () => l.listListingDesigns())
    .on("GET", "/api/etsy/sections", () => l.listEtsySections())
    .on("POST", "/api/etsy/sections", ({ body }) => l.createEtsySection(field(body, "title")));
  return l;
}

let made: { server: FakeApi; listings: ReturnType<typeof serveListings> } | null = null;

/** The listings routes on the test's fake server: lists answer none, and a read or write of one
 * listing a 404, until a test says otherwise. One per test: every call in a test answers with
 * the same handles. */
export function fakeListings() {
  const server = fakeApi();
  if (made?.server !== server) made = { server, listings: serveListings(server) };
  return made.listings;
}
