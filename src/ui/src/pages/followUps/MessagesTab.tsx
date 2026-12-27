import { Alert } from "../../components/ui/Alert";
import { ErrorText } from "../../components/ui/ErrorText";
import { useState } from "react";
import {
  getFollowUpMessages,
  previewFollowUpMessage,
  type FollowUpKind,
  type FollowUpMessages,
  type FollowUpTemplate,
} from "../../api/followUps";
import type { WorkspaceSettings } from "../../api/workspaceSettings";
import { SaveState } from "../../components/ui/SaveState";
import { useWorkspaceSettings } from "../admin/useWorkspaceSettings";
import { MessageEditor, MessagePane, type Mode } from "../editor/buyerMessages/MessageEditor";
import { FilledBody } from "../editor/buyerMessages/MessagePreview";
import { useFilled } from "../editor/buyerMessages/useFilled";
import { type MessageFiles, useMessageFiles } from "../editor/buyerMessages/useMessageFiles";
import { pickerItems } from "../editor/buyerMessages/model";
import { MUTED, PREVIEW, PREVIEW_HEAD } from "../editor/buyerMessages/ui";
import { LoadingLine } from "../../components/ui/EmptyState";
import { usePageUsable } from "../../telemetry/usable";

type Save = (field: string, value: unknown) => void;

type Settings = WorkspaceSettings["follow_ups"];
type Key = "ship_by_extended" | "shipped" | "delivered" | "review_request";

const KEY: Record<FollowUpKind, Key> = {
  "ship-by-extended": "ship_by_extended",
  shipped: "shipped",
  delivered: "delivered",
  "review-request": "review_request",
};

const WHEN: Record<FollowUpKind, string> = {
  "ship-by-extended": "You move an order's ship-by date",
  shipped: "Etsy marks the order shipped",
  delivered: "Printify reports the parcel delivered",
  "review-request": "The buyer's reply to the check-in reads happy",
};

const DETAIL: Record<FollowUpKind, string> = {
  "ship-by-extended":
    "Etsy sends it with the new date: the Listings extension fills it into Etsy's Update ship by date dialog.",
  shipped: "Offered with its tracking as soon as Etsy marks the order shipped.",
  delivered: "Offered once Printify reports the parcel delivered.",
  "review-request":
    "Offered when the buyer answers the check-in happily and hasn't left a review. Nobody unhappy is ever asked.",
};

function sendLabel(kind: FollowUpKind, send: boolean): string {
  if (kind === "ship-by-extended")
    return send ? "Sent when you move a date" : "Off: Etsy's own note goes out";
  return send ? "Offered on every order" : "Off: never offered";
}

/** A message as `settings.yaml` has it. Its text is in the file named there, else in the shop
 * default, read as the packaged text until it is written. */
function messageOf(template: FollowUpTemplate, settings: Settings, files: MessageFiles) {
  const { send, ref: named } = settings[KEY[template.kind]] ?? { send: true };
  const ref = named ?? template.default_ref;
  const text = files.textOf(ref, template.default_text);
  return { ...template, send, ref, text, edited: text.trim() !== template.default_text.trim() };
}

/** The messages: each on or off, when it goes, and its text beside a preview. Every
 * field saves on its own: the switches, the delay and the signature through `settings.yaml`'s
 * `follow_ups` section, each message's text to its file in `common-copy/follow_up_messages/`. */
export function MessagesTab() {
  const state = useWorkspaceSettings();
  const files = useMessageFiles("follow-ups", getFollowUpMessages);
  const catalog = files.data;
  usePageUsable(state.settings !== null && catalog !== null);

  const save = (path: string, value: unknown) => state.set({ [`follow_ups.${path}`]: value });

  const failure =
    state.loadError || (files.loadError !== null && "The messages could not be loaded.");
  if (failure)
    return (
      <p className="app__status" role="alert">
        {failure}
      </p>
    );
  if (!state.settings || !catalog) return <LoadingLine>Loading messages…</LoadingLine>;
  const settings = state.settings.follow_ups;
  const messages = catalog.templates.map((template) => messageOf(template, settings, files));
  const errors = Object.entries(state.fieldErrors).filter(([key]) => key.startsWith("follow_ups"));
  return (
    <fieldset
      className="m-0 grid min-w-0 gap-4 rounded-none p-0 [background:none] [border:0]"
      disabled={state.locked}
      key={state.loadedVersion}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <label className="inline-flex items-center gap-2 text-md font-semibold">
          <span>Sign messages as</span>
          <input
            type="text"
            className="input"
            defaultValue={settings.signature ?? ""}
            placeholder="Your name"
            onBlur={(event) => {
              const signature = event.target.value.trim() || null;
              if (signature !== (settings.signature ?? null)) save("signature", signature);
            }}
          />
        </label>
        <SaveState status={state.status} onRetry={state.retry} />
      </div>
      {state.locked && (
        <Alert tone="warn">
          <span>
            settings.yaml changed on disk. Nothing was overwritten. Reload, then make your change
            again.
          </span>
          <button type="button" className="btn btn-secondary" onClick={() => void state.reload()}>
            Reload
          </button>
        </Alert>
      )}
      {errors.map(([key, message]) => (
        <ErrorText key={key}>{message}</ErrorText>
      ))}
      <MessageEditor
        label="Follow-up messages"
        entries={messages.map(({ kind, title, edited, send }) => ({
          kind,
          title,
          edited,
          when: WHEN[kind],
          tag: (
            <span className={send ? "tag tag-accent" : "tag tag-neutral"}>
              {send ? "On" : "Off"}
            </span>
          ),
        }))}
        pane={(kind, onBack) => {
          const message = messages.find((m) => m.kind === kind);
          return (
            message && (
              <FollowUpPane
                key={`${kind}:${message.ref}`}
                message={message}
                settings={settings}
                placeholders={catalog.placeholders}
                files={files}
                onSave={(field, value) => save(`${KEY[kind]}.${field}`, value)}
                onBack={onBack}
              />
            )
          );
        }}
      />
    </fieldset>
  );
}

