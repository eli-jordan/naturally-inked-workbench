// A bar sharing out 100% with draggable dividers. A drag shows as it moves and saves once, on
// release; each arrow key press saves.
import { useRef, useState, type PointerEvent, type ReactNode } from "react";
import "./splitBar.css";

const edgesOf = (shares: number[]) =>
  shares.slice(0, -1).map((_, i) => shares.slice(0, i + 1).reduce((a, b) => a + b, 0));

/** `shares` with divider `index` moved to `percent`, kept between its neighbours. */
function moved(shares: number[], index: number, percent: number): number[] {
  const edges = edgesOf(shares);
  const lo = index === 0 ? 0 : (edges[index - 1] ?? 0);
  const hi = edges[index + 1] ?? 100;
  const at = Math.round(Math.min(hi, Math.max(lo, percent)));
  const next = [...shares];
  next[index] = at - lo;
  next[index + 1] = hi - at;
  return next;
}

interface Drag {
  shares: number[];
  /** The divider that moves. Of several on one spot, the way the pointer first goes picks it. */
  index: number | null;
  stack: number[];
  x: number;
}

export function SplitBar({
  labels,
  colors,
  shares,
  locked,
  lockedDividers = true,
  caption,
  classes,
  onChange,
  children,
}: {
  labels: string[];
  colors: string[];
  shares: number[];
  locked: boolean;
  /** A locked bar shows its dividers, or only its shares. */
  lockedDividers?: boolean;
  /** What a segment says of itself. */
  caption: (share: number, label: string) => ReactNode;
  classes: { bar: string; segment: string; grip?: string };
  onChange: (shares: number[]) => void;
  /** What the bar's shares are, as they show during a drag. */
  children: (shown: number[]) => ReactNode;
}) {
  const bar = useRef<HTMLDivElement>(null);
  const drag = useRef<Drag | null>(null);
  const [dragged, setDragged] = useState<Drag | null>(null);
  const shown = dragged?.shares ?? shares;
  const active = dragged?.index ?? null;
  const edges = edgesOf(shown);
  const show = (next: Drag | null) => {
    drag.current = next;
    setDragged(next);
  };
  const save = (next: number[]) => {
    if (next.some((share, i) => share !== shares[i])) onChange(next);
  };
  const onDown = (event: PointerEvent<HTMLSpanElement>, index: number) => {
    if (locked || event.button !== 0 || drag.current) return;
    event.preventDefault();
    event.currentTarget.focus();
    event.currentTarget.setPointerCapture(event.pointerId);
    const stack = edges.flatMap((edge, i) => (edge === edges[index] ? [i] : []));
    show({ shares, index: stack.length === 1 ? index : null, stack, x: event.clientX });
  };
  const onMove = (event: PointerEvent<HTMLSpanElement>) => {
    const held = drag.current;
    const rect = bar.current?.getBoundingClientRect();
    if (locked || !held || !rect?.width) return;
    const by = event.clientX - held.x;
    if (held.index === null && Math.abs(by) < 2) return;
    const index = held.index ?? (by < 0 ? Math.min(...held.stack) : Math.max(...held.stack));
    const percent = ((event.clientX - rect.left) / rect.width) * 100;
    show({ ...held, index, shares: moved(held.shares, index, percent) });
  };
  const release = () => {
    if (!drag.current) return;
    save(drag.current.shares);
    show(null);
  };
  return (
    <>
      <div
        ref={bar}
        className={`sp-weights relative mt-2 flex h-[40px] touch-none rounded-sm bg-bg select-none ${classes.bar} ${locked ? "pointer-events-none" : ""}`}
      >
        {shown.map((share, i) => (
          <span
            key={labels[i]}
            className={`flex items-center justify-center overflow-hidden text-sm font-bold whitespace-nowrap text-bg first:rounded-l-sm ${classes.segment}`}
            style={{ width: `${share}%`, background: colors[i] }}
            title={`${labels[i]}: ${share}%`}
          >
            {caption(share, labels[i] ?? "")}
          </span>
        ))}
        {(!locked || lockedDividers) &&
          edges.map((edge, i) => (
            <span
              key={i}
              role="separator"
              tabIndex={locked ? -1 : 0}
              aria-disabled={locked}
              aria-orientation="vertical"
              aria-label={`Between ${labels[i]} and ${labels[i + 1]}`}
              aria-valuenow={edge}
              aria-valuemin={edges[i - 1] ?? 0}
              aria-valuemax={edges[i + 1] ?? 100}
              aria-valuetext={`${labels[i]} ${shown[i]}%, ${labels[i + 1]} ${shown[i + 1]}%`}
              className={`sp-weights__divider absolute top-[-6px] bottom-[-6px] grid w-[18px] cursor-col-resize place-items-center outline-none [transform:translateX(-50%)] focus-visible:z-30! phone:before:absolute phone:before:inset-x-[-13px] phone:before:inset-y-0 ${active === i ? "is-active" : ""}`}
              style={{ left: `${edge}%`, zIndex: active === i ? 20 : 10 + i }}
              onPointerDown={(event) => onDown(event, i)}
              onPointerMove={onMove}
              onPointerUp={release}
              onPointerCancel={() => show(null)}
              onLostPointerCapture={release}
              onKeyDown={(event) => {
                if (locked || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
                event.preventDefault();
                const step = (event.key === "ArrowLeft" ? -1 : 1) * (event.shiftKey ? 5 : 1);
                save(moved(shares, i, edge + step));
              }}
            >
              <span
                className={`sp-weights__grip h-full w-[6px] rounded-[3px] bg-bg [box-shadow:0_0_0_1px_color-mix(in_srgb,var(--color-text)_30%,transparent),0_1px_3px_rgb(40_30_20/0.25)] ${classes.grip ?? ""}`}
              />
            </span>
          ))}
      </div>
      {children(shown)}
    </>
  );
}
