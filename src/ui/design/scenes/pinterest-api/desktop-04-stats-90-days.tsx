import { DailyChart, DesktopPage, RangeMenu, Tiles } from "./_parts";

export const meta = {
  title: "Pin stats, last 90 days at most",
  viewport: "laptop",
  description: "The range menu stops at 90 days back; daily bars, the last three days pending.",
};

export default function Frame() {
  return (
    <DesktopPage tab="stats">
      <RangeMenu />
      <Tiles />
      <DailyChart every={3} />
    </DesktopPage>
  );
}
