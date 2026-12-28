import { useState } from "react";
import type { PrintPosition, ReviewImage, ReviewListing } from "../../api/batches";
import { isMockup } from "../../media";
import type { TemplateMediaEntry } from "../../types";
import type { Reviewing } from "./useReview";

/** What is printed on `image`: a print of the listing's on a mockup. Nothing on a file, a canvas or
 * an image every listing has. */
export function printedOn({ entry, kind }: ReviewImage): TemplateMediaEntry | null {
  return kind !== "shared" && isMockup(entry) ? entry : null;
}

/** Whether the print of the image being looked at is being adjusted. It ends once another image is
 * looked at, and with it goes on in the larger view and back. */
export function useAdjusting(
  { place, savedPositions }: Pick<Reviewing, "place" | "savedPositions">,
  listing: ReviewListing | undefined,
  image: ReviewImage | undefined,
) {
  const looked = listing && image && printedOn(image) ? `${listing.row} ${image.id}` : null;
  const [adjusted, setAdjusted] = useState<string | null>(null);
  if (adjusted !== null && adjusted !== looked) setAdjusted(null);
  const on = looked !== null && adjusted === looked;
  return {
    on,
    /** `null`: it has no print to adjust. */
    toggle: looked === null ? null : () => setAdjusted(on ? null : looked),
    stop: () => setAdjusted(null),
    saved: listing && savedPositions(listing),
    place: (template: string, position: PrintPosition | null) => {
      if (listing) place(listing, template, position);
    },
  };
}

export type Adjusting = ReturnType<typeof useAdjusting>;
