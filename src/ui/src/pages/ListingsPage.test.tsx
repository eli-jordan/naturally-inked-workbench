import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useLocation, useParams } from "react-router-dom";
import { conflict, type FakeRuns, fakeRuns } from "../test/runs";
import type { ListingDetail, ListingSummary } from "../types";
import { deferred, must, runSummary } from "../test/helpers";
import { listingSummary, fakeListings } from "../test/listings";
import { refusal } from "../test/api";
import { choiceTexts, pickFilter } from "../test/filters";
import { orderRow, serveOrders } from "../test/orders";
import { ListingsPage } from "./ListingsPage";
import { renderAt } from "../test/router";

function Probe({ label }: { label: string }) {
  return <p>{`${label} ${useLocation().search}`}</p>;
}

function EditorStub() {
  const { name } = useParams();
  return <p>editor for {name}</p>;
}

/* A listing's name appears twice in its row -- once as the link, once inside
   the hover card -- so every query for "the row for X" goes through the link,
   which is unique and is the affordance a user actually clicks. */
const findRowLink = (name: string) => screen.findByRole("button", { name });
const queryRowLink = (name: string) => screen.queryByRole("button", { name });
const rowOf = (name: string) => must(must(queryRowLink(name)).closest("tr"));
const rowFor = (name: string) => within(rowOf(name));

const renderPage = () =>
  renderAt("/listings", {
    "/listings": <ListingsPage />,
    "/listings/deploy/:runId": <p>batch review route</p>,
    "/listings/new": <Probe label="new-listing page" />,
    "/orders": <Probe label="orders page" />,
    "/listings/:name": <EditorStub />,
  });

type Row = Partial<ListingSummary> & { name: string };

/** The page over the listings given, once they are there. */
async function openWith(...rows: [Row, ...Row[]]) {
  fakeListings().listListings.mockResolvedValue(rows.map((row) => listingSummary(row)));
  const view = renderPage();
  await findRowLink(rows[0].name);
  return view;
}

const pressIn = (row: string, name: string) =>
  fireEvent.click(rowFor(row).getByRole("button", { name }));

afterEach(() => {
  vi.restoreAllMocks();
});

let runs: FakeRuns;

beforeEach(() => {
  runs = fakeRuns();
});

