import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { listingsQuery } from "../api/queries";
import { queryClient } from "../shell/query";
import { refusal } from "../test/api";
import { type FakeBatches, fakeBatches } from "../test/batches";
import { controlledClock } from "../test/clock";
import {
  deferred,
  runDetail,
  stagePlan,
  type RunSummaryOverrides,
  type StagePlanOverrides,
} from "../test/helpers";
import { fakeListings, listingSummary } from "../test/listings";
import { renderAt } from "../test/router";
import { conflict, type FakeRuns, fakeRuns } from "../test/runs";
import {
  listingDelta,
  overviewDelta,
  phaseDelta,
  viewOf,
  type RunDeltaDraft,
} from "../test/runViews";
import type { ListingDetail, PlanDTO, RunDetail, RunOverview } from "../types";
import type { BatchDetail } from "../api/batches";
import { BatchDeployPage } from "./BatchDeployPage";
import { MARK_SEEN_GRACE_MS } from "./deploy/runPhases";
import * as runStreamModule from "./deploy/runStream";

let batches: FakeBatches;
let runs: FakeRuns;
let stream: MockInstance<typeof runStreamModule.openRunStream>;

beforeEach(() => {
  batches = fakeBatches();
  runs = fakeRuns();
  stream = vi.spyOn(runStreamModule, "openRunStream").mockReturnValue({ close: vi.fn() });
});
afterEach(() => vi.restoreAllMocks());

/** A plan of `listing` with one render step to run, `step` over it. */
function plan(
  listing = "take-a-hike",
  overrides: Partial<PlanDTO> = {},
  step: StagePlanOverrides<"render"> = { will_run: true, reason: "new preview" },
): PlanDTO {
  return {
    listing,
    is_live: true,
    etsy_listing_id: 42,
    publishable: false,
    stage_plans: [stagePlan("render", step)],
    ...overrides,
  };
}

const NO_RESULT = { succeeded: 0, failed: 0, stale: 0, blocked: 0, partial: false };

/** A workspace run showing the view `deltas` leave, finished as its overview says. */
function run(overrides: RunSummaryOverrides, ...deltas: RunDeltaDraft[]): RunDetail {
  const view = viewOf(deltas);
  return runDetail({
    id: "plan-1",
    scope: "workspace",
    finished: view.overview.finished,
    ...overrides,
    view,
  });
}

/** The server's overview of a finished review: `listings` would change, whether published or not. */
function reviewed(listings: number, facts: Partial<RunOverview> = {}): RunDeltaDraft {
  const work = { listings, nothing_to_do: listings === 0 };
  return overviewDelta({
    stage: "review",
    finished: true,
    work,
    work_publishing: work,
    ...facts,
  });
}

/** The reviewed plan `plan-1` of `plans`; each changes something unless `facts` say otherwise. */
function review(
  plans: PlanDTO[],
  overrides: RunSummaryOverrides = {},
  facts: RunDeltaDraft = reviewed(plans.length),
): RunDetail {
  const listings = plans.map((p) => p.listing);
  return run(
    { phase: "ready", listings, ...overrides },
    ...plans.map((p, i) =>
      listingDelta(
        p.listing,
        {
          plan: p,
          reviewed_plan: p,
          fingerprint: `fp-${p.listing}`,
          group: "change",
          status: "1 stage",
        },
        { reviewed_listing_order: listings.slice(0, i + 1) },
      ),
    ),
    phaseDelta("ready"),
    facts,
  );
}

/** The apply `apply-1` of `plan`, showing its review with `deltas` merged over it. */
function applyOf(
  plan: RunDetail,
  phase: RunDetail["phase"],
  facts: Partial<RunOverview> = {},
  ...deltas: RunDeltaDraft[]
): RunDetail {
  const finished = phase !== "applying";
  const view = viewOf(
    [
      ...deltas,
      phaseDelta(phase),
      overviewDelta({ stage: finished ? "applied" : "applying", finished, ...facts }),
    ],
    { ...plan.view, version: 0, apply_started: true },
  );
  return runDetail({ ...plan, id: "apply-1", kind: "apply", phase, finished, view });
}

