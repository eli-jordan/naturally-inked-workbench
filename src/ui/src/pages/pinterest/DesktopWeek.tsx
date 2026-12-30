// The weeks on a desktop (interactions, *The week on a desktop*), lifted from the prototype's
// DesktopWeek.tsx: one fixed row per slot whose pin card drags to another slot of its week, and
// the selected slot in the panel with its Pin and Details tabs, or Fill for an empty slot.
import { CheckIcon } from "@phosphor-icons/react/dist/csr/Check";
import { DotsSixVerticalIcon } from "@phosphor-icons/react/dist/csr/DotsSixVertical";
import { TrashIcon } from "@phosphor-icons/react/dist/csr/Trash";
import { type MouseEvent, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { Alert } from "../../components/ui/Alert";
import { LoadingLine } from "../../components/ui/EmptyState";
import { Tabs } from "../../components/ui/Tabs";
import { SearchBox } from "../../components/ui/SearchBox";
import { queryClient, useData } from "../../shell/query";
import { PinDetails } from "./PinDetails";
import { PinImage } from "./PinImage";
import { PostNow } from "./PostNow";
import { PatternLabel, PinChips, PinStatusTag, PostingNote } from "./pieces";
import { type Pin, type WeekSlot, weeksQuery } from "./week";
import { canApprove, fillListingsQuery, longWeekday, monthDay, weekday } from "./weekPage";
import { type ShownWeek, useWeek, WeekContext } from "./weekActions";
import { type Arrival, WeekSection } from "./WeekSection";

const stop = (fn: () => void) => (event: MouseEvent) => {
  event.stopPropagation();
  fn();
};

/** What a row offers: the decision while the pin waits, Undo once decided. */
function RowActions({ pin }: { pin: Pin }) {
  const { actions } = useWeek();
  if (pin.status === "pending")
    return (
      <>
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          onClick={stop(() => void actions.edit(pin.id, { status: "skipped" }))}
        >
          Skip
        </button>
        <button
          type="button"
          className="btn btn-primary btn-sm"
          disabled={!canApprove(pin)}
          onClick={stop(() => void actions.edit(pin.id, { status: "approved" }))}
        >
          Approve
        </button>
      </>
    );
  if (pin.status === "approved" || pin.status === "skipped")
    return (
      <button
        type="button"
        className="btn-quiet"
        onClick={stop(() => void actions.edit(pin.id, { status: "pending" }))}
      >
        Undo
      </button>
    );
  return null;
}

function CardBody({ pin }: { pin: Pin }) {
  return (
    <>
      <PinImage pin={pin} compact />
      <span className="pad-main">
        <span className="pad-title">{pin.title}</span>
        <PinChips pin={pin} />
      </span>
    </>
  );
}

type Drag = {
  dragId: string | null;
  over: number | null;
  landed: string[];
  start: (id: string) => void;
  enter: (slot: number | null) => void;
  drop: (slot: WeekSlot) => void;
  end: () => void;
};

/** How long both cards play their landing after a drop (interactions, *Drag to another day*). */
const LANDED_MS = 400;

function useDrag(onMove: (pin: string, slot: number) => Promise<unknown>): Drag {
  const [dragId, setDragId] = useState<string | null>(null);
  const [over, setOver] = useState<number | null>(null);
  const [landed, setLanded] = useState<string[]>([]);
  const end = () => {
    setDragId(null);
    setOver(null);
  };
  return {
    dragId,
    over,
    landed,
    start: setDragId,
    enter: setOver,
    drop: (slot) => {
      if (dragId && !slot.pin?.locked) {
        const moved = slot.pin ? [dragId, slot.pin.id] : [dragId];
        // The landing plays once the cards stand where the server put them, not on the old
        // places while a slow answer is on its way.
        void onMove(dragId, slot.slot).then(() => {
          setLanded(moved);
          window.setTimeout(() => setLanded([]), LANDED_MS);
        });
      }
      end();
    },
    end,
  };
}

function rowClass(
  pin: Pin | null,
  state: { selected: boolean; movable: boolean; leaving: boolean; drag: Drag },
): string {
  const { selected, movable, leaving, drag } = state;
  return [
    "pad-row",
    selected && "is-sel",
    pin ? `is-${pin.status}` : "is-skipped",
    movable && "is-movable",
    pin && drag.dragId === pin.id && "is-dragging",
    leaving && "is-leaving",
    pin && drag.landed.includes(pin.id) && "is-landed",
  ]
    .filter(Boolean)
    .join(" ");
}

/** The card's picture, words and actions, or "No pin" with Fill. */
function SlotCard({ pin, onFill }: { pin: Pin | null; onFill: () => void }) {
  if (pin)
    return (
      <>
        <CardBody pin={pin} />
        <span className="pad-act">
          <RowActions pin={pin} />
        </span>
      </>
    );
  return (
    <>
      <span className="pad-gap" aria-hidden="true" />
      <span className="pad-main pad-empty">No pin</span>
      <span className="pad-act">
        <button type="button" className="btn btn-secondary btn-sm" onClick={stop(onFill)}>
          Fill
        </button>
      </span>
    </>
  );
}

/** One fixed slot: the day label stays put, the pin card in it is what moves. Dropping a card
 * on another slot swaps the two pins (an empty slot just takes it); pins gone to Pinterest,
 * missed or removed have no handle and take no drops. */
function Slot({
  slot,
  selected,
  drag,
  onSelect,
  onFill,
}: {
  slot: WeekSlot;
  selected: boolean;
  drag: Drag;
  onSelect: () => void;
  onFill: () => void;
}) {
  const { pin } = slot;
  const movable = pin !== null && !pin.locked;
  const target = drag.dragId !== null && drag.dragId !== pin?.id && !pin?.locked;
  const leaving = target && drag.over === slot.slot;
  const cls = rowClass(pin, { selected, movable, leaving, drag });
  const day = `${longWeekday(slot.at)} ${monthDay(slot.at)}`;
  return (
    <li
      className={["pad-slot", leaving && "is-target"].filter(Boolean).join(" ")}
      onDragOver={(e) => {
        if (!target) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        if (drag.over !== slot.slot) drag.enter(slot.slot);
      }}
      onDragLeave={(e) => {
        if (target && !e.currentTarget.contains(e.relatedTarget as Node | null)) drag.enter(null);
      }}
      onDrop={(e) => {
        if (!target) return;
        e.preventDefault();
        drag.drop(slot);
      }}
    >
      <span className="pad-date">
        <b>{weekday(slot.at)}</b> {monthDay(slot.at)}
      </span>
      <div
        className={cls}
        role="button"
        draggable={movable}
        onDragStart={(e) => {
          if (!pin) return;
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData("text/plain", pin.id);
          drag.start(pin.id);
        }}
        onDragEnd={drag.end}
        onClick={onSelect}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onSelect();
          }
        }}
        tabIndex={0}
        aria-label={pin ? `${day}: ${pin.listing_name}` : `${day}: no pin`}
        aria-current={selected || undefined}
      >
        <span className="pad-grip" aria-hidden="true">
          {movable && <DotsSixVerticalIcon weight="bold" />}
        </span>
        <SlotCard pin={pin} onFill={onFill} />
      </div>
    </li>
  );
}

