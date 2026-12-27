import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from "vitest";
import * as backupApi from "../../../api/backup";
import type { BackupStatus, HistoryEntry, RestoreStatus } from "../../../api/backup";
import * as settingsApi from "../../../api/workspaceSettings";
import type { WorkspaceSettings } from "../../../api/workspaceSettings";
import { renderAdminPage } from "../../../test/admin";
import { refusal } from "../../../test/api";
import {
  BACKUP_ICLOUD as ICLOUD,
  BACKUP_REPOSITORY as REPO,
  backupDestination,
  backupsMissing,
  backupsOff,
  backupsOn,
  type FakeBackup,
  fakeBackup,
  hoursFromNow,
} from "../../../test/backup";
import { deferred, must } from "../../../test/helpers";
import { serveSettings, workspaceSettings } from "../../../test/settings";

/** Its slowest tests take about 2.5 s alone, past vitest's 5 s default under
 * `test:coverage` on a busy machine. */
const SLOW_UNDER_COVERAGE = { timeout: 15_000 };

/* Workspace-backup plan, PR 6: Admin › Settings › Backup against a mocked
   HTTP surface (interactions, *Status and history*, *Set up and Setup*,
   *Warnings*, *Changed and unexpected files*). */

const PASSPHRASE = ["correct", "horse", "battery"].join("-");
const weights = { reviews: 100 };

function workspace(backup?: WorkspaceSettings["backup"]): WorkspaceSettings {
  return workspaceSettings({ weights, default_weights: weights, ...(backup && { backup }) });
}

const SAVED = workspace({
  repository: REPO,
  destinations: [ICLOUD],
  interval_hours: 12,
  retention: { keep_within_days: 7, weekly: 4, monthly: 3 },
});

function run(startedHoursAgo: number, extra: Partial<HistoryEntry["run"]> = {}): HistoryEntry {
  return {
    kept_as: "recent",
    names: { [ICLOUD]: "iCloud Drive" },
    run: {
      started_at: hoursFromNow(-startedHoursAgo),
      finished_at: hoursFromNow(0.01 - startedHoursAgo),
      outcome: "succeeded",
      repository: REPO,
      snapshot_id: "a3f9c2e1",
      data_added: 41_000_000,
      copies: [{ destination: ICLOUD, outcome: "copied" }],
      warnings: [],
      ...extra,
    },
  };
}

const running = (over: Partial<NonNullable<BackupStatus["running"]>>) => ({
  running: {
    operation: "backup" as const,
    started_at: hoursFromNow(0),
    step: "backing_up",
    ...over,
  },
});

let status: FakeBackup["getBackupStatus"];
let history: FakeBackup["getBackupHistory"];

