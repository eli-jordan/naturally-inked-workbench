import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { fakeCalibrator } from "../test/calibrator";
import { fakeListings } from "../test/listings";
import * as templatesApi from "../api/listingTemplates";
import { delivered, refusal } from "../test/api";
import { fakeListingTemplates } from "../test/listingTemplates";
import type { ListingTemplateDetail, ListingTemplateSaveResult } from "../types";
import { onPhone } from "../test/touch";
import { ListingTemplateEditorPage } from "./ListingTemplateEditorPage";

/**
 * The listing-template editor (UI doc §3; batch plan PR 6): the listing
 * editor's shell over a listing template, saved only when complete.
 */

const NAME = "heavyweight-tee";
const TEMPLATE: ListingTemplateDetail = {
  name: NAME,
  modified_at: "2026-09-27T11:38:00Z",
  garment_profile: "comfort-colors-1717",
  garment: "Comfort Colors 1717",
  colors: ["black", "ivory"],
  prices: { S: "349 NOK" },
  pricing_plan: null,
  pricing_plan_name: null,
  price_overrides: {},
  etsy: {
    description: { text: "Cotton.", ref: null },
    renewal: "auto",
    section: "Hiking tees",
    shipping_profile: null,
    variation_images: null,
  },
  media: [{ template: "flat-lay-01", colour: "black" }],
  issues: [],
  source: null,
  assets: [],
  resolved_prices: [{ size: "S", amount: "349 NOK" }],
  garment_materials: ["cotton"],
  layered_images: 0,
  description_composed: "Cotton.",
};

const SAVED: ListingTemplateSaveResult = {
  saved: true,
  issues: [],
  field_errors: {},
  template: TEMPLATE,
};
const INCOMPLETE: ListingTemplateSaveResult = {
  saved: false,
  issues: [
    {
      severity: "block",
      tab: "variants",
      where: "Variants › Colours",
      message: "Turn on at least one colour.",
    },
  ],
  field_errors: {},
  template: null,
};

const HOME = `/listing-templates/${NAME}`;
const FROM_LISTING = "/listing-templates/new?from_listing=take-a-hike";

function openAt(path = HOME) {
  // As in routes.tsx: a section's address keeps the editor mounted.
  const editor = {
    element: <ListingTemplateEditorPage />,
    children: [{ path: ":section", element: null }],
  };
  const router = createMemoryRouter(
    [
      { path: "/listing-templates", element: <p>listing templates page</p> },
      { path: "/batches/new", element: <p>new batch</p> },
      { path: "/listing-templates/new", ...editor },
      { path: "/listing-templates/:name", ...editor },
    ],
    { initialEntries: [path] },
  );
  const { unmount } = render(<RouterProvider router={router} />);
  const isAt = (pathname: string, search = "") =>
    waitFor(() => expect(router.state.location).toMatchObject({ pathname, search }));
  return { router, unmount, isAt };
}

/** The editor over a draft made from `take-a-hike`, not named yet. */
async function openDraft(over: Partial<ListingTemplateDetail> = {}, path = FROM_LISTING) {
  const source = { kind: "listing", name: "take-a-hike" } as const;
  const draft = { ...TEMPLATE, name: "", modified_at: null, source, ...over };
  const get = vi.spyOn(templatesApi, "getListingTemplateDraft").mockResolvedValue(draft);
  const view = openAt(path);
  return { ...view, get, field: await screen.findByLabelText("Template name") };
}

/** The editor over the saved template. */
async function openSaved() {
  const view = openAt();
  await screen.findByRole("button", { name: /^Saved / });
  return view;
}

const press = (name: string | RegExp, scope: ReturnType<typeof within> = screen) =>
  fireEvent.click(scope.getByRole("button", { name }));
const dialog = async (name: string) => within(await screen.findByRole("dialog", { name }));
const nameIt = (value: string) => {
  const field = screen.getByLabelText("Template name");
  fireEvent.change(field, { target: { value } });
  fireEvent.keyDown(field, { key: "Enter" });
};

/** Listing Details' body: the one edit every test can make without a
 * garment profile loaded. */
async function editBody(text: string) {
  fireEvent.click(screen.getByText("Listing Details"));
  const body = await screen.findByLabelText("Description body");
  fireEvent.change(body, { target: { value: text } });
  fireEvent.blur(body);
}

beforeEach(() => {
  fakeCalibrator().listTemplates.mockResolvedValue([]);
  fakeCalibrator().listDesigns.mockResolvedValue([
    { id: "bundled-grid", label: "Grid / ruler target", source: "bundled" },
  ]);
  fakeListings().listListingDesigns.mockResolvedValue([
    { name: "night-hike-club", file: "designs/night-hike-club.png" },
  ]);
  fakeListingTemplates().getListingTemplate.mockResolvedValue(TEMPLATE);
});

