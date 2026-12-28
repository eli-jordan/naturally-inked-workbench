import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi, beforeEach } from "vitest";
import { type FakeRuns, fakeRuns } from "../test/runs";
import { must, runSummary } from "../test/helpers";
import { listingSummary, fakeListings } from "../test/listings";
import { onPhone, swipeCardOpen } from "../test/touch";
import type { BatchDetail, BatchRow } from "../api/batches";
import type { ListingDetail, ListingSummary, WorkflowStep } from "../types";
import { BatchSummaryPage, POLL_MS } from "./BatchSummaryPage";
import { renderAt } from "../test/router";
import { type FakeBatches, fakeBatches } from "../test/batches";
import { refusal } from "../test/api";

let batches: FakeBatches;
let runs: FakeRuns;

beforeEach(() => {
  batches = fakeBatches();
  runs = fakeRuns();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function row(name: string, over: Partial<BatchRow> = {}): BatchRow {
  return {
    id: name,
    sources: [`${name}.png`],
    name,
    design: name,
    creation: "created",
    error: null,
    ai: "done",
    ai_steps: [],
    ai_error: null,
    queue_position: null,
    waiting_for_backup: false,
    proposal: null,
    stale_reasons: [],
    reviewed: false,
    reviewable: true,
    deleted: false,
    deployable: false,
    flagged: false,
    lead_picture: null,
    design_backdrop: null,
    design_version: null,
    ...over,
  };
}

/** `name`'s stock draft in four colours, as the listings list shows it. */
function drafted(name: string, over: Partial<ListingSummary> = {}): ListingSummary {
  return listingSummary({ name, design: name, colour_count: 4, ...over });
}

const steps = (...states: WorkflowStep["state"][]): WorkflowStep[] =>
  (["brief", "market", "seo"] as const).map((id, i) => ({ id, state: states[i] ?? "pending" }));

function batch(rows: BatchRow[], over: Partial<BatchDetail> = {}): BatchDetail {
  return {
    id: "b1",
    label: "heavyweight-tee · 27 Sep 11:42",
    listing_template: "heavyweight-tee",
    created_at: "2026-09-27T11:42:00",
    rows,
    concurrency: 1,
    status: "drafting",
    ...over,
  };
}

/** The `batch-summary` frame's rows, one per AI state. */
const MID_RUN = [
  row("night-hike-club", { proposal: "ready" }),
  row("after-rain-trail-2", { proposal: "stale", stale_reasons: ["brief edited since"] }),
  row("aurora-switchbacks", {
    ai: "running",
    ai_steps: steps("done", "active"),
    reviewable: false,
  }),
  row("lake-loop", { ai: "queued", queue_position: 1, reviewable: false }),
  row("pine-ridge-run", { ai: "queued", queue_position: 2, reviewable: false }),
  row("summit-coffee", {
    ai: "failed",
    ai_steps: steps("done", "failed"),
    ai_error: "Etsy market search failed: rate limit reached",
  }),
  row("trailhead-sunset", {
    creation: "failed",
    ai: null,
    error: "Couldn't write designs/trailhead-sunset.png: the disk is full. Free space, then Retry.",
    reviewable: false,
  }),
];

/** The frame's review column: one reviewed, one not, one deleted. */
const IN_REVIEW = [
  row("night-hike-club", { reviewed: true }),
  row("after-rain-trail-2", { proposal: "ready" }),
  row("old-mill-run", { ai: "cancelled", deleted: true, reviewable: false }),
];

/** `rows` with `name`'s changed by `over`. */
const changed = (rows: BatchRow[], name: string, over: Partial<BatchRow>) =>
  rows.map((r) => (r.name === name ? { ...r, ...over } : r));

/** The page of a batch of `rows`, drawn once they are read. */
async function open(rows: BatchRow[], over: Partial<BatchDetail> = { status: "in_review" }) {
  batches.getBatch.mockResolvedValue(batch(rows, over));
  renderAt("/batches/b1", {
    "/batches/:id": <BatchSummaryPage />,
    "/batches": <p>Batches page</p>,
    "/listings/deploy/:runId": <p>Deploy review page</p>,
  });
  await screen.findAllByText(rows[0]?.name ?? "");
}

/** `name`'s own row, or its card on a phone. */
function rowFor(name: string) {
  const found = screen.getAllByText(name)[0]?.closest<HTMLElement>("tr, li");
  if (!found) throw new Error(`no row ${name}`);
  return { ...within(found), element: found };
}

const counts = () => document.querySelector(".bc-counts")?.textContent ?? "";
const press = async (name: string | RegExp) =>
  fireEvent.click(await screen.findByRole("button", { name }));
const pressIn = (name: string, button: string | RegExp) =>
  fireEvent.click(rowFor(name).getByRole("button", { name: button }));
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

const SECTIONS = {
  available: true,
  sections: [
    { id: 1, title: "Outdoors" },
    { id: 2, title: "Valentine's Day" },
  ],
};

describe("BatchSummaryPage", () => {
  it("shows a drafted listing's status and shop section, not its AI or SEO proposal", async () => {
    fakeListings().listListings.mockResolvedValue([
      drafted("night-hike-club", { section: "Outdoors", status: "live" }),
      drafted("lake-loop", { section: null }),
    ]);
    await open([row("night-hike-club", { proposal: "ready" }), row("lake-loop")]);

    const headers = screen.getAllByRole("columnheader").map((th) => th.textContent);
    expect(headers).toEqual(["Listing", "Status", "Shop section", "Approved", " "]);
    expect(await rowFor("night-hike-club").findByText("Outdoors")).toBeInTheDocument();
    expect(rowFor("night-hike-club").getAllByText("Live")).not.toHaveLength(0);
    expect(rowFor("lake-loop").getAllByText("Draft")).not.toHaveLength(0);
    expect(screen.queryByText(/Brief ready|Ready to review/)).toBeNull();
  });

  it("moves a listing to another shop section, or says why it was refused", async () => {
    fakeListings().listListings.mockResolvedValue([drafted("night-hike-club", { section: null })]);
    fakeListings().listEtsySections.mockResolvedValue(SECTIONS);
    const section = "Valentine's Day";
    const patch = fakeListings().patchListing;
    patch.mockResolvedValueOnce(refusal(422, "could not save"));
    patch.mockResolvedValue({ etsy: { section }, field_errors: {} } as unknown as ListingDetail);
    await open([row("night-hike-club"), row("lake-loop", { creation: "failed", ai: null })]);

    const picker = await screen.findByRole("combobox");
    expect(picker).toHaveAccessibleName("Shop section for night-hike-club");
    fireEvent.change(picker, { target: { value: section } });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn't change night-hike-club's section: could not save",
    );
    expect(picker).toHaveValue("");

    fireEvent.change(picker, { target: { value: section } });
    await waitFor(() => expect(picker).toHaveValue(section));
    expect(patch).toHaveBeenLastCalledWith("night-hike-club", { etsy: { section } });
  });

  it("shows the queue mid-run in the counts, and in each row only what it offers", async () => {
    await open(MID_RUN);

    for (const count of ["2 drafted", "1 drafting", "2 queued", "2 need retry"])
      expect(counts()).toContain(count);
    expect(screen.queryByText(/in line|rate limit reached/)).toBeNull();
    // The name is the way into the editor; a row with no listing has none.
    const name = rowFor("night-hike-club").getByRole("link", { name: "night-hike-club" });
    expect(name).toHaveAttribute("href", "/listings/night-hike-club?batch=b1");
    expect(rowFor("trailhead-sunset").queryByRole("link")).toBeNull();
    const offers = (button: string) =>
      MID_RUN.filter((r) => rowFor(r.name).queryByRole("button", { name: button }) !== null).map(
        (r) => r.name,
      );
    expect(offers("Retry")).toEqual(["summit-coffee", "trailhead-sunset"]);
    expect(offers("Approve")).toEqual(["night-hike-club", "after-rain-trail-2", "summit-coffee"]);
    expect(rowFor("trailhead-sunset").element.querySelector("img")).toHaveAttribute(
      "src",
      "/api/files/batches/b1/trailhead-sunset?thumbnail=1",
    );
  });

  it("retries one row, or every failed row at once, and says a retry that failed", async () => {
    batches.retryBatchRow
      .mockResolvedValueOnce(refusal(409, "Retry failed."))
      .mockResolvedValue(batch(MID_RUN.map((r) => ({ ...r, ai: "queued" }))));
    batches.controlBatch.mockResolvedValue(batch(MID_RUN));
    await open(MID_RUN);

    await press(/Retry 2 failed/);
    await waitFor(() => expect(batches.controlBatch).toHaveBeenCalledWith("b1", "retry"));
    pressIn("summit-coffee", "Retry");
    expect(await screen.findByRole("alert")).toHaveTextContent("Retry failed.");
    pressIn("summit-coffee", "Retry");
    await waitFor(() => expect(counts()).toContain("6 queued"));
    expect(batches.retryBatchRow).toHaveBeenLastCalledWith("b1", "summit-coffee");
  });

  it("cancels the batch, then offers Resume", async () => {
    const after = { queued: "stopped", running: "cancelled" } as const;
    const stopped = MID_RUN.map((r) => ({ ...r, ai: after[r.ai as "queued"] ?? r.ai }));
    batches.controlBatch
      .mockResolvedValueOnce(batch(stopped))
      .mockResolvedValueOnce(batch(MID_RUN));
    await open(MID_RUN);

    await press("Cancel batch");
    const resume = await screen.findByRole("button", { name: "Resume" });
    expect(batches.controlBatch).toHaveBeenCalledWith("b1", "cancel");
    expect(screen.queryByRole("button", { name: "Cancel batch" })).toBeNull();
    fireEvent.click(resume);
    expect(await screen.findByRole("button", { name: "Cancel batch" })).toBeInTheDocument();
    expect(batches.controlBatch).toHaveBeenLastCalledWith("b1", "resume");
  });

  it("polls the batch, not the listings, while a row is queued or running", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { listListings } = fakeListings();
    await open(MID_RUN);
    expect(counts()).toContain("1 drafting");
    await pass(POLL_MS * 3);
    expect(batches.getBatch).toHaveBeenCalledTimes(4);
    expect(listListings).toHaveBeenCalledTimes(1);

    batches.getBatch.mockResolvedValue(
      batch(MID_RUN.map((r) => (r.creation === "created" ? { ...r, ai: "done" } : r))),
    );
    await pass(POLL_MS);
    await waitFor(() => expect(counts()).toContain("6 drafted"));
    await pass(POLL_MS * 3);
    expect(batches.getBatch).toHaveBeenCalledTimes(5);
  });

  it("says a batch that does not exist", async () => {
    batches.getBatch.mockResolvedValue(refusal(404, "No such batch."));
    renderAt("/batches/b1", { "/batches/:id": <BatchSummaryPage /> });
    expect(await screen.findByRole("alert")).toHaveTextContent("No such batch.");
  });

  it("shows a row a deploy cancelled, offers its own Retry and no Resume", async () => {
    const cancelled = changed(IN_REVIEW, "after-rain-trail-2", { ai: "cancelled_by_deploy" });
    batches.retryBatchRow.mockResolvedValue(
      batch(changed(IN_REVIEW, "after-rain-trail-2", { ai: "queued" })),
    );
    await open(cancelled);

    expect(counts()).toContain("1 cancelled for deploy");
    expect(counts()).toContain("0 need retry");
    expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
    pressIn("after-rain-trail-2", "Retry");
    await waitFor(() => expect(counts()).toContain("1 queued"));
    expect(batches.retryBatchRow).toHaveBeenCalledWith("b1", "after-rain-trail-2");
  });

  it("approves a row and takes it back, counting the approved and the deleted listings", async () => {
    const approved = changed(IN_REVIEW, "after-rain-trail-2", { reviewed: true });
    batches.setReviewed
      .mockResolvedValueOnce(batch(approved, { status: "complete" }))
      .mockResolvedValueOnce(batch(IN_REVIEW, { status: "in_review" }));
    await open(IN_REVIEW);

    expect(counts()).toContain("1 of 2 approved");
    expect(counts()).toContain("1 deleted");
    expect(screen.getByText("old-mill-run").closest("s")).not.toBeNull();
    expect(rowFor("old-mill-run").queryByRole("link")).toBeNull();
    pressIn("after-rain-trail-2", "Approve");
    await waitFor(() => expect(counts()).toContain("2 of 2 approved"));
    expect(batches.setReviewed).toHaveBeenCalledWith("b1", "after-rain-trail-2", true);

    const undo = rowFor("after-rain-trail-2").getByRole("button", { name: /Approved/ });
    expect(undo).toHaveAttribute("title", "Take approval back");
    fireEvent.click(undo);
    await waitFor(() => expect(counts()).toContain("1 of 2 approved"));
    expect(batches.setReviewed).toHaveBeenLastCalledWith("b1", "after-rain-trail-2", false);
  });

  it("renames the batch by double-clicking its label", async () => {
    const label = "Autumn trail drop";
    batches.renameBatch.mockResolvedValue(batch(IN_REVIEW, { label }));
    await open(IN_REVIEW);

    expect(screen.getByRole("link", { name: "Batches" })).toHaveAttribute("href", "/batches");
    expect(screen.queryByText(/double-click/i)).toBeNull();
    fireEvent.doubleClick(screen.getByRole("heading", { name: "heavyweight-tee · 27 Sep 11:42" }));
    const field = screen.getByRole("textbox", { name: "Batch label" });
    fireEvent.change(field, { target: { value: label } });
    fireEvent.keyDown(field, { key: "Enter" });
    expect(await screen.findByRole("heading", { name: label })).toBeInTheDocument();
    expect(batches.renameBatch).toHaveBeenCalledWith("b1", label);
  });

  it("deletes the batch record after saying what stays, then returns to Batches", async () => {
    await open(IN_REVIEW);
    await press("Delete batch record");
    expect(screen.getByRole("dialog")).toHaveTextContent(
      /keeps every listing, design, brief and proposal/,
    );
    await press("Delete record");
    expect(await screen.findByText("Batches page")).toBeInTheDocument();
    expect(batches.deleteBatch).toHaveBeenCalledWith("b1");
  });

  it("reveals the Listings table's hover card on a created listing's name", async () => {
    fakeListings().listListings.mockResolvedValue([drafted("night-hike-club")]);
    await open(IN_REVIEW);
    expect(await rowFor("night-hike-club").findByText("comfort-colors-1717")).toBeInTheDocument();
    expect(rowFor("night-hike-club").getByText("4 colours")).toBeInTheDocument();
    expect(rowFor("night-hike-club").queryByRole("link", { name: "Open" })).toBeNull();
  });

  it("keeps the names as plain links when the listings will not load", async () => {
    fakeListings().listListings.mockResolvedValue(refusal(422, "500"));
    await open(IN_REVIEW);
    await waitFor(() => expect(fakeListings().listListings).toHaveBeenCalled());
    rowFor("night-hike-club").getByRole("link", { name: "night-hike-club" });
    expect(rowFor("night-hike-club").queryByText("comfort-colors-1717")).toBeNull();
  });

  it("deploys the batch's approved rows with changes, on the shared review page", async () => {
    runs.create.mockResolvedValue(runSummary({ id: "plan-1", scope: "batch", batch_id: "b1" }));
    await open([
      row("night-hike-club", { reviewed: true, deployable: true }),
      row("after-rain-trail-2", { reviewed: true }),
      row("lake-loop"),
    ]);

    await press("Deploy approved (1)");
    expect(await screen.findByText("Deploy review page")).toBeInTheDocument();
    const plan = { kind: "plan", scope: "batch", batch_id: "b1", publish: false };
    expect(runs.create).toHaveBeenCalledWith(plan);
  });

  it("offers the way back to this batch's deploy while it runs", async () => {
    const running = { id: "plan-1", scope: "batch", batch_id: "b1", phase: "planning" } as const;
    runs.latest.mockResolvedValue(runSummary(running));
    await open([row("night-hike-club", { reviewed: true })]);

    expect(screen.getByRole("button", { name: "Deploy approved (0)" })).toBeDisabled();
    await press(/View batch progress/);
    expect(await screen.findByText("Deploy review page")).toBeInTheDocument();
  });

  it.each([
    ["none unfinished", null, "/batches/b1/add"],
    ["one in progress", "s9", "/batches/staging/s9"],
  ])("opens the upload for this batch from Add designs, with %s", async (_, pending_add, to) => {
    await open(IN_REVIEW, { pending_add });
    expect(screen.getByRole("link", { name: "+ Add designs" })).toHaveAttribute("href", to);
    const resumes = screen.queryAllByRole("link", { name: "Continue" });
    expect(resumes.map((a) => a.getAttribute("href"))).toEqual(pending_add ? [to] : []);
    expect(screen.queryAllByText("Add designs in progress")).toHaveLength(resumes.length);
  });
});

