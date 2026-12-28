import { ArrowLeftIcon } from "@phosphor-icons/react/dist/csr/ArrowLeft";
import { ArrowRightIcon } from "@phosphor-icons/react/dist/csr/ArrowRight";
import { XIcon } from "@phosphor-icons/react/dist/csr/X";
import { type CSSProperties, type ReactNode, useState } from "react";
import type { ReviewImage, ReviewListing } from "../../../api/batches";
import { arranged, describe, type LargeProps } from "../images";
import { canFlag, hasChanged } from "../reviewRules";
import { useCover } from "../useCover";
import { type Keys, useKeys } from "../useKeys";
import { AdjustPrint } from "./AdjustPrint";
import { Changed } from "./Changed";
import { ImageName } from "./ImageName";
import { ImageTools, PILL } from "./ImageTools";
import { Key } from "./Key";
import { LookedAt } from "./LookedAt";
import { Rail } from "./Rail";
import { ZoomIcon } from "./ZoomIcon";

const VIEW =
  "inline-flex min-h-[38px] cursor-pointer items-center gap-[7px] rounded-pill border-0 bg-transparent px-[10px] py-[5px] text-text [font:600_var(--text-md)/1.4_var(--font-body)] hover:[background:var(--color-neutral-200)]";
const GO =
  "grid size-[44px] flex-none cursor-pointer place-items-center rounded-[50%] border-0 p-0 text-[18px] text-text [background:var(--color-neutral-100)] [box-shadow:var(--shadow-sm)] hover:text-accent-600";

/** The image in its own shape, as large as the row and the column beside it leave room for. */
function Stage({
  listing,
  image,
  zoomed,
  children,
}: {
  listing: ReviewListing;
  image: ReviewImage;
  zoomed: boolean;
  /** Gives what lies over the image, whose longer side has at most so many CSS pixels. */
  children: (side: number) => ReactNode;
}) {
  const [shape, setShape] = useState(1);
  // Never less than it is, which is all that choosing a picture's size needs.
  const side = Math.min(window.innerHeight * Math.max(shape, 1), window.innerWidth);
  return (
    <div
      style={{ "--shape": shape } as CSSProperties}
      className="relative [aspect-ratio:var(--shape)] w-[min(100cqh*var(--shape),100cqw-234px)] flex-none overflow-hidden rounded-md bg-surface"
    >
      <LookedAt
        listing={listing}
        image={image}
        zoomed={zoomed}
        side={side}
        large
        onShape={setShape}
      />
      {children(side)}
    </div>
  );
}

/** One image of a listing over everything else, with all of them in a row to go through. It has its
 * own keys, so the page under it has to have none meanwhile. Closed while a print is adjusted, it
 * leaves that going on under it. */
export function LargeView({
  listing,
  image,
  count,
  zoomed,
  onZoom,
  adjusting,
  onLook,
  onFlag,
  onClose,
}: LargeProps) {
  const { on, toggle, stop } = adjusting;
  const panel = useCover(on ? stop : onClose);
  const [tools, setTools] = useState<HTMLElement | null>(null);
  const images = arranged(listing);
  const { shown } = images;
  const at = shown.findIndex(({ id }) => id === image.id);
  const step = (by: 1 | -1) => {
    const next = shown[(at + by + shown.length) % shown.length];
    if (next) onLook(next.id);
  };
  /** What the keys do while no print is adjusted, which has some of them for itself. */
  const looking: Keys = {
    Enter: onClose,
    ArrowLeft: () => step(-1),
    ArrowRight: () => step(1),
    ...(canFlag(image) && { f: () => onFlag(image.id) }),
    ...(toggle && { e: toggle }),
    ...(image.print && { z: onZoom }),
  };
  useKeys({ " ": onClose, ...(!on && looking) });
  return (
    <div
      ref={panel}
      role="dialog"
      aria-modal="true"
      aria-label={describe(image)}
      tabIndex={-1}
      className="fixed inset-0 z-6 grid grid-rows-[minmax(0,1fr)_auto] gap-[12px] bg-bg px-[24px] pt-[16px] pb-[14px] [outline:none]"
    >
      <div className="grid min-h-0 place-items-center [container-type:size]">
        <div className="flex gap-[22px]">
          <Stage
            key={`${listing.row} ${image.id}`}
            listing={listing}
            image={image}
            zoomed={zoomed && !on}
          >
            {(side) => <AdjustPrint {...{ listing, image, adjusting, side, tools }} pill={PILL} />}
          </Stage>
          <div className="grid w-[212px] flex-none content-start justify-items-start gap-[14px] pt-[58px]">
            <ImageName listing={listing} images={images} image={image} count={count} className="" />
            <ImageTools {...{ listing, image, onFlag, adjusting }} tools={setTools} />
            {hasChanged(listing, image.id) && <Changed className="text-md font-semibold" />}
          </div>
        </div>
      </div>
      <div className="flex min-w-0 items-center justify-center gap-[16px]">
        <button
          type="button"
          aria-label="Previous image"
          title="Previous image (←)"
          onClick={() => step(-1)}
          className={GO}
        >
          <ArrowLeftIcon weight="bold" aria-hidden="true" />
        </button>
        <Rail listing={listing} images={images} now={image} onLook={onLook} />
        <button
          type="button"
          aria-label="Next image"
          title="Next image (→)"
          onClick={() => step(1)}
          className={GO}
        >
          <ArrowRightIcon weight="bold" aria-hidden="true" />
        </button>
      </div>
      <div className="absolute top-[14px] right-[18px] flex gap-[2px]">
        {image.print && !on && (
          <button
            type="button"
            onClick={onZoom}
            className={`${VIEW} ${zoomed ? "[background:var(--color-neutral-200)]" : ""}`}
          >
            <ZoomIcon zoomed={zoomed} />
            {zoomed ? "Whole" : "Zoom"} <Key>Z</Key>
          </button>
        )}
        <button type="button" onClick={onClose} className={VIEW}>
          <XIcon weight="bold" aria-hidden="true" /> Close <Key>{on ? "Space" : "Esc"}</Key>
        </button>
      </div>
    </div>
  );
}
