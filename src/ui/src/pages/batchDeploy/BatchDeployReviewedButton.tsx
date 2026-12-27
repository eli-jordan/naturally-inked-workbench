import { useState } from "react";
import { useNavigate } from "react-router-dom";
import type { BatchDetail } from "../../api/batches";
import { waitsForReview } from "../batches/rowKinds";
import { NOT_STARTED, startBatchDeploy } from "./startBatchDeploy";
import { useBatchRun } from "./useBatchRun";

/** The batch's latest deploy (its progress, review or result) while running or not yet seen. */
export function BatchRunStatus({
  batchId,
  className = "",
}: {
  batchId: string;
  className?: string;
}) {
  const navigate = useNavigate();
  const run = useBatchRun(batchId);
  if (run === null) return null;
  return (
    <button
      type="button"
      className={`btn btn-secondary ${className}`}
      onClick={() => navigate(run.url)}
    >
      {run.prefix} · {run.label} →
    </button>
  );
}

/** **Deploy approved (N)**: plans a deploy of the batch's approved listings, and is the filled
 * button once none waits for review. `compact` reads Deploy (N), the phone's round button beside
 * the batch's name. */
export function BatchDeployButton({
  batch: { id, rows },
  onError,
  compact = false,
}: {
  batch: Pick<BatchDetail, "id" | "rows">;
  onError: (message: string) => void;
  compact?: boolean;
}) {
  const navigate = useNavigate();
  const [starting, setStarting] = useState(false);

  const deployable = rows.filter((row) => row.deployable).length;
  const words = `Deploy approved (${deployable})`;

  async function start() {
    setStarting(true);
    onError("");
    await startBatchDeploy(id).then(navigate, () => onError(NOT_STARTED));
    setStarting(false);
  }

  return (
    <button
      type="button"
      className={`btn ${rows.some(waitsForReview) ? "btn-secondary" : "btn-primary"} ${compact ? "min-h-[44px] rounded-pill whitespace-nowrap" : ""}`}
      disabled={deployable === 0 || starting}
      title={deployable === 0 ? "No approved listings have changes to deploy" : undefined}
      aria-label={words}
      onClick={() => void start()}
    >
      {compact ? `Deploy (${deployable})` : words}
    </button>
  );
}
