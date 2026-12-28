import { PencilSimpleIcon } from "@phosphor-icons/react/dist/csr/PencilSimple";
import type { MouseEvent, Ref } from "react";
import { Link } from "react-router-dom";
import type { ReviewImage, ReviewListing } from "../../../api/batches";
import { PositionGlyph } from "../../editor/positions/PositionControls";
import { OVER_REVIEW } from "../../editor/wayBack";
import { useEditorLinks } from "../editorUrls";
import { canFlag, hasFlag } from "../reviewRules";
import type { Adjusting } from "../useAdjusting";
import { RING_ON_PHOTO } from "./buttons";
import { Flag } from "./Flag";
import { Key } from "./Key";

/** The look of what lies on an image or beside it, without a colour. */
export const PILL = `${RING_ON_PHOTO} inline-flex min-h-[30px] items-center gap-[6px] rounded-pill border-0 px-[11px] py-[3px] whitespace-nowrap [box-shadow:var(--shadow-sm)] [font:600_var(--text-md)/1.3_var(--font-body)]`;

/** The same on the images' own cream. */
export const PLAIN = "bg-[rgb(255_254_251/94%)] text-text";

/** Starts adjusting the print and ends it: one button, so the focus stays on it. */
function Adjust({
  adjusting: { on, toggle },
  pill,
}: {
  adjusting: Pick<Adjusting, "on" | "toggle">;
  pill: string;
}) {
  if (toggle === null) return null;
  const look = on
    ? "text-bg [background:var(--color-accent)] hover:[background:var(--color-accent-600)]"
    : `${PLAIN} hover:text-accent-600`;
  return (
    <button
      type="button"
      title={on ? undefined : "Move, resize or tilt the print"}
      onClick={toggle}
      className={`${pill} cursor-pointer ${look}`}
    >
      {!on && <PositionGlyph />}
      {on ? "Done" : "Adjust"}
      <Key className={on ? "min-w-[18px] bg-[rgb(255_255_255/20%)] px-[5px] py-[3px]" : ""}>E</Key>
    </button>
  );
}

/** What can be done about the image being looked at. Nothing for one every listing has: it is
 * changed in the template, for all of them. While its print is adjusted, only that. */
export function ImageTools({
  listing,
  image,
  onFlag,
  pill = PILL,
  onEdit,
  adjusting,
  tools,
}: {
  listing: ReviewListing;
  image: ReviewImage;
  onFlag: (id: string) => void;
  /** The look of each, without a colour. */
  pill?: string;
  /** Goes to the editor in its own way, given the address. */
  onEdit?: (to: string) => void;
  /** None where the print can't be adjusted in place. */
  adjusting?: Pick<Adjusting, "on" | "toggle">;
  /** Gets the place of the adjusting's own buttons. */
  tools?: Ref<HTMLElement>;
}) {
  const editor = useEditorLinks(listing, image.id);
  if (!canFlag(image)) return null;
  const to = image.editable ? editor.image : null;
  const edit = (event: MouseEvent) => {
    if (onEdit === undefined || to === null) return editor.remember();
    event.preventDefault();
    onEdit(to);
  };
  const isAdjusting = adjusting?.on === true;
  return (
    <div className="flex flex-none flex-wrap gap-[6px]">
      {isAdjusting && <span ref={tools} className="contents" />}
      {adjusting && <Adjust adjusting={adjusting} pill={pill} />}
      {!isAdjusting && to !== null && (
        <Link
          to={to}
          state={OVER_REVIEW}
          onClick={edit}
          title="Edit this image"
          className={`${pill} ${PLAIN} no-underline hover:text-accent-600`}
        >
          <PencilSimpleIcon weight="bold" className="flex-none" aria-hidden="true" />
          <span className="@max-[460px]:sr-only">Edit</span>
        </Link>
      )}
      {!isAdjusting && (
        <Flag on={hasFlag(listing, image.id)} onFlag={() => onFlag(image.id)} className={pill} />
      )}
    </div>
  );
}
