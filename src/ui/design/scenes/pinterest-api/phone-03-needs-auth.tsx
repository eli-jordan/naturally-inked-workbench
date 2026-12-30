import { EmptyState } from "../../../src/components/ui/EmptyState";
import { ConnectionAlert, PhonePage, RangeButton } from "./_parts";

export const meta = {
  title: "Pinterest needs you on a phone",
  viewport: "mobile",
  description: "The banner under the tabs; stats wait for the sign-in.",
};

export default function Frame() {
  return (
    <PhonePage tab="stats" banner={<ConnectionAlert />}>
      <div className="pt-range">
        <RangeButton label="Last 30 days · Dec 1 – 30" />
      </div>
      <EmptyState>Stats load once Pinterest is connected.</EmptyState>
    </PhonePage>
  );
}
