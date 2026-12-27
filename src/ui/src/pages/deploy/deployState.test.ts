import { describe, expect, it } from "vitest";
import { stage as stagePlan } from "../../test/plans";
import { phaseDelta, plannedDelta, viewOf } from "../../test/runViews";
import type { PlanDTO, StagePlanDTO } from "../../types";
import { initialRunView, mergeDelta } from "./deployState";

/**
 * The server folds a run's events into its view (`run_view.py`, tested there); this side
 * merges the streamed deltas.
 */

const LISTING = "mushroom-club-tee";

function plan(stagePlans: StagePlanDTO[], overrides: Partial<PlanDTO> = {}): PlanDTO {
  return {
    listing: LISTING,
    is_live: false,
    etsy_listing_id: 1698234512,
    publishable: false,
    stage_plans: stagePlans,
    ...overrides,
  };
}

const RENDER_RUN = stagePlan({ stage: "render", will_run: true, reason: "scenes changed" });

describe("mergeDelta", () => {
  it("replaces the run fields a delta names and patches only the listing fields it names", () => {
    const planned = viewOf([phaseDelta("planning"), plannedDelta(plan([RENDER_RUN]), "fp-1")]);
    const merged = mergeDelta(planned, {
      id: 3,
      run: { phase: "ready", version: 3 },
      listings: { [LISTING]: { checking_stage: "render" } },
    });

    expect(merged.version).toBe(3);
    expect(merged.phase).toBe("ready");
    expect(merged.listings[LISTING]?.plan).toEqual(plan([RENDER_RUN]));
    expect(merged.listings[LISTING]?.fingerprint).toBe("fp-1");
    expect(merged.listings[LISTING]?.checking_stage).toBe("render");
    expect(planned.phase).toBe("planning");
  });

  it("gives a listing it has not seen every field", () => {
    const merged = mergeDelta(initialRunView, {
      id: 1,
      run: {},
      listings: { other: { failure_message: "invalid" } },
    });

    expect(merged.listings.other).toMatchObject({ plan: null, stale: false, stage_runtime: {} });
    expect(merged.listings.other?.failure_message).toBe("invalid");
  });
});