/** Fill an empty slot: a search over the listings Fill may use, the week's shortlist first
 * with its reason; picking one makes an app-made pin (interactions, *The week on a desktop*). */
export function FillPanel({
  slot,
  onDone,
  titled = true,
}: {
  slot: WeekSlot;
  onDone: () => void;
  /** False on a phone's Fill page, whose bar already names the day. */
  titled?: boolean;
}) {
  const { week, actions } = useWeek();
  const [q, setQ] = useState("");
  const read = useData(fillListingsQuery(week.id, q.trim()));
  const day = `${longWeekday(slot.at)}, ${monthDay(slot.at)}`;
  return (
    <aside className="card pp-panel" aria-label={`Fill ${day}`}>
      {titled && <h2 className="pp-panel__title">Fill {day}</h2>}
      <SearchBox
        type="search"
        value={q}
        placeholder="Search listings"
        aria-label="Search listings"
        onChange={(e) => setQ(e.target.value)}
      />
      {read.isPending && <LoadingLine>Finding listings…</LoadingLine>}
      <div className="grid gap-2">
        {read.data?.map((listing) => (
          <div key={listing.name} className="pa-pick grid-cols-[minmax(0,1fr)_auto]!">
            <span>
              <b className="block text-md">{listing.title}</b>
              <span className="hint m-0">
                {listing.shortlisted
                  ? "On the week's shortlist"
                  : (listing.section ?? listing.name)}
              </span>
            </span>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              aria-label={`Pin ${listing.title}`}
              onClick={() => {
                void actions.fill(slot.slot, listing.name);
                onDone();
              }}
            >
              Pin this
            </button>
          </div>
        ))}
      </div>
    </aside>
  );
}

