import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ListingSave } from "../../../hooks/listingAutosave";
import {
  aiRunSummary,
  briefEvent,
  type FakeAiRuns,
  fakeAiRuns,
  listingProposal,
  phaseEvent,
  proposalEvent,
  queriesEvent,
  stepEvent,
} from "../../../test/aiRuns";
import { refusal } from "../../../test/api";
import type { ListingDetail, MarketSnapshot } from "../../../types";
import { type AiRunHandlers, useAiRun } from "./useAiRun";
import { listingDetail } from "../../../test/listings";

/**
 * The editor's side of an AI run (features/market-seo-20260924/spec.md, *AI runs*): starting one,
 * following its events into `steps`, `queries`, `market` and `proposal`,
 * reattaching after a reload, cancelling -- and ADR-0003's auto chain, which
 * a design pick arms and the first successful save fires.
 *
 * The server is `test/aiRuns.ts`'s stand-in at `api/aiRuns.ts`'s seam; a
 * test pushes the events `core/application/ai/runner.py` would write.
 */

let runs: FakeAiRuns;

beforeEach(() => {
  runs = fakeAiRuns();
});

afterEach(() => {
  vi.restoreAllMocks();
});

function detail(over: Partial<ListingDetail> = {}): ListingDetail {
  return listingDetail({
    brief: "A relaxed hiking tee.",
    modified_at: "2026-09-25T10:00:00Z",
    ...over,
  });
}

const proposal = () => listingProposal({ generated_at: "2026-09-25T10:00:30Z" });

function snapshot(): MarketSnapshot {
  return {
    queries: ["retro hiking shirt", "mountain sunset tee", "hiking gift shirt"],
    found: 58,
    scored: 20,
    searched_at: "2026-09-25T10:00:20Z",
    listings: [],
    phrases: [],
    relaxed: false,
    empty: false,
    block: "",
  };
}

const saved = (at: number): ListingSave => ({ kind: "saved", savedAt: at });

interface Props {
  detail: ListingDetail;
  save?: ListingSave;
}

function setup(initial: Partial<Props> = {}) {
  const handlers = { onBrief: vi.fn(), onProposal: vi.fn() } satisfies AiRunHandlers;
  const props: Props = { detail: detail(), save: saved(1), ...initial };
  const view = renderHook((p: Props) => useAiRun(p.detail, p.save, handlers), {
    initialProps: props,
  });
  return { ...view, ...handlers, run: () => view.result.current };
}

/** The editor over a run it started, now at `phase`. */
async function started({ draftBrief = false, phase = "running" } = {}) {
  const view = setup();
  act(() => view.run().start({ draftBrief }));
  await waitFor(() => expect(view.run().phase).toBe(phase));
  return view;
}

/** Lets every pending effect and promise settle. */
const settle = () => act(async () => {});

const LEAD = "Retro sunset over mountains.";
const SEARCHING = "Searching Etsy for 3 phrases…";

