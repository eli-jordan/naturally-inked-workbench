import { ConnectionSection, DesktopPage, TodaySettings } from "./_parts";

export const meta = {
  title: "Settings: Pinterest connection",
  viewport: "laptop",
  description: "A read-only section at the top of Settings: account, access, stats.",
};

export default function Frame() {
  return (
    <DesktopPage tab="settings">
      <ConnectionSection />
      <TodaySettings />
    </DesktopPage>
  );
}