describe.each([
  ["a laptop", false],
  ["a phone", true],
])("BatchSummaryPage's review on %s", (_, phone) => {
  beforeEach(() => onPhone({ phone }));

  it.each([
    [
      "is first while listings are left",
      [
        row("night-hike-club", { reviewed: true, deployable: true }),
        row("lake-loop"),
        row("after-rain-trail-2", { flagged: true }),
        row("pine-ridge-run", { ai: "queued", reviewable: false }),
      ],
      "Review 2 listings",
    ],
    ["counts one listing as one", [row("lake-loop")], "Review 1 listing"],
    ["comes second to the deploy with none left", [row("lake-loop", { reviewed: true })], "Review"],
    ["is absent with nothing to review", [row("lake-loop", { reviewable: false })], null],
  ])("%s", async (_name, rows, says) => {
    await open(rows);
    const review = screen.queryByRole("link", { name: /^Review/ });
    expect(review?.textContent ?? null).toBe(says);
    const left = /\d/.test(says ?? "");
    if (review) {
      expect(review).toHaveAttribute("href", "/batches/b1/review");
      expect(review).toHaveClass(left ? "btn-primary" : "btn-secondary");
    }
    expect(screen.getByRole("button", { name: /^Deploy approved/ })).toHaveClass(
      left ? "btn-secondary" : "btn-primary",
    );
  });

  it("opens at the flagged image from a flagged listing's chip", async () => {
    await open([row("night-hike-club", { flagged: true }), row("lake-loop")]);
    expect(rowFor("night-hike-club").getByRole("link", { name: "Flagged" })).toHaveAttribute(
      "href",
      "/batches/b1/review/night-hike-club?flagged=1",
    );
    expect(rowFor("lake-loop").queryByText("Flagged")).toBeNull();
    if (!phone) rowFor("night-hike-club").getByRole("button", { name: "Approve" });
  });
});

