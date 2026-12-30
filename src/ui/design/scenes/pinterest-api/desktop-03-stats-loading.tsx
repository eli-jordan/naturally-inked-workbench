import { LoadingLine } from "../../../src/components/ui/EmptyState";
import { DesktopPage, RangeButton } from "./_parts";

export const meta = {
  title: "Pin stats loading",
  viewport: "laptop",
  description: "After a restart with no fresh cache the app reads Pinterest for 1–2 minutes.",
};

export default function Frame() {
  return (
    <DesktopPage tab="stats">
      <div className="pt-range">
        <RangeButton />
      </div>
      <LoadingLine>Loading Pinterest stats…</LoadingLine>
    </DesktopPage>
  );
}
