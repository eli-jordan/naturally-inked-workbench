import { useCallback } from "react";
import {
  type BackupSetUp,
  type ConnectRepository,
  connectRepository,
  createRepository,
  type NewRepository,
  type SetUpOutcome,
  setUpBackup,
} from "../../api/backup";
import {
  getSettings,
  saveSettings,
  type SettingsChanges,
  type WorkspaceSettings,
} from "../../api/workspaceSettings";
import { type DocumentSpec, useDocument } from "../../hooks/useDocument";

const amount = (value: string | number | null | undefined) =>
  value == null ? null : Number(value);

const SETTINGS_FILE: DocumentSpec<WorkspaceSettings, SettingsChanges> = {
  key: ["admin-settings"],
  // Resolved at call time, so a reload reads whatever `getSettings` is then.
  load: () => getSettings(),
  send: (revision, changes) =>
    saveSettings(revision, changes).then((outcome) =>
      outcome.kind === "saved" ? { kind: "saved", file: outcome.settings } : outcome,
    ),
  values: ({ custom_designs: custom, ...file }) => ({
    ...file,
    custom_designs: {
      ...custom,
      extra_revision_price: amount(custom.extra_revision_price),
      design_runs: { max_concurrent: 10, timeout_minutes: 20, ...custom.design_runs },
      budget: { max_generations: 8, max_spend: "0.60", ...custom.budget },
    },
  }),
  readFailed: "Could not read settings.yaml",
  saveFailed: "Could not save settings.yaml",
};

export type RepositoryAction =
  | { kind: "create"; body: Omit<NewRepository, "revision"> }
  | { kind: "connect"; body: Omit<ConnectRepository, "revision"> };

export function useWorkspaceSettings() {
  const file = useDocument(SETTINGS_FILE);
  const { writeOutside, reload } = file;

  const outsideQueue = useCallback(
    (send: (revision: string) => Promise<SetUpOutcome>) =>
      writeOutside(async (revision) => {
        const outcome = await send(revision);
        if (outcome.kind === "started") await reload();
        return outcome;
      }),
    [writeOutside, reload],
  );
  const setUp = useCallback(
    (answers: Omit<BackupSetUp, "revision">) =>
      outsideQueue((revision) => setUpBackup({ ...answers, revision })),
    [outsideQueue],
  );
  const replaceRepository = useCallback(
    (action: RepositoryAction) =>
      outsideQueue((revision) =>
        action.kind === "create"
          ? createRepository({ ...action.body, revision })
          : connectRepository({ ...action.body, revision }),
      ),
    [outsideQueue],
  );

  return { ...file, settings: file.file, setUp, replaceRepository };
}
