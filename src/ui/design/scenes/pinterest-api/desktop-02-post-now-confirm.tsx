import { SELECTED } from "./_fixtures";
import { DesktopPage, Panel, PostNow, WeekList } from "./_parts";

export const meta = {
  title: "Post now after Standard (later PR)",
  viewport: "laptop",
  description: "After Standard access Post now publishes for real, so it asks first.",
};

export default function Frame() {
  return (
    <DesktopPage tab="week">
      <div className="pp-split">
        <div className="pp-weeks">
          <WeekList />
        </div>
        <Panel pin={SELECTED}>
          <PostNow standard />
        </Panel>
      </div>
      <div className="pa-dialog-backdrop">
        <div className="card pa-dialog" role="dialog" aria-modal="true" aria-labelledby="pa-confirm">
          <h2 id="pa-confirm" className="mt-0 mb-2 text-lg">Post this pin now?</h2>
          <p className="m-0">
            It goes on Pinterest at once, on the board Botanical Shirts, and won't post again Mon Dec 28 at 8:00 pm ET.
          </p>
          <div className="pa-dialog__row">
            <button type="button" className="btn btn-secondary">Cancel</button>
            <button type="button" className="btn btn-primary">Post now</button>
          </div>
        </div>
      </div>
    </DesktopPage>
  );
}
