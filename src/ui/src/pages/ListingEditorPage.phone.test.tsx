import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fakeApi } from "../test/api";
import { fakeBatches } from "../test/batches";
import { fakeCalibrator } from "../test/calibrator";
import { mockSeoReadiness } from "../test/editor";
import { must } from "../test/helpers";
import { fakeListings, listingDetail } from "../test/listings";
import { onPhone } from "../test/touch";
import type { Issue, ListingDetail } from "../types";
import { ListingEditorPage } from "./ListingEditorPage";

/**
 * The listing editor on a phone (docs/features/phone-listing-editor-20261219, PR 1): the gallery
 * across the top, the round pins, and the list of sections, each opening at its own address.
 */

const HOME = "/listings/take-a-hike";

/** The app's listing routes (routes.tsx): the editor stays mounted across its sections. */
function openAt(path: string) {
  const element = <ListingEditorPage />;
  const section = { path: ":section", element: null };
  const router = createMemoryRouter(
    [
      { path: "/listings/new", element, children: [section] },
      {
        path: "/listings/:name",
        element,
        children: [{ path: "images/:entryId", element: null }, section],
      },
      { path: "/listing-templates/new", element: <p>new listing template</p> },
    ],
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
  const isAt = (pathname: string, search = "") =>
    waitFor(() => expect(router.state.location).toMatchObject({ pathname, search }));
  return { router, isAt };
}

const list = () => screen.findByRole("list", { name: "Sections" });
async function openListing(over: Partial<ListingDetail> = {}) {
  fakeListings().getListing.mockResolvedValue(listingDetail(over));
  const view = openAt(HOME);
  await list();
  return view;
}

const row = (name: string) => screen.getByRole("link", { name: new RegExp(`^${name}`) });
const press = async (name: string | RegExp, scope: ReturnType<typeof within> = screen) =>
  fireEvent.click(await scope.findByRole("button", { name }));
const dialog = (name: string | RegExp) => screen.findByRole("dialog", { name });
const sources = (from: Element) =>
  [...from.querySelectorAll("img")].map((img) => img.getAttribute("src"));

const NO_PLAN = {
  issues: [{ severity: "block", tab: "pricing", where: "Pricing", message: "No pricing plan" }],
} as { issues: Issue[] };
const customListing = (over: object = {}) =>
  ({
    kind: "custom",
    custom: { brief: "", questions: [], messages: {}, ...over },
  }) as Partial<ListingDetail>;
const BLACK = { id: "flat-lay-01-black", template: "flat-lay-01", colour: "black" };
const IVORY = { id: "flat-lay-01-ivory", template: "flat-lay-01", colour: "ivory" };
const THREE = { media: [BLACK, IVORY, "./size-guide.png"] };

let batches: ReturnType<typeof fakeBatches>;

beforeEach(() => {
  onPhone();
  batches = fakeBatches();
  batches.getListingBatch.mockResolvedValue(null);
  fakeCalibrator().listTemplates.mockResolvedValue([]);
  fakeListings().getWorkspace.mockResolvedValue({ shop_name: "Pine", storage_id: "w1" });
  mockSeoReadiness({ ready: false, has_design: true, batch_pending: false, deploying: false });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the phone listing page", () => {
  it("has no hero picture or count without images", async () => {
    await openListing({ media: [] });
    expect(screen.queryByRole("button", { name: /Open the slideshow/ })).toBeNull();
    expect(screen.queryByText(/^\d+\/\d+$/)).toBeNull();
  });

  it("lists a custom listing's sections in one ruled card, Design first, icons in green", async () => {
    await openListing(customListing());
    const sections = await list();
    const rows = within(sections).getAllByRole("listitem");
    expect(rows.map((r) => r.querySelector(".section-row__name")?.textContent)).toEqual([
      "Design",
      "Variants",
      "Pricing",
      "Listing images",
      "Listing details",
      "Customisation",
      "Buyer messages",
    ]);
    // The desktop's tab strip is gone.
    expect(screen.queryByRole("tablist", { name: "Listing sections" })).toBeNull();
    expect(sections).toHaveClass("rounded-[22px]");
    expect(sections).not.toHaveClass("gap-3");
    for (const r of rows) {
      expect(r).toHaveClass("border-b");
      const icon = r.querySelector(".section-row__icon");
      expect(icon).toHaveClass("bg-accent-2-100", "text-accent-2-700");
    }
  });

  it("gives each row its summary and its issue count, and Listing details the title's start", async () => {
    const etsy = { ...listingDetail().etsy, title: "Take a hike tee" };
    await openListing({ colors: ["black", "ivory"], ...NO_PLAN, etsy });
    expect(row("Pricing")).toHaveTextContent("No prices yet");
    expect(within(row("Pricing")).getByText("1")).toHaveClass("tab-badge");
    expect(row("Variants")).toHaveTextContent("2 colours");
    expect(row("Listing details")).toHaveTextContent("Take a hike tee");
    expect(screen.getByText("4 of 5 sections ready")).toBeInTheDocument();
  });

  it("opens a section at its own address, and Back returns to the list", async () => {
    const { isAt } = await openListing();
    fireEvent.click(row("Pricing"));
    await isAt(`${HOME}/pricing`);
    // The section's name sits in the pinned bar, beside the round buttons.
    const heading = screen.getByRole("heading", { name: "Pricing" });
    const bar = within(must(heading.closest<HTMLElement>(".section-bar")));
    expect(bar.getByRole("group", { name: "Listing actions" })).toBeVisible();
    expect(await screen.findByLabelText("Pricing plan")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Sections" })).toBeNull();
    await press("Back to Listing");
    await isAt(HOME);
    expect(await list()).toBeInTheDocument();
  });

  it("opens the Design section on the artwork strip, and a section from a shared link", async () => {
    fakeListings().getListing.mockResolvedValue(listingDetail());
    const { isAt } = openAt(`${HOME}/design`);
    expect(await screen.findByRole("heading", { name: "Design" })).toBeInTheDocument();
    expect(await screen.findByRole("radio", { name: /Design file/ })).toBeInTheDocument();
    await press("Back to Listing");
    await isAt(HOME);
  });

  it("opens the section an issue's Fix names", async () => {
    const { isAt } = await openListing(NO_PLAN);
    await press("Show");
    await press("Fix: No pricing plan");
    await isAt(`${HOME}/pricing`);
    expect(await screen.findByRole("heading", { name: "Pricing" })).toBeInTheDocument();
  });

  it("pins Approve, Deploy and ⋯, whose Create listing template opens the new one", async () => {
    batches.getListingBatch.mockResolvedValue({
      batch_id: "b1",
      label: "heavyweight-tee · 27 Sep 11:42",
      row_id: "r1",
      reviewed: false,
      reviewable: true,
    });
    const mark = batches.setReviewed.mockResolvedValue({
      rows: [{ id: "r1", reviewed: true }],
    } as never);
    const { isAt } = await openListing();
    const pins = within(screen.getByRole("group", { name: "Listing actions" }));
    await press("Approve", pins);
    const approved = await pins.findByRole("button", { name: "Approved" });
    expect(approved).toHaveAttribute("aria-pressed", "true");
    expect(mark).toHaveBeenCalledWith("b1", "r1", true);
    expect(pins.getByRole("button", { name: "Deploy changes" })).toBeInTheDocument();

    await press("More actions");
    const sheet = within(await dialog("take-a-hike"));
    expect(sheet.queryByRole("button", { name: "Approve" })).toBeNull();
    await press("Create listing template", sheet);
    await isAt("/listing-templates/new", "?from_listing=take-a-hike");
  });

  it("has no Deploy before the listing is saved", async () => {
    fakeListings().getListingDraft.mockResolvedValue(listingDetail({ name: "" }));
    const { isAt } = openAt("/listings/new");
    await list();
    expect(screen.queryByRole("button", { name: "Deploy changes" })).toBeNull();
    fireEvent.click(row("Pricing"));
    await isAt("/listings/new/pricing");
  });
});

describe("the section rows' pictures", () => {
  it("dots the Variants row with ten colours on sale, sampling only those with no dye", async () => {
    const colours = Array.from({ length: 12 }, (_, at) => `colour-${String(at).padStart(2, "0")}`);
    const garment = {
      name: "comfort-colors-1717",
      sizes: ["S", "3XL"],
      colors: Object.fromEntries(colours.map((colour) => [colour, "light"])),
      color_hex: { "colour-00": "#e1d0a6" },
      preview_template: "flat-lay-01",
    };
    fakeListings().listGarmentProfiles.mockResolvedValue([garment] as never);
    const sampled: string[] = [];
    fakeApi().on("GET", "/api/templates/{name}/swatches", ({ query }) => {
      const asked = (query.get("colours") ?? "").split(",");
      sampled.push(...asked);
      return Object.fromEntries(asked.map((name) => [name, `#0000${10 + colours.indexOf(name)}`]));
    });
    await openListing({ colors: colours });
    const dots = () => row("Variants").querySelectorAll(".section-row__dot");
    await waitFor(() => expect(dots()).toHaveLength(10));
    expect(dots()[0]).toHaveStyle({ background: "#e1d0a6" });
    expect(dots()[1]).toHaveStyle({ background: "#000011" });
    expect(sampled).toContain("colour-01");
    expect(sampled).not.toContain("colour-00");
    expect(row("Variants")).toHaveTextContent("+2");
  });

  it("shows the design's thumbnail on the Design row, both of a light and dark pair", async () => {
    const design = { "on-light": "designs/sunrise.png", "on-dark": "designs/dusk.png" };
    await openListing({ design });
    const both = [/sunrise.*thumbnail/, /dusk.*thumbnail/];
    expect(sources(row("Design"))).toEqual(both.map((src) => expect.stringMatching(src)));
  });

  it("shows a custom listing's style reference on the Design row", async () => {
    await openListing(customListing({ style_reference: "style.png" }));
    const reference = /style-references.*take-a-hike.*thumbnail/;
    expect(sources(row("Design"))[0]).toMatch(reference);
  });

  it("draws the video as a tile on the Listing images row, not a broken picture", async () => {
    await openListing({ media: [BLACK, "./clip.mp4"] });
    expect(sources(row("Listing images"))).toHaveLength(1);
    expect(row("Listing images").querySelector(".section-row__video")).not.toBeNull();
  });

  it("counts a custom listing's questions, samples and proofs, and shows a proof of each sample", async () => {
    const saved_at = "2026-12-03T09:00:00Z";
    const proof = (id: string) => ({
      id,
      model: "gpt-image-2",
      made_at: saved_at,
      verdict: "ok",
      warning: null,
      role: "candidate",
    });
    const sample = (id: string, ...proofs: string[]) => ({
      id,
      label: id,
      answers: {},
      proofs: proofs.map(proof),
      run: null,
      saved_at,
    });
    fakeApi().on("GET", "/api/listings/{name}/samples", () => ({
      samples: [sample("s1", "v1", "v2"), sample("s2", "v1"), sample("s3")],
      run: null,
      thread: null,
      max_spend: "0.60",
    }));
    await openListing(customListing({ questions: [{ id: "pet", label: "Pet" }] }));
    const counts = "1 question · 3 samples · 3 proofs";
    await waitFor(() => expect(row("Customisation")).toHaveTextContent(counts));
    const proofs = [/samples%2Fs1%2Fproofs%2Fv1/, /samples%2Fs2%2Fproofs%2Fv1/];
    expect(sources(row("Customisation"))).toEqual(proofs.map((src) => expect.stringMatching(src)));
  });
});

/** An image's page (PR 2, plan P6) at an address inside the Listing images section. */
it("opens an image's page from a row of the images section, and Images goes back", async () => {
  fakeListings().getListing.mockResolvedValue(
    listingDetail({ media: [BLACK, "./size-guide.png"] }),
  );
  const { isAt } = openAt(`${HOME}/images`);
  await press("Open Size Guide");
  await isAt(`${HOME}/images/@2`);
  const page = within(await dialog("Image 2 of 2"));
  // The section stays mounted under the page.
  expect(screen.getByRole("heading", { name: "Listing images" })).toBeInTheDocument();
  await press("Back to Images", page);
  await isAt(`${HOME}/images`);
  expect(screen.queryByRole("dialog")).toBeNull();
});

/** Edit from the slideshow (PR 4, plan P8): the image page over the Lightbox, and back. */
describe("the slideshow the hero opens", () => {
  it("counts the pictures, and Edit opens one's page, whose Slideshow returns to it", async () => {
    const { isAt } = await openListing(THREE);
    expect(screen.getByText("1/3")).toBeInTheDocument();
    await press(/Open the slideshow/);
    expect(await dialog(/preview 1 of 3/)).toBeInTheDocument();
    await press("Next preview");
    await press("Next preview");
    expect(await dialog("size-guide, preview 3 of 3")).toBeInTheDocument();
    await press("Edit");
    await isAt(`${HOME}/images/@3`);
    await press("Back to Slideshow", within(await dialog("Image 3 of 3")));
    await isAt(HOME);
    expect(await dialog("size-guide, preview 3 of 3")).toBeInTheDocument();
  });

  it("closes with the phone's Back, back on the list of sections", async () => {
    const { router, isAt } = await openListing(THREE);
    await press(/Open the slideshow/);
    await press("Edit");
    await dialog("Image 1 of 3");
    await act(() => router.navigate(-1));
    expect(await dialog(/flat-lay-01 · black, preview 1 of 3/)).toBeInTheDocument();
    await act(() => router.navigate(-1));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await isAt(HOME);
    expect(await list()).toBeInTheDocument();
  });
});