beforeEach(() => {
  serveSettings(SAVED);
  status = fakeBackup().getBackupStatus.mockResolvedValue(backupsOn());
  history = fakeBackup().getBackupHistory.mockResolvedValue([run(2)]);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const open = (page = "") => renderAdminPage(`?section=backup${page}`);
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const press = async (name: string | RegExp) =>
  userEvent.click(await screen.findByRole("button", { name }));
const field = (label: string) => screen.getByLabelText<HTMLInputElement>(label);
const enter = (label: string, value: string) =>
  fireEvent.change(field(label), { target: { value } });
/** The page's next poll of a run in progress. */
const poll = () => act(() => vi.advanceTimersByTimeAsync(2000));

describe("Set up", SLOW_UNDER_COVERAGE, () => {
  let setUp: MockInstance<typeof backupApi.setUpBackup>;

  beforeEach(async () => {
    setUp = vi.spyOn(backupApi, "setUpBackup");
    vi.mocked(settingsApi.getSettings).mockResolvedValue(workspace());
    status.mockResolvedValue(backupsOff());
    open();
    await press("Set up backups");
    await screen.findByRole("heading", { name: "Set up backups" });
  });

  async function fill(destination?: string) {
    enter("Backup storage folder", REPO);
    enter("Password", PASSPHRASE);
    enter("Repeat password", PASSPHRASE);
    await userEvent.click(screen.getByRole("checkbox"));
    if (destination === undefined) return;
    await press("Add destination");
    enter("Destination 1 folder", destination);
  }

  function savedAs(answer: BackupStatus) {
    vi.mocked(settingsApi.getSettings).mockResolvedValue({ ...SAVED, revision: "s2" });
    status.mockResolvedValue(answer);
    history.mockResolvedValue([]);
  }

  it("holds Create back until the password is long enough, matches and is saved", async () => {
    const create = button("Create and back up now");
    enter("Backup storage folder", REPO);
    enter("Password", "short");
    expect(screen.getByText("Use at least 12 characters.")).toBeVisible();
    enter("Password", PASSPHRASE);
    enter("Repeat password", "different");
    expect(screen.getByText("The two passwords don't match.")).toBeVisible();
    enter("Repeat password", PASSPHRASE);
    expect(screen.queryByText(/match|12 characters/)).toBeNull();
    expect(create).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox"));
    expect(create).toBeEnabled();

    const types = () => [field("Password").type, field("Repeat password").type];
    expect(types()).toEqual(["password", "password"]);
    await press(/Show/);
    expect(types()).toEqual(["text", "text"]);
    await press(/Hide/);
    expect(types()).toEqual(["password", "password"]);

    await press("Cancel");
    expect(await screen.findByRole("heading", { name: "Backups are off" })).toBeVisible();
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
  });

  it("offers five intervals, 12 hours by default, with a hint for each side", async () => {
    const group = within(screen.getByRole("radiogroup", { name: "Back up every" }));
    const names = group.getAllByRole("radio").map((r) => r.textContent);
    expect(names).toEqual(["4 hours", "6 hours", "12 hours", "1 day", "2 days"]);
    expect(group.getByRole("radio", { name: "12 hours" })).toBeChecked();
    expect(screen.getByText(/Recommended: at most half a day/)).toBeVisible();
    await userEvent.click(group.getByRole("radio", { name: "4 hours" }));
    expect(screen.getByText(/More often means less to lose/)).toBeVisible();
    await userEvent.click(group.getByRole("radio", { name: "2 days" }));
    const longest = "Up to 2 days of work could be lost if this computer fails.";
    expect(screen.getByText(longest)).toBeVisible();
  });

  it("adds and removes destinations, warning when there are none; Keep takes digits", async () => {
    expect(screen.getByText(/a failed disk loses them too/)).toBeVisible();
    await press("Add destination");
    enter("Destination 1 folder", ICLOUD);
    // A folder the server has not named yet goes by its own name.
    expect(screen.getByText("studio-backups")).toBeVisible();
    expect(screen.queryByText(/a failed disk loses them too/)).toBeNull();
    await press("Add destination");
    await press("Remove destination 1");
    expect(field("Destination 1 folder")).toHaveValue("");

    for (const typed of ["14a", "0", ""]) {
      enter("days of every backup", typed);
      expect(field("days of every backup")).toHaveValue("14");
    }
  });

  it("creates with every answer, then shows the first backup running", async () => {
    setUp.mockResolvedValue({ kind: "started", status: backupsOff() });
    await fill(ICLOUD);
    await userEvent.click(screen.getByRole("radio", { name: "1 day" }));
    enter("weeks, latest each week", "6");
    savedAs(backupsOn({ last_success: null, ...running({}) }));
    await press("Create and back up now");

    expect(setUp).toHaveBeenCalledWith({
      revision: "s1",
      repository: REPO,
      destinations: [ICLOUD],
      interval_hours: 24,
      retention: { keep_within_days: 7, weekly: 6, monthly: 3 },
      password: PASSPHRASE,
    });
    expect(await screen.findByRole("heading", { name: "Making the first backup" })).toBeVisible();
    expect(button("Backing up…")).toBeDisabled();
    const page = screen.getByRole("link", { name: "Status and history" });
    expect(page).toHaveAttribute("aria-current", "page");
  });

  it("says it is connecting while a destination's backup is copied, then what it connected", async () => {
    const outcome = deferred<backupApi.SetUpOutcome>();
    setUp.mockReturnValue(outcome.promise);
    await fill(ICLOUD);
    status.mockResolvedValue(
      backupsOff(running({ operation: "connect", step: "copying", destination: ICLOUD })),
    );
    await press("Create and back up now");
    expect(screen.getByRole("status")).toHaveTextContent("Setting up backups…");
    const connecting = /^Connecting to the backup in .+… Copying it to this computer/;
    expect(await screen.findByText(connecting, undefined, { timeout: 4000 })).toBeVisible();
    expect(button("Create and back up now")).toBeDisabled();

    savedAs(backupsOn());
    const connected = { destination: ICLOUD, snapshots: 12, notice: "Starts its own retention." };
    await act(async () => outcome.resolve({ kind: "started", status: backupsOn(), connected }));
    const said = "Connected to the backup in iCloud Drive: 12 snapshots. Starts its own retention.";
    expect(await screen.findByText(said)).toBeVisible();
  });

  const WRONG = `${ICLOUD} already holds a backup, and this password does not open it.`;
  const SET_UP = "Backups are set up; edit the revision in Setup.";
  it.each([
    [{ kind: "refused", message: WRONG, fieldErrors: { password: WRONG } }, WRONG],
    [{ kind: "refused", message: SET_UP, fieldErrors: {} }, SET_UP],
    [
      { kind: "stale", message: "Something else wrote settings.yaml." },
      "settings.yaml changed on disk. Nothing was overwritten. Reload, then try again.",
    ],
  ] as const)(
    "says a set-up that came back %o once, keeping the answers",
    async (outcome, says) => {
      setUp.mockResolvedValue(outcome);
      await fill();
      await press("Create and back up now");
      expect((await screen.findByRole("alert")).textContent).toBe(says);
      expect(field("Backup storage folder")).toHaveValue(REPO);
    },
  );
});

describe("Setup", () => {
  it("shows the folder and password read-only, discards changes, and saves only what changed", async () => {
    const settings = { ...SAVED, revision: "s2" };
    const save = vi
      .spyOn(settingsApi, "saveSettings")
      .mockResolvedValue({ kind: "saved", settings });
    open("&page=setup");
    const form = within(await screen.findByRole("region", { name: "Backup settings" }));
    expect(screen.getByText(REPO)).toBeVisible();
    expect(form.getByText(/can't be changed here/)).toBeVisible();
    expect(screen.getByText("Set, in .env")).toBeVisible();
    expect(screen.queryByLabelText("Password")).toBeNull();
    expect(button("Save")).toBeDisabled();
    expect(button("Discard changes")).toBeDisabled();

    await press("Remove destination 1");
    expect(screen.queryByLabelText("Destination 1 folder")).toBeNull();
    await press("Discard changes");
    expect(field("Destination 1 folder")).toHaveValue(ICLOUD);
    expect(button("Save")).toBeDisabled();

    await userEvent.click(screen.getByRole("radio", { name: "6 hours" }));
    await press("Save");
    expect(save).toHaveBeenCalledWith("s1", { backup_interval_hours: 6 });
    expect(await screen.findByText("Saved to settings.yaml · every 6 hours")).toBeVisible();
    expect(button("Save")).toBeDisabled();
    expect(screen.getByRole("heading", { name: "Backup settings" })).toBeVisible();
  });

  it("shows a refused save with its reason", async () => {
    const reason = "The folder above it does not exist.";
    const fieldErrors = { "backup.destinations": reason };
    vi.spyOn(settingsApi, "saveSettings").mockResolvedValue({
      kind: "refused",
      message: "Refused",
      fieldErrors,
    });
    open("&page=setup");
    await screen.findByRole("heading", { name: "Backup settings" });
    enter("Destination 1 folder", "Q:/nowhere/copy");
    await press("Save");
    expect(await screen.findByRole("alert")).toHaveTextContent(reason);
  });
});

describe("Status and history", () => {
  it("says when it last backed up, what is next, and lists every run", async () => {
    const notice = "This workspace starts its own retention.";
    const message = "Wrong repository password.";
    const nothing = { snapshot_id: null, data_added: null, copies: [] };
    const failed = run(14, { outcome: "failed", message, ...nothing });
    history.mockResolvedValue([run(2, { notice }), { ...failed, kept_as: null }]);
    open();
    expect(await screen.findByRole("heading", { name: "Backed up 2 hrs ago" })).toBeVisible();
    const next = "Next backup in about 10 hours · every 12 hours · 5 backups kept";
    expect(screen.getByText(next)).toBeVisible();
    // The history arrives after the status: the table shows its header row first.
    await screen.findByText(message);
    const rows = within(screen.getByRole("table")).getAllByRole("row");
    expect(rows).toHaveLength(3);
    for (const text of ["Backed up", `Copied to iCloud Drive. ${notice}`, "41 MB", "Recent"])
      expect(rows[1]).toHaveTextContent(text);
    for (const text of ["Failed", message, "Nothing saved"])
      expect(rows[2]).toHaveTextContent(text);
    expect(screen.getByText(/Every backup from the last 7 days/)).toBeVisible();
  });

  it("says why the history could not be read", async () => {
    history.mockResolvedValue(refusal(500, "history.json is unreadable"));
    open();
    expect(await screen.findByText("history.json is unreadable")).toHaveAttribute("role", "alert");
  });

  it.each([
    [
      { step: "waiting", waiting_for: "the deploy of now-or-never" },
      "Waiting for the deploy of now-or-never to finish…",
    ],
    [{ files_done: 1206, files_total: 5142 }, "Backing up… 1,206 of 5,142 files checked"],
    [{ step: "copying", destination: ICLOUD }, "Copying new files to iCloud Drive…"],
  ])("starts a backup with Back up now, and says it is at %o", async (step, line) => {
    const start = fakeBackup().runBackup.mockResolvedValue(backupsOn());
    open();
    await screen.findByRole("heading", { name: "Backed up 2 hrs ago" });
    status.mockResolvedValue(backupsOn(running(step)));
    await press("Back up now");
    expect(start).toHaveBeenCalled();
    expect(await screen.findByText(line)).toBeVisible();
    expect(button("Backing up…")).toBeDisabled();
  });

  it("highlights the run that finished while the page was open", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    status.mockResolvedValue(backupsOn(running({})));
    const { container } = open();
    await screen.findByRole("table");
    status.mockResolvedValue(backupsOn({ last_success: hoursFromNow(0) }));
    history.mockResolvedValue([run(0), run(2)]);
    await poll();
    await waitFor(() => expect(container.querySelectorAll(".bk-run--fresh")).toHaveLength(1));
  });
});

describe("Warnings on the Backup page", () => {
  it("shows a failure with Try again, an amber status and a pill on the destination", async () => {
    const start = fakeBackup().runBackup.mockResolvedValue(backupsOn());
    const problem = { problem: "Folder not found.", short_problem: "Folder not found" };
    const message = `${ICLOUD} is more than a day behind the backups. Folder not found.`;
    status.mockResolvedValue(
      backupsOn({
        destinations: [
          backupDestination({ last_copy: hoursFromNow(-50), behind: true, ...problem }),
        ],
        warnings: [{ kind: "behind", destination: ICLOUD, message, banner: true }],
      }),
    );
    const { container } = open();
    expect(await screen.findByRole("alert")).toHaveTextContent("more than a day behind");
    const headline = "Backed up 2 hrs ago, not copied to iCloud Drive";
    expect(screen.getByRole("heading", { name: headline })).toBeVisible();
    expect(container.querySelector(".bk-status--warn")).not.toBeNull();
    expect(screen.getByText("Folder not found")).toHaveClass("bk-pill--warn");

    status.mockResolvedValue(backupsOn());
    await press("Try again");
    expect(start).toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("names a missing repository, and the storage folder as not found", async () => {
    status.mockResolvedValue(backupsMissing());
    open();
    expect(await screen.findByRole("alert")).toHaveTextContent("Backup repository not found");
    expect(screen.getByText("Not found")).toHaveClass("bk-pill--bad");
  });
});

describe("Changed and unexpected files", () => {
  const REPAIR = "Repair the iCloud Drive copy…";
  // The server's own choice: a folder set aside earlier today already has the plain name.
  const SET_ASIDE = "studio-backups-set-aside-2026-11-23-2";
  const files = { changed: "data/7c/7c41e0d2", unexpected: "index/a3f9c2e1 2" };

  beforeEach(() => {
    const message = `Something else changed files in ${ICLOUD}.`;
    status.mockResolvedValue(
      backupsOn({
        destinations: [
          backupDestination({
            changed: [{ name: files.changed, expected_size: 16_800_000, actual_size: 16_100_000 }],
            unexpected: [files.unexpected],
            set_aside: ICLOUD.replace("studio-backups", SET_ASIDE),
          }),
        ],
        warnings: [{ kind: "changed", destination: ICLOUD, message, banner: true }],
      }),
    );
    open();
  });

  it("lists each file with its pill, says the copy stopped, and Cancel changes nothing", async () => {
    const listed = within(await screen.findByRole("alert")).getAllByRole("listitem");
    expect(listed.map((each) => each.textContent)).toEqual([
      `${files.changed}Changed16.8 MB when copied, 16.1 MB now`,
      expect.stringContaining(`${files.unexpected}Unexpected`),
    ]);
    const headline = "Backed up 2 hrs ago, iCloud Drive copy stopped";
    expect(screen.getByRole("heading", { name: headline })).toBeVisible();
    expect(screen.getByText("2 files to check")).toBeVisible();

    await press(REPAIR);
    const dialog = screen.getByRole("dialog", { name: "Repair the iCloud Drive copy" });
    expect(dialog).toHaveTextContent(`Set aside in${SET_ASIDE}`);
    await press("Cancel");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(fakeBackup().repairDestination).not.toHaveBeenCalled();
  });

  it("keeps the dialog open when the repair fails, then repairs with its buttons held", async () => {
    const repaired = deferred<backupApi.RepairResult>();
    const repair = fakeBackup()
      .repairDestination.mockResolvedValueOnce(refusal(409, "iCloud Drive is offline"))
      .mockReturnValue(repaired.promise);
    await press(REPAIR);
    const dialog = within(screen.getByRole("dialog"));
    await press("Set aside and copy again");
    expect(await dialog.findByRole("alert")).toHaveTextContent("iCloud Drive is offline");
    await press("Set aside and copy again");
    expect(repair).toHaveBeenLastCalledWith(ICLOUD);
    expect(dialog.getByText("Setting files aside and copying…")).toBeVisible();
    expect(button("Cancel")).toBeDisabled();

    status.mockResolvedValue(backupsOn());
    await act(async () =>
      repaired.resolve({
        set_aside: ICLOUD.replace("studio-backups", SET_ASIDE),
        moved: Object.values(files),
        outcome: "copied",
      }),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    const note = await screen.findByText(
      `Repaired the iCloud Drive copy. 2 files were set aside in ${SET_ASIDE}, next to it.`,
    );
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    await press("Dismiss");
    expect(note).not.toBeInTheDocument();
  });
});

describe("Restore", () => {
  const NEWEST = "b".repeat(64);
  const OLDER = `a3f9c2e1${"0".repeat(56)}`;
  const LIVE = "C:/Users/me/studio";
  const NEW_FOLDER = `${LIVE}-restore-bbbbbbbb`;
  const restoring = (extra: Partial<RestoreStatus> = {}) =>
    backupsOn({
      restore: {
        snapshot_id: NEWEST,
        snapshot_time: hoursFromNow(-2),
        target: NEW_FOLDER,
        started_at: hoursFromNow(0),
        outcome: "running",
        fraction: 0.25,
        bytes_done: 5_000_000_000,
        bytes_total: 20_100_000_000,
        files_done: 1285,
        files_total: 5142,
        seconds_left: 600,
        ...extra,
      },
    });
  const RESTORED = restoring({ outcome: "succeeded", fraction: 1, files_done: 5142 });
  let start: MockInstance<typeof backupApi.startRestore>;

  beforeEach(() => {
    const snapshot = (id: string, hoursAgo: number, files: number, size: number) => {
      const short_id = id.slice(0, 8);
      const restore_target = `${LIVE}-restore-${short_id}`;
      return { id, short_id, time: hoursFromNow(-hoursAgo), files, size, restore_target };
    };
    fakeBackup().getBackupSnapshots.mockResolvedValue({
      workspace: LIVE,
      snapshots: [
        snapshot(NEWEST, 2, 5142, 20_100_000_000),
        snapshot(OLDER, 26, 5100, 20_000_000_000),
      ],
    });
    history.mockResolvedValue([run(2, { snapshot_id: NEWEST }), run(26, { snapshot_id: OLDER })]);
    start = vi.spyOn(backupApi, "startRestore").mockImplementation(async () => {
      status.mockResolvedValue(restoring());
      return { kind: "started", status: restoring() };
    });
  });

  const target = () => field("Restore into");
  const progress = () => screen.findByRole("dialog", { name: /Restoring the backup from/ });

  async function openRestore() {
    open();
    await press("Restore…");
    await waitFor(() => expect(target()).toHaveValue(NEW_FOLDER));
  }

  it("says why the backups could not be listed, until Restore… is opened again", async () => {
    fakeBackup().getBackupSnapshots.mockResolvedValueOnce(refusal(503, "The repository is locked"));
    open();
    await press("Restore…");
    expect(await screen.findByText("The repository is locked")).toBeVisible();
    await userEvent.click(must(screen.getAllByRole("button", { name: "Restore…" })[0]));
    await waitFor(() => expect(target()).toHaveValue(NEW_FOLDER));
    expect(screen.queryByText("The repository is locked")).toBeNull();
  });

  it("opens on the newest backup, or a row's, and names the folder after it", async () => {
    await openRestore();
    expect(screen.getByText("20.1 GB · 5,142 files")).toBeVisible();
    await press("Cancel");

    const older = within(must(screen.getAllByRole("row")[2]));
    await userEvent.click(older.getByRole("button", { name: "Restore…" }));
    await waitFor(() => expect(target()).toHaveValue(`${LIVE}-restore-a3f9c2e1`));
    enter("Backup to restore", NEWEST);
    expect(target()).toHaveValue(NEW_FOLDER);
  });

  it("refuses the live workspace at once, and says a refused or lost start in the same place", async () => {
    const message = "D:/full already holds files.";
    start.mockRejectedValueOnce(new Error("Network unavailable"));
    start.mockResolvedValueOnce({ kind: "refused", message, fieldErrors: {} });
    await openRestore();
    enter("Restore into", `${LIVE}/`);
    const live = "That's your live workspace. Choose a new, empty folder.";
    expect(screen.getByText(live)).toBeVisible();
    expect(button("Restore to this folder")).toBeDisabled();

    enter("Restore into", "D:/full");
    await press("Restore to this folder");
    expect(await screen.findByText("Network unavailable")).toBeVisible();
    await press("Restore to this folder");
    expect(await screen.findByText(message)).toBeVisible();
    expect(start).toHaveBeenLastCalledWith(NEWEST, "D:/full");
  });

  it("shows progress, closes to a strip whose Show reopens it, and ends in Restored", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await openRestore();
    await press("Restore to this folder");
    const dialog = within(await progress());
    for (const text of ["25%", "about 10 min left", "5 of 20.1 GB · 1,285 of 5,142 files"])
      expect(dialog.getByText(text)).toBeVisible();

    await press("Keep working");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText(/25% · 5 of 20.1 GB · about 10 min left/)).toBeVisible();
    for (const restore of screen.getAllByRole("button", { name: "Restore…" }))
      expect(restore).toBeDisabled();
    await press("Show");
    expect(await progress()).toBeVisible();

    status.mockResolvedValue(RESTORED);
    await poll();
    expect(await screen.findByRole("dialog", { name: "Restored 5,142 files" })).toBeVisible();
    expect(field("Restored folder")).toHaveValue(NEW_FOLDER);
    await press("Done");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText(/Restored the backup from/)).toBeNull();
  });

  it("finishing with the dialog closed leaves a note whose Show opens Restored", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await openRestore();
    await press("Restore to this folder");
    await press("Keep working");
    status.mockResolvedValue(RESTORED);
    await poll();
    expect(await screen.findByText(/^Restored the backup from/)).toBeVisible();
    await press("Show");
    expect(screen.getByRole("dialog", { name: "Restored 5,142 files" })).toBeVisible();

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    await press(/Copy path/);
    expect(writeText).toHaveBeenCalledWith(NEW_FOLDER);
  });

  const KEPT =
    "The folder holds the files restored so far; delete it before restoring there again.";

  it("Stop restore stops it and says how far it got", async () => {
    const stopped = restoring({ outcome: "stopped" });
    const stop = fakeBackup().stopRestore.mockImplementation(async () => {
      status.mockResolvedValue(stopped);
      return stopped;
    });
    await openRestore();
    await press("Restore to this folder");
    await press("Stop restore");
    expect(stop).toHaveBeenCalled();
    expect(await screen.findByText(`Restore stopped at 25%. ${KEPT}`)).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    await press("Dismiss");
    expect(screen.queryByText(/Restore stopped/)).toBeNull();
  });

  it("a restore that fails says how far it got and why", async () => {
    status.mockResolvedValue(restoring({ outcome: "failed", message: "restic: disk full" }));
    open();
    const why = `The restore failed at 25%: restic: disk full ${KEPT}`;
    expect(await screen.findByText(why)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Show" })).toBeNull();
  });
});