describe("useAiRun starting and following a run", () => {
  it("is idle, with no steps, when the listing has no run", async () => {
    const { run } = setup();
    await waitFor(() => expect(runs.find).toHaveBeenCalledWith("take-a-hike"));
    expect(run()).toMatchObject({ phase: "idle", steps: [], busy: false });
    act(() => run().cancel());
    expect(runs.cancel).not.toHaveBeenCalled();
  });

  it("starts a run and follows its stream, latest step event first, until the editor goes", async () => {
    const started_at = "2026-09-25T10:03:00Z";
    runs.start.mockResolvedValue(aiRunSummary({ created_at: "2026-09-25T10:00:00Z", started_at }));
    const view = setup();
    act(() => view.run().start({ draftBrief: false }));
    expect(view.run().busy).toBe(true);
    await waitFor(() => expect(view.run().phase).toBe("running"));
    expect(runs.start).toHaveBeenCalledWith("take-a-hike", { draftBrief: false });
    expect(view.run()).toMatchObject({ autoNotice: false, startedAt: Date.parse(started_at) });
    expect(runs.stream().runId).toBe("run-1");
    const brief = { id: "brief", state: "skipped", detail: "You wrote the brief, so it was kept" };
    const seo = { id: "seo", state: "pending", detail: null };
    expect(view.run().steps).toEqual([brief, { ...seo, id: "market" }, seo]);
    runs.emit(
      stepEvent("market", "active", "Choosing Etsy searches from the brief"),
      stepEvent("market", "active", SEARCHING),
    );
    const market = { id: "market", state: "active", detail: SEARCHING };
    expect(view.run().steps).toEqual([brief, market, seo]);
    // The run carries on without the editor.
    view.unmount();
    expect(runs.stream().closed).toBe(true);
    expect(runs.cancel).not.toHaveBeenCalled();
  });

  it("holds the searches and the market snapshot as they arrive", async () => {
    const { run } = await started();
    runs.emit(queriesEvent(snapshot().queries));
    expect(run()).toMatchObject({ queries: snapshot().queries, market: null });
    runs.emit({ type: "market", seq: 99, snapshot: snapshot() });
    expect(run().market).toEqual(snapshot());
  });

  it("hands over a brief it wrote and each proposal, keeping quiet about a brief it did not write", async () => {
    const { onBrief, onProposal } = await started({ draftBrief: true });
    runs.emit(briefEvent(LEAD, false));
    expect(onBrief).not.toHaveBeenCalled();
    runs.emit(briefEvent(LEAD), proposalEvent(proposal()));
    expect(onBrief).toHaveBeenCalledWith(LEAD);
    const running = expect.objectContaining({ phase: "running" });
    expect(onProposal).toHaveBeenCalledWith(expect.objectContaining(proposal()), running);
  });

  it("ends with the run's phase, and a failure keeps its message", async () => {
    const { run } = await started();
    const message = "Etsy market search failed: timed out";
    runs.emit(stepEvent("market", "failed", message), phaseEvent("failed", message));
    runs.end();
    expect(run()).toMatchObject({ phase: "failed", busy: false, message });
  });

  it.each([
    [
      "a refusal, naming the rule",
      () => runs.start.mockResolvedValue(refusal(409, "the listing brief is empty")),
      "the listing brief is empty",
    ],
    [
      "a server it could not reach",
      () => runs.start.mockRejectedValue(new Error("network down")),
      "The server could not be reached.",
    ],
  ])("reports %s as a failure", async (_, answer, message) => {
    answer();
    const { run } = await started({ phase: "failed" });
    expect(run().message).toBe(message);
    expect(runs.streams).toEqual([]);
  });

  it("follows the run already active for the listing instead of starting another", async () => {
    const active = { detail: "An AI run is already running.", active_run: "run-0" };
    runs.start.mockResolvedValue(Response.json(active, { status: 409 }));
    const { run } = setup();
    await waitFor(() => expect(runs.find).toHaveBeenCalledTimes(1));
    runs.find.mockResolvedValue(aiRunSummary({ id: "run-0" }));
    act(() => run().start({ draftBrief: false }));
    await waitFor(() => expect(runs.stream().runId).toBe("run-0"));
    expect(run().phase).toBe("running");
  });

  it("says so when the stream is lost mid-run", async () => {
    const { run } = await started();
    act(() => runs.stream().options.onError?.(new Error("connection reset")));
    expect(run().phase).toBe("failed");
    expect(run().message).toMatch(/reload/i);
  });
});

describe("useAiRun while a backup holds the run", () => {
  beforeEach(() => {
    const steps = (["brief", "market", "seo"] as const).map((id) => ({
      id,
      state: "pending" as const,
      detail: null,
    }));
    const held = { phase: "queued", started_at: null, waiting_for_backup: true } as const;
    runs.start.mockResolvedValue(aiRunSummary({ ...held, steps }));
  });

  it("is busy and queued until the run's first step, then running and writing the brief", async () => {
    const { run, onBrief } = await started({ draftBrief: true, phase: "queued" });
    expect(run()).toMatchObject({ busy: true, startedAt: null });
    const before = Date.now();
    runs.emit(stepEvent("brief", "active", "Drafting a brief from the design"));
    expect(run().phase).toBe("running");
    expect(run().startedAt).toBeGreaterThanOrEqual(before);
    runs.emit(briefEvent(LEAD));
    expect(onBrief).toHaveBeenCalledWith(LEAD);
  });

  it("cancels a held run", async () => {
    const { run } = await started({ phase: "queued" });
    act(() => run().cancel());
    await waitFor(() => expect(runs.cancel).toHaveBeenCalledWith("run-1"));
  });
});