describe("BatchSummaryPage on a phone", () => {
  beforeEach(() => onPhone());

  it("shows one card per listing with its review state, and keeps Add designs in the ⋯", async () => {
    await open(IN_REVIEW);
    expect(screen.getByRole("list", { name: "Listings in this batch" })).toBeInTheDocument();
    expect(rowFor("night-hike-club").getByText("Approved")).toBeInTheDocument();
    expect(rowFor("after-rain-trail-2").getByText("Needs review")).toBeInTheDocument();
    expect(screen.queryByText(/^Created /)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    await press("More actions");
    const add = screen.getByRole("link", { name: "Add designs" });
    expect(add).toHaveAttribute("href", "/batches/b1/add");
  });

  it("draws a listing as the Listings page does, opening it in the batch's editor", async () => {
    fakeListings().listListings.mockResolvedValue([
      drafted("night-hike-club", { status: "live", issue_counts: { block: 1, warn: 2 } }),
    ]);
    await open([row("night-hike-club", { reviewed: true, deployable: true })]);

    const card = rowFor("night-hike-club");
    expect(await card.findByText("comfort-colors-1717")).toBeInTheDocument();
    expect(card.getByText("Live")).toBeInTheDocument();
    expect(card.getByRole("img", { name: "Stock" })).toBeInTheDocument();
    expect(card.getByRole("button", { name: /1 error · 2 warnings/ })).toBeInTheDocument();
    expect(card.getByText("Ready to deploy.")).toBeInTheDocument();
    expect(card.getByRole("link", { name: "night-hike-club" })).toHaveAttribute(
      "href",
      "/listings/night-hike-club?batch=b1",
    );
  });

  it("opens nothing from a row without a listing, and retries one that failed", async () => {
    batches.retryBatchRow.mockResolvedValue(batch(MID_RUN));
    await open([...MID_RUN, ...IN_REVIEW.slice(2)]);

    for (const name of ["trailhead-sunset", "old-mill-run"]) {
      expect(rowFor(name).queryByRole("link")).toBeNull();
      expect(rowFor(name).queryByRole("button", { name: /^View images/ })).toBeNull();
    }
    expect(screen.getByText("old-mill-run")).toHaveClass("line-through");
    expect(rowFor("old-mill-run").getByText("The listing was deleted.")).toBeInTheDocument();
    pressIn("trailhead-sunset", "Retry");
    await waitFor(() =>
      expect(batches.retryBatchRow).toHaveBeenCalledWith("b1", "trailhead-sunset"),
    );
  });

  it("draws a card's first image from lead_picture alone, plain when layers can't be drawn", async () => {
    await open([
      row("night-hike-club", {
        lead_picture: {
          entry: { id: "lead", template: "flat-lay-01", colour: "black" },
          versions: { scene: "bare-1", layered: "drawn-1" },
        },
      }),
    ]);

    const cover = await waitFor(() => must(document.querySelector('img[src*="scene-preview"]')));
    const plain =
      "/api/listings/night-hike-club/scene-preview" +
      "?template=flat-lay-01&colour=black&scale=tile&v=drawn-1&entry=lead";
    expect(cover).toHaveAttribute("src", `${plain}&layers=1`);
    expect(cover).toHaveAttribute("loading", "eager");
    fireEvent.error(cover);
    expect(cover).toHaveAttribute("src", plain);
    expect(fakeListings().getListing).not.toHaveBeenCalled();
  });

  it("falls back to the design's preview, over an eager versioned thumbnail", async () => {
    await open([row("night-hike-club", { design_backdrop: "light", design_version: "ver1" })]);
    const design = "/api/files/designs/shop/night-hike-club";
    expect(document.querySelector('img[src*="preview=1"]')?.getAttribute("src")).toContain(design);
    const thumbnail = must(rowFor("night-hike-club").element.querySelector("img"));
    expect(thumbnail).toHaveAttribute("src", `${design}?thumbnail=1&v=ver1`);
    expect(thumbnail).toHaveAttribute("loading", "eager");
    expect(thumbnail).toHaveAttribute("decoding", "sync");
    expect(thumbnail.parentElement?.className).toContain("bg-[#f1ede6]");
    expect(fakeListings().getListing).not.toHaveBeenCalled();
  });

  it("approves a listing from its card's swipe, and asks before deleting it", async () => {
    fakeListings().listListings.mockResolvedValue([drafted("after-rain-trail-2")]);
    batches.setReviewed.mockResolvedValue(batch(IN_REVIEW));
    await open(IN_REVIEW);

    swipeCardOpen(rowFor("after-rain-trail-2").element);
    await press("Approve");
    await waitFor(() =>
      expect(batches.setReviewed).toHaveBeenCalledWith("b1", "after-rain-trail-2", true),
    );
    swipeCardOpen(rowFor("after-rain-trail-2").element);
    await press("Delete");
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(dialog.getByRole("button", { name: /Delete/ }));
    await waitFor(() =>
      expect(fakeListings().deleteListing).toHaveBeenCalledWith("after-rain-trail-2"),
    );
  });

  it("moves every listing to one shop section, showing Mixed while they differ", async () => {
    fakeListings().listEtsySections.mockResolvedValue(SECTIONS);
    fakeListings().listListings.mockResolvedValue([
      drafted("night-hike-club", { section: "Outdoors" }),
      drafted("after-rain-trail-2", { section: null }),
    ]);
    batches.setSection.mockResolvedValue(batch(IN_REVIEW));
    await open(IN_REVIEW);

    const picker = await screen.findByRole("combobox");
    expect(picker).toHaveAccessibleName("Shop section for every listing in this batch");
    await waitFor(() => expect(picker).toHaveValue(" mixed"));
    fireEvent.change(picker, { target: { value: "Outdoors" } });
    await waitFor(() => expect(batches.setSection).toHaveBeenCalledWith("b1", "Outdoors"));
  });
});