function EmptyPanel({ slot, onFill }: { slot: WeekSlot; onFill: () => void }) {
  return (
    <aside className="card pp-panel" aria-label={`${longWeekday(slot.at)} pin`}>
      <h2 className="pp-panel__title">No pin on {longWeekday(slot.at)}</h2>
      <p className="hint m-0">Fill the day with any listing, or leave it empty.</p>
      <button type="button" className="btn btn-primary btn-sm justify-self-start" onClick={onFill}>
        Fill
      </button>
    </aside>
  );
}

type PanelTab = "pin" | "details";

/** What the Pin tab offers under the picture: the decision while the pin waits, or Post now
 * once approved. */
function PinPaneActions({ pin }: { pin: Pin }) {
  const { actions } = useWeek();
  if (pin.status === "approved") return <PostNow pin={pin} />;
  if (pin.status !== "pending") return null;
  return (
    <div className="pp-panel__decide">
      <button
        type="button"
        className="btn btn-secondary"
        onClick={() => void actions.edit(pin.id, { status: "skipped" })}
      >
        Skip
      </button>
      <button
        type="button"
        className="btn btn-primary"
        disabled={!canApprove(pin)}
        onClick={() => void actions.edit(pin.id, { status: "approved" })}
      >
        <CheckIcon weight="bold" aria-hidden="true" />
        Approve
      </button>
    </div>
  );
}

/** The selected pin in two tabs: Pin, the picture sized to the window with the decision, and
 * Details, the rest. The panel never scrolls by itself: the Details tab lets the page scroll. */
function PinPanel({ pin }: { pin: Pin }) {
  const { actions } = useWeek();
  const [tab, setTab] = useState<PanelTab>("pin");
  return (
    <aside
      className={tab === "pin" ? "card pp-panel" : "card pp-panel pp-panel--grow"}
      aria-label={pin.slot_at ? `${longWeekday(pin.slot_at)} pin` : "Pin"}
    >
      <div className="pp-panel__tabrow">
        <Tabs<PanelTab>
          label="Pin"
          className="pp-panel__tabs"
          value={tab}
          onChange={setTab}
          tabs={[
            { id: "pin", label: "Pin" },
            { id: "details", label: "Details" },
          ]}
        />
        <PinStatusTag pin={pin} dated />
        {!pin.locked && (
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => void actions.edit(pin.id, { status: "removed" })}
          >
            <TrashIcon aria-hidden="true" />
            Remove
          </button>
        )}
      </div>
      <PostingNote pin={pin} />
      {tab === "pin" ? (
        <div className="pp-pane">
          <PinImage pin={pin} className="pp-pane__pic" play />
          <PatternLabel pin={pin} />
          <PinPaneActions pin={pin} />
        </div>
      ) : (
        <PinDetails pin={pin} />
      )}
    </aside>
  );
}

/** The slot first shown: the first pin to review, else the first slot not folded away. */
function firstSlot(shown: readonly ShownWeek[]): WeekSlot | undefined {
  const slots = shown.flatMap(({ week }) => week.slots);
  const earlier = shown.flatMap(({ view }) => view.earlier);
  return (
    slots.find((s) => s.pin?.status === "pending") ??
    slots.find((s) => !earlier.includes(s)) ??
    slots[0]
  );
}

/** One week's list. Its drag is its own: a pin moves within its week. */
function DesktopWeek({
  shown,
  arrival,
  selected,
  onSelect,
  onFill,
}: {
  shown: ShownWeek;
  arrival: Arrival | null;
  selected: WeekSlot;
  onSelect: (slot: WeekSlot) => void;
  onFill: (slot: WeekSlot) => void;
}) {
  const drag = useDrag(shown.actions.move);
  return (
    <WeekSection shown={shown} arrival={arrival}>
      {(slots) => (
        <ul className="pad-list" aria-label={`${shown.view.name}'s pins`}>
          {slots.map((slot) => (
            <Slot
              key={slot.slot}
              slot={slot}
              drag={drag}
              selected={slot.at === selected.at}
              onSelect={() => onSelect(slot)}
              onFill={() => onFill(slot)}
            />
          ))}
        </ul>
      )}
    </WeekSection>
  );
}

