import { useEffect, useMemo, useState } from "react";
import { getMarketSnapshot } from "../../../api/market";
import { showAnswer, useData } from "../../../shell/query";
import type { MarketSnapshot } from "../../../types";
import type { AiRun } from "../aiSeo/useAiRun";
import type { MarketPanelState } from "./MarketListingsPanel";

export type MarketRun = Pick<AiRun, "busy" | "steps" | "queries" | "market">;

function shown(snapshot: MarketSnapshot): MarketPanelState {
  return snapshot.empty
    ? { kind: "empty", queries: snapshot.queries }
    : { kind: "ready", snapshot };
}

export function useMarketPanel(listing: string, run: MarketRun): MarketPanelState | null {
  const [watched, setWatched] = useState(false);
  if (run.busy && !watched) setWatched(true);

  const queryKey = useMemo(() => ["market-snapshot", listing], [listing]);
  const { data = null } = useData({
    queryKey,
    queryFn: () => getMarketSnapshot(listing),
    enabled: listing !== "",
  });
  useEffect(() => {
    if (run.market !== null) showAnswer(queryKey, run.market);
  }, [run.market, queryKey]);

  const step = run.steps.find((s) => s.id === "market");
  if (step?.state === "active") return { kind: "loading", queries: run.queries };
  if (step?.state === "failed" && watched) return null;
  const snapshot = run.market ?? data;
  return snapshot === null ? null : shown(snapshot);
}
