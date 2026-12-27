import { act, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { StepStrip } from "./StepStrip";
import type { StageRuntimeStatus } from "./deployState";
import { plan, stage } from "../../test/plans";

const at = (ms: number) => new Date(ms).toISOString();

describe("StepStrip", () => {
  it("draws exactly the stages the plan returned, in order -- one for a retract-only plan", () => {
    render(
      <StepStrip
        plan={plan([stage({ stage: "retract", will_run: true, reason: "marked for deletion" })])}
        stageRuntime={{}}
        heading="What apply will do"
      />,
    );

    expect(screen.getByText("Remove from Etsy")).toBeInTheDocument();
    expect(screen.getByText("marked for deletion")).toBeInTheDocument();
    expect(screen.queryByText("Render mockups")).not.toBeInTheDocument();
  });

  it("shows a stage with no changes as skipped, and a blocked one as blocked", () => {
    render(
      <StepStrip
        plan={plan([
          stage({ stage: "render", will_run: false }),
          stage({ stage: "publish", blocked: "below cost\nraise the price" }),
        ])}
        stageRuntime={{}}
        heading="What apply will do"
      />,
    );

    expect(screen.getByText("No changes")).toBeInTheDocument();
    expect(screen.getByText("Blocked")).toBeInTheDocument();
  });

  it("overlays applying/applied/failed from stageRuntime over the static plan", () => {
    const runtime: Record<string, StageRuntimeStatus> = {
      render: { kind: "applied", started_at: at(1_000), finished_at: at(3_500) },
      printify_product: { kind: "applying", log: "PUT product 123", started_at: at(Date.now()) },
      publish: {
        kind: "failed",
        message: "Etsy rejected the request",
        started_at: at(10_000),
        finished_at: at(22_900),
      },
    };
    render(
      <StepStrip
        plan={plan([
          stage({ stage: "render", will_run: true, reason: "x" }),
          stage({ stage: "printify_product", will_run: true, reason: "y" }),
          stage({ stage: "publish", will_run: true, reason: "z" }),
          stage({ stage: "etsy_listing", will_run: true, reason: "w" }),
        ])}
        stageRuntime={runtime}
        heading="What apply did"
      />,
    );

    expect(screen.getByText("Done")).toBeInTheDocument();
    expect(
      screen.getByText((_, node) => node?.textContent === "› PUT product 123"),
    ).toBeInTheDocument();
    expect(screen.getByText("Etsy rejected the request")).toBeInTheDocument();
    // etsy_listing was never reached because publish failed before it.
    expect(screen.getByText("Not reached")).toBeInTheDocument();
    expect(screen.getByLabelText("Elapsed 2s")).toBeInTheDocument();
    expect(screen.getByLabelText("Elapsed 12s")).toBeInTheDocument();
    expect(document.querySelector(".dv-step--running .spinner")).toBeInTheDocument();
  });

  it("counts from 0 for a time it can't read", () => {
    const publish = { kind: "applied" as const, started_at: "not a time", finished_at: at(3_000) };
    render(
      <StepStrip
        plan={plan([stage({ stage: "publish" })])}
        stageRuntime={{ publish }}
        heading=""
      />,
    );
    expect(screen.getByLabelText("Elapsed 3s")).toBeInTheDocument();
  });

  it("updates a running stage's elapsed time and stops at the recorded finish time", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-09-17T10:00:00Z"));
    const started_at = at(Date.now());
    const finished_at = at(Date.now() + 1_250);
    const { rerender } = render(
      <StepStrip
        plan={plan([stage({ stage: "publish", will_run: true, reason: "x" })])}
        stageRuntime={{ publish: { kind: "applying", log: null, started_at } }}
        heading="What apply will do"
      />,
    );

    expect(screen.getByLabelText("Elapsed 0s")).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(1_250));
    expect(screen.getByLabelText("Elapsed 1s")).toBeInTheDocument();

    rerender(
      <StepStrip
        plan={plan([stage({ stage: "publish", will_run: true, reason: "x" })])}
        stageRuntime={{ publish: { kind: "applied", started_at, finished_at } }}
        heading="What apply did"
      />,
    );
    act(() => vi.advanceTimersByTime(5_000));
    expect(screen.getByLabelText("Elapsed 1s")).toBeInTheDocument();
    vi.useRealTimers();
  });
});

/** `group` is the engine's, never inferred from a name. */
describe("StepStrip's grouped stages", () => {
  it("nests etsy_videos under Etsy media, by the group the engine gave it", () => {
    render(
      <StepStrip
        plan={plan([
          stage({ stage: "etsy_listing" }),
          stage({ stage: "etsy_media", will_run: true, reason: "the media manifest changed" }),
          stage({
            stage: "etsy_videos",
            group: "etsy_media",
            will_run: true,
            reason: "2 video(s)",
          }),
        ])}
        stageRuntime={{}}
        heading="What apply will do"
      />,
    );

    const group = screen.getByRole("group", { name: "Etsy media" });
    expect(within(group).getByText("Etsy media")).toBeInTheDocument();
    expect(within(group).getByText("Etsy videos")).toBeInTheDocument();
    expect(within(group).getByText("2 video(s)")).toBeInTheDocument();
    expect(within(group).queryByText("Etsy listing")).not.toBeInTheDocument();
  });

  it("draws a grouped stage on its own when the stage it belongs under is not in the plan", () => {
    render(
      <StepStrip
        plan={plan([stage({ stage: "etsy_videos", group: "etsy_media" })])}
        stageRuntime={{}}
        heading="What apply will do"
      />,
    );

    expect(screen.queryByRole("group")).not.toBeInTheDocument();
    expect(screen.getByText("Etsy videos")).toBeInTheDocument();
  });

  it("marks a grouped stage after a failed one as not reached", () => {
    render(
      <StepStrip
        plan={plan([
          stage({ stage: "etsy_media", will_run: true }),
          stage({ stage: "etsy_videos", group: "etsy_media", will_run: true }),
        ])}
        stageRuntime={{
          etsy_media: { kind: "failed", started_at: at(0), finished_at: at(1), message: "boom" },
        }}
        heading="What apply did"
      />,
    );

    expect(screen.getByText("Not reached")).toBeInTheDocument();
  });
});
