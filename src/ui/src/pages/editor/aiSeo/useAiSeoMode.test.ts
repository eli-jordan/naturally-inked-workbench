import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  AI_RUN_CREATED_AT,
  aiRunSummary,
  briefEvent,
  type FakeAiRuns,
  fakeAiRuns,
  listingProposal as proposal,
  phaseEvent,
  proposalEvent,
} from "../../../test/aiRuns";
import type { ListingSave } from "../../../hooks/listingAutosave";
import { mockSeoReadiness, runDelivers, seoNotReady, seoReadiness } from "../../../test/editor";
import { deferred } from "../../../test/helpers";
import type { ListingDetail, ListingProposal, SeoReadinessResponse } from "../../../types";
import { READINESS_POLL_MS, useAiSeoMode } from "./useAiSeoMode";
import { listingDetail, listingEtsy } from "../../../test/listings";

function detail(over: Partial<ListingDetail> = {}): ListingDetail {
  return listingDetail({
    brief: "A relaxed hiking tee.",
    garment_materials: ["ring-spun cotton"],
    garment_product_type: "tee",
    garment_brand: "Comfort Colors",
    garment_model: "1717",
    etsy: listingEtsy({ title: "Take A Hike Tee", section: "Graphic Tees" }),
    design_content_hash: null,
    ...over,
  });
}

const HIKE = "take-a-hike";
const STALE = { is_stale: true, reasons: ["brief edited since"] };
const FRESH = proposal({ generated_at: "2026-09-24T00:00:00Z" });
const SAVED_AGAIN = "2026-09-17T10:10:00Z";

let runs: FakeAiRuns;

