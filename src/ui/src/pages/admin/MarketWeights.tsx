import { useState } from "react";
import { ArrowCounterClockwiseIcon } from "@phosphor-icons/react/dist/csr/ArrowCounterClockwise";
import { SplitBar } from "../../components/ui/SplitBar";
import { METRICS, sharesOf, weightsOf } from "./marketShares";
import { Panel } from "./Panel";

const SEG = [
  "var(--color-accent-600)",
  "var(--color-accent-400)",
  "var(--color-accent-2-700)",
  "var(--color-accent-2-400)",
  "var(--color-neutral-700)",
  "var(--color-neutral-400)",
];

export function MarketWeights({
  weights,
  defaults,
  locked,
  onSave,
}: {
  weights: Record<string, number>;
  defaults: Record<string, number>;
  locked: boolean;
  onSave: (weights: Record<string, number>) => void;
}) {
  const [shares, setShares] = useState(() => sharesOf(weights));
  const fallback = sharesOf(defaults);
  const save = (next: number[]) => {
    setShares(next);
    onSave(weightsOf(next));
  };

  return (
    <Panel
      id="settings-market"
      title="Market SEO scoring"
      lede="How much each signal counts when ranking comparable Etsy listings. Drag the dividers to share out 100%; the arrow keys move a focused divider by 1 (Shift for 5)."
    >
      <SplitBar
        labels={METRICS.map((metric) => metric.label)}
        colors={SEG}
        shares={shares}
        locked={locked}
        caption={(share) => (share >= 9 ? `${share}%` : "")}
        classes={{
          bar: "mb-4",
          segment: "even:text-text nth-6:rounded-r-sm",
          grip: "[transition:transform_0.1s] motion-reduce:[transition:none]",
        }}
        onChange={save}
      >
        {(shown) => (
          <ul className="m-0 grid list-none grid-cols-3 gap-x-6 gap-y-0 p-0 [@media(max-width:950px)_and_(not_(max-width:580px))]:grid-cols-2 [@media(max-width:580px)]:grid-cols-[1fr]">
            {METRICS.map((metric, i) => (
              <li
                key={metric.key}
                className={`grid grid-cols-[14px_minmax(0,1fr)_auto] items-center gap-[6px] border-b border-b-divider py-2 ${shown[i] === 0 ? "opacity-60" : ""}`}
              >
                <span
                  className="h-[10px] w-[10px] rounded-[2px] [outline:1px_solid_var(--color-divider)]"
                  style={{ background: shown[i] ? SEG[i] : "transparent" }}
                />
                <span className="flex flex-col">
                  <span className="text-md font-semibold">{metric.label}</span>
                  <span className="text-xs text-ink-soft">{metric.hint}</span>
                </span>
                <span
                  className={`sp-legend__pct ${shown[i] === 0 ? "text-sm font-medium" : "text-md font-bold"}`}
                >
                  {shown[i] === 0 ? "Not counted" : `${shown[i]}%`}
                </span>
              </li>
            ))}
          </ul>
        )}
      </SplitBar>
      <div className="mt-3 flex items-center justify-between text-sm [@media(max-width:950px)]:flex-wrap [@media(max-width:950px)]:gap-3">
        <span className="text-ink-soft">
          A signal at 0% is not counted. Drag its divider out to bring it back.
        </span>
        <button
          type="button"
          className="btn btn-ghost"
          disabled={locked || shares.every((value, i) => value === fallback[i])}
          onClick={() => save(fallback)}
        >
          <ArrowCounterClockwiseIcon size={15} /> Reset to defaults
        </button>
      </div>
    </Panel>
  );
}
