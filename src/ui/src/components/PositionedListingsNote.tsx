import { templatePath } from "../api/calibrator";
import { client, dataOf } from "../api/client";
import { useIsPhone } from "../phone/usePhone";
import { keepWhile, useData } from "../shell/query";
import { Alert } from "./ui/Alert";

/** Above the workbench rather than under one kind's canvas: every kind can have positioned
 * listings (spec, *Recalibration*). */
export function PositionedListingsNote({
  templateName,
  savedAt,
}: {
  templateName: string;
  savedAt: number | null;
}) {
  const phone = useIsPhone();
  const listings =
    useData({
      queryKey: ["positioned-listings", templateName, savedAt],
      queryFn: () =>
        dataOf(
          client.GET("/api/templates/{name}/positioned-listings", templatePath(templateName)),
        ).catch(() => []),
      placeholderData: keepWhile(["positioned-listings", templateName]),
    }).data ?? [];

  if (listings.length === 0) return null;
  const count = listings.length;
  const names = listings
    .map(({ listing, placements }) =>
      placements.length ? `${listing} (${placements.join(", ")})` : listing,
    )
    .join(", ");
  const them = count === 1 ? "it" : "them";
  const lead = count === 1 ? "1 listing holds its" : `${count} listings hold their`;
  if (phone) {
    return (
      <Alert tone="warn" role="note" className="wrap-anywhere">
        <details>
          <summary className="min-h-[24px] cursor-pointer">{`${lead} own position on this template`}</summary>
          <p className="mx-0 mt-2 mb-0">
            {names}. Changing the box does not move {them}; the next plan re-checks {them} against
            the position limits.
          </p>
        </details>
      </Alert>
    );
  }
  return (
    <Alert tone="warn" role="note" className="mb-3">
      <span>
        {lead} own position on this template: {names}. Changing the box does not move {them}; the
        next plan re-checks {them} against the position limits.
      </span>
    </Alert>
  );
}
