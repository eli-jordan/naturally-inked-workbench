import { templatePhotoUrl } from "../../../api/calibrator";
import { listingSceneArtworkUrl } from "../../../api/listings";
import { maskUrl } from "../../../api/preparation";
import type { SavedGallery } from "../../../media";
import type { LiveSource } from "./useLiveScene";

/** What the live scene of a listing's mockup is drawn from. `design`: the design's version, for a
 * mockup the saved gallery doesn't have. */
export function liveSourceOf(
  { name, picture_versions }: SavedGallery,
  { template, colour, id }: { template: string; colour: string | null; id: string | undefined },
  design = "",
): LiveSource {
  const version = (id === undefined ? undefined : picture_versions[id]?.scene) ?? design;
  return {
    photo: templatePhotoUrl(template, colour),
    artwork: (placement) =>
      listingSceneArtworkUrl(name, template, colour, placement, version, id ?? null),
    mask: (placement) => maskUrl(template, placement),
  };
}
