import { useEffect, useEffectEvent, useRef } from "react";
import { createPortal } from "react-dom";
import type { ReviewImage, ReviewListing } from "../../../api/batches";
import { templatesQuery } from "../../../api/queries";
import { templateEntries } from "../../../media";
import { useIsPhone } from "../../../phone/usePhone";
import { useData } from "../../../shell/query";
import type { TemplateMediaEntry } from "../../../types";
import { liveSourceOf } from "../../editor/positions/liveSource";
import { PositionStage } from "../../editor/positions/PositionStage";
import {
  paneOf,
  type Positioning,
  useIsUnreadable,
  usePositioning,
} from "../../editor/positions/usePositioning";
import { describe } from "../images";
import { needsLarger } from "../printZoom";
import { type Adjusting, printedOn } from "../useAdjusting";
import { useKeys } from "../useKeys";
import { PLAIN } from "./ImageTools";
import { usePictureOf } from "./usePicture";

const NUDGES = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"];

interface Props {
  listing: ReviewListing;
  image: ReviewImage;
  adjusting: Adjusting;
  /** Its place's longer side in CSS pixels. */
  side: number;
  /** Where its buttons go, once that is on the page. */
  tools: HTMLElement | null;
  /** The look of each, without a colour. */
  pill: string;
}

/** The editor's *Adjust position* over the image being looked at, which fills the `relative` box
 * this is in. */
export function AdjustPrint(props: Props) {
  const entry = printedOn(props.image);
  return props.adjusting.on && entry ? <Tool {...props} entry={entry} /> : null;
}

function Tool({
  listing,
  image,
  entry,
  adjusting,
  side,
  tools,
  pill,
}: Props & { entry: TemplateMediaEntry }) {
  const { template, id } = entry;
  const colour = entry.colour ?? null;
  const { data: templates, isError } = useData(templatesQuery);
  const { url, now } = usePictureOf(listing, image);
  const composite = now(url(needsLarger("editor", side) ? "full" : "editor"));
  const pane = paneOf(template, colour);
  const alike = templateEntries(
    listing.images.map((each) => each.entry),
    template,
  );
  const summary = templates?.find(({ name }) => name === template);
  const positioning = usePositioning({
    positions: listing.template_positions,
    appliesTo: () => (alike > 1 ? `Moves on all ${alike} colours` : null),
    template,
    pane,
    summary,
    savedComposite: composite,
    saved: adjusting.saved,
    onPositions: (positions) => adjusting.place(template, positions?.[template] ?? null),
    onFlush: undefined,
    phone: useIsPhone(),
    startsOn: pane,
  });
  const hasNoPhoto = templates !== undefined && summary?.width == null;
  const isUnreadable = useIsUnreadable(template) || isError || hasNoPhoto;
  const isOn = positioning?.on === true;
  usePreparing(positioning);

  const nudges = NUDGES.map((key) => [
    key,
    (event: KeyboardEvent) => void positioning?.nudge(key, event.shiftKey),
  ]);
  useKeys({
    ...Object.fromEntries(nudges),
    e: adjusting.stop,
    Enter: adjusting.stop,
    Escape: adjusting.stop,
  });

  const box = useRef<HTMLDivElement>(null);
  useFocusOnPrint(box, isOn);
  return (
    <div ref={box} className="absolute inset-0">
      {positioning && isOn && (
        <PositionStage
          positioning={positioning}
          composite={composite}
          title={describe(image)}
          source={liveSourceOf(listing, { template, colour, id })}
          className="size-full"
        />
      )}
      <Says note={isUnreadable ? UNREADABLE : (positioning?.note ?? null)} />
      {tools && positioning && createPortal(<Buttons {...{ positioning, pill }} />, tools)}
    </div>
  );
}

const UNREADABLE = { text: "The mockup couldn't be read, so its print can't be moved", warn: true };

/** What there is to know, at the bottom of the image, where the print isn't. */
function Says({ note }: { note: Positioning["note"] }) {
  return (
    <p
      role="status"
      className={`pointer-events-none absolute bottom-[12px] left-[12px] m-0 max-w-[min(330px,62%)] rounded-md px-[11px] py-[5px] [box-shadow:var(--shadow-sm)] [font:600_var(--text-sm)/1.3_var(--font-body)] empty:hidden ${PLAIN} ${note?.warn ? "text-warning-ink!" : ""}`}
    >
      {note?.text}
    </p>
  );
}

function Buttons({
  positioning: { fit, reset },
  pill,
}: {
  positioning: Positioning;
  pill: string;
}) {
  const look = `${pill} ${PLAIN} cursor-pointer hover:text-accent-600 disabled:cursor-default disabled:text-ink-muted`;
  return (
    <>
      {fit && (
        <button type="button" onClick={fit} className={look}>
          Fit within limits
        </button>
      )}
      {reset && (
        <button
          type="button"
          disabled={reset.run === null}
          onClick={reset.run ?? undefined}
          className={look}
        >
          {reset.label}
        </button>
      )}
    </>
  );
}

/** A mockup that has to be prepared first is, as when the editor's switch is pressed. The tool
 * comes by itself once it is. */
function usePreparing(positioning: Positioning | null) {
  const isHeldBack = positioning !== null && positioning.waiting && !positioning.on;
  const ask = useEffectEvent(() => positioning?.toggle());
  useEffect(() => {
    if (isHeldBack) ask();
  }, [isHeldBack]);
}

/** The print has the focus while it is adjusted, and gives it back. */
function useFocusOnPrint(box: { current: HTMLElement | null }, isOn: boolean) {
  useEffect(() => {
    const opener = document.activeElement;
    return () => {
      if (opener instanceof HTMLElement) opener.focus({ preventScroll: true });
    };
  }, []);
  useEffect(() => {
    if (isOn)
      box.current?.querySelector<SVGElement>("[role=button]")?.focus({ preventScroll: true });
  }, [box, isOn]);
}