beforeEach(() => {
  localStorage.clear();
  runs = fakeAiRuns();
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

type Mode = ReturnType<typeof useAiSeoMode>;

/** The hook over `initial`, and what it asked of the editor. */
function renderMode(initial = detail()) {
  const asked = { update: vi.fn(), flush: vi.fn(), adopt: vi.fn() };
  const hook = renderHook(
    (d: ListingDetail) => useAiSeoMode(d, asked.update, asked.flush, undefined, asked.adopt),
    { initialProps: initial },
  );
  return {
    ...hook,
    ...asked,
    now: () => hook.result.current,
    says: (reason: string) => waitFor(() => expect(hook.result.current.reason).toBe(reason)),
    press: (choose: (mode: Mode) => void) => act(() => choose(hook.result.current)),
  };
}

/** The hook once the readiness endpoint has said ready. */
async function renderReady(initial = detail()) {
  const readiness = mockSeoReadiness();
  const hook = renderMode(initial);
  await waitFor(() => expect(hook.now().available).toBe(true));
  return { ...hook, readiness };
}

/** The hook with a proposal its own run delivered. */
async function withProposal(initial = detail()) {
  const hook = await renderReady(initial);
  const body = proposal();
  hook.press((mode) => mode.generate());
  await runDelivers(runs, body);
  await waitFor(() => expect(hook.now().proposal).not.toBeNull());
  return { ...hook, body };
}

const streaming = () => waitFor(() => expect(runs.streams).toHaveLength(1));

describe("useAiSeoMode availability", () => {
  it("is unavailable, and asks neither readiness nor a proposal, for an unnamed draft", async () => {
    const readiness = mockSeoReadiness();
    const { now } = renderMode(detail({ name: "" }));
    await waitFor(() => expect(now().available).toBe(false));
    expect(readiness).not.toHaveBeenCalled();
    expect(runs.loadProposal).not.toHaveBeenCalled();
  });

  /* Spec, *Representative artwork*: an empty light/dark pair has no image to send, and a
     colour's own design is never promoted to one. */
  it.each([
    ["there is no design", {}],
    ["neither base slot holds a file", { "on-light": null, "on-dark": null, black: "b.png" }],
  ])("is unavailable without calling the readiness endpoint when %s", async (_, design) => {
    const readiness = mockSeoReadiness();
    const { now } = renderMode(detail({ design }));
    const lacks = { label: "Design selected", ready: false };
    await waitFor(() => expect(now().requirements).toContainEqual(lacks));
    expect(now()).toMatchObject({ available: false, reason: null });
    expect(readiness).not.toHaveBeenCalled();
  });

  it("asks the server whether a custom listing has a sample, and is available once it has", async () => {
    /* A custom listing has no design file: the server finds its newest sample proof or its
       style reference, so the readiness check runs without a design. */
    const noSample = "the listing has no sample proof or style reference";
    const readiness = mockSeoReadiness(seoNotReady(noSample, { has_design: false }));
    const { now, says, press } = renderMode(detail({ kind: "custom", design: {} }));
    const requirements = (ready: boolean) => [
      { label: "Saved listing", ready: true },
      { label: "A sample or style reference", ready },
      { label: "SEO prompt and AI provider ready", ready },
    ];
    await says(noSample);
    expect(now()).toMatchObject({ available: false, requirements: requirements(false) });
    readiness.mockResolvedValue(seoReadiness());
    press((mode) => mode.recheck());
    await waitFor(() => expect(now().available).toBe(true));
    expect(now().requirements).toEqual(requirements(true));
  });

  it.each(["", "   "])(
    "is available with the brief %j, and the click drafts one",
    async (brief) => {
      const { now, press, readiness } = await renderReady(detail({ brief }));
      expect(readiness).toHaveBeenCalledWith(HIKE);
      expect(now()).toMatchObject({ draftsBrief: true, reason: null });
      expect(now().requirements.map(({ label }) => label)).not.toContain("Brief filled in");
      press((mode) => mode.generate());
      await waitFor(() => expect(runs.start).toHaveBeenCalledWith(HIKE, { draftBrief: true }));
    },
  );

  it.each([
    ["a save that leaves modified_at as it was", { save: { kind: "saved", savedAt: 2 } as const }],
    [
      "a change of the listing that wasn't saved here",
      { listing: detail({ modified_at: SAVED_AGAIN }) },
    ],
  ])("asks again after %s", async (_, change) => {
    const readiness = mockSeoReadiness();
    const initialProps: { listing: ListingDetail; save: ListingSave } = {
      listing: detail(),
      save: { kind: "saved", savedAt: 1 },
    };
    const { result, rerender } = renderHook(
      ({ listing, save }) => useAiSeoMode(listing, vi.fn(), vi.fn(), save),
      { initialProps },
    );
    await waitFor(() => expect(result.current.available).toBe(true));
    const asked = readiness.mock.calls.length;
    rerender({ ...initialProps, ...change });
    await waitFor(() => expect(readiness.mock.calls.length).toBeGreaterThan(asked));
  });

  it.each([
    ["the readiness endpoint says not ready", "no AI provider is ready"],
    ["the readiness check itself fails", "Could not check AI setup."],
  ])("stays unavailable when %s, and says why", async (_, reason) => {
    const answer = deferred<SeoReadinessResponse>();
    mockSeoReadiness().mockReturnValue(answer.promise);
    const { now, says } = renderMode();
    expect(now()).toMatchObject({ available: false, reason: "Checking AI setup..." });
    await act(async () => {
      if (reason.startsWith("Could")) answer.reject(new Error("network down"));
      else answer.resolve(seoNotReady(reason));
      await answer.promise.catch(() => undefined);
    });
    await says(reason);
    expect(now().available).toBe(false);
    const provider = { label: "SEO prompt and AI provider ready", ready: false };
    expect(now().requirements.at(-1)).toEqual(provider);
  });
});

describe("useAiSeoMode generation", () => {
  it("starts a run without drafting, and keeps the proposal it delivers", async () => {
    const body = proposal();
    const { now, press } = await renderReady();
    press((mode) => mode.generate());
    expect(now().phase).toBe("loading");
    await waitFor(() => expect(runs.start).toHaveBeenCalledWith(HIKE, { draftBrief: false }));
    await waitFor(() => expect(now().run.steps).toHaveLength(3));
    // The server's start, which the elapsed-time readout counts from.
    expect(now().startedAt).toBe(Date.parse(AI_RUN_CREATED_AT));
    await runDelivers(runs, body);
    expect(now()).toMatchObject({ phase: "idle", proposal: body });
  });

  it("moves to a failed phase, says why, and stores nothing when the run fails", async () => {
    const { now, press } = await renderReady();
    press((mode) => mode.generate());
    await streaming();
    const failure = "Etsy market search failed: timed out";
    runs.emit(phaseEvent("failed", failure));
    expect(now()).toMatchObject({ phase: "failed", failure, proposal: null });
  });

  it("cancels the run and returns to idle with no proposal", async () => {
    const { now, press } = await renderReady();
    press((mode) => mode.generate());
    await streaming();
    press((mode) => mode.cancel());
    runs.emit(phaseEvent("cancelled"));
    await waitFor(() => expect(runs.cancel).toHaveBeenCalledWith("run-1"));
    expect(now()).toMatchObject({ phase: "idle", proposal: null });
  });

  it("does not reopen drawers the seller resolved when the run replays after a reload", async () => {
    const first = await withProposal();
    first.press((mode) => mode.rejectTitle());
    await waitFor(() => expect(runs.cached.proposal?.resolution.title).toBe("dismissed"));
    first.unmount();

    runs.find.mockResolvedValue(aiRunSummary({ phase: "done" }));
    const { now } = renderMode();
    await waitFor(() => expect(now().proposal).not.toBeNull());
    await waitFor(() => expect(runs.streams).toHaveLength(2));
    const cached = runs.cached.proposal;
    runs.emit(proposalEvent(first.body), phaseEvent("done"));
    runs.cached.proposal = cached;
    expect(now().proposal?.resolution.title).toBe("dismissed");
  });
});

describe("useAiSeoMode while a batch or a deploy holds the listing", () => {
  const BATCH = "This listing is drafting in a batch. AI Mode is back once that is done.";
  const DEPLOYING = "This listing is deploying. AI Mode is back once the deploy finishes.";

  beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
  afterEach(() => vi.useRealTimers());

  const poll = () =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(READINESS_POLL_MS);
    });

  it("is disabled with the hint, follows the batch run live, and is back once it is done", async () => {
    const readiness = mockSeoReadiness(seoNotReady(BATCH, { batch_pending: true }));
    const { now, says } = renderMode();
    await says(BATCH);
    expect(now().available).toBe(false);
    expect(runs.streams).toHaveLength(0);

    // The row's turn comes while the editor is open.
    runs.find.mockResolvedValue(aiRunSummary({ id: "batch-run", origin: "batch" }));
    await poll();
    await streaming();
    expect(runs.stream().runId).toBe("batch-run");
    expect(now().run.busy).toBe(true);

    runs.emit(proposalEvent(proposal()), phaseEvent("done"));
    expect(now().proposal).not.toBeNull();
    readiness.mockResolvedValue(seoReadiness());
    await poll();
    await waitFor(() => expect(now().available).toBe(true));
    expect(runs.streams).toHaveLength(1);
  });

  it("is disabled with the hint and asks again until the deploy lets go", async () => {
    const readiness = mockSeoReadiness(seoNotReady(DEPLOYING, { deploying: true }));
    const { now, says } = renderMode();
    await says(DEPLOYING);
    expect(now().available).toBe(false);
    readiness.mockResolvedValue(seoReadiness());
    await poll();
    await waitFor(() => expect(now().available).toBe(true));
    expect(runs.streams).toHaveLength(0);
  });
});