/** For a link to a pin no week on show has. */
export function PinGone() {
  return (
    <Alert tone="info" className="mb-4">
      That pin isn&apos;t here any more: its week is over, or it was removed.
    </Alert>
  );
}

/** Reads the weeks again for a linked pin none of them has, since the link may be newer than
 * they are; true once they still don't have it. */
function useStillMissing(link: Arrival | null): boolean {
  const [looked, setLooked] = useState<Arrival | null>(null);
  useEffect(() => {
    if (link === null) return;
    let current = true;
    void queryClient.invalidateQueries({ queryKey: weeksQuery.queryKey }).then(() => {
      if (current) setLooked(link);
    });
    return () => {
      current = false;
    };
  }, [link]);
  return link !== null && looked === link;
}

/** The selected slot: the first to review, then whatever is clicked or a pin's link opens. Every
 * opening counts, the same pin's again too, so it goes by the address's history entry. */
function useSelection(shown: readonly ShownWeek[], linked: string | undefined) {
  const { key } = useLocation();
  // The selection follows its pin when the pin moves, and stays on its slot once it's gone. A
  // slot's time tells it from every other week's.
  const [sel, setSel] = useState(() => ({
    at: firstSlot(shown)?.at,
    pin: null as string | null,
  }));
  const [opened, setOpened] = useState<string | null>(null);
  const [link, setLink] = useState<Arrival | null>(null);
  const [arrival, setArrival] = useState<Arrival | null>(null);
  if (opened !== key) {
    setOpened(key);
    setLink(linked === undefined ? null : { pin: linked });
  }
  const slots = shown.flatMap(({ week }) => week.slots);
  const target = link && slots.find((s) => s.pin?.id === link.pin);
  if (target) {
    setSel({ at: target.at, pin: link.pin });
    setArrival(link);
    setLink(null);
  }
  const gone = useStillMissing(link);
  const selected =
    slots.find((s) => sel.pin !== null && s.pin?.id === sel.pin) ??
    slots.find((s) => s.at === sel.at) ??
    firstSlot(shown);
  const select = (slot: WeekSlot) => {
    setSel({ at: slot.at, pin: slot.pin?.id ?? null });
    setLink(null);
  };
  return { selected, select, arrival, gone };
}

/** The weeks' lists one under the other, and the selected slot of any of them in the panel. */
export function DesktopWeeks({
  shown,
  pin,
}: {
  shown: readonly ShownWeek[];
  /** The pin the address names, as a notification's does. */
  pin: string | undefined;
}) {
  const { selected, select, arrival, gone } = useSelection(shown, pin);
  const [filling, setFilling] = useState<string | null>(null);
  const lists = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (arrival)
      lists.current?.querySelector("[aria-current=true]")?.scrollIntoView({ block: "center" });
  }, [arrival]);
  const held = shown.find(({ week }) => week.slots.some((s) => s === selected));
  if (!selected || !held) return null;
  let panel;
  if (selected.pin) panel = <PinPanel key={selected.pin.id} pin={selected.pin} />;
  else if (filling === selected.at)
    panel = <FillPanel key={selected.at} slot={selected} onDone={() => setFilling(null)} />;
  else panel = <EmptyPanel slot={selected} onFill={() => setFilling(selected.at)} />;
  return (
    <>
      {gone && <PinGone />}
      <div className="pp-split">
        <div ref={lists} className="pp-weeks">
          {shown.map((one) => (
            <DesktopWeek
              key={one.week.id}
              shown={one}
              arrival={arrival}
              selected={selected}
              onSelect={select}
              onFill={(slot) => {
                select(slot);
                setFilling(slot.at);
              }}
            />
          ))}
        </div>
        <WeekContext.Provider value={held}>{panel}</WeekContext.Provider>
      </div>
    </>
  );
}
