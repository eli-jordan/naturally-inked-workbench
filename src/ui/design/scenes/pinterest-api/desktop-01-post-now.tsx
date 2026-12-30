import { SELECTED } from "./_fixtures";
import { DesktopPage, Panel, PostNow, WeekList } from "./_parts";

export const meta = {
  title: "Post now during Trial",
  viewport: "laptop",
  description: "An approved pin in the panel: Post now makes a private test copy in the sandbox and leaves the pin approved.",
};

export default function Frame() {
  return (
    <DesktopPage tab="week">
      <div className="pp-split">
        <div className="pp-weeks">
          <WeekList />
        </div>
        <Panel pin={SELECTED}>
          <PostNow state="made" />
        </Panel>
      </div>
    </DesktopPage>
  );
}
