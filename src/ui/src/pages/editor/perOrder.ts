import { plural } from "../../plural";
import type { CustomListing } from "../../api/customListings";
import { listingDesign, mockupPreviewUrl } from "../../api/mockupPreviews";
import { preferredProof, proofFile, type Sample, type SampleProof } from "../../api/samples";
import type { ListingDetail } from "../../types";

/** The `custom:` block a listing starts designing per order with: the default proofs. */
export const EMPTY_CUSTOM: CustomListing = {
  brief: "",
  style_reference: null,
  messages: {},
  questions: [],
  proofs: [{ model: "nano-banana-2.1" }, { model: "gpt-image-2" }],
  proof_mockup: null,
};

export interface SetupCounts {
  questions: number;
  /** `null` until the listing's samples have loaded. */
  samples: number | null;
}

export function questionCount(count: number): string {
  return count === 0 ? "No buyer questions" : plural(count, "buyer question");
}

export function sampleCount(count: number): string {
  return count === 0 ? "No samples yet" : plural(count, "sample");
}

/** What turning designed per order off keeps with the listing, for its dialog: "the style",
 * "the 2 buyer questions", "the 3 samples". Empty when nothing was set up. */
export function keptSetup(custom: ListingDetail["custom"], samples: number): string[] {
  return [
    ...(custom?.style_reference || custom?.brief ? ["the style"] : []),
    ...(custom?.questions.length ? [`the ${questionCount(custom.questions.length)}`] : []),
    ...(samples > 0 ? [`the ${sampleCount(samples)}`] : []),
  ];
}

/** A sample's proof the Variants stage prints. */
export interface ShownProof {
  sample: Sample;
  proof: SampleProof;
}

/** The newest of the samples' preferred proofs (the first on a tie), which the Variants stage
 * prints; `null` before any sample has a proof. View only: buyers see the listing photos, and
 * each order prints its own design. */
export function newestProof(samples: readonly Sample[]): ShownProof | null {
  let shown: ShownProof | null = null;
  for (const sample of samples) {
    const proof = preferredProof(sample);
    if (proof !== null && (shown === null || proof.made_at > shown.proof.made_at)) {
      shown = { sample, proof };
    }
  }
  return shown;
}

/** A sample's proof as a mockup design. */
export const proofDesign = (listing: string, { sample, proof }: ShownProof) =>
  listingDesign(listing, `samples/${sample.id}/${proofFile(proof.id)}`);

/** `proof` on `template` in `colour`, as the Customisation tab's samples mock it up. */
export function sampleMockupUrl(
  listing: string,
  sample: Sample,
  proof: SampleProof,
  template: string,
  colour: string | null,
): string {
  return mockupPreviewUrl(proofDesign(listing, { sample, proof }), template, colour, null, {
    scale: "editor",
    version: proof.made_at,
  });
}
