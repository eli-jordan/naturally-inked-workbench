import { UploadSimpleIcon } from "@phosphor-icons/react/dist/csr/UploadSimple";
import { type ChangeEvent, type DragEvent, useEffect, useMemo, useRef, useState } from "react";
import type { CustomQuestion } from "../../../api/customListings";
import type { SampleDraft } from "../../../api/samples";
import { QuestionTypeIcon, TEXT_LIMIT } from "./QuestionsEditor";
import { errorMessage } from "../../../errors";
import { PhoneScreen } from "../../../phone/PhoneScreen";
import { useIsPhone } from "../../../phone/usePhone";
import { DROP, FIELD, OVER } from "./ui";
import { ErrorText } from "../../../components/ui/ErrorText";

/**
 * **Add sample** and **Edit inputs** (interactions, *Samples*): one field per current buyer
 * question, as a buyer would answer it. Save sample stays disabled until every required
 * question has its answer. `photoUrl` is the sample's saved photo, kept unless replaced. A phone
 * opens the form as a full-screen sheet over the panel (interactions, *Phone*).
 */
export function SampleForm({
  questions,
  initial,
  photoUrl,
  onSave,
  onCancel,
}: {
  questions: CustomQuestion[];
  initial: SampleDraft;
  photoUrl: string | null;
  onSave: (draft: SampleDraft) => Promise<void>;
  onCancel: () => void;
}) {
  const phone = useIsPhone();
  const title = initial.id === null ? "Add sample" : "Edit sample";
  const [draft, setDraft] = useState(initial);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const preview = usePreview(draft.photo) ?? photoUrl;
  const answered = (q: CustomQuestion) =>
    q.type === "photo" ? preview !== null : Boolean(draft.answers[q.id]?.trim());
  const missing = questions.filter((q) => q.required && !answered(q)).length;

  const answerField = ({ id }: CustomQuestion) => ({
    id: `ls-a-${id}`,
    className: "input",
    value: draft.answers[id] ?? "",
    onChange: (e: ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
      setDraft({ ...draft, answers: { ...draft.answers, [id]: e.target.value } }),
  });

  const save = async () => {
    setSaving(true);
    setError("");
    const asked = (id: string) => questions.some((q) => q.id === id && q.type !== "photo");
    const answers = Object.fromEntries(
      Object.entries(draft.answers).filter(([id, value]) => asked(id) && value.trim()),
    );
    try {
      await onSave({ ...draft, answers });
    } catch (e) {
      setError(errorMessage(e));
      setSaving(false);
    }
  };

  const form = (
    <div className="flex flex-col gap-3" {...(!phone && { role: "dialog", "aria-label": title })}>
      <div className="[&_h3]:[margin:0_0_2px] [&_h3]:text-lg">
        <h3>{questions.length ? "Answer the buyer questions" : "Add sample"}</h3>
        <span className="hint block">
          This sample is a pretend order. It answers each question the way a buyer would.
        </span>
      </div>
      <div className={FIELD}>
        <label htmlFor="ls-sample-name">Sample name</label>
        <input
          id="ls-sample-name"
          className="input"
          value={draft.label}
          onChange={(e) => setDraft({ ...draft, label: e.target.value })}
        />
      </div>
      {questions.map((q, i) => (
        <div
          key={q.id}
          className={`${FIELD} [&>label]:flex [&>label]:items-center [&>label]:gap-[6px]`}
        >
          <label htmlFor={`ls-a-${q.id}`}>
            <span className="inline-grid h-[22px] w-[22px] place-items-center rounded-[4px] bg-neutral-200 text-md">
              <QuestionTypeIcon type={q.type} />
            </span>
            {i + 1}. {q.label}
            {!q.required && <span className="hint ml-[4px] inline font-normal">Optional</span>}
          </label>
          {q.type === "photo" && (
            <PhotoField
              id={`ls-a-${q.id}`}
              question={q.label}
              preview={preview}
              onPick={(photo) => setDraft({ ...draft, photo })}
            />
          )}
          {q.type === "text" && (
            <input
              {...answerField(q)}
              maxLength={q.max_length ?? TEXT_LIMIT}
              placeholder={q.required ? "" : "Leave blank to test no answer"}
            />
          )}
          {q.type === "choice" && (
            <select {...answerField(q)}>
              <option value="">Choose…</option>
              {q.options.map((o) => (
                <option key={o}>{o}</option>
              ))}
            </select>
          )}
        </div>
      ))}
      <div className="flex items-center gap-3 [&_.btn]:whitespace-nowrap">
        <button
          type="button"
          className="btn btn-primary btn-sm"
          disabled={missing > 0 || saving}
          onClick={() => void save()}
        >
          Save sample
        </button>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onCancel}>
          Cancel
        </button>
        {missing > 0 && (
          <span className="hint block">
            Answer the required {missing === 1 ? "question" : "questions"} first
          </span>
        )}
      </div>
      {error && <ErrorText className="mt-[6px]">{error}</ErrorText>}
    </div>
  );
  if (!phone) return form;
  return (
    <PhoneScreen title={title} onClose={onCancel} className="ls-form-sheet" done={false} scroll>
      {form}
    </PhoneScreen>
  );
}

const PHOTO =
  "flex items-center gap-2 [&_img]:h-[64px] [&_img]:w-[64px] [&_img]:rounded-sm [&_img]:object-cover";

const PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp"];

function PhotoField({
  id,
  question,
  preview,
  onPick,
}: {
  id: string;
  question: string;
  preview: string | null;
  onPick: (photo: File) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  // A photo dropped on the empty field or on the chosen one, as a click-to-upload would pick.
  const dropTarget = (look: string) => ({
    className: over ? `${look} ${OVER}` : look,
    onDragOver: (e: DragEvent) => {
      e.preventDefault();
      setOver(true);
    },
    onDragLeave: () => setOver(false),
    onDrop: (e: DragEvent) => {
      e.preventDefault();
      setOver(false);
      const file = e.dataTransfer.files[0];
      if (file && PHOTO_TYPES.includes(file.type)) onPick(file);
    },
  });
  const browse = () => input.current?.click();
  return (
    <>
      <input
        ref={input}
        id={id}
        type="file"
        hidden
        accept={PHOTO_TYPES.join(",")}
        aria-label={`Photo for ${question}`}
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) onPick(file);
          e.target.value = "";
        }}
      />
      {preview ? (
        <span {...dropTarget(PHOTO)}>
          <img src={preview} alt="Sample photo" />
          <button type="button" className="btn btn-secondary btn-sm" onClick={browse}>
            Replace
          </button>
        </span>
      ) : (
        <button type="button" onClick={browse} {...dropTarget(`${DROP} p-3`)}>
          <UploadSimpleIcon aria-hidden="true" />
          <strong>Drop a photo here or click to upload</strong>
          <span>JPG or PNG, like a buyer&apos;s phone photo</span>
        </button>
      )}
    </>
  );
}

/** An object URL for a picked file, revoked when it changes. */
function usePreview(file: File | null): string | null {
  const url = useMemo(() => (file ? URL.createObjectURL(file) : null), [file]);
  useEffect(
    () => () => {
      if (url) URL.revokeObjectURL(url);
    },
    [url],
  );
  return url;
}
