import type { ListingRunView, RunDelta, RunOverview, RunView } from "../../types";

export type StageRuntimeStatus = ListingRunView["stage_runtime"][string];

const EMPTY_LISTING: ListingRunView = {
  reviewed_plan: null,
  plan: null,
  fingerprint: null,
  plan_failure: null,
  failure_message: null,
  stale: false,
  checking_stage: null,
  stage_runtime: {},
  previews_rendered: [],
  group: "attention",
  status: "Needs attention",
  previews_waiting: [],
};

const NO_WORK = { listings: 0, nothing_to_do: false };

/** `run_overview.py`'s `RunOverview()`: a queued run's. */
export const initialOverview: RunOverview = {
  stage: "planning",
  finished: false,
  counts: { add: 0, edit: 0, remove: 0 },
  previews: { required: 0, ready: 0 },
  stages: [],
  result: { succeeded: 0, failed: 0, stale: 0, blocked: 0, partial: false },
  work: NO_WORK,
  work_publishing: NO_WORK,
  going_live: [],
};

export const initialRunView: RunView = {
  version: 0,
  phase: "queued",
  apply_started: false,
  phase_times: {},
  generated_at: null,
  result_at: null,
  reviewed_listing_order: [],
  listings: {},
  current_listing: null,
  current_stage: null,
  overview: initialOverview,
};

/** `view` with one streamed delta merged in. */
export function mergeDelta(view: RunView, delta: RunDelta): RunView {
  const listings = { ...view.listings };
  for (const [name, patch] of Object.entries(delta.listings)) {
    listings[name] = { ...EMPTY_LISTING, ...listings[name], ...patch };
  }
  return { ...view, ...delta.run, listings };
}