describe("useAiSeoMode and the auto chain's brief", () => {
  it.each([
    ["puts a drafted brief into an empty field without saving it again", ""],
    ["leaves a brief the seller typed meanwhile alone", "My own words."],
  ])("%s", async (_, typed) => {
    const brief = "Retro sunset over mountains.";
    mockSeoReadiness();
    const { press, rerender, adopt, update } = renderMode(detail({ brief: "" }));
    press((mode) => mode.run.start({ draftBrief: true }));
    await streaming();
    if (typed) rerender(detail({ brief: typed }));
    runs.emit(briefEvent(brief));
    expect(adopt.mock.calls).toEqual(typed ? [] : [[{ brief }]]);
    expect(update).not.toHaveBeenCalled();
  });
});

describe("useAiSeoMode acceptance", () => {
  const TAGS = proposal().proposal.tags;
  const withTags = (tags: string[]) => detail({ etsy: { ...detail().etsy, tags } });
  const thirteen = Array.from({ length: 13 }, (_, i) => `existing-${i}`);

  type Resolution = Partial<ListingProposal["resolution"]>;
  /* Each choice, what it writes to the listing, and the drawers it closes. A resolution is shown
     at once and kept by the server, so both are checked. */
  it.each<[string, (mode: Mode) => void, object[], Resolution, string[]?]>([
    [
      "choosing a title updates the field and resolves only the title drawer",
      (mode) => mode.chooseTitle("Title B"),
      [{ title: "Title B" }],
      { title: "accepted" },
    ],
    [
      "rejecting the title drawer closes it without touching the field",
      (mode) => mode.rejectTitle(),
      [],
      { title: "dismissed" },
    ],
    [
      "choosing a lead patches the structured description and resolves only the lead drawer",
      (mode) => mode.chooseLead("Lead B"),
      [{ description: { lead: "Lead B", text: null, ref: null } }],
      { lead: "accepted" },
    ],
    [
      "toggling an unselected tag adds it without closing the tags drawer",
      (mode) => mode.toggleTag("tag-0"),
      [{ tags: ["tag-0"] }],
      {},
    ],
    [
      "toggling a selected tag removes it again",
      (mode) => mode.toggleTag("tag-0"),
      [{ tags: [] }],
      {},
      ["tag-0"],
    ],
    ["does not add a 14th tag", (mode) => mode.toggleTag("tag-0"), [], {}, thirteen],
    [
      "accepting best 13 replaces the whole tag collection and closes the tags drawer",
      (mode) => mode.acceptBestTags(),
      [{ tags: TAGS.slice(0, 13) }],
      { tags: "accepted" },
    ],
    [
      "closing the tags drawer resolves only tags",
      (mode) => mode.closeTags(),
      [],
      { tags: "dismissed" },
    ],
  ])("%s", async (_, choose, written, resolves, tags = []) => {
    const { now, press, update, flush, body } = await withProposal(withTags(tags));
    press(choose);
    expect(update.mock.calls).toEqual(written.map((etsy) => [{ etsy }]));
    expect(flush.mock.calls.length > 0).toBe(written.length > 0);
    const resolution = { title: "pending", tags: "pending", lead: "pending", ...resolves };
    await waitFor(() => expect(now().proposal?.resolution).toEqual(resolution));
    await waitFor(() => expect(runs.cached.proposal?.resolution).toEqual(resolution));
    const { generated_at } = body;
    // Recorded on the proposal it was made on.
    expect(runs.resolveProposal.mock.calls).toEqual(
      Object.keys(resolves).length > 0 ? [[HIKE, { generated_at, ...resolves }]] : [],
    );
  });

  it("has nothing pending once every drawer resolves, and the server keeps the record", async () => {
    const { now, press } = await withProposal();
    press((mode) => mode.rejectTitle());
    press((mode) => mode.closeTags());
    press((mode) => mode.rejectLead());
    const resolution = { title: "dismissed", tags: "dismissed", lead: "dismissed" };
    await waitFor(() => expect(runs.cached.proposal?.resolution).toEqual(resolution));
    await waitFor(() => expect(now().proposal).toBeNull());
  });

  it("reads the current proposal again when the one it resolved was replaced", async () => {
    const { now, press } = await withProposal();
    runs.cached.proposal = FRESH;
    press((mode) => mode.rejectTitle());
    await waitFor(() => expect(now().proposal).toEqual(FRESH));
  });
});