describe("ListingsPage", () => {
  it("mounts the batch candidate control and navigates to a fresh workspace plan", async () => {
    const listings = ["dirty-shirt", "new-shirt"];
    runs.create.mockResolvedValue(runSummary({ id: "batch-1", scope: "workspace", listings }));
    await openWith(
      { name: "new-shirt", status: "draft", etsy_listing_id: null, deploy: "add" },
      { name: "dirty-shirt", status: "dirty", deploy: "edit" },
    );
    const deploy = screen.getByRole("button", { name: /Deploy changes/ });
    expect(deploy).toHaveAccessibleName("Deploy changes: 1 to add, 1 to edit");
    fireEvent.click(deploy);
    expect(await screen.findByText("batch review route")).toBeInTheDocument();
    const plan = { kind: "plan", scope: "workspace", publish: false };
    expect(runs.create).toHaveBeenCalledWith(plan);
  });

  it("opens the workspace run named by a conflict instead of retrying", async () => {
    runs.create.mockResolvedValue(conflict("batch-2"));
    await openWith({ name: "new-shirt" });
    fireEvent.click(screen.getByRole("button", { name: /Deploy changes/ }));
    expect(await screen.findByText("batch review route")).toBeInTheDocument();
  });

  it.each([
    ["planning", "Planning… · View batch progress →"],
    ["applying", "Deploying… · View batch progress →"],
    ["applied", "Deployed ✓ · View batch result →"],
    ["failed", "Deploy failed · View batch result →"],
    ["stale", "Deploy failed · View batch result →"],
  ] as const)("offers a workspace run in %s, or its unseen result", async (phase, name) => {
    const planning = phase === "planning";
    runs.latest.mockResolvedValue(
      runSummary({
        id: "batch-3",
        kind: planning ? "plan" : "apply",
        scope: "workspace",
        listings: ["new-shirt"],
        phase,
        seen: false,
        finished: !planning && phase !== "applying",
        reviewed_run_id: planning ? null : "batch-plan",
      }),
    );
    await openWith({ name: "new-shirt" });
    expect(await screen.findByRole("button", { name })).toBeInTheDocument();
  });

  it("shows each listing's artwork, garment, status and issues, with the rest on a hover card", async () => {
    await openWith(
      { name: "take-a-hike", design: "mountain-sunset", colour_count: 4, status: "live" },
      { name: "two-inks", design: null, colour_count: 1, issue_counts: { block: 2, warn: 0 } },
    );
    // Queried by tag, not by role: the thumbnail is decorative (`alt=""`,
    // the row's name is right beside it), so it deliberately has no role.
    expect(rowOf("take-a-hike").querySelector("img")).toHaveAttribute(
      "src",
      "/api/files/designs/shop/mountain-sunset?thumbnail=1",
    );
    expect(rowOf("two-inks").querySelector("img")).toBeNull();
    expect(rowFor("two-inks").getByText("2")).toBeInTheDocument();
    const hint = "Never applied, or edited since the last apply and not yet on Etsy";
    expect(rowFor("two-inks").getAllByText(hint)).not.toHaveLength(0);

    /* Revealed on hover by CSS alone (no JS state), so what is asserted here
       is that the card's *content* is on the row -- the artwork, the garment
       and the colour count the table has no column for. That it appears on
       hover is a CSS rule, checked in the browser layer. */
    const card = (name: string) =>
      within(must(rowOf(name).querySelector<HTMLElement>(".listing-popup")));
    for (const text of ["4 colours", "comfort-colors-1717", "Live"])
      expect(card("take-a-hike").getByText(text)).toBeInTheDocument();
    expect(card("two-inks").getByText("1 colour")).toBeInTheDocument();
  });

  it("links a row's open-on menu at the listing and product themselves, until clicked away", async () => {
    const printify_product_id = "6aa332559f8d2ff30103b4c9";
    await openWith(
      { name: "live-one", status: "live", etsy_listing_id: 4572960161, printify_product_id },
      { name: "draft-one", status: "draft" },
    );
    const menu = "Open in Etsy or Printify";
    expect(rowFor("draft-one").queryByRole("button", { name: menu })).not.toBeInTheDocument();
    pressIn("live-one", menu);
    const items = rowFor("live-one").getAllByRole("menuitem");
    expect(items.map((item) => [item.textContent, item.getAttribute("href")])).toEqual([
      [
        expect.stringContaining("Open in Etsy"),
        "https://www.etsy.com/your/shops/me/listing-editor/edit/4572960161",
      ],
      [
        expect.stringContaining("Open in Printify"),
        `https://printify.com/app/product-details/${printify_product_id}`,
      ],
    ]);
    expect(items[0]).toBeVisible();
    fireEvent.mouseDown(document.body);
    expect(rowFor("live-one").queryByRole("menuitem")).not.toBeInTheDocument();
  });

  it("filters by status from the search's filters, and by the search box", async () => {
    await openWith(
      { name: "draft-one", status: "draft" },
      { name: "deployed-one", status: "deployed" },
      { name: "live-one", status: "live" },
      { name: "dirty-one", status: "dirty" },
    );
    const shown = () =>
      ["draft-one", "deployed-one", "live-one", "dirty-one"].filter((name) => queryRowLink(name));
    pickFilter("Status", "Live");
    expect(shown()).toEqual(["live-one"]);
    pickFilter("Status", "Dirty");
    expect(shown()).toEqual(["dirty-one"]);
    pickFilter("Status", "Any");
    const search = screen.getByPlaceholderText("Search listings…");
    fireEvent.change(search, { target: { value: "draft" } });
    expect(shown()).toEqual(["draft-one"]);
  });

  it("navigates to the editor when a listing row is clicked", async () => {
    await openWith({ name: "take-a-hike" });
    fireEvent.click(await findRowLink("take-a-hike"));
    expect(await screen.findByText("editor for take-a-hike")).toBeInTheDocument();
  });

  it("says nothing about an empty table until the list has loaded", async () => {
    const list = deferred<ListingSummary[]>();
    fakeListings().listListings.mockReturnValue(list.promise);
    renderPage();
    expect(screen.queryByText("No listings match.")).not.toBeInTheDocument();
    expect(screen.queryByText(/shown$/)).not.toBeInTheDocument();
    list.resolve([]);
    expect(await screen.findByText("No listings match.")).toBeInTheDocument();
    expect(screen.getByText("0 shown")).toBeInTheDocument();
  });

  it("draws the last loaded list at once on returning, then refreshes it", async () => {
    const first = await openWith({ name: "take-a-hike" });
    first.unmount();
    const both = ["take-a-hike", "wildflower-crew"].map((name) => listingSummary({ name }));
    fakeListings().listListings.mockResolvedValue(both);
    renderPage();
    expect(queryRowLink("take-a-hike")).toBeInTheDocument();
    expect(await findRowLink("wildflower-crew")).toBeInTheDocument();
  });

  it("reports a status message when the list fails to load", async () => {
    fakeListings().listListings.mockResolvedValue(refusal(422, "network"));
    renderPage();
    expect(await screen.findByText("failed to load listings")).toBeInTheDocument();
  });

  it("puts lifecycle buttons in the rightmost column, retire and renew when Etsy paused us", async () => {
    await openWith(
      { name: "draft-one", gestures: ["delete"] },
      { name: "paused", status: "inactive", gestures: ["retire", "renew"] },
    );
    const offered = (name: string) => {
      const last = must(rowOf(name).querySelector<HTMLElement>("td:last-child"));
      expect(last).toHaveClass("listings__actions");
      return within(last)
        .getAllByRole("button")
        .map((button) => button.textContent);
    };
    expect(offered("draft-one")).toEqual(["Delete"]);
    expect(offered("paused")).toEqual(["Retire", "Renew"]);
  });

  it.each([
    [
      "deletes a listing never pushed",
      { status: "draft" } as const,
      "Delete",
      "Are you sure you want to delete draft-one?",
      "removed now",
    ],
    [
      "marks a remote draft for deletion",
      { status: "deployed", etsy_listing_id: 1 } as const,
      "Mark for deletion",
      "Are you sure you want to mark draft-one for deletion?",
      "pending-delete",
    ],
  ])(
    "%s once confirmed, explaining it behind collapsed details",
    async (_, over, name, title, details) => {
      const del = fakeListings().deleteListing.mockResolvedValue(null);
      await openWith({ name: "draft-one", gestures: ["delete"], ...over });
      pressIn("draft-one", name);
      const dialog = screen.getByRole("dialog");
      expect(dialog).toHaveAccessibleName(title);
      const explained = must(dialog.querySelector("details"));
      expect(explained).not.toHaveAttribute("open");
      fireEvent.click(within(dialog).getByText("Details"));
      expect(explained).toHaveAttribute("open");
      expect(dialog).toHaveTextContent(details);
      fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      expect(del).not.toHaveBeenCalled();

      pressIn("draft-one", name);
      fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name }));
      await waitFor(() => expect(del).toHaveBeenCalledWith("draft-one"));
    },
  );

  it("puts an undo control next to pending-delete instead of a Cancel button", async () => {
    const patch = fakeListings().patchListing.mockResolvedValue({} as ListingDetail);
    const name = "deployed-one";
    await openWith({ name, status: "pending-delete", gestures: ["cancel"], etsy_listing_id: 1 });
    expect(rowFor(name).queryByRole("button", { name: "Cancel" })).toBeNull();
    expect(rowFor(name).getByText("Undo mark for delete")).toBeInTheDocument();
    const undo = rowFor(name).getByRole("button", { name: "Undo mark for delete" });
    expect(undo.closest("td")).not.toHaveClass("listings__actions");
    fireEvent.click(undo);
    await waitFor(() => expect(patch).toHaveBeenCalledWith(name, { lifecycle: null }));
  });

  it("retires without a confirm dialog", async () => {
    const patch = fakeListings().patchListing.mockResolvedValue({} as ListingDetail);
    await openWith({ name: "live-one", status: "live", gestures: ["retire"] });
    pressIn("live-one", "Retire");
    await waitFor(() => expect(patch).toHaveBeenCalledWith("live-one", { lifecycle: "retired" }));
  });

  it("+ New listing opens the new-listing page straight away, with no menu", async () => {
    renderPage();
    const button = await screen.findByRole("button", { name: "+ New listing" });
    expect(button).not.toHaveAttribute("aria-haspopup");
    fireEvent.click(button);
    expect(await screen.findByText("new-listing page")).toBeInTheDocument();
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("prefetches a listing on hover pause and cancels when the pointer leaves early", async () => {
    const get = fakeListings().getListing.mockResolvedValue({ name: "tee" } as ListingDetail);
    await openWith({ name: "tee" });
    const rowLink = await findRowLink("tee");
    vi.useFakeTimers();
    try {
      fireEvent.mouseEnter(rowLink);
      await vi.advanceTimersByTimeAsync(20);
      fireEvent.mouseLeave(rowLink);
      await vi.advanceTimersByTimeAsync(100);
      expect(get).not.toHaveBeenCalled();
      fireEvent.mouseEnter(rowLink);
      await vi.advanceTimersByTimeAsync(80);
      expect(get).toHaveBeenCalledWith("tee");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("custom listings on the Listings page", () => {
  const PORTRAIT = "Western Pet Portrait Tee";
  const COFFEE = "Camp Coffee Tee";
  const METAL = "Metal Pet Tee";
  const openCustom = () =>
    openWith(
      { name: PORTRAIT, kind: "custom", status: "dirty" },
      { name: COFFEE, status: "live" },
      { name: METAL, kind: "custom", status: "live" },
    );

  it("tags custom listings Custom, and filters by type", async () => {
    await openCustom();
    expect(rowFor(PORTRAIT).getByText("Custom")).toBeInTheDocument();
    expect(rowFor(COFFEE).queryByText("Custom")).toBeNull();
    expect(choiceTexts("Type")).toEqual(["Any3", "Stock1", "Custom2"]);
    pickFilter("Type", "Custom");
    expect(queryRowLink(COFFEE)).toBeNull();
    expect(queryRowLink(METAL)).toBeInTheDocument();
    expect(screen.getByText("2 shown")).toBeInTheDocument();
    pickFilter("Type", "Stock");
    expect(queryRowLink(METAL)).toBeNull();
    expect(queryRowLink(COFFEE)).toBeInTheDocument();
  });

  it("links a custom listing's open orders, saying how many need you", async () => {
    const groups = ["needs_you", "needs_you", "waiting", "waiting", "done"] as const;
    const orders = groups.map((group, i) => orderRow({ receipt: i + 1, listing: PORTRAIT, group }));
    serveOrders({ needs_you: 2, orders });
    await openCustom();
    const link = await screen.findByRole("button", { name: "4 orders · 2 need you" });
    expect(rowFor(PORTRAIT).getByText("2 need you")).toBeInTheDocument();
    // No open orders, no link.
    expect(rowFor(METAL).queryByText(/orders/)).toBeNull();
    fireEvent.click(link);
    const landed = await screen.findByText("orders page ?listing=Western+Pet+Portrait+Tee");
    expect(landed).toBeInTheDocument();
  });
});
