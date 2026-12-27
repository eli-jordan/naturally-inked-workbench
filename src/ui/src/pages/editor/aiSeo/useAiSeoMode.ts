import { useCallback, useEffect, useRef } from "react";
import type { ListingSave } from "../../../hooks/listingAutosave";
import { client, dataOf } from "../../../api/client";
import { keepWhile, queryClient, useData } from "../../../shell/query";
import type { ListingDetail, ListingProposal } from "../../../types";
import { representative } from "../artwork";
import { useProposalReview } from "./useProposalReview";
import { type AiRun, useAiRun } from "./useAiRun";
import type { MarketPanelState } from "../market/MarketListingsPanel";
import { useMarketPanel } from "../market/useMarketPanel";

export type AiSeoPhase = "idle" | "loading" | "failed";

export interface AiSeoMode {
  available: boolean;
  requirements: { label: string; ready: boolean }[];
  reason: string | null;
  phase: AiSeoPhase;
  proposal: ListingProposal | null;
  staleReason: string | null;
  generate: () => void;
  draftsBrief: boolean;
  cancel: () => void;
  failure: string | null;
  startedAt: number | null;
  /** Ask the server again: a custom listing's samples change outside `detail`. */
  recheck: () => void;
  run: AiRun;
  market: MarketPanelState | null;
  chooseTitle: (value: string) => void;
  rejectTitle: () => void;
  chooseLead: (value: string) => void;
  rejectLead: () => void;
  toggleTag: (tag: string) => void;
  acceptBestTags: () => void;
  closeTags: () => void;
}

/** How often the editor looks again while batch work or a deploy owns the listing. */
export const READINESS_POLL_MS = 3000;

/** `has_design`: whether the run has an image to look at, which on a custom listing is a sample
 * proof or the style reference, and only the server can see. */
const NOT_READY = {
  ready: false,
  reason: null,
  has_design: false,
  batch_pending: false,
  deploying: false,
};

const readinessKey = (name: string) => ["ai-readiness", name];

/** AI Mode's design requirement. A custom listing has no design file: its run looks at the
 * newest sample proof or the style reference, which the server finds. */
function designRequirement(detail: ListingDetail, serverHasDesign: boolean) {
  return detail.kind === "custom"
    ? { label: "A sample or style reference", ready: serverHasDesign }
    : { label: "Design selected", ready: representative(detail.design) !== null };
}

export function useAiSeoMode(
  detail: ListingDetail,
  onUpdate: (patch: Record<string, unknown>) => void,
  onFlush: () => void,
  save?: ListingSave,
  onAdopt?: (patch: Record<string, unknown>) => void,
): AiSeoMode {
  const review = useProposalReview(detail, onUpdate, onFlush, save);
  const latestDetail = useRef(detail);
  const latestOnAdopt = useRef(onAdopt);
  useEffect(() => {
    latestDetail.current = detail;
    latestOnAdopt.current = onAdopt;
  });
  const onBrief = useCallback((text: string) => {
    if (latestDetail.current.brief.trim() !== "") return;
    latestOnAdopt.current?.({ brief: text });
  }, []);

  const run = useAiRun(detail, save, { onBrief, onProposal: review.onProposal });
  const market = useMarketPanel(detail.name, run);

  const name = detail.name;
  // Checked before any network call. An empty brief is not one: the button
  // drafts it. A listing with no name or no design cannot have had a run.
  const prerequisitesMet =
    name !== "" && (detail.kind === "custom" || representative(detail.design) !== null);
  const saved = save === undefined || save.kind === "saved";
  const canCheck = prerequisitesMet && saved;

  // Only what the endpoint answered. The prerequisites come straight from `detail`, so an edit
  // the server has not seen yet disables the control at once.
  const { data: remote = NOT_READY } = useData({
    queryKey: [...readinessKey(name), detail.modified_at, save],
    queryFn: () =>
      dataOf(
        client.GET("/api/listings/{name}/ai-seo/readiness", { params: { path: { name } } }),
      ).catch(() => ({ ...NOT_READY, reason: "Could not check AI setup." })),
    enabled: canCheck,
    placeholderData: keepWhile(readinessKey(name)),
    gcTime: 0,
  });
  const recheck = useCallback(
    () => void queryClient.invalidateQueries({ queryKey: readinessKey(name) }),
    [name],
  );
  const { batch_pending: batchPending, deploying } = remote;
  const design = designRequirement(detail, remote.has_design);
  const hasDesign = design.ready;
  const hasBrief = detail.brief.trim() !== "";

  const follow = run.follow;
  const refreshProposal = review.refresh;
  useEffect(() => {
    if (!batchPending && !deploying) return;
    const timer = setInterval(() => {
      if (batchPending) follow();
      recheck();
      refreshProposal();
    }, READINESS_POLL_MS);
    return () => clearInterval(timer);
  }, [batchPending, deploying, follow, recheck, refreshProposal]);

  const ready = canCheck && remote.ready;
  const reason = canCheck && !ready ? (remote.reason ?? "Checking AI setup...") : null;
  const requirements = [
    { label: "Saved listing", ready: name !== "" && saved },
    { label: design.label, ready: hasDesign },
    { label: "SEO prompt and AI provider ready", ready },
  ];

  const startRun = run.start;
  const generate = useCallback(
    () => startRun({ draftBrief: latestDetail.current.brief.trim() === "" }),
    [startRun],
  );
  const settledPhase = run.phase === "failed" ? "failed" : "idle";
  const phase: AiSeoPhase = run.busy ? "loading" : settledPhase;

  return {
    available: ready,
    requirements,
    reason,
    phase,
    proposal: review.proposal,
    staleReason: review.staleReason,
    generate,
    draftsBrief: !hasBrief,
    cancel: run.cancel,
    failure: run.phase === "failed" ? run.message : null,
    startedAt: run.startedAt,
    recheck,
    run,
    market,
    ...review.actions,
  };
}
