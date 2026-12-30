// One week on the page, phone or desktop (interactions, *The weeks on the page*): its name and
// dates, its warnings, the days it is done with folded away, then its list.
import { CaretRightIcon } from "@phosphor-icons/react/dist/csr/CaretRight";
import { type ReactNode, useState } from "react";
import { Alert } from "../../components/ui/Alert";
import { HeldPins, UnansweredUpload } from "./PostingAlerts";
import type { WeekSlot } from "./week";
import { type ShownWeek, useWeek, WeekContext } from "./weekActions";

/** The warnings above the list (interactions, *States and failures*). */
function WeekAlerts() {
  const { week, actions } = useWeek();
  const { failure } = actions;
  const days = week.empty === 1 ? "1 day has" : `${week.empty} days have`;
  return (
    <>
      {week.status === "building" && (
        <Alert tone="info" className="mb-4">
          Preparing next week's pins…
        </Alert>
      )}
      {week.timed_out && week.empty > 0 && (
        <Alert tone="warn" className="mb-4">
          {days} no pin. Fill them or leave them empty.
        </Alert>
      )}
      {week.held.map((held) => (
        <HeldPins key={held.why} held={held} />
      ))}
      {week.unanswered.map((upload) => (
        <UnansweredUpload key={upload.sent_at} week={week.id} upload={upload} />
      ))}
      {week.needs_you && (
        <Alert tone="danger" className="mb-4">
          <div className="pp-needs-you">
            <p>
              <strong>Pinterest posting needs you</strong>
              <br />
              {week.needs_you}
            </p>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => void actions.retryWeek()}
            >
              Try again
            </button>
          </div>
        </Alert>
      )}
      {failure && (
        <Alert tone="danger" className="mb-4">
          {failure}
        </Alert>
      )}
    </>
  );
}

/** A pin just opened from its link. Each opening is an object of its own. */
export interface Arrival {
  pin: string;
}

export function WeekSection({
  shown,
  arrival = null,
  children,
}: {
  shown: ShownWeek;
  /** Unfolds the earlier days when the pin is among them. */
  arrival?: Arrival | null;
  /** The week's list, of the slots not folded away. */
  children: (slots: readonly WeekSlot[]) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const { week } = shown;
  const { name, meta, earlier } = shown.view;
  const [met, setMet] = useState<Arrival | null>(null);
  if (arrival !== met) {
    setMet(arrival);
    if (earlier.some((slot) => slot.pin && slot.pin.id === arrival?.pin)) setOpen(true);
  }
  const pins = earlier.filter((slot) => slot.pin).length;
  return (
    <WeekContext.Provider value={shown}>
      <section className="pp-week" aria-label={name}>
        <div className="pp-week__head">
          <h2 className="pp-week__name">{name}</h2>
          <span className="pp-week__meta">{meta}</span>
        </div>
        <WeekAlerts />
        {pins > 0 && (
          <button
            type="button"
            className="btn-quiet pp-week__earlier"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
          >
            <CaretRightIcon aria-hidden="true" weight="bold" />
            {pins} earlier {pins === 1 ? "pin" : "pins"}
          </button>
        )}
        {children(open ? week.slots : week.slots.filter((slot) => !earlier.includes(slot)))}
      </section>
    </WeekContext.Provider>
  );
}