/** One follow-up in the shared pane: on or off and when it goes above where its text comes
 * from, the text saved to its common-copy file. */
function FollowUpPane({
  message,
  settings,
  placeholders,
  files,
  onSave,
  onBack,
}: {
  message: ReturnType<typeof messageOf>;
  settings: Settings;
  placeholders: FollowUpMessages["placeholders"];
  files: MessageFiles;
  onSave: Save;
  onBack: (() => void) | undefined;
}) {
  const { kind, title, ref, text, edited } = message;
  const { default_text: defaultText, default_ref: defaultRef } = message;
  const [send, setSend] = useState(message.send);
  const [mode, setMode] = useState<Mode>("preview");
  const shown = useFilled(previewFollowUpMessage, text, settings.signature);
  const commit = (next: string) => files.commit(ref, next, defaultText);

  /** Picking the shop default clears the setting, so a renamed default still applies. */
  const pick = (picked: string | null) => {
    if (picked !== null) onSave("ref", picked === defaultRef ? null : picked);
  };
  const toDefault = () => {
    files.edit(ref, defaultText);
    commit(defaultText);
  };
  let reset = null;
  if (ref !== defaultRef)
    reset = { label: "Use the shop default", onReset: () => pick(defaultRef) };
  else if (edited) reset = { label: "Reset to the default", onReset: toDefault };

  return (
    <MessagePane
      title={title}
      edited={edited}
      subtitle={DETAIL[kind]}
      onBack={onBack}
      mode={mode}
      onMode={setMode}
      settings={
        <div className="flex flex-wrap items-center gap-x-[24px] gap-y-3">
          <label className="inline-flex cursor-pointer items-center gap-2 text-md font-semibold [&_input]:h-[18px] [&_input]:w-[18px] [&_input]:accent-accent">
            <input
              type="checkbox"
              checked={send}
              onChange={(event) => {
                setSend(event.target.checked);
                onSave("send", event.target.checked);
              }}
            />
            <span>{sendLabel(kind, send)}</span>
          </label>
          {kind === "delivered" && <CheckInDelay settings={settings} onSave={onSave} />}
        </div>
      }
      picker={{
        value: ref,
        items: pickerItems(
          Object.values(files.files),
          kind,
          ref,
          defaultRef,
          "Common copy: follow-up messages",
        ),
        onSelect: pick,
        onCreate: () =>
          void files.create(kind, text).then((made) => made && onSave("ref", made.ref)),
      }}
      problem={
        !files.files[ref] && ref !== defaultRef
          ? `${ref} can't be read, so the default text is used: pick another file.`
          : null
      }
      message={{
        text,
        readOnly: false,
        placeholders: {
          order: placeholders.map((p) => ({ key: p.name, label: p.label })),
          questions: [],
        },
        onEdit: (next) => files.edit(ref, next),
        onCommit: commit,
        path: ref,
        reset,
        status: files.status,
      }}
      preview={(label) => (
        <div className={PREVIEW}>
          <div className={PREVIEW_HEAD}>
            <span>{label}</span>
            <span className={MUTED}>A sample order</span>
          </div>
          <FilledBody shown={shown} />
        </div>
      )}
    />
  );
}

function CheckInDelay({ settings, onSave }: { settings: Settings; onSave: Save }) {
  const afterDays = settings.delivered?.after_days ?? 1;
  const [days, setDays] = useState(String(afterDays));
  const value = Number(days);
  const valid = /^\d+$/.test(days) && value >= 0 && value <= 7;
  return (
    <label className="inline-flex flex-wrap items-center gap-[6px] text-md">
      <span>Wait</span>
      <input
        type="text"
        inputMode="numeric"
        className="input min-h-[28px] w-[3.2em] px-[8px] py-[2px] text-center"
        aria-label="Days after delivery"
        aria-invalid={!valid}
        value={days}
        onChange={(event) => setDays(event.target.value)}
        onBlur={() => valid && value !== afterDays && onSave("after_days", value)}
      />
      <span>{`${value === 1 ? "day" : "days"} after delivery, so they've tried it on (0 to 7)`}</span>
    </label>
  );
}
