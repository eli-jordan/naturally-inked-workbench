import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { type SwipeAction, SwipeReveal } from "./SwipeReveal";

export type { SwipeAction } from "./SwipeReveal";

/** A card's link, covering the whole card, so a tap anywhere on it opens what it shows. */
export const STRETCHED =
  "flex min-w-0 flex-1 cursor-pointer justify-start p-0 text-left text-text no-underline [border:0] [background:transparent] [font:inherit] after:absolute after:inset-0 after:z-[1] after:content-[''] [-webkit-user-drag:none]";

/** A phone list's card: a tinted header row (`title`), then the body. A tap anywhere opens it
 * (`open`, named `openLabel` when the title doesn't say what it opens); controls in the body sit
 * above that. Swiped left it shows `actions` as round buttons, and a tap on one runs it; none, no
 * swipe. Held, it calls `onHold` with where the finger is, for a menu. */
export function ListCard({
  title,
  open,
  openLabel,
  actions,
  onHold,
  children,
}: {
  title: ReactNode;
  open: string;
  openLabel?: string;
  actions: SwipeAction[];
  onHold?: (x: number, y: number) => void;
  children: ReactNode;
}) {
  return (
    <li className="relative list-none">
      <SwipeReveal actions={actions} {...(onHold === undefined ? {} : { onHold })}>
        <div className="relative overflow-hidden rounded-[12px] border border-divider bg-surface [-webkit-tap-highlight-color:transparent] has-[a:active,button:active]:bg-[color-mix(in_srgb,var(--color-text)_4%,var(--color-surface))]">
          <div className="flex min-h-[40px] min-w-0 items-center justify-between gap-2 border-b border-b-divider bg-ink-4 px-3 py-2">
            <Link className={STRETCHED} to={open} draggable={false} aria-label={openLabel}>
              {title}
            </Link>
          </div>
          <div className="flex gap-3 p-3 [&_:is(a,button,select)]:relative [&_:is(a,button,select)]:z-[2]">
            {children}
          </div>
        </div>
      </SwipeReveal>
    </li>
  );
}

/** The cards of a phone list. */
export function ListCards({ label, children }: { label: string; children: ReactNode }) {
  return (
    <ul className="m-0 flex list-none flex-col gap-[10px] px-0 pt-[4px] pb-3" aria-label={label}>
      {children}
    </ul>
  );
}
