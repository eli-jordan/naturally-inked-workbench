import { type CSSProperties, type ReactNode, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { ReviewImage, ReviewListing } from "../../../api/batches";
import { useModal } from "../../../hooks/useModal";
import { useCarousel } from "../../../phone/useCarousel";
import { usePhoneModal } from "../../../phone/usePhoneModal";
import { useSheetDrag } from "../../../phone/useSheetDrag";
import { arranged, describe, type LargeProps } from "../images";
import { AdjustPrint } from "../parts/AdjustPrint";
import { NEXT } from "../parts/buttons";
import { Changed } from "../parts/Changed";
import { ImageName } from "../parts/ImageName";
import { ImageTools, PLAIN } from "../parts/ImageTools";
import { LookedAt } from "../parts/LookedAt";
import { Rail } from "../parts/Rail";
import { hasChanged } from "../reviewRules";
import { FOOT, MAIN, NO_KEYS, PILL } from "./look";
import { ZoomIcon } from "../parts/ZoomIcon";

const TOOL =
  "inline-flex min-h-[48px] flex-1 items-center justify-center gap-[5px] rounded-md border-0 px-[4px] py-[5px] whitespace-nowrap [box-shadow:var(--shadow-sm)] [font:600_var(--text-md)/1.3_var(--font-body)]";

const PLACES = {
  "-1": "[transform:translateX(calc(-100%_-_var(--lightbox-gap)))]",
  "0": "",
  "1": "[transform:translateX(calc(100%_+_var(--lightbox-gap)))]",
};

/** An image in its own shape, as large as the room for it. */
function Slide({
  listing,
  image,
  zoomed,
  from,
  children,
}: {
  listing: ReviewListing;
  image: ReviewImage;
  zoomed: boolean;
  /** Its place from the one on screen: that one, or the one a swipe brings. */
  from: -1 | 0 | 1;
  /** Gives what lies over the image, whose longer side has at most so many CSS pixels. */
  children: (side: number) => ReactNode;
}) {
  const [shape, setShape] = useState(1);
  const side = Math.min(window.innerHeight * Math.max(shape, 1), window.innerWidth);
  return (
    <div
      inert={from !== 0}
      aria-hidden={from !== 0 || undefined}
      className={`absolute inset-0 grid place-items-center [container-type:size] ${PLACES[from]}`}
    >
      <div
        style={{ "--shape": shape } as CSSProperties}
        className="relative [aspect-ratio:var(--shape)] w-[min(100cqw,100cqh*var(--shape))] overflow-hidden bg-surface"
      >
        <LookedAt
          listing={listing}
          image={image}
          zoomed={zoomed}
          side={side}
          large
          beside={from !== 0}
          onShape={setShape}
        />
        {children(side)}
      </div>
      {from === 0 && hasChanged(listing, image.id) && (
        <Changed
          className={`${PILL} ${PLAIN} pointer-events-none absolute top-[12px] left-[12px]`}
        />
      )}
    </div>
  );
}

/** One image of a listing over the whole phone, and every other a swipe or a press away. */
export function OneImage({
  listing,
  image,
  count,
  zoomed,
  onZoom,
  adjusting,
  onLook,
  onFlag,
  onEdit,
  onClose,
}: LargeProps & {
  /** Goes to an address of the editor, once this is closed. */
  onEdit: (to: string) => void;
}) {
  const panel = useRef<HTMLDivElement>(null);
  // Each kind of swipe on an element of its own: both say there which way a finger may still scroll.
  const stage = useRef<HTMLDivElement>(null);
  const strip = useRef<HTMLDivElement>(null);
  const images = arranged(listing);
  const { shown } = images;
  const at = shown.indexOf(image);
  const { on, stop } = adjusting;
  const [tools, setTools] = useState<HTMLElement | null>(null);
  const finish = on ? stop : onClose;
  useModal(panel, finish);
  usePhoneModal(panel, { onClose });
  const track = useCarousel(strip, {
    count: shown.length,
    index: at,
    // A finger on the image moves the print then.
    enabled: !on,
    onIndexChange: (next) => {
      const to = shown[next];
      if (to) onLook(to.id);
    },
  });
  useSheetDrag(stage, { fade: true, enabled: !on, onDismiss: onClose });
  const slides = ([-1, 0, 1] as const).flatMap((from) => {
    const each = shown[at + from];
    return each ? [{ from, each }] : [];
  });
  return createPortal(
    <div
      ref={panel}
      role="dialog"
      aria-modal="true"
      aria-label={describe(image)}
      tabIndex={-1}
      className={`fixed inset-0 z-70 bg-bg text-text [outline:none] ${NO_KEYS}`}
    >
      <div className="mx-auto grid h-full max-w-[600px] grid-rows-[auto_minmax(0,1fr)_auto_auto] pt-[env(safe-area-inset-top)] phone-landscape:max-w-none phone-landscape:grid-cols-[minmax(0,1fr)_minmax(0,360px)] phone-landscape:grid-rows-[auto_minmax(0,1fr)_auto]">
        <ImageName
          listing={listing}
          images={images}
          image={image}
          count={count}
          className="grid min-h-[68px] content-center px-[16px] text-center"
        />
        <div
          ref={stage}
          data-stage
          className="relative min-h-0 overflow-hidden phone-landscape:col-start-1 phone-landscape:row-span-3 phone-landscape:row-start-1"
        >
          <div ref={strip} className="absolute inset-0">
            <div ref={track} className="absolute inset-0 [--lightbox-gap:16px]">
              {slides.map(({ from, each }) => (
                <Slide
                  key={each.id}
                  listing={listing}
                  image={each}
                  zoomed={zoomed && !on}
                  from={from}
                >
                  {(side) =>
                    from === 0 && (
                      <AdjustPrint {...{ listing, image, adjusting, side, tools }} pill={TOOL} />
                    )
                  }
                </Slide>
              ))}
            </div>
          </div>
        </div>
        <div className="grid content-start gap-[12px] px-[16px] pt-[14px] pb-[12px] phone-landscape:overflow-y-auto">
          {on && <div ref={setTools} className="flex min-h-[48px] gap-[8px]" />}
          {!on && image.kind !== "shared" && (
            <div className="flex gap-[8px] [&>div]:contents">
              <ImageTools
                listing={listing}
                image={image}
                onFlag={onFlag}
                adjusting={adjusting}
                pill={TOOL}
                onEdit={onEdit}
              />
              {image.print && (
                <button
                  type="button"
                  onClick={onZoom}
                  className={`${TOOL} ${PLAIN} cursor-pointer`}
                >
                  <ZoomIcon zoomed={zoomed} />
                  {zoomed ? "Whole" : "Zoom"}
                </button>
              )}
            </div>
          )}
          {shown.length > 1 && (
            <Rail listing={listing} images={images} now={image} onLook={onLook} inRows />
          )}
        </div>
        <footer className={`${FOOT} phone-landscape:col-start-2`}>
          <button type="button" onClick={finish} className={`${MAIN} ${NEXT}`}>
            Done
          </button>
        </footer>
      </div>
    </div>,
    document.body,
  );
}