/** The server holds `details`, and the workspace every listing they show unless `listings` says. */
function serve(details: RunDetail[], listings = Object.keys(details[0]?.view.listings ?? {})) {
  runs.get.mockImplementation(async (id) => details.find((r) => r.id === id) ?? refusal(404, id));
  fakeListings().listListings.mockResolvedValue(
    listings.map((name) => listingSummary({ name, etsy_listing_id: 42 })),
  );
}

function open(path = "plan-1") {
  function WhereAmI() {
    const { pathname, search } = useLocation();
    const navigate = useNavigate();
    return (
      <button type="button" onClick={() => navigate("/listings/deploy/plan-1")}>
        {pathname + search}
      </button>
    );
  }
  renderAt(
    `/listings/deploy/${path}`,
    {
      "/listings/deploy/:runId": <BatchDeployPage />,
      "/listings": <p>listings page</p>,
      "/listings/:name": <p>editor page</p>,
      "/batches/:id": <p>batch page</p>,
    },
    <WhereAmI />,
  );
}

const press = async (name: string, inside: Pick<typeof screen, "findByRole"> = screen) =>
  userEvent.click(await inside.findByRole("button", { name }));
const at = (path: string) => screen.findByRole("button", { name: `/listings/deploy/${path}` });

const PLAN = { kind: "plan", scope: "workspace", publish: false };
const APPLY = { kind: "apply", scope: "workspace", reviewed_run_id: "plan-1", publish: false };
const PUBLISH = /Publish new listings on Etsy/;

