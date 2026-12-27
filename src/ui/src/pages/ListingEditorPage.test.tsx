import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import type userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { reviewQuery } from "../api/batchReview";
import type { BatchDetail, BatchReview, BatchRow } from "../api/batches";
import { AUTOSAVE_DEBOUNCE_MS } from "../hooks/writeLoop";
import { assetsChanged } from "../layers/editor/assetVersion";
import { queryClient } from "../shell/query";
import { briefEvent, type FakeAiRuns, fakeAiRuns, stepEvent } from "../test/aiRuns";
import { delivered, fakeApi, refusal } from "../test/api";
import { type FakeBatches, fakeBatches } from "../test/batches";
import { fakeCalibrator } from "../test/calibrator";
import { controlledClock } from "../test/clock";
import { mockSeoReadiness } from "../test/editor";
import { deferred, must } from "../test/helpers";
import { fakeListings, listingDetail as detail } from "../test/listings";
import { image, review, reviewListing } from "../test/review";
import { renderAt } from "../test/router";
import { fakeSamples } from "../test/samples";
import { onPhone } from "../test/touch";
import type { DesignMap, Issue, ListingDetail, ListingSummary, TemplateSummary } from "../types";
import { ListingEditorPage } from "./ListingEditorPage";
import { OVER_REVIEW } from "./editor/wayBack";

let batches: FakeBatches;
let runs: FakeAiRuns;

beforeEach(() => {
  batches = fakeBatches();
  batches.getListingBatch.mockResolvedValue(null);
  runs = fakeAiRuns();
  fakeCalibrator().listTemplates.mockResolvedValue([]);
  fakeApi().on("GET", "/api/proof-models", () => []);
  // The editor asks these as soon as a saved listing has a design, brief or
  // not. A fixture that never opens Listing Details still mounts the hook.
  fakeListings().getWorkspace.mockResolvedValue({
    shop_name: "Pine & Thread",
    storage_id: "workspace-1",
  });
  mockSeoReadiness({ ready: false, has_design: true, batch_pending: false, deploying: false });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

type User = ReturnType<typeof userEvent.setup>;

/** Another page, saying which address led to it. */
function Elsewhere({ page }: { page: string }) {
  const { pathname, search } = useLocation();
  return (
    <p>
      {page} at {pathname + search}
    </p>
  );
}

function openAt(path: string) {
  return renderAt(path, {
    "/listings": <Elsewhere page="listings" />,
    "/listings/new": <ListingEditorPage />,
    "/listings/:name": <ListingEditorPage />,
    "/listings/:name/images/:entryId": <ListingEditorPage />,
    "/listings/:name/:section": <ListingEditorPage />,
    "/listing-templates/new": <Elsewhere page="new template" />,
    "/batches/:id": <Elsewhere page="batch" />,
    "/batches/:id/review/:row?": <Elsewhere page="review" />,
  });
}

const HIKE = "/listings/take-a-hike";
const listed = (over: Partial<ListingDetail> = {}) =>
  fakeListings().getListing.mockResolvedValue(detail(over));
/** The server answers every save with `over`. */
const saves = (over: Partial<ListingDetail> = {}) =>
  fakeListings().patchListing.mockResolvedValue(detail(over));

/** `take-a-hike` with `over`, opened at `path` and loaded. */
async function openListing(over: Partial<ListingDetail> = {}, path = HIKE) {
  listed(over);
  const view = openAt(path);
  await screen.findByRole("heading", { name: "take-a-hike" });
  return view;
}

const press = async (name: string | RegExp, role = "button") =>
  fireEvent.click(await screen.findByRole(role, { name }));
const go = (tab: string) =>
  fireEvent.click(screen.getByRole("tab", { name: new RegExp(`^${tab}`) }));
const enter = async (label: string, value: string) =>
  fireEvent.change(await screen.findByLabelText(label), { target: { value } });
const confirmDialog = (name: string) =>
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name }));

async function editTitle(value = "Mine") {
  go("Listing Details");
  await enter("Title", value);
}

const designs = (...names: string[]) =>
  fakeListings().listListingDesigns.mockResolvedValue(
    names.map((name) => ({ name, file: `designs/${name}.png` })),
  );

const garmentColours = (colors: Record<string, "dark" | "light">) =>
  fakeListings().listGarmentProfiles.mockResolvedValue([
    {
      name: "comfort-colors-1717",
      sizes: ["S"],
      colors,
      color_hex: {},
      preview_template: "flat-lay-01",
    },
  ]);

const issue = (
  severity: Issue["severity"],
  tab: Issue["tab"],
  message: string,
  where = "Title",
): Issue => ({ severity, tab, where, message });

/** Opens the design picker from `button` and picks the design named like `pick`. */
async function pickDesign(user: User, button: RegExp, pick = /cosmic-cat/) {
  await user.click(await screen.findByRole("button", { name: button }));
  await user.click(await screen.findByRole("button", { name: pick }));
}

const tabLabels = () =>
  [...document.querySelectorAll(".tabs .line-tab")].map((tab) => tab.textContent);
const colorPrintsCard = () =>
  waitFor(() => must(document.querySelector<HTMLElement>(".color-prints")));

const TEE: TemplateSummary = {
  name: "tee",
  kind: "colour-matrix",
  colours: ["black", "moss", "ivory"],
  photos: [],
  has_config: true,
  labels: [],
  status: "calibrated",
  status_reason: null,
  width: 480,
  height: 576,
};

const inBatch = (reviewable = true) =>
  batches.getListingBatch.mockResolvedValue({
    batch_id: "b1",
    label: "heavyweight-tee · 27 Sep 11:42",
    row_id: "r1",
    reviewed: false,
    reviewable,
  });

const REASON = "media position 1 must be an image";
const refusesEdits = () => saves({ field_errors: { __root__: REASON } });

