import { useEffect, useRef, useState } from "react";
import type { Runtime } from "../api/preparation";
import { InfoIcon } from "@phosphor-icons/react/dist/csr/Info";
import { ArrowCounterClockwiseIcon } from "@phosphor-icons/react/dist/csr/ArrowCounterClockwise";
import "./marigold.css";
import { Dialog } from "./ui/Dialog";
import { useIsPhone } from "../phone/usePhone";
import { IconButton } from "./ui/IconButton";
const defaults = { num_inference_steps: 10, ensemble_size: 3 };
type Key = keyof typeof defaults;
const fields = {
  num_inference_steps: {
    name: "Inference steps",
    body: "The number of denoising steps in each prediction. More steps take longer and may improve the result; extra steps do not guarantee better folds.",
    link: "https://huggingface.co/docs/diffusers/main/using-diffusers/marigold_usage#speeding-up-inference",
  },
  ensemble_size: {
    name: "Ensemble size",
    body: "The number of predictions combined for each map. More predictions can reduce inconsistent estimates, at the cost of preparation time. Three or more also enable uncertainty estimates.",
    link: "https://huggingface.co/docs/diffusers/main/using-diffusers/marigold_usage#maximizing-precision-and-ensembling",
  },
};
export function InferenceSettings({
  value,
  onSave,
  templateName,
  runtime = null,
}: {
  value: typeof defaults;
  onSave: (value: typeof defaults) => void;
  templateName: string;
  /** Null until the server has said what it can run: the defaults are the limits till then. */
  runtime?: Runtime | null;
}) {
  const limits = {
    num_inference_steps: runtime?.max_num_inference_steps ?? defaults.num_inference_steps,
    ensemble_size: runtime?.max_ensemble_size ?? defaults.ensemble_size,
  };
  const [open, setOpen] = useState(false);

  const [draft, setDraft] = useState(defaults);

  const [highlight, setHighlight] = useState<Key | null>(null);
  const fieldsBox = useRef<HTMLDivElement>(null);
  const launch = useRef<HTMLButtonElement>(null);
  const phone = useIsPhone();
  // Not on a phone, where focusing a field opens the keyboard over the sheet
  // before the seller has read it.
  useEffect(() => {
    if (open && !phone) fieldsBox.current?.querySelector<HTMLInputElement>("input")?.focus();
  }, [open, phone]);
  const close = () => {
    setOpen(false);
    launch.current?.focus();
  };
  return (
    <div className="font-body [&_svg]:shrink-0">
      <button
        ref={launch}
        className="btn btn-secondary w-full justify-between! px-[13px] py-[11px]"
        onClick={() => {
          setDraft({ ...value });
          setOpen(true);
        }}
      >
        Advanced settings <span>→</span>
      </button>
      {open && (
        <Dialog
          title="Advanced Marigold Settings"
          onClose={close}
          closeButton
          className="w-[730px] phone:w-full phone-landscape:w-[min(100%,600px)]"
        >
          <p className="hint m-0">Custom settings for preparing {templateName}.</p>
          <div
            ref={fieldsBox}
            className="-mx-1 grid grid-cols-[1fr_1.1fr] gap-6 overflow-auto p-1 phone:grid-cols-[1fr] phone:overflow-visible"
          >
            <div>
              <p className="mx-0 mt-[12px] mb-[18px] text-xs leading-[1.55] text-neutral-700">
                Changes take effect the next time you prepare this template.
                {!runtime &&
                  " Checking runtime capability; supported defaults are the current limits."}
              </p>
              <div className="flex flex-col gap-[24px]">
                {(Object.keys(fields) as Key[]).map((key) => (
                  <div key={key}>
                    <div className="mb-[7px] flex items-center gap-[6px]">
                      <label
                        htmlFor={"mi-" + key}
                        className="m-0 flex items-center gap-[5px] text-sm font-semibold text-text"
                      >
                        {fields[key].name}
                      </label>
                      <IconButton
                        label={"About " + fields[key].name}
                        onClick={() => setHighlight(key)}
                      >
                        <InfoIcon />
                      </IconButton>
                    </div>
                    <input
                      id={"mi-" + key}
                      className="input w-full"
                      aria-describedby={"mi-help-" + key}
                      type="number"
                      min={1}
                      max={limits[key]}
                      step={1}
                      value={draft[key]}
                      onChange={(e) => setDraft({ ...draft, [key]: Number(e.target.value) })}
                    />
                    <span className="mt-[4px] block text-2xs text-ink-faint">
                      Default: {defaults[key]}
                    </span>
                  </div>
                ))}
              </div>
            </div>
            <aside className="flex flex-col gap-[14px] pt-[16px]">
              {(Object.keys(fields) as Key[]).map((key) => (
                <div
                  id={"mi-help-" + key}
                  className={`rounded-[6px] border bg-accent-100 p-[12px] text-xs leading-[1.6] ${highlight === key ? "border-accent" : "border-divider"}`}
                  key={key}
                >
                  <div className="flex items-center gap-[7px] text-accent-800 [&_svg]:size-[16px]">
                    <InfoIcon />
                    <strong className="text-xs font-semibold">{fields[key].name}</strong>
                  </div>
                  <p className="mx-0 my-[8px]">{fields[key].body}</p>
                  <a
                    href={fields[key].link}
                    className="text-accent-800 underline-offset-[3px]"
                    target="_blank"
                    rel="noreferrer"
                  >
                    Marigold documentation ↗
                  </a>
                </div>
              ))}
            </aside>
          </div>
          <div className="confirm-dialog__actions">
            <button
              className="btn-link gap-[6px] text-xs phone:min-h-[44px] [&_svg]:size-[16px]"
              onClick={() => setDraft({ ...defaults })}
            >
              <ArrowCounterClockwiseIcon />
              Reset to defaults
            </button>
            <button
              className="btn btn-primary"
              disabled={
                !Object.values(draft).every((n) => Number.isInteger(n) && n >= 1) ||
                draft.num_inference_steps > limits.num_inference_steps ||
                draft.ensemble_size > limits.ensemble_size
              }
              onClick={() => {
                onSave({ ...draft });

                close();
              }}
            >
              Save settings
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}