describe("BatchDeployPage", () => {
  it("replays a finished plan, applies exactly it, follows the apply and leaves it running", async () => {
    const plan1 = review([plan("alpha"), plan("bravo")]);
    const apply = applyOf(plan1, "applying");
    serve([plan1, apply]);
    runs.create.mockResolvedValue(apply);
    open();

    expect(await screen.findByRole("heading", { name: "Review all changes" })).toBeVisible();
    await waitFor(() => expect(runs.seen).toHaveBeenCalledWith("plan-1"));
    expect(stream).not.toHaveBeenCalled();
    expect(screen.queryByRole("checkbox", { name: PUBLISH })).toBeNull();
    await press("alpha: 1 stage");
    await press("Apply 2 listings");

    expect(await at("apply-1")).toBeVisible();
    expect(runs.create).toHaveBeenCalledWith({
      ...APPLY,
      listings: ["alpha", "bravo"],
      expect: { alpha: "fp-alpha", bravo: "fp-bravo" },
    });
    expect(document.querySelector("dialog")).toHaveAttribute("aria-hidden", "true");
    expect(await screen.findByRole("heading", { name: "Applying all changes…" })).toBeVisible();

    await press("← Back to listings");
    expect(await screen.findByText("listings page")).toBeVisible();
    expect(runs.cancel).not.toHaveBeenCalled();
  });

  it("attaches to a run in progress, and again from its last event when the stream drops", async () => {
    serve([run({ phase: "planning" }, phaseDelta("queued"), phaseDelta("planning"))]);
    open();

    const planning = { name: "Planning all listings…", level: 2 };
    expect(await screen.findByRole("heading", planning)).toBeVisible();
    await waitFor(() => expect(stream).toHaveBeenCalledTimes(1));
    expect(stream.mock.lastCall?.[1].lastEventId).toBe(2);
    stream.mock.lastCall?.[1].onError?.(new Error("dropped"));

    await waitFor(() => expect(stream).toHaveBeenCalledTimes(2));
    expect(runs.get).toHaveBeenCalledTimes(2);
  });

  it("does not unlock Apply while a required preview is still missing", async () => {
    serve([review([plan()], {}, reviewed(1, { previews: { required: 1, ready: 0 } }))]);
    open();

    expect(await screen.findByText(/Preview images before applying \(0 of 1\)/)).toBeVisible();
    expect(screen.getByRole("button", { name: /Apply 1 listing/ })).toBeDisabled();
  });

  it.each([
    ["workspace", {}, PLAN, "Everything is up to date."],
    [
      "batch",
      { scope: "batch", batch_id: "b1" },
      { ...PLAN, scope: "batch", batch_id: "b1" },
      "The batch plan found no changes to apply.",
    ],
  ] as const)("offers Plan again, not Apply, for a %s up to date", async (_, scope, body, says) => {
    serve([review([plan("take-a-hike", {}, {})], scope, reviewed(0))]);
    open();

    expect(await screen.findByText(says)).toBeVisible();
    expect(screen.queryByRole("button", { name: /Apply/ })).toBeNull();
    await press("Plan again");
    await waitFor(() => expect(runs.create).toHaveBeenCalledWith(body));
  });

  it("reviews a batch's run on the same page, applying it and going back by batch", async () => {
    serve([review([plan("alpha")], { scope: "batch", batch_id: "b1" })]);
    batches.getBatch.mockResolvedValue({ label: "Autumn drop" } as BatchDetail);
    runs.create.mockRejectedValue(new Error("refused"));
    open();

    expect(await screen.findByRole("heading", { name: "Review batch changes" })).toBeVisible();
    expect(await screen.findByText(/Autumn drop/)).toBeVisible();
    await press("Apply 1 listing");
    expect(await screen.findByText("Could not start the batch apply.")).toBeVisible();
    expect(runs.create).toHaveBeenCalledWith({
      ...APPLY,
      scope: "batch",
      batch_id: "b1",
      listings: ["alpha"],
      expect: { alpha: "fp-alpha" },
    });
    await press("← Back to batch");
    expect(await screen.findByText("batch page")).toBeVisible();
  });

  it("shows a finished apply over its review, reads the listings again and marks it seen", async () => {
    const clock = controlledClock();
    const plan1 = review([plan("alpha"), plan("bravo")]);
    const result = { ...NO_RESULT, succeeded: 1, failed: 1 };
    serve([plan1, applyOf(plan1, "failed", { result })]);
    open("apply-1");

    expect(await screen.findByText(/1 listing succeeded/)).toBeVisible();
    expect(screen.getByText(/1 listing failed/)).toBeVisible();
    await waitFor(() => expect(fakeListings().listListings).toHaveBeenCalledTimes(2));
    expect(runs.seen).not.toHaveBeenCalled();
    await clock.advance(MARK_SEEN_GRACE_MS);
    expect(runs.seen).toHaveBeenCalledWith("apply-1");

    await clock.user.click(screen.getByRole("button", { name: "Plan again" }));
    await waitFor(() => expect(runs.create).toHaveBeenCalledWith(PLAN));
  });

  it("says the listings could not be read, naming a result only once there is one", async () => {
    const plan1 = review([plan()]);
    serve([plan1, applyOf(plan1, "applied")]);
    fakeListings().listListings.mockRejectedValue(new Error("down"));
    queryClient.setQueryData(listingsQuery.queryKey, [listingSummary({ name: "take-a-hike" })]);
    open("apply-1");
    const stale = "Could not refresh listing statuses after the batch result.";
    expect(await screen.findByText(stale)).toBeVisible();

    await press("/listings/deploy/apply-1");
    const unread = "Could not load listing details for this review.";
    expect(await screen.findByText(unread)).toBeVisible();
  });

  // The apply can attach already finished; marked seen by a Back pressed at once, its listing
  // page would lose "View batch result".
  it("keeps a just-finished apply unseen when Back is pressed at once", async () => {
    const clock = controlledClock();
    const plan1 = review([plan()]);
    serve([plan1, applyOf(plan1, "stale", { result: { ...NO_RESULT, stale: 1 } })]);
    open("apply-1");

    expect(await screen.findByText("Some listings became stale.")).toBeVisible();
    expect(screen.getByText(/1 listing stale/)).toBeVisible();
    await clock.user.click(screen.getByRole("button", { name: "← Back to listings" }));
    await screen.findByText("listings page");
    await clock.advance(MARK_SEEN_GRACE_MS);
    expect(runs.seen).not.toHaveBeenCalled();
  });

  it("offers Try again when the plan fails before review", async () => {
    serve([
      run(
        { phase: "failed" },
        listingDelta("alpha", { plan_failure: "down", failure_message: "down" }),
        phaseDelta("failed"),
        overviewDelta({ stage: "review", finished: true }),
      ),
    ]);
    open();

    expect(await screen.findByText("Planning could not finish.")).toBeVisible();
    await press("Try again");
    await waitFor(() => expect(runs.create).toHaveBeenCalledWith(PLAN));
  });

  it("drops an apply left while it was still loading", async () => {
    const plan1 = review([plan()]);
    const slow = deferred<RunDetail>();
    serve([plan1]);
    runs.get.mockImplementation(async (id) => (id === "apply-1" ? slow.promise : plan1));
    open("apply-1");
    await waitFor(() => expect(runs.get).toHaveBeenCalledWith("apply-1"));
    await press("/listings/deploy/apply-1");
    expect(await screen.findByRole("heading", { name: "Review all changes" })).toBeVisible();

    slow.resolve(applyOf(plan1, "applying"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getByRole("heading", { name: "Review all changes" })).toBeVisible();
    expect(stream).not.toHaveBeenCalled();
  });

  it("opts in to publishing without planning again, naming what goes live", async () => {
    const draft = plan("alpha", { is_live: false, publishable: true });
    serve([review([draft, plan("beta")], {}, reviewed(2, { going_live: ["alpha"] }))]);
    open();

    const toggle = await screen.findByRole("checkbox", { name: PUBLISH });
    expect(toggle).not.toBeChecked();
    expect(screen.getByText(/On, 1 would go live/)).toBeVisible();
    await userEvent.click(toggle);
    expect(toggle).toBeChecked();
    expect(runs.create).not.toHaveBeenCalled();
    expect(screen.getByRole("list", { name: "Listings that go live" })).toHaveTextContent(
      /^alpha$/,
    );

    await press("Apply 2 listings");
    // The review's own fingerprints: the publish step is left out of them.
    await waitFor(() =>
      expect(runs.create).toHaveBeenLastCalledWith({
        ...APPLY,
        listings: ["alpha", "beta"],
        expect: { alpha: "fp-alpha", beta: "fp-beta" },
        publish: true,
      }),
    );
  });

  it("can apply drafts with nothing else to change, once publishing is on", async () => {
    const draft = plan("alpha", { is_live: false, publishable: true }, {});
    const work_publishing = { listings: 1, nothing_to_do: false };
    serve([review([draft], {}, reviewed(0, { work_publishing, going_live: ["alpha"] }))]);
    open();

    expect(await screen.findByText("Everything is up to date.")).toBeVisible();
    await userEvent.click(screen.getByRole("checkbox", { name: PUBLISH }));
    expect(screen.queryByText("Everything is up to date.")).toBeNull();
    expect(screen.getByRole("button", { name: /Apply 1 listing/ })).toBeEnabled();
  });
});

describe("BatchDeployPage: a listing deploy (one listing, drawer open)", () => {
  const PLAN_LISTING = { ...PLAN, scope: "listings", listings: ["take-a-hike"] };
  const drawer = () => within(screen.getByRole("dialog", { name: "take-a-hike" }));
  const listingReview = (p = plan(), facts = reviewed(1)) =>
    review([p], { scope: "listings" }, facts);
  const openListing = (id = "plan-1") => open(`${id}?listing=take-a-hike`);

  it("applies from the open drawer, saying so when that cannot be started", async () => {
    const plan1 = listingReview();
    const apply = applyOf(plan1, "applying");
    serve([plan1, apply]);
    runs.create.mockRejectedValueOnce(new Error("refused")).mockResolvedValue(apply);
    openListing();

    expect(await screen.findByRole("heading", { name: "Deploy", level: 1 })).toBeVisible();
    expect(drawer().getByText("Apply will change what buyers see")).toBeVisible();
    await press("Apply 1 listing");
    expect(await drawer().findByText("Could not start the apply. Try again.")).toBeVisible();
    await press("Apply 1 listing");

    expect(await screen.findByRole("heading", { name: "Applying…", level: 1 })).toBeVisible();
    expect(runs.create).toHaveBeenLastCalledWith({
      kind: "apply",
      scope: "listings",
      listings: ["take-a-hike"],
      expect: { "take-a-hike": "fp-take-a-hike" },
      publish: false,
    });
    expect(await at("apply-1?listing=take-a-hike")).toBeVisible();
    expect(drawer().getByText("Live progress for this listing")).toBeVisible();
  });

  it("says a queued plan waits for the backup, then cancels it on Back to the editor", async () => {
    const queued = { scope: "listings", phase: "queued", waiting_for_backup: true } as const;
    serve([run(queued, phaseDelta("queued"))]);
    openListing();

    expect(await drawer().findByText("Waiting for backup")).toBeVisible();
    await press("← Back to editor", drawer());
    expect(await screen.findByText("editor page")).toBeVisible();
    expect(runs.cancel).toHaveBeenCalledWith("plan-1");
  });

  it("waits for an Apply click to register its run before leaving", async () => {
    const created = deferred<RunDetail>();
    serve([listingReview()]);
    runs.create.mockReturnValue(created.promise);
    openListing();

    await press("Apply 1 listing");
    await press("← Back to editor");
    expect(screen.queryByText("editor page")).toBeNull();
    created.resolve(runDetail({ id: "apply-1", kind: "apply" }));
    expect(await screen.findByText("editor page")).toBeVisible();
    expect(runs.cancel).not.toHaveBeenCalled();
  });

  it.each([
    ["a review", listingReview()],
    [
      "a cancelled plan",
      run(
        { scope: "listings", phase: "cancelled" },
        phaseDelta("cancelled"),
        overviewDelta({ stage: "review", finished: true }),
      ),
    ],
  ])("plans %s again, following a run already holding the listing", async (_, detail) => {
    serve([detail]);
    runs.create.mockResolvedValue(conflict("plan-9"));
    openListing();

    await press("Plan again");
    expect(await at("plan-9?listing=take-a-hike")).toBeVisible();
    expect(runs.create).toHaveBeenCalledWith(PLAN_LISTING);
  });

  it("pins Printify's placement and plans again, saying so when it cannot be saved", async () => {
    const live = { x: 0.5, y: 0.42, scale: 0.9, angle: 0 };
    const last_applied = { x: 0.5, y: 0.35, scale: 0.8, angle: 0 };
    const drift = [{ path: "placement.default", last_applied, live, live_label: "x 0.500" }];
    const moved = stagePlan("printify_product", { will_run: true, drift });
    serve([listingReview(plan("take-a-hike", { stage_plans: [moved] }))]);
    const patch = fakeListings().patchListing;
    patch.mockResolvedValueOnce(refusal(422, "no")).mockResolvedValue({} as ListingDetail);
    openListing();

    await press("Use Printify’s placement");
    const refused = "Could not save Printify's placement to this listing. Try again.";
    expect(await drawer().findByText(refused)).toBeVisible();
    expect(runs.create).not.toHaveBeenCalled();
    await press("Use Printify’s placement");
    await waitFor(() => expect(runs.create).toHaveBeenCalledWith(PLAN_LISTING));
    expect(patch).toHaveBeenLastCalledWith("take-a-hike", {
      printify_placement: { default: live },
    });
  });

  it.each([
    ["Create it again", "recreate"],
    ["Unlink", "unlink"],
  ])("relinks a listing deleted on Etsy, or says why not: %s", async (button, choice) => {
    const blocked = "This listing was deleted on Etsy.\nCreate it again or unlink it.";
    const work = { listings: 0, nothing_to_do: false };
    serve([listingReview(plan("take-a-hike", {}, { blocked }), reviewed(0, { work }))]);
    const relink = fakeListings().relinkDeletedListing;
    relink.mockResolvedValueOnce(refusal(422, "Etsy is down")).mockResolvedValue(undefined);
    openListing();

    await press(button);
    expect(await drawer().findByText("Etsy is down")).toBeVisible();
    expect(screen.queryByText("Everything is up to date.")).toBeNull();
    expect(drawer().getAllByText(/This listing was deleted on Etsy/)[0]).toBeVisible();
    await press(button);

    if (choice === "recreate")
      await waitFor(() => expect(runs.create).toHaveBeenCalledWith(PLAN_LISTING));
    else expect(await screen.findByText("editor page")).toBeVisible();
    expect(relink).toHaveBeenLastCalledWith("take-a-hike", choice);
  });

  it.each([
    ["the editor", ["take-a-hike"], "← Back to editor", "editor page"],
    ["Listings, the apply having removed it,", [], "← Back to listings", "listings page"],
  ])(
    "ends an apply with the way back to %s and Etsy's page if any",
    async (_, kept, back, page) => {
      const plan1 = listingReview();
      serve([plan1, applyOf(plan1, "applied")], kept);
      openListing("apply-1");

      expect(await drawer().findByRole("button", { name: back })).toBeVisible();
      expect(drawer().getByText("Deployed.")).toBeVisible();
      const links = drawer().queryAllByRole("link", { name: /Open on Etsy/ });
      expect(links.map((a) => a.getAttribute("href"))).toEqual(
        kept.map(() => expect.stringContaining("42")),
      );
      await press(back, drawer());
      expect(await screen.findByText(page)).toBeVisible();
    },
  );
});
