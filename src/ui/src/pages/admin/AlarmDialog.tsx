import { WarningOctagonIcon } from "@phosphor-icons/react/dist/csr/WarningOctagon";
import { XIcon } from "@phosphor-icons/react/dist/csr/X";
import { type ReactNode, useId } from "react";
import { Dialog } from "../../components/ui/Dialog";
import { NOTE } from "./backup/ui";

export const DIALOG_FACTS = "m-0 pl-[18px] text-md leading-[1.55] *:not-first:mt-[6px]";

type Alarm = { title: string; lede: ReactNode; onCancel: () => void; children: ReactNode };

/** A dialog to read before a change that can't be undone. The caller moves focus in. */
export function AlarmDialog({ title, lede, onCancel, children }: Alarm) {
  return (
    <Dialog title={title} onClose={onCancel} closeButton className="bk-dialog">
      <p className={`${NOTE} m-0`}>
        <WarningOctagonIcon size={20} weight="fill" className="flex-none text-danger" />
        {lede}
      </p>
      {children}
    </Dialog>
  );
}

/** The gravest alarm: the same dialog under a red band. */
export function RedAlarmDialog({ title, lede, onCancel, children }: Alarm) {
  const titleId = useId();
  return (
    <Dialog
      labelledBy={titleId}
      onClose={onCancel}
      className="bk-dialog phone:[&_.sheet-grabber]:mb-[calc(-1*var(--space-4))]"
    >
      <div className="relative -mx-6 -mt-6 flex items-center gap-3 bg-danger p-4 pr-6 text-bg phone:-mx-4 phone:mt-0">
        <WarningOctagonIcon size={40} weight="fill" className="flex-none" />
        <div>
          <h2 id={titleId} className="m-0 text-lg text-inherit">
            {title}
          </h2>
          <p className="m-0 mt-[2px] text-md opacity-90">{lede}</p>
        </div>
        <button
          type="button"
          className="absolute top-[10px] right-[10px] cursor-pointer p-[4px] text-inherit [background:none] [border:none]"
          aria-label="Close"
          onClick={onCancel}
        >
          <XIcon size={16} />
        </button>
      </div>
      {children}
    </Dialog>
  );
}