describe("useAiRun reattaching", () => {
  it("replays a run still in flight after a reload", async () => {
    runs.find.mockResolvedValue(aiRunSummary({ id: "run-7" }));
    const { run } = setup();
    await waitFor(() => expect(runs.stream().runId).toBe("run-7"));
    expect(run().phase).toBe("running");
    runs.emit(
      stepEvent("brief", "done", "Drafted from take-a-hike.png"),
      stepEvent("market", "active", SEARCHING),
    );
    expect(run().steps[1]).toEqual({ id: "market", state: "active", detail: SEARCHING });
  });

  it("hands over the proposal of a run that had already finished, but not its brief", async () => {
    // The listing that loaded has the brief already, or the seller has changed it since.
    runs.find.mockResolvedValue(aiRunSummary({ phase: "done" }));
    const { run, onBrief, onProposal } = setup();
    await waitFor(() => expect(runs.streams).toHaveLength(1));
    runs.emit(briefEvent("Drafted an hour ago."), proposalEvent(proposal()), phaseEvent("done"));
    const done = expect.objectContaining({ phase: "done" });
    expect(onProposal).toHaveBeenCalledWith(expect.objectContaining(proposal()), done);
    expect(run().phase).toBe("done");
    expect(onBrief).not.toHaveBeenCalled();
  });

  const NO_BASE = { "on-light": null, "on-dark": null };
  it.each<[string, Partial<Props>]>([
    ["is not saved yet", { detail: detail({ name: "" }), save: { kind: "unnamed" } }],
    [
      "has no representative artwork, only a colour's own design",
      { detail: detail({ design: { ...NO_BASE, black: "designs/black.png" } }) },
    ],
  ])("asks nothing for a listing that %s", async (_, props) => {
    setup(props);
    await settle();
    expect(runs.find).not.toHaveBeenCalled();
  });

  it("asks for one whose only base file is the dark slot, staying idle when that fails", async () => {
    runs.find.mockRejectedValue(new Error("network down"));
    const { run } = setup({
      detail: detail({ design: { ...NO_BASE, "on-dark": "designs/x.png" } }),
    });
    await waitFor(() => expect(runs.find).toHaveBeenCalledWith("take-a-hike"));
    await settle();
    expect(run().phase).toBe("idle");
  });
});

describe("useAiRun cancelling", () => {
  it("stays busy after a cancel until the run's own cancelled phase arrives", async () => {
    const { run } = await started();
    act(() => run().cancel());
    await waitFor(() => expect(runs.cancel).toHaveBeenCalledWith("run-1"));
    expect(run().busy).toBe(true);
    runs.emit(stepEvent("market", "pending", "Cancelled"), phaseEvent("cancelled"));
    expect(run()).toMatchObject({ phase: "cancelled", busy: false });
  });

  it("lets the server's own ending win when the run finished first", async () => {
    runs.cancel.mockResolvedValue(false);
    const { run } = await started();
    act(() => run().cancel());
    runs.emit(phaseEvent("done"));
    expect(run().phase).toBe("done");
  });
});

describe("useAiRun auto chain", () => {
  /** A pick on a listing with an empty brief, then the saves that follow. */
  function picked(over: Partial<ListingDetail> = {}) {
    const showing = saved(1);
    const view = setup({ detail: detail({ brief: "", ...over }), save: showing });
    act(() => view.run().arm());
    return {
      ...view,
      showing,
      /** The editor now shows the empty-brief listing with `next`, at `save`. */
      show: async (save: ListingSave, next: Partial<ListingDetail> = {}) => {
        view.rerender({ detail: detail({ brief: "", ...next }), save });
        await settle();
      },
    };
  }
  const starts = () => runs.start.mock.calls.map(([, asked]) => asked);

  it("fires once, on the first successful save after the pick, drafting the brief", async () => {
    const { run, show, showing } = picked();
    await show(showing);
    await show({ kind: "saving" });
    expect(starts()).toEqual([]);
    await show(saved(2));
    expect(runs.start).toHaveBeenCalledWith("take-a-hike", { draftBrief: true });
    expect(run().autoNotice).toBe(true);
    await show(saved(3));
    expect(starts()).toHaveLength(1);
  });

  it.each<[string, Partial<ListingDetail>, ListingSave]>([
    ["garment profile", { garment_profile: "" }, saved(2)],
    ["name", { name: "" }, { kind: "unsaved" }],
    ["representative artwork", { design: { "on-light": null, "on-dark": null } }, saved(2)],
  ])(
    "waits for the save that carries a %s, not the edit that chose it",
    async (_, lacking, save) => {
      /* Choosing one changes the editor at once, while the save showing is still the one before:
       the file has nothing yet. */
      const { show } = picked(lacking);
      await show(save, lacking);
      await show(save);
      expect(starts()).toEqual([]);
      await show(saved(3));
      expect(starts()).toHaveLength(1);
    },
  );

  it("skips the brief when the seller wrote one before it fired", async () => {
    await picked().show(saved(2), { brief: "My own words." });
    expect(starts()).toEqual([{ draftBrief: false }]);
  });

  it("is not armed by a pick on a listing that already has a brief", async () => {
    const written = { brief: "Already here." };
    await picked(written).show(saved(2), written);
    expect(starts()).toEqual([]);
  });

  it("never fires again after a failure without a new pick, and a new pick re-arms it", async () => {
    runs.start.mockResolvedValue(refusal(409, "no AI provider is ready"));
    const { run, show } = picked();
    await show(saved(2));
    expect(run().phase).toBe("failed");
    await show(saved(3));
    expect(starts()).toHaveLength(1);
    act(() => run().arm());
    await show(saved(4));
    expect(starts()).toHaveLength(2);
  });

  it("is disarmed by leaving the editor", async () => {
    picked().unmount();
    await settle();
    expect(starts()).toEqual([]);
  });
});
