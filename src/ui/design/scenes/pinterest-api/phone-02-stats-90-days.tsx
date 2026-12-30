import { DailyChart, PhonePage, RangeButton, Tiles } from "./_parts";

export const meta = {
  title: "Pin stats on a phone",
  viewport: "mobile",
  description: "Last 30 days with daily bars and the pending days.",
};

export default function Frame() {
  return (
    <PhonePage tab="stats">
      <div className="pt-range">
        <RangeButton label="Last 30 days · Dec 1 – 30" />
      </div>
      <Tiles />
      <DailyChart every={7} inset={false} />
    </PhonePage>
  );
}
