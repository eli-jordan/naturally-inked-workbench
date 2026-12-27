import type { CSSProperties } from "react";
import type { ReviewListing } from "../../../api/batches";
import { GAP, NAME, stepOf, type Wall } from "../useWall";

/** A big monitor is further away. */
const FAR =
  "min-[1700px]:[--text-lg:24px] min-[1700px]:[--text-md:16.5px] min-[1700px]:[--text-sm:15px] min-[1700px]:[--text-xs:14px]";

/** The whole of a laptop screen. */
export const SCREEN = `relative flex min-h-0 flex-[1_0_640px] flex-col bg-bg text-text ${FAR}`;

/** The main button: one box and one corner, whatever it says and on every screen. */
export const BOX =
  "min-h-[52px] w-[clamp(224px,calc(var(--wall)*0.36),300px)] flex-none justify-center text-center";

const IN_PIXELS = ["head", "foot", "edge", "picture", "between", "wall", "colour"] as const;

/** The batch's sizes as the custom properties the layout's classes read. */
export function styleOf(
  sizes: Wall,
  listing: Pick<ReviewListing, "title" | "lead"> = { title: "", lead: "" },
): CSSProperties {
  const step = stepOf(listing);
  return Object.fromEntries([
    ...IN_PIXELS.map((name) => [`--${name}`, `${sizes[name]}px`]),
    ["--gap", `${GAP}px`],
    ["--name", `${NAME}px`],
    ["--title", `${sizes.title * step.title}px`],
    ["--lead", `${sizes.lead * step.lead}px`],
    ["--photos-across", sizes.photosAcross],
    ["--colours-across", sizes.coloursAcross],
  ]);
}