describe("useAiSeoMode proposal reconciliation", () => {
  /** The hook with its next resolution PATCH held back until the test answers it. */
  async function holding() {
    const hook = await withProposal();
    const held = deferred<ListingProposal | null>();
    runs.resolveProposal.mockReturnValueOnce(held.promise);
    /** The server's record of the proposal, its title resolved. */
    const resolved = (title: "accepted" | "dismissed", body = hook.body): ListingProposal => ({
      ...body,
      resolution: { ...body.resolution, title },
    });
    return {
      ...hook,
      held,
      resolved,
      answer: (body: ListingProposal) => act(async () => held.resolve(body)),
      rejectBoth: () =>
        hook.press((mode) => {
          mode.rejectTitle();
          mode.rejectLead();
        }),
    };
  }

  it("keeps a newer staleness judgment when an older resolution response arrives", async () => {
    const { now, press, rerender, body, answer, resolved } = await holding();
    press((mode) => mode.rejectTitle());
    const stale = { ...body, stale: STALE };
    runs.cached.proposal = stale;
    rerender(detail({ brief: "Edited brief", modified_at: SAVED_AGAIN }));
    await waitFor(() => expect(now().staleReason).toBe("brief edited since"));
    runs.cached.proposal = resolved("dismissed", stale);
    await answer(resolved("dismissed"));
    expect(now().staleReason).toBe("brief edited since");
    expect(now().proposal?.resolution.title).toBe("dismissed");
  });

  it("finishes queued choices on their listing after the editor navigates away", async () => {
    const { now, rerender, body, answer, resolved, rejectBoth } = await holding();
    rejectBoth();
    runs.cached.proposal = null;
    rerender(detail({ name: "another-listing" }));
    await waitFor(() => expect(runs.loadProposal).toHaveBeenCalledWith("another-listing"));
    runs.cached.proposal = resolved("dismissed");
    await answer(resolved("dismissed"));
    await waitFor(() => expect(runs.resolveProposal).toHaveBeenCalledTimes(2));
    const { generated_at } = body;
    expect(runs.resolveProposal).toHaveBeenLastCalledWith(HIKE, {
      generated_at,
      lead: "dismissed",
    });
    expect(now().proposal).toBeNull();
  });

  it("keeps later choices closed when an earlier resolution is acknowledged", async () => {
    const { now, answer, resolved, rejectBoth } = await holding();
    const shown = { title: "dismissed", lead: "dismissed", tags: "pending" };
    rejectBoth();
    await waitFor(() => expect(now().proposal?.resolution).toEqual(shown));
    await waitFor(() => expect(runs.resolveProposal).toHaveBeenCalledTimes(1));
    runs.cached.proposal = resolved("dismissed");
    await answer(resolved("dismissed"));
    await waitFor(() => expect(runs.cached.proposal?.resolution.lead).toBe("dismissed"));
    expect(now().proposal?.resolution).toEqual(shown);
  });

  it("ignores an old resolution response after a replacement proposal arrives", async () => {
    const { now, rerender, answer, resolved, rejectBoth } = await holding();
    rejectBoth();
    runs.cached.proposal = FRESH;
    rerender(detail({ modified_at: SAVED_AGAIN }));
    await waitFor(() => expect(now().proposal).toEqual(FRESH));
    await answer(resolved("dismissed"));
    expect(now().proposal).toEqual(FRESH);
    expect(runs.resolveProposal).toHaveBeenCalledTimes(1);
  });

  it("keeps a choice closed while the proposal is read again after it", async () => {
    const { now, press, answer, resolved } = await holding();
    runs.loadProposal.mockReturnValueOnce(deferred<ListingProposal | null>().promise);
    press((mode) => mode.rejectTitle());
    await waitFor(() => expect(now().proposal?.resolution.title).toBe("dismissed"));
    await answer(resolved("dismissed"));
    await waitFor(() => expect(runs.loadProposal).toHaveBeenCalledTimes(2));
    expect(now().proposal?.resolution.title).toBe("dismissed");
  });

  it("restores the server drawer state if a resolution fails", async () => {
    const { now, press, body, held } = await holding();
    press((mode) => mode.rejectTitle());
    await waitFor(() => expect(now().proposal?.resolution.title).toBe("dismissed"));
    await act(async () => held.reject(new Error("offline")));
    await waitFor(() => expect(now().proposal).toEqual(body));
  });

  it("ignores a late cache read once a live proposal has arrived", async () => {
    const late = deferred<ListingProposal | null>();
    runs.loadProposal.mockReturnValueOnce(late.promise);
    const { now, press } = await renderReady();
    press((mode) => mode.generate());
    await runDelivers(runs, FRESH);
    await waitFor(() => expect(now().proposal).toEqual(FRESH));
    await act(async () => late.resolve(proposal()));
    expect(now().proposal).toEqual(FRESH);
  });

  it("keeps a chosen drawer closed when a save reads the proposal before resolution finishes", async () => {
    const { now, press, rerender, body, answer, resolved } = await holding();
    const refresh = deferred<ListingProposal | null>();
    runs.loadProposal.mockReturnValueOnce(refresh.promise);
    press((mode) => mode.chooseTitle("Title B"));
    rerender(detail({ modified_at: SAVED_AGAIN }));
    await waitFor(() => expect(runs.loadProposal).toHaveBeenCalledTimes(2));
    await act(async () => refresh.resolve(body));
    expect(now().proposal?.resolution.title).toBe("accepted");
    await answer(resolved("accepted"));
  });
});