describe("ListingEditorPage", () => {
  it.each([
    ["with", HIKE, true],
    [
      "only once asked for, with the image editor over the page, not with",
      `${HIKE}/images/x`,
      false,
    ],
  ])("reads the tabs' catalogs %s the listing itself", async (_, path, beside) => {
    const listing = deferred<ListingDetail>();
    fakeListings().getListing.mockReturnValue(listing.promise);
    const paths = [
      "templates",
      "garment-profiles",
      "listing-designs",
      "listings/take-a-hike/batch",
    ];
    openAt(path);
    await waitFor(() => expect(fakeApi().sent("GET", "/api/listings/take-a-hike")).toHaveLength(1));
    await delivered();
    const asked = paths.map((each) => fakeApi().sent("GET", `/api/${each}`).length);
    expect(asked).toEqual(paths.map(() => (beside ? 1 : 0)));
    if (beside) expect(screen.getByRole("status")).toHaveTextContent("Loading");
  });

  it("opens the unsaved listing template from a saved listing, with no dialog (UI doc §1)", async () => {
    await openListing();
    // No batch made this one, so it offers neither batch action.
    expect(screen.queryByRole("button", { name: /Approve|Back to batch/ })).toBeNull();
    await press("Create listing template");
    const opened = "new template at /listing-templates/new?from_listing=take-a-hike";
    expect(await screen.findByText(opened)).toBeInTheDocument();
  });

  it.each([
    ["make a template from the file without it", "Create listing template"],
    ["go back to the batch without it", "Back to batch"],
  ])("stays with an edit the server will not write rather than %s", async (_, button) => {
    inBatch();
    refusesEdits();
    await openListing({}, `${HIKE}?batch=b1`);
    await editTitle("Refused");
    await press(button);
    expect(await screen.findByText(`Not saved — ${REASON}`)).toBeInTheDocument();
    expect(screen.queryByText(/ at \//)).toBeNull();
  });

  it.each([
    ["Listings", "", "listings at /listings"],
    ["its batch", "?batch=b1", "batch at /batches/b1"],
    ["the review, not the listing that is gone", "?review=b1%2Fr1", "review at /batches/b1/review"],
  ])(
    "asks, then deletes a never-pushed listing, unwritable edit and all, and leaves for %s",
    async (_, search, lands) => {
      const del = fakeListings().deleteListing.mockResolvedValue(null);
      refusesEdits();
      await openListing({ gestures: ["delete"] }, HIKE + search);
      await editTitle("Refused");
      await press("Delete");
      expect(screen.getByText("Are you sure you want to delete take-a-hike?")).toBeInTheDocument();
      confirmDialog("Delete");
      expect(await screen.findByText(lands)).toBeInTheDocument();
      expect(del).toHaveBeenCalledWith("take-a-hike");
    },
  );

  describe("opened from a batch (UI doc §8)", () => {
    it("approves the listing, and back, on the batch's row, then goes back to the batch", async () => {
      inBatch();
      const answer = (reviewed: boolean) =>
        ({ rows: [{ id: "r1", reviewed } as BatchRow] }) as BatchDetail;
      const mark = batches.setReviewed
        .mockResolvedValueOnce(answer(true))
        .mockResolvedValueOnce(answer(false));
      await openListing({}, `${HIKE}?batch=b1`);
      await press("Approve");
      const approved = await screen.findByRole("button", { name: "Approved" });
      expect(approved).toHaveAttribute("aria-pressed", "true");
      expect(approved).toHaveAttribute("title", "Take approval back");
      expect(mark).toHaveBeenCalledWith("b1", "r1", true);
      fireEvent.click(approved);
      const approve = await screen.findByRole("button", { name: "Approve" });
      expect(approve).toHaveAttribute("aria-pressed", "false");
      expect(mark).toHaveBeenLastCalledWith("b1", "r1", false);

      // In place of the breadcrumb, and named in its tooltip, so the identity row keeps its room.
      const back = screen.getByRole("button", { name: "Back to batch" });
      expect(back).toHaveAttribute("title", "Back to batch heavyweight-tee · 27 Sep 11:42");
      expect(screen.queryByText("Listings")).toBeNull();
      fireEvent.click(back);
      expect(await screen.findByText("batch at /batches/b1")).toBeInTheDocument();
    });

    it("offers Approve from anywhere, held while the batch still drafts, but Back only from it", async () => {
      inBatch(false);
      await openListing();
      expect(await screen.findByRole("button", { name: "Approve" })).toBeDisabled();
      expect(screen.queryByRole("button", { name: /Back to batch/ })).toBeNull();
    });

    it("pins Approve beside Deploy on a phone, not behind ⋯", async () => {
      onPhone();
      inBatch();
      await openListing({}, `${HIKE}?batch=b1`);
      const mark = await screen.findByRole("button", { name: "Approve" });
      expect(mark.closest("[aria-label='Listing actions']")).not.toBeNull();
      await press("More actions");
      const sheet = within(must(document.querySelector<HTMLElement>(".head-more__list")));
      expect(sheet.getByRole("button", { name: "Create listing template" })).toBeVisible();
      expect(sheet.queryByRole("button", { name: "Approve" })).toBeNull();
    });
  });

  describe("opened from the review of a batch", () => {
    beforeEach(() => inBatch());

    const AT = `${HIKE}?review=b1%2Fr1&image=tee-black`;
    const LISTING = "review at /batches/b1/review/r1?image=tee-black";

    it.each([
      [
        "the same listing with the same image",
        "?review=b1%2Fr1&image=tee-black",
        "r1?image=tee-black",
      ],
      ["the last screen", "?review=b1%2Fr1&end=1", "end"],
      ["the listing it names no image of", "?review=b1%2Fr1", "r1"],
      ["the review, when both are named", "?batch=b1&review=b1%2Fr1", "r1"],
    ])("goes back to %s, in place of the breadcrumb", async (_, search, to) => {
      await openListing({}, HIKE + search);
      expect(screen.queryByText("Listings")).toBeNull();
      await press("Back to review", "link");
      expect(await screen.findByText(`review at /batches/b1/review/${to}`)).toBeInTheDocument();
    });

    it("is a step back on a phone when the review is what the editor was opened over", async () => {
      onPhone();
      const { router } = await openListing();
      await act(() => router.navigate("/batches/b1/review/r1?image=tee-black"));
      await act(() => router.navigate(AT, { state: OVER_REVIEW }));
      await press("Back to review");
      expect(await screen.findByText(LISTING)).toBeInTheDocument();
      expect(router.state.historyAction).toBe("POP");
    });

    it.each(["&review=b1", "&review=b1/", "&review=/r1", "&review=", ""])(
      "takes %j for no review at all",
      async (search) => {
        await openListing({}, `${HIKE}?batch=b1${search}`);
        await screen.findByRole("button", { name: "Back to batch" });
        expect(screen.queryByText("Back to review")).toBeNull();
      },
    );

    describe.each(["Back to review", "the browser's Back"])("%s", (way) => {
      /** The listing opened by a link of the review, so the browser's Back leads there, left
       * with its title changed. */
      async function changeAndLeave() {
        listed();
        const { router } = openAt("/batches/b1/review/r1?image=tee-black");
        await act(() => router.navigate(AT));
        await screen.findByRole("heading", { name: "take-a-hike" });
        await editTitle();
        const link = screen.getByRole("link", { name: "Back to review" });
        await act(async () => {
          if (way === "Back to review") fireEvent.click(link);
          else void router.navigate(-1);
        });
        return router;
      }

      it("waits for what was changed to be saved", async () => {
        const saving = deferred<ListingDetail>();
        fakeListings().patchListing.mockReturnValue(saving.promise);
        await changeAndLeave();
        await waitFor(() => expect(fakeListings().patchListing).toHaveBeenCalled());
        expect(screen.queryByText(LISTING)).toBeNull();
        await act(async () => saving.resolve(detail()));
        expect(await screen.findByText(LISTING)).toBeInTheDocument();
      });

      it("stays, with the reason, when that can't be saved", async () => {
        refusesEdits();
        const router = await changeAndLeave();
        // In the head, and where the seller has scrolled to.
        expect(await screen.findAllByText(`Not saved — ${REASON}`)).toHaveLength(2);
        expect(router.state.location.pathname).toBe(HIKE);
        expect(screen.queryByText(LISTING)).toBeNull();
      });
    });

    it("goes back from a phone's image page, or stays there with the reason", async () => {
      onPhone();
      const tee = (colour: string) => ({ id: "tee-one", template: "tee", colour });
      refusesEdits();
      garmentColours({ black: "dark", moss: "dark" });
      fakeCalibrator().listTemplates.mockResolvedValue([{ ...TEE, colours: ["black", "moss"] }]);
      listed({ colors: ["black", "moss"], media: [tee("black")] });
      openAt(`${HIKE}/images/tee-one?review=b1%2Fr1&image=tee-one`);
      await screen.findByRole("dialog", { name: "Image 1 of 1" });
      await press("moss", "radio");
      await press("Back to review");
      expect(await screen.findByText(`Not saved — ${REASON}`)).toBeInTheDocument();

      saves({ media: [tee("moss")] });
      await press("Back to review");
      const listing = "review at /batches/b1/review/r1?image=tee-one";
      expect(await screen.findByText(listing)).toBeInTheDocument();
    });

    describe("on one of its images", () => {
      const media = TEE.colours.map((colour) => ({ id: `tee-${colour}`, template: "tee", colour }));
      const IMAGES = `${HIKE}/images?review=b1%2Fr1&image=tee-moss`;
      const foot = () => document.querySelector(".preview-foot");
      const showsColour = (colour: string) =>
        waitFor(() => expect(foot()).toHaveTextContent(`tee · ${colour}`));
      beforeEach(() => {
        sessionStorage.clear();
        vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
        fakeCalibrator().listTemplates.mockResolvedValue([TEE]);
      });

      it("shows it, whatever was shown last, then what is pointed at since, over tabs and a reload", async () => {
        const last = JSON.stringify({ kind: "template", template: "tee", colour: "ivory" });
        sessionStorage.setItem("editor-view:listing:take-a-hike:focus", last);
        const { router, unmount } = await openListing({ media }, IMAGES);
        await showsColour("moss");
        fireEvent.click(must(document.querySelectorAll<HTMLElement>(".rtile__face")[2]));
        await showsColour("ivory");
        go("Listing Details");
        go("Listing Images");
        await showsColour("ivory");
        expect(router.state.location.search).toBe("?review=b1%2Fr1&image=tee-moss");
        unmount();
        await openListing({ media }, IMAGES);
        await showsColour("ivory");
      });

      it("shows the first image for one that has left the gallery", async () => {
        await openListing({ media }, IMAGES.replace("tee-moss", "gone"));
        await waitFor(() => expect(foot()).toHaveTextContent("tee · black"));
      });
    });

    it("keeps the way back when the listing is renamed", async () => {
      const { router } = await openListing({}, AT.replace("?", "/images?"));
      fakeListings().renameListing.mockResolvedValue(detail({ name: "new-name" }));
      await press("Rename");
      const box = screen.getByRole("textbox", { name: "Listing name" });
      fireEvent.change(box, { target: { value: "new-name" } });
      fireEvent.keyDown(box, { key: "Enter" });
      const search = "?review=b1%2Fr1&image=tee-black";
      await waitFor(() =>
        expect(router.state.location).toMatchObject({
          pathname: "/listings/new-name/images",
          search,
        }),
      );
      expect(await screen.findByRole("link", { name: "Back to review" })).toBeInTheDocument();
    });

    it("hands the review what it saved, so it never shows or asks for what was there before", async () => {
      const lacks = (part: "title" | "other") => ({ part, where: "Details", message: "" });
      const versions = (scene: string) => ({ "tee-black": { scene, layered: null } });
      const black = { id: "tee-black", template: "tee", colour: "black" };
      const photo = (id: string) => ({ ...image("photo", id), id, entry: { ...black, id } });
      const moth = reviewListing("moth", {
        row: "r1",
        name: "take-a-hike",
        title: "",
        blocked: [lacks("title"), lacks("other")],
        images: [photo("tee-black"), photo("taken-out")],
        flags: [{ image: "tee-black", changed: false }],
        picture_versions: versions("before"),
      });
      const fern = reviewListing("fern");
      const { queryKey } = reviewQuery("b1");
      queryClient.setQueryData(queryKey, review([moth, fern]));
      const { etsy } = detail();
      const description = { ...etsy.description, lead: "Written now." };
      saves({
        media: [black],
        picture_versions: versions("after"),
        etsy: { ...etsy, title: "Mine", tags: ["a new one"], description },
      });
      await openListing({ media: [black], picture_versions: versions("before") }, AT);
      await editTitle();
      await press("Back to review", "link");
      await screen.findByText(LISTING);
      expect(queryClient.getQueryData<BatchReview>(queryKey)?.listings).toEqual([
        {
          ...moth,
          title: "Mine",
          lead: "Written now.",
          tags: ["a new one"],
          blocked: [lacks("other")],
          images: [photo("tee-black")],
          flags: [{ image: "tee-black", changed: true }],
          picture_versions: versions("after"),
        },
        fern,
      ]);
    });
  });

  describe("lifecycle actions", () => {
    it.each([
      ["none", {}, []],
      [
        "Retire and Renew",
        { status: "inactive", gestures: ["retire", "renew"] },
        ["Retire", "Renew"],
      ],
    ] as const)("offers exactly the gestures the server serves: %s", async (_, over, offered) => {
      await openListing({ ...over, gestures: [...(("gestures" in over && over.gestures) || [])] });
      await screen.findByRole("button", { name: "Create listing template" });
      const all = ["Delete", "Mark for deletion", "Retire", "Un-retire", "Cancel", "Renew"];
      expect(all.filter((name) => screen.queryByRole("button", { name }))).toEqual(offered);
    });

    it("marks a pushed listing for deletion and offers the undo in place", async () => {
      const marked = { status: "pending-delete", gestures: ["cancel"] };
      fakeListings().deleteListing.mockResolvedValue(marked as unknown as ListingSummary);
      await openListing({ printify_product_id: "p1", gestures: ["delete"] });
      await press("Mark for deletion");
      confirmDialog("Mark for deletion");
      expect(await screen.findByRole("button", { name: "Undo mark for deletion" })).toBeVisible();
      expect(screen.getByText("Pending delete")).toBeInTheDocument();
    });

    it("keeps the delete confirmation on screen after the phone's ⋯ sheet closes", async () => {
      onPhone();
      await openListing({ printify_product_id: "p1", gestures: ["delete"] });
      await press("More actions");
      await press("Mark for deletion");
      const confirm = await screen.findByRole("dialog", { name: /deletion/i });
      expect(confirm.closest("[hidden]")).toBeNull();
    });

    it("sends a retire as an edit to lifecycle, straight away", async () => {
      const patch = saves({ status: "pending-retire", gestures: ["un-retire"] });
      await openListing({ status: "live", etsy_listing_id: 555, gestures: ["retire"] });
      await press("Retire");
      expect(await screen.findByRole("button", { name: "Un-retire" })).toBeInTheDocument();
      const retired = expect.objectContaining({ lifecycle: "retired" });
      expect(patch).toHaveBeenCalledWith("take-a-hike", retired);
    });
  });

  it("opens on Variants, and saves a pending edit when switching tabs", async () => {
    const patch = saves();
    const { container } = await openListing({
      resolved_prices: [{ size: "S", amount: "349 NOK" }],
    });
    expect(screen.getByLabelText("Garment profile")).toBeInTheDocument();
    expect(tabLabels()).toEqual(["Variants", "Pricing", "Listing Images", "Listing Details"]);
    expect(container.querySelector(".page-head .tag-accent")).toBeNull();

    await editTitle("Take A Hike Tee");
    expect(screen.queryByLabelText("Plan")).toBeNull();
    go("Pricing");
    expect(screen.getByLabelText("Plan")).toBeInTheDocument();
    expect(screen.getByLabelText("Price for size S")).toBeInTheDocument();
    expect(screen.queryByLabelText("Title")).toBeNull();
    const etsy = { title: "Take A Hike Tee" };
    await waitFor(() => expect(patch).toHaveBeenCalledWith("take-a-hike", { etsy }));
  });

  it.each([
    ["pricing", "Pricing"],
    ["design", "Variants"],
  ])("opens a /%s address on %s (phone listing editor, plan P3)", async (section, tab) => {
    await openListing({}, `${HIKE}/${section}`);
    expect(screen.getByRole("tab", { name: tab })).toHaveAttribute("aria-selected", "true");
    if (tab === "Pricing") expect(await screen.findByLabelText("Plan")).toBeInTheDocument();
  });

  /* The plan may mention Etsy stripping audio, and ImagesTab can show the note beside the
     focused clip. It is not an editor-wide warning. */
  const AUDIO = issue("info", "images", "sound is stripped", "Clip");
  const NO_TAGS = issue("warn", "details", "no tags", "Tags");
  const BLOCK = issue("block", "details", "still <generate>");
  it.each([
    [
      "warnings alongside the blocks",
      [BLOCK, NO_TAGS, issue("warn", "images", "ivory uncovered", "Swatches")],
      "1 to fix before deploying · 2 other warnings",
    ],
    ["warnings alone when nothing blocks", [NO_TAGS, AUDIO], "1 warning"],
    [
      "several blocking problems",
      [BLOCK, issue("block", "images", "b", "Media")],
      "2 to fix before deploying",
    ],
    ["nothing for an audio note alone", [AUDIO], null],
  ])("summarises %s in the issues banner", async (_, issues, says) => {
    await openListing({ issues });
    if (says === null) expect(document.querySelector(".issues")).toBeNull();
    else {
      expect(screen.getByText(says)).toBeInTheDocument();
      expect(screen.getByText(must(issues[0]).message)).toBeInTheDocument();
    }
    expect(screen.queryByText(AUDIO.message)).toBeNull();
  });

  /* None of these stops the save, so an error's red circle told a seller their work was refused.
     A blocker wears the warning icon like everything else, and says what it stops in words. */
  it("presents blockers as warnings, on the row and the tab that owns it, and Fix goes there", async () => {
    const colours = issue("block", "variants", "no colours", "Colours");
    const { container } = await openListing({ issues: [BLOCK, NO_TAGS, colours] });
    expect(container.querySelector(".issue--block")).toBeNull();
    expect(container.querySelectorAll(".issue--warn")).toHaveLength(3);
    expect(screen.getAllByText("Prevents deploying")).toHaveLength(2);
    expect(tabLabels()).toEqual(["Variants1", "Pricing", "Listing Images", "Listing Details2"]);
    expect(container.querySelectorAll(".tab-badge--warn")).toHaveLength(2);
    // The tab already open has nowhere to go.
    expect(screen.getAllByText("Below")).toHaveLength(1);
    expect(screen.queryByLabelText("Title")).toBeNull();
    await press("Fix: still <generate>");
    expect(screen.getByLabelText("Title")).toBeInTheDocument();
  });

  /* Interactions, *Position outside the limits*: a key naming a template not in `media:` has no
     stage to fix it on, so its row removes it. */
  it("removes a template position no stage can show from its banner row", async () => {
    const corner = (x: number, y: number) => ({ x, y });
    const kept = {
      bounding_box: [corner(10, 20), corner(110, 20), corner(110, 220), corner(10, 220)],
    } as NonNullable<ListingDetail["template_positions"]>[string];
    const outside = (name: string, message: string) => {
      const key = `template_positions.${name}`;
      return issue("block", "images", `take-a-hike: ${key} ${message}`, key);
    };
    const patch = saves();
    await openListing({
      template_positions: { "old-scene": kept, kept },
      issues: [
        outside("old-scene", "names a template that is not in media"),
        outside("kept", "has rotation 18°; the limit is ±15°"),
      ],
    });
    expect(screen.queryByRole("button", { name: "Remove template_positions.kept" })).toBeNull();
    await press("Remove template_positions.old-scene");
    const template_positions = { kept };
    await waitFor(() => expect(patch).toHaveBeenCalledWith("take-a-hike", { template_positions }));
  });

  /* ADR-0003: a pick on a listing whose brief is empty arms the chain; the save that follows
     fires it. The server writes the drafted brief, so the field fills in without another save. */
  it("saves a picked design, keeping the listing's name, and runs the AI chain on it", async () => {
    const design = { default: "designs/cosmic-cat.png" };
    const { user, advance } = controlledClock();
    designs("take-a-hike", "cosmic-cat");
    const patch = saves({ design });
    await openListing();
    await pickDesign(user, /Change design/);
    await advance(AUTOSAVE_DEBOUNCE_MS);
    expect(patch).toHaveBeenCalledWith("take-a-hike", { design });
    expect(fakeListings().renameListing).not.toHaveBeenCalled();
    expect(screen.getByRole("heading", { name: "take-a-hike" })).toBeInTheDocument();

    expect(runs.start).toHaveBeenCalledWith("take-a-hike", { draftBrief: true });
    await waitFor(() => expect(runs.streams).toHaveLength(1));
    runs.emit(stepEvent("brief", "active", "Reading cosmic-cat.png"));
    expect(screen.getByText("Drafting brief…")).toBeInTheDocument();
    // Up at the moment the run starts, with the details tab unmounted, and portaled to the
    // document, so leaving a tab does not take it along.
    const notice = "AI Mode is writing a title, tags and a description from this design.";
    for (const tab of ["Variants", "Pricing", "Listing Images", "Listing Details"]) {
      go(tab);
      const toast = screen.getByText(notice).closest(".ai-auto-toast");
      expect(toast?.parentElement).toBe(document.body);
    }
    runs.emit(briefEvent("A cat in a spacesuit."), stepEvent("brief", "done"));
    expect(screen.getByLabelText("Brief")).toHaveValue("A cat in a spacesuit.");
    expect(patch).toHaveBeenCalledTimes(1);
  });

  describe("the design switch", () => {
    const PROOFS = [{ model: "nano-banana-2.1" }, { model: "gpt-image-2" }];
    const PHOTO = {
      id: "photo",
      type: "photo" as const,
      label: "Photo",
      fills: "subject",
      options: [],
      required: true,
    };
    const SETUP = {
      brief: "A woodcut badge of the {subject}.",
      style_reference: null,
      messages: {},
      questions: [PHOTO],
      proofs: PROOFS,
      proof_mockup: null,
    };
    const CUSTOM = { kind: "custom", design: {}, custom: SETUP } as const;
    const strip = () => document.querySelector(".design-strip");
    const radio = (name: string) =>
      within(screen.getByRole("radiogroup", { name: "Where the design comes from" })).getByRole(
        "radio",
        { name },
      );

    const withSamples = (count: number, made_at = "2026-12-01T10:00:00Z") =>
      fakeSamples().listSamples.mockResolvedValue({
        max_spend: "5",
        run: null,
        thread: null,
        samples: Array.from({ length: count }, (_, i) => ({
          id: `s${i + 1}`,
          label: `Sample ${i + 1}`,
          answers: {},
          proofs: [{ id: "v1", model: "gpt-image-2", made_at, role: "candidate" as const }],
          saved_at: made_at,
        })),
      });

    it("gives a custom listing its own tabs, badge and tag, without the design strip", async () => {
      withSamples(0);
      const missing = issue("block", "customisation", "Style reference not found", "Style");
      const { container } = await openListing({ ...CUSTOM, issues: [missing] });
      const both = ["Customisation1", "Buyer messages"];
      expect(tabLabels()).toEqual(
        ["Variants", "Pricing", "Listing Images", "Listing Details"].concat(both),
      );
      expect(container.querySelector(".page-head .tag-accent")).toHaveTextContent("Custom");
      expect(strip()).toBeNull();
      fireEvent.click(must(container.querySelectorAll<HTMLElement>(".tabs .line-tab")[4]));
      expect(await screen.findByRole("region", { name: "Buyer questions" })).toBeInTheDocument();
    });

    it("reads the listing again once its samples' proofs were made again under the same ids", async () => {
      withSamples(1);
      await openListing(CUSTOM);
      expect(await screen.findByText("1 sample")).toBeInTheDocument();
      go("Pricing");
      await waitFor(() => expect(fakeSamples().listSamples).toHaveBeenCalledTimes(2));
      expect(fakeListings().getListing).toHaveBeenCalledTimes(1);
      withSamples(1, "2026-12-02T10:00:00Z");
      go("Listing Images");
      await waitFor(() => expect(fakeListings().getListing).toHaveBeenCalledTimes(2));
    });

    it("reads the listing again once a picture file was replaced", async () => {
      await openListing();
      act(() => assetsChanged());
      await waitFor(() => expect(fakeListings().getListing).toHaveBeenCalledTimes(2));
    });

    it("turns a stock listing to designed per order with the default proofs", async () => {
      withSamples(0);
      const patch = fakeListings().patchListing.mockImplementation(async (_name, body) =>
        detail(body as Partial<ListingDetail>),
      );
      await openListing();
      expect(strip()).not.toBeNull();
      fireEvent.click(radio("Designed per order"));
      await waitFor(() => expect(tabLabels()).toContain("Customisation"));
      const custom = expect.objectContaining({ proofs: PROOFS });
      expect(patch).toHaveBeenCalledWith("take-a-hike", { kind: "custom", custom });
      expect(strip()).toBeNull();
      await press("Set up in Customisation");
      expect(await screen.findByRole("region", { name: "Buyer questions" })).toBeInTheDocument();
    });

    it("asks before printing one design file again, and keeps the setup", async () => {
      withSamples(3);
      const patch = saves({ kind: "stock", custom: SETUP });
      await openListing(CUSTOM);
      expect(await screen.findByText("3 samples")).toBeInTheDocument();
      fireEvent.click(radio("One design file"));
      const dialog = screen.getByRole("dialog", { name: "Print one design file instead?" });
      expect(dialog).toHaveTextContent(
        "The style, the 1 buyer question and the 3 samples stay with the listing, unused",
      );
      confirmDialog("Cancel");
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(patch).not.toHaveBeenCalled();

      fireEvent.click(radio("One design file"));
      await press("Use one design file");
      await waitFor(() => expect(tabLabels()).not.toContain("Customisation"));
      expect(patch).toHaveBeenCalledWith("take-a-hike", { kind: "stock" });
    });

    it("prints one design file again without asking when nothing was set up", async () => {
      withSamples(0);
      const patch = saves({ kind: "stock" });
      await openListing({ ...CUSTOM, custom: { ...SETUP, brief: "", questions: [] } });
      expect(await screen.findByText("No samples yet")).toBeInTheDocument();
      fireEvent.click(radio("One design file"));
      expect(screen.queryByRole("dialog")).toBeNull();
      await waitFor(() => expect(patch).toHaveBeenCalledWith("take-a-hike", { kind: "stock" }));
    });

    it("locks the switch once the listing deployed as its kind", async () => {
      const reason = "Deployed with one design file, so it stays one.";
      await openListing({ kind_locked: true, kind_lock_reason: reason });
      expect(radio("Designed per order")).toBeDisabled();
      expect(radio("Designed per order")).toHaveAttribute("title", reason);
    });
  });

  /* Interactions §10: the fix for an empty slot is one click from where the seller notices it. */
  it("opens a slot's Recent designs from the card under the Variants stage", async () => {
    garmentColours({ black: "dark", ivory: "light" });
    const scrollTo = vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
    const design = { "on-light": null, "on-dark": "designs/x.png" };
    await openListing({ colors: ["ivory"], design });
    const card = within(await colorPrintsCard());
    fireEvent.click(card.getByRole("button", { name: "Choose design for light shirts" }));
    expect(screen.getByText("Recent designs for light shirts")).toBeInTheDocument();
    expect(scrollTo).toHaveBeenCalled();
  });

  /* Interactions Part 2 §1: the names in "Also printing their own design" preview the colour,
     so the previewed colour is the shell's. */
  it("previews a colour named in the strip's own-design line, from any tab", async () => {
    garmentColours({ black: "dark", moss: "dark" });
    const design = { default: "designs/take-a-hike.png", moss: "designs/moss.png" };
    await openListing({ colors: ["black", "moss"], design });
    await screen.findByText(/Also printing their own design:/);
    go("Listing Details");
    await press("Moss");
    expect(await colorPrintsCard()).toHaveTextContent("Moss prints moss");
    expect(screen.getByText("moss").closest(".color-row")).toHaveClass("color-row--selected");
  });

  it.each<[string, Partial<ListingDetail>, [string, string][]]>([
    ["nothing for a draft", { status: "draft" }, []],
    [
      "a live listing's own Etsy editor",
      { status: "live", etsy_listing_id: 4572960161 },
      [["Etsy", "https://www.etsy.com/your/shops/me/listing-editor/edit/4572960161"]],
    ],
    [
      "a Printify product alone",
      { status: "deployed", printify_product_id: "6aa3" },
      [["Printify", "https://printify.com/app/product-details/6aa3"]],
    ],
  ])("opens elsewhere: %s", async (_, over, links) => {
    await openListing(over);
    if (links.length > 0) await press("Open in");
    else {
      expect(screen.getByText("Draft")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Open in" })).toBeNull();
    }
    const items = screen
      .queryAllByRole("menuitem")
      .map((a) => [a.textContent, a.getAttribute("href")]);
    expect(items).toEqual(links.map(([name, href]) => [expect.stringContaining(name), href]));
  });

  it("goes back to the listings page when the breadcrumb is clicked", async () => {
    await openListing();
    fireEvent.click(screen.getByText("Listings"));
    expect(await screen.findByText("listings at /listings")).toBeInTheDocument();
  });

  it("reports a load failure, and keeps it up until another listing has loaded", async () => {
    const other = deferred<ListingDetail>();
    fakeListings().getListing.mockImplementation((name) =>
      name === "gone" ? Promise.reject(new Error("404")) : other.promise,
    );
    const { router } = openAt("/listings/gone");
    const failure = await screen.findByText("failed to load listing gone");
    await act(() => router.navigate(HIKE));
    expect(failure).toBeInTheDocument();
    await act(async () => other.resolve(detail()));
    expect(screen.queryByText("failed to load listing gone")).toBeNull();
  });
});

describe("ListingEditorPage at /listings/new", () => {
  const draft = (design: DesignMap = {}) =>
    detail({ name: "", garment_profile: "", design, colors: [], prices: {}, media: [] });

  /** A new draft holding `design`, whose picker offers `cosmic-cat`. */
  async function openDraft(design: DesignMap = {}) {
    fakeListings().getListingDraft.mockResolvedValue(draft(design));
    fakeListings().describeListingDraft.mockResolvedValue(draft(design));
    designs("cosmic-cat");
    const clock = controlledClock();
    openAt("/listings/new");
    await screen.findByLabelText("Listing name");
    return clock;
  }

  const creates = (over: Partial<ListingDetail> = { name: "cosmic-cat" }) =>
    fakeListings().createListing.mockResolvedValue(detail(over));

  /** The pick, dispatched rather than clicked: a real click elsewhere blurs the name field,
   * and blur commits the name. */
  async function pickForAllShirts() {
    await press(/Choose design for all shirts/);
    await press(/cosmic-cat/);
  }

  it("opens the editor itself, on a draft, saying what stands between it and a file", async () => {
    await openDraft();
    // The same editor, not a second form: the tabs are right there.
    expect(screen.getByLabelText("Garment profile")).toBeInTheDocument();
    expect(screen.getByText("Not saved — use the pencil to name this listing")).toBeInTheDocument();
    // Nothing to act on before the listing exists.
    expect(screen.queryByRole("button", { name: "Create listing template" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Actions" })).toBeNull();
  });

  it("opens on a custom draft from ?kind=custom, or explains one that cannot be started", async () => {
    const start = fakeListings().getListingDraft.mockResolvedValue(refusal(422, "nope"));
    openAt("/listings/new?kind=custom");
    expect(await screen.findByText("could not start a new listing")).toBeInTheDocument();
    expect(start).toHaveBeenCalledWith("custom");
  });

  it("naming it creates it and replaces the route with the real editor", async () => {
    const create = creates({ name: "my-shirt" });
    await openDraft();
    await enter("Listing name", "my-shirt");
    fireEvent.keyDown(screen.getByLabelText("Listing name"), { key: "Enter" });
    expect(await screen.findByRole("heading", { name: "my-shirt" })).toBeInTheDocument();
    expect(create).toHaveBeenCalledTimes(1);
    // The listing rode along in the navigation: the new route mounts a fresh
    // editor, and making it re-fetch would open a window for a GET to answer
    // with a document older than the create that just landed.
    expect(fakeListings().getListing).not.toHaveBeenCalled();
  });

  /* ADR-0003: the pick arms the AI chain before the draft has a name, and the create that names
     it is the save that fires it. The design is in the document that created it, not in a
     follow-up patch. */
  it("takes its name from the design's filename when it has none, keeping the AI chain armed", async () => {
    const design = { default: "designs/cosmic-cat.png" };
    const create = creates({ name: "cosmic-cat", design });
    await openDraft();
    await pickForAllShirts();
    expect(await screen.findByRole("heading", { name: "cosmic-cat" })).toBeInTheDocument();
    expect(create).toHaveBeenCalledTimes(1);
    expect(create.mock.calls[0]?.[0]).toMatchObject({ name: "cosmic-cat", document: { design } });
    await waitFor(() =>
      expect(runs.start).toHaveBeenCalledWith("cosmic-cat", { draftBrief: true }),
    );
  });

  /* A create is refused until the document validates -- no price source, usually. The server
     answers with the empty draft back, and the reasons; the seller must not watch the name field
     stay empty, then find the listing suddenly called something nobody typed. */
  it("shows the picked name even while the listing still cannot be written", async () => {
    creates({ name: "", field_errors: { pricing_plan: "no price source" } });
    await openDraft();
    await pickForAllShirts();
    expect(await screen.findByRole("heading", { name: "cosmic-cat" })).toBeInTheDocument();
  });

  it("keeps a name the seller already typed, even if the design is picked after", async () => {
    const create = creates({ name: "my-shirt" });
    const patch = saves({ name: "my-shirt" });
    const { user, advance } = await openDraft();
    await user.type(screen.getByLabelText("Listing name"), "my-shirt{Enter}");
    await screen.findByRole("heading", { name: "my-shirt" });
    await pickDesign(user, /Change design for all shirts/);
    await advance(AUTOSAVE_DEBOUNCE_MS);
    expect(patch).toHaveBeenCalled();
    expect(create).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("heading", { name: "my-shirt" })).toBeInTheDocument();
  });

  const LIGHT_HOLDS = { "on-light": "designs/light-ink.png", "on-dark": null };
  it.each<[string, DesignMap, string, RegExp]>([
    ["over a name part-way through being typed", {}, "my-shi", /for all shirts/],
    ["while the light slot holds the representative", LIGHT_HOLDS, "", /for dark shirts/],
  ])("is not named after the picked file %s", async (_, design, typed, slot) => {
    const { user, advance } = await openDraft(design);
    if (typed) await user.type(screen.getByLabelText("Listing name"), typed);
    // Dispatched: see `pickForAllShirts`.
    await press(new RegExp(`Choose design ${slot.source}`));
    await press(/cosmic-cat/);
    await advance(AUTOSAVE_DEBOUNCE_MS);
    expect(fakeListings().describeListingDraft).toHaveBeenCalled();
    expect(fakeListings().createListing).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Listing name")).toHaveValue(typed);
    // The unnamed draft's pending edit is described on unmount, which must come before the
    // shared `afterEach` restores the mocks.
    cleanup();
  });

  it("takes the name of the dark-shirt file when that becomes the representative", async () => {
    const create = creates();
    const { user, advance } = await openDraft({ "on-light": null, "on-dark": null });
    await pickDesign(user, /Choose design for dark shirts/);
    await advance(AUTOSAVE_DEBOUNCE_MS);
    expect(create).toHaveBeenCalledTimes(1);
    expect(create.mock.calls[0]?.[0].name).toBe("cosmic-cat");
  });
});

/* Spec, *Representative artwork*; interactions Part 1 §2-§7 and Part 2 §3: only a change to the
   first non-null of default, on-light, on-dark arms the chain. The alternate slot and a colour's
   own design are print treatment, not a new listing concept. */
describe("ListingEditorPage's AI chain follows the representative artwork (PRD 68)", () => {
  const LIGHT = "designs/light-ink.png";
  const DARK = "designs/dark-ink.png";
  const COSMIC = "designs/cosmic-cat.png";
  const PAIR = { "on-light": LIGHT, "on-dark": DARK };

  const pick = (button: RegExp) => (user: User) => pickDesign(user, button);
  const split = async (user: User) =>
    user.click(
      await screen.findByRole("button", { name: "Use different designs on light & dark shirts" }),
    );
  const backToOne = (keep: RegExp) => async (user: User) => {
    const button = (name: string) => screen.findByRole("button", { name });
    await user.click(await button("Use one design for all shirts"));
    await user.click(screen.getByRole("radio", { name: keep }));
    await user.click(await button("Use one design"));
  };

  it.each<[string, DesignMap, (user: User) => Promise<void>, boolean, DesignMap?]>([
    ["arms on a pick for the light slot, the representative", PAIR, pick(/design for light/), true],
    [
      "does not arm on a pick for the dark slot while the light slot holds a file",
      PAIR,
      pick(/design for dark/),
      false,
      { "on-light": LIGHT, "on-dark": COSMIC },
    ],
    [
      "arms on a pick for the dark slot when it is the only base file",
      { "on-light": null, "on-dark": DARK },
      pick(/design for dark/),
      true,
    ],
    [
      "does not arm on a colour's own design",
      { default: LIGHT },
      pick(/design for Moss/),
      false,
      { default: LIGHT, moss: COSMIC },
    ],
    [
      "does not arm on splitting, which keeps the light slot's file",
      { default: LIGHT },
      split,
      false,
    ],
    [
      "does not arm on splitting an empty design, which leaves both slots null",
      {},
      split,
      false,
      { "on-light": null, "on-dark": null },
    ],
    ["arms when going back to the dark-shirt file", PAIR, backToOne(/dark-ink/), true],
    [
      "does not arm when going back to the light-shirt file, already the representative",
      PAIR,
      backToOne(/light-ink/),
      false,
      { default: LIGHT },
    ],
  ])("%s", async (_, design, change, arms, saved) => {
    designs("light-ink", "dark-ink", "cosmic-cat");
    garmentColours({ black: "dark", moss: "dark" });
    listed({ design, colors: ["black", "moss"] });
    const { user, advance } = controlledClock();
    const write = deferred<ListingDetail>();
    const patch = fakeListings().patchListing.mockReturnValue(write.promise);
    openAt(HIKE);
    await change(user);

    // The debounce has run out, the one save it sent has landed with what it sent, and
    // whatever that save would fire has had its turn.
    await advance(AUTOSAVE_DEBOUNCE_MS);
    expect(patch).toHaveBeenCalledTimes(1);
    const body = must(patch.mock.calls[0])[1] as { design: DesignMap };
    await act(async () => write.resolve(detail({ design: body.design })));
    if (saved !== undefined) expect(body).toEqual({ design: saved });
    expect(runs.start.mock.calls).toEqual(arms ? [["take-a-hike", { draftBrief: true }]] : []);
  });
});

describe("ListingEditorPage renaming", () => {
  async function renameTo(name: string) {
    await openListing();
    fireEvent.doubleClick(screen.getByRole("heading", { name: "take-a-hike" }));
    await enter("Listing name", name);
    fireEvent.keyDown(screen.getByLabelText("Listing name"), { key: "Enter" });
  }

  it("double-clicking the title renames the listing and follows it to the new URL", async () => {
    const rename = fakeListings().renameListing.mockResolvedValue(detail({ name: "hike-away" }));
    await renameTo("hike-away");
    expect(await screen.findByRole("heading", { name: "hike-away" })).toBeInTheDocument();
    expect(rename).toHaveBeenCalledWith("take-a-hike", "hike-away");
  });

  it("a refused rename says so and leaves the listing where it was", async () => {
    fakeListings().renameListing.mockResolvedValue(refusal(409, "taken is already a listing"));
    await renameTo("taken");
    const says = await screen.findByText(/already a listing called/i);
    expect(says.closest('[role="alert"]')).not.toBeNull();
  });

  it("stays on the tab it was on after a refresh, and opens another listing on Variants", async () => {
    fakeListings().getListing.mockImplementation(async (name) => detail({ name }));
    const first = openAt(HIKE);
    fireEvent.click(await screen.findByText("Listing Images"));
    expect(await screen.findByText("Add media")).toBeInTheDocument();
    first.unmount();
    const again = openAt(HIKE);
    expect(await screen.findByText("Add media")).toBeInTheDocument();
    again.unmount();
    openAt("/listings/other-shirt");
    await screen.findByRole("heading", { name: "other-shirt" });
    expect(screen.queryByText("Add media")).toBeNull();
  });
});