afterEach(() => vi.restoreAllMocks());

describe("ListingTemplateEditorPage, unsaved (UI doc §1)", () => {
  it("opens on the draft with the name field focused, the real tabs and no Clone or Delete", async () => {
    const { get, field, router } = await openDraft();
    expect(field).toHaveValue("");
    expect(field).toHaveFocus();
    expect(screen.getByText("Not saved — name this template to save it")).toBeInTheDocument();
    const tabs = "VariantsPricingListing ImagesListing Details";
    expect(document.querySelector(".tabs")).toHaveTextContent(tabs);
    expect(get).toHaveBeenCalledWith({ kind: "listing", name: "take-a-hike" });
    expect(screen.queryByRole("button", { name: "Clone" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.queryByText(/The layers on/)).toBeNull();
    await act(() => router.navigate(HOME));
    await screen.findByRole("button", { name: "Clone" });
    expect(screen.queryByText(/The layers on/)).toBeNull();
  });

  it("naming it writes it with the edits made before, and opens it by name", async () => {
    const description = { text: "Linen.", ref: null };
    const written = { ...TEMPLATE, etsy: { ...TEMPLATE.etsy, description } };
    const create = vi
      .spyOn(templatesApi, "createListingTemplate")
      .mockResolvedValue({ ...SAVED, template: written });
    const { isAt } = await openDraft();
    await editBody("Linen.");
    nameIt(NAME);
    await isAt(HOME);
    const [name, source, document] = create.mock.calls[0] ?? [];
    expect([name, source]).toEqual([NAME, { kind: "listing", name: "take-a-hike" }]);
    expect(document).toMatchObject({ etsy: { description } });
    expect(document).not.toHaveProperty("design");
    expect(document).not.toHaveProperty("brief");
  });

  it.each([
    [1, "The layers on 1 image won’t be in this template. The listing keeps them."],
    [2, "The layers on 2 images won’t be in this template. The listing keeps them."],
  ])("says the layers on %i of the listing's images stay behind", async (images, words) => {
    await openDraft({ layered_images: images });
    expect(screen.getByText(words)).toBeVisible();
  });

  it("clones from a listing template with the same unsaved state", async () => {
    const source = { kind: "listing-template", name: NAME } as const;
    const path = `/listing-templates/new?from_template=${NAME}`;
    const { get, field } = await openDraft({ source }, path);
    expect(field).toHaveValue("");
    expect(get).toHaveBeenCalledWith(source);
  });
});

describe("ListingTemplateEditorPage, saved", () => {
  it("has a head with no status and no Deploy, and the template's file", async () => {
    await openSaved();
    press(/^Saved /);
    expect(screen.getByText(`listing-templates/${NAME}/template.yaml`)).toBeInTheDocument();
    expect(screen.getByText("Listing templates")).toBeInTheDocument();
    expect(screen.queryByText("Draft")).not.toBeInTheDocument();
    for (const name of [/Deploy/, "Create listing template"])
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  });

  it("clones into the unsaved name-it state, but not while an edit can't be saved", async () => {
    const put = fakeListingTemplates().putListingTemplate.mockResolvedValue(refusal(500, "Error"));
    const { isAt } = await openSaved();
    await editBody("An incomplete edit.");
    press("Clone");
    await waitFor(() => expect(put).toHaveBeenCalled());
    await act(delivered);
    await isAt(HOME);
    put.mockResolvedValue(SAVED);
    press("Clone");
    await isAt("/listing-templates/new", `?from_template=${NAME}`);
  });

  it("deletes the saved template after asking, and leaves for the templates page", async () => {
    const del = fakeListingTemplates().deleteListingTemplate.mockResolvedValue(undefined);
    await openSaved();
    press("Delete");
    press("Delete", await dialog(`Delete ${NAME}?`));
    expect(await screen.findByText("listing templates page")).toBeInTheDocument();
    expect(del).toHaveBeenCalledWith(NAME);
  });

  it("keeps the preview design out of the saved document, and resets it on remount", async () => {
    const put = fakeListingTemplates().putListingTemplate.mockResolvedValue(SAVED);
    const { unmount } = await openSaved();
    const grid = "Preview design: Grid / ruler target";
    expect(await screen.findByText(grid)).toBeInTheDocument();
    press("Change preview design");
    fireEvent.click(await screen.findByRole("button", { name: /night-hike-club/ }));
    expect(screen.getByText("Preview design: night-hike-club")).toBeInTheDocument();
    await editBody("Linen.");
    await waitFor(() => expect(put).toHaveBeenCalled());
    const document = put.mock.calls[0]?.[1] ?? {};
    expect(JSON.stringify(document)).not.toContain("night-hike-club");
    expect(document).not.toHaveProperty("design");
    unmount();
    await openSaved();
    expect(await screen.findByText(grid)).toBeInTheDocument();
  });

  it("an incomplete edit is not saved: the head, banner and badge say so, and leaving warns", async () => {
    fakeListingTemplates().putListingTemplate.mockResolvedValue(INCOMPLETE);
    const { isAt } = await openSaved();
    await editBody("Linen.");
    const why = "Not saved — fix the highlighted field and it will be written";
    expect(await screen.findByText(why)).toBeInTheDocument();
    expect(screen.getByText("1 to fix before this template saves")).toBeInTheDocument();
    expect(screen.getByText("Last complete version is kept until then")).toBeInTheDocument();
    expect(screen.queryByText("Prevents deploying")).not.toBeInTheDocument();
    expect(within(screen.getByText("Variants")).getByText("1")).toHaveClass("tab-badge");
    // The seller's value is still on screen.
    expect(screen.getByLabelText("Description body")).toHaveValue("Linen.");

    // `useBlocker` arms itself in a passive effect, after the render that shows the issue.
    await act(async () => {});
    const leave = async (answer: string) => {
      fireEvent.click(screen.getByText("Listing templates"));
      const asks = await dialog("Leave without saving this listing template?");
      await isAt(HOME);
      press(answer, asks);
    };
    await leave("Cancel");
    await isAt(HOME);
    await leave("Leave");
    await isAt("/listing-templates");
  });

  it("renames by the name field, exactly like a listing", async () => {
    const rename = fakeListingTemplates().renameListingTemplate.mockResolvedValue({
      ...TEMPLATE,
      name: "everyday-tee",
    });
    const { isAt } = await openSaved();
    fireEvent.doubleClick(screen.getByText(NAME));
    nameIt("everyday-tee");
    await isAt("/listing-templates/everyday-tee");
    expect(rename).toHaveBeenCalledWith(NAME, "everyday-tee");
  });
});

/** On a phone the template opens on the listing's page of sections (phone listing editor). */
describe("ListingTemplateEditorPage on a phone", () => {
  beforeEach(() => onPhone());
  afterEach(() => vi.unstubAllGlobals());

  const pins = async () => within(await screen.findByRole("group", { name: "Template actions" }));

  it("lists the template's sections, with ⋯ but no Approve or Deploy", async () => {
    const { router, isAt } = openAt();
    const list = await screen.findByRole("list", { name: "Sections" });
    const names = within(list)
      .getAllByRole("listitem")
      .map((row) => row.querySelector(".section-row__name")?.textContent);
    const sections = ["Design", "Variants", "Pricing", "Listing images", "Listing details"];
    expect(names).toEqual(sections);
    const design = screen.getByRole("link", { name: /^Design/ });
    expect(design).toHaveTextContent("One PNG per listing");
    expect(screen.queryByRole("button", { name: /Deploy|Approve/ })).toBeNull();

    press("More actions");
    const sheet = await dialog(NAME);
    expect(sheet.getByRole("button", { name: "Delete" })).toBeInTheDocument();
    press("Clone", sheet);
    await isAt("/listing-templates/new", `?from_template=${NAME}`);
    await act(() => router.navigate(HOME));
    fireEvent.click(await screen.findByRole("link", { name: /^Variants/ }));
    await isAt(`${HOME}/variants`);
    press("Back to Template");
    await isAt(HOME);
  });

  it("pins Start batch beside ⋯, which writes the edits and opens the new batch flow", async () => {
    const { isAt } = openAt();
    press("Start batch", await pins());
    await isAt("/batches/new", `?template=${NAME}`);
  });

  it("names the template in place under a Listing template tag", async () => {
    openAt();
    fireEvent.click(await screen.findByTitle("Tap to rename"));
    expect(screen.getByLabelText("Template name")).toHaveValue(NAME);
    expect(screen.getByText("Listing template")).toHaveClass("tag");
  });

  it("holds Start batch until a template made from a listing is named", async () => {
    await openDraft();
    expect((await pins()).getByRole("button", { name: "Start batch" })).toBeDisabled();
  });

  it("has no AI Mode or related listings in its Listing details", async () => {
    openAt(`${HOME}/details`);
    expect(await screen.findByRole("heading", { name: "Listing details" })).toBeInTheDocument();
    expect(await screen.findByLabelText("Description body")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /AI Mode/ })).toBeNull();
    expect(screen.queryByText("Related listings")).toBeNull();
  });

  it("opens the Design section on the preview design choice", async () => {
    openAt(`${HOME}/design`);
    expect(await screen.findByRole("heading", { name: "Design" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change preview design" })).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Sections" })).toBeNull();
  });
});