describe("useAiSeoMode restoring from the server", () => {
  beforeEach(() => void mockSeoReadiness());

  it("names what changed, from the server, and keeps every choice usable", async () => {
    const reasons = ["brief edited since", "colours changed since"];
    runs.cached.proposal = proposal({ stale: { is_stale: true, reasons } });
    const { now, press, update } = renderMode();
    await waitFor(() => expect(now().proposal).not.toBeNull());
    expect(now().staleReason).toBe("brief edited since, colours changed since");
    press((mode) => mode.chooseTitle("Title B"));
    press((mode) => mode.toggleTag("tag-0"));
    press((mode) => mode.acceptBestTags());
    expect(update.mock.calls.slice(0, 2)).toEqual([
      [{ etsy: { title: "Title B" } }],
      [{ etsy: { tags: ["tag-0"] } }],
    ]);
    expect(update).toHaveBeenCalledTimes(3);
  });

  it("opens the cached proposal on mount, and reads it again once the listing is saved", async () => {
    const body = proposal({
      resolution: { title: "accepted", tags: "pending", lead: "dismissed" },
    });
    runs.cached.proposal = body;
    const { now, rerender } = renderMode();
    await waitFor(() => expect(now().proposal).toEqual(body));
    expect(runs.loadProposal).toHaveBeenCalledWith(HIKE);
    expect(now().staleReason).toBeNull();
    runs.cached.proposal = { ...body, stale: STALE };
    rerender(detail({ brief: "A different brief.", modified_at: SAVED_AGAIN }));
    await waitFor(() => expect(now().staleReason).toBe("brief edited since"));
  });

  it("has nothing pending when every section of the cached proposal is resolved", async () => {
    const resolution = { title: "accepted", tags: "accepted", lead: "dismissed" } as const;
    runs.cached.proposal = proposal({ resolution });
    const { now } = renderMode();
    await waitFor(() => expect(runs.loadProposal).toHaveBeenCalled());
    expect(now().proposal).toBeNull();
  });

  it("drops the previous listing's proposal when the editor moves to another", async () => {
    runs.cached.proposal = proposal();
    const { now, rerender } = renderMode();
    await waitFor(() => expect(now().proposal).not.toBeNull());
    runs.cached.proposal = null;
    rerender(detail({ name: "another-listing" }));
    expect(now().proposal).toBeNull();
    await waitFor(() => expect(runs.loadProposal).toHaveBeenCalledWith("another-listing"));
    expect(now().proposal).toBeNull();
  });
});
