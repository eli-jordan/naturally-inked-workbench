import { SELECTED } from "./_fixtures";
import { ConnectionAlert, DesktopPage, Panel, PostNow, WeekList } from "./_parts";

export const meta = {
  title: "Pinterest needs you",
  viewport: "laptop",
  description: "A token refresh failed: every tab shows the banner with the command.",
};

export default function Frame() {
  return (
    <DesktopPage tab="week" banner={<ConnectionAlert />}>
      <div className="pp-split">
        <div className="pp-weeks">
          <WeekList />
        </div>
        <Panel pin={SELECTED}>
          <PostNow />
        </Panel>
      </div>
    </DesktopPage>
  );
}
