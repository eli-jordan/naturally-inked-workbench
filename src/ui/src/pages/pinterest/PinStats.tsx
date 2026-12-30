// Pin stats (interactions, *Pin stats*): a range of days inside the last 90, which is all
// Pinterest keeps (D2, ADR-0082), the four tiles, outbound clicks by type a bar a day or a week,
// and the top pins as an inset.
import { CaretDownIcon } from "@phosphor-icons/react/dist/csr/CaretDown";
import { queryOptions } from "@tanstack/react-query";
import { useState } from "react";
import { client, dataOf } from "../../api/client";
import type { components } from "../../api/schema";
import { EmptyState, LoadingLine } from "../../components/ui/EmptyState";
import { ErrorText } from "../../components/ui/ErrorText";
import { Menu, MenuItem } from "../../components/ui/Menu";
import { useMenu } from "../../hooks/useMenuDismiss";
import { useIsPhone } from "../../phone/usePhone";
import { loadFailure, useData } from "../../shell/query";
import { settingsQuery } from "./pinSettings";
import { squarePin } from "./week";
import { type PinType, TYPE_OF } from "./weekPage";

type Stats = components["schemas"]["PinStatsView"];
type TilesView = components["schemas"]["StatsTiles"];
type ClicksBar = components["schemas"]["ClicksBar"];
type TopPin = components["schemas"]["TopPin"];
/** Days as `2026-12-30`, which also compare in order as text. */
type Dates = { start: string; end: string };

const TYPES = [
  { key: "app_made", label: "App-made", css: "app", seg: "pp-chart__seg--app" },
  { key: "scenes", label: "AI scene", css: "scene", seg: "pp-chart__seg--scene" },
  { key: "videos", label: "Video", css: "video", seg: "pp-chart__seg--video" },
] as const;

/** A pin type's swatch in the chart's colours, named where no words beside it do. */
function TypeKey({ type, named = false }: { type: PinType; named?: boolean }) {
  const label = TYPES.find((t) => t.css === type)?.label;
  return (
    <i
      className={`pp-chart__key pp-chart__key--${type}`}
      {...(named && { role: "img", "aria-label": label, title: label })}
    />
  );
}

const PENDING =
  "border border-[color:var(--color-divider)] [background:repeating-linear-gradient(135deg,var(--color-divider)_0_3px,transparent_3px_6px)]";

type RangeId = "7" | "30" | "90" | "custom";
const RANGES: readonly { id: RangeId; label: string }[] = [
  { id: "7", label: "Last 7 days" },
  { id: "30", label: "Last 30 days" },
  { id: "90", label: "Last 90 days" },
  { id: "custom", label: "Custom dates…" },
];

const LOADING_POLL_MS = 3000;
/** After a failed read, which the app tries again by itself. */
const FAILED_POLL_MS = 60_000;

const DAY_MS = 86_400_000;
const addDays = (day: string, n: number) =>
  new Date(Date.parse(`${day}T00:00:00Z`) + n * DAY_MS).toISOString().slice(0, 10);

/** Today in the Pinterest account's zone: its days are the ones Pinterest counts. */
const todayIn = (timeZone: string) =>
  // Sweden writes a date as 2026-12-30.
  new Intl.DateTimeFormat("sv-SE", { timeZone }).format(new Date());

const shortDay = (day: string) =>
  new Date(`${day}T00:00:00Z`).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
const span = ({ start, end }: Dates) => `${shortDay(start)} – ${shortDay(end)}`;

function spanWithYear(dates: Dates): string {
  const [from, to] = [dates.start.slice(0, 4), dates.end.slice(0, 4)];
  if (from === to) return `${span(dates)}, ${to}`;
  return `${shortDay(dates.start)}, ${from} – ${shortDay(dates.end)}, ${to}`;
}

const lastDays = (days: number, today: string): Dates => ({
  start: addDays(today, 1 - days),
  end: today,
});

/** The custom dates in order and inside the 90 days: a date can be typed past the picker's own
 * limits. */
function inside(custom: Dates, limits: Dates): Dates {
  const clamp = (day: string) => {
    if (day < limits.start) return limits.start;
    return day > limits.end ? limits.end : day;
  };
  const [one, other] = [clamp(custom.start), clamp(custom.end)];
  return one <= other ? { start: one, end: other } : { start: other, end: one };
}

const statsQuery = ({ start, end }: Dates) =>
  queryOptions({
    queryKey: ["pinterest", "stats", start, end],
    queryFn: () =>
      dataOf(client.GET("/api/pinterest/stats", { params: { query: { from: start, to: end } } })),
    refetchInterval: ({ state: { data } }) => {
      if (data?.loading) return LOADING_POLL_MS;
      return data?.error && !data.tiles ? FAILED_POLL_MS : false;
    },
    meta: { refresh: "page" },
  });

function RangePicker({
  range,
  custom,
  shown,
  today,
  onRange,
  onCustom,
}: {
  range: RangeId;
  custom: Dates;
  shown: Dates;
  today: string;
  onRange: (r: RangeId) => void;
  onCustom: (c: Dates) => void;
}) {
  const { open, setOpen, close, root } = useMenu();
  const limits = lastDays(90, today);
  const label = spanWithYear(shown);
  const name = RANGES.find((r) => r.id === range)?.label;
  return (
    <div className="pt-range">
      <div ref={root} className="relative">
        <button
          type="button"
          className="btn btn-secondary"
          aria-label={`Time range: ${label}`}
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          {range === "custom" ? label : `${name} · ${label}`}
          <CaretDownIcon aria-hidden="true" />
        </button>
        {open && (
          <Menu className="pt-range__menu" label="Time range" origin="top left">
            {RANGES.map((r) => (
              <MenuItem
                key={r.id}
                onClick={() => {
                  onRange(r.id);
                  close();
                }}
              >
                <span className="flex-1">{r.label}</span>
                <span className="text-sm text-ink-soft font-normal">
                  {r.id === "custom"
                    ? "Within the last 90 days"
                    : span(lastDays(Number(r.id), today))}
                </span>
              </MenuItem>
            ))}
          </Menu>
        )}
      </div>
      {range === "custom" && (
        <div className="pt-range__dates">
          {(["start", "end"] as const).map((edge) => (
            <label key={edge} className="ps-field">
              {edge === "start" ? "From" : "To"}
              <input
                className="input"
                type="date"
                min={limits.start}
                max={limits.end}
                value={custom[edge]}
                onChange={(e) => e.target.value && onCustom({ ...custom, [edge]: e.target.value })}
              />
            </label>
          ))}
        </div>
      )}
    </div>
  );
}

/** The card over the chart's empty upper left: the top pins and their clicks. */
function TopInset({ top, label }: { top: readonly TopPin[]; label: string }) {
  if (top.length === 0) return null;
  return (
    <aside className="card pt-inset" aria-label="Clicks per pin">
      <p className="pt-inset__head">Clicks per pin · {label}</p>
      <ul>
        {top.map((pin) => (
          <li key={pin.id}>
            <TypeKey type={TYPE_OF[pin.pattern]} named />
            {pin.image_url && (
              <img
                className={squarePin(pin.pattern) ? "pt-inset__square" : undefined}
                src={pin.image_url}
                alt={pin.title}
              />
            )}
            <span className="pt-inset__title">{pin.title}</span>
            <b>{pin.clicks}</b>
          </li>
        ))}
      </ul>
    </aside>
  );
}

/** How many labels fit under the bars: about one per 45px on a phone, as many as a 90-day range's
 * weeks on a desktop. */
const MOST_LABELS = { phone: 4, desktop: 14 };

type BarProps = { bar: ClicksBar; weekly: boolean; max: number; label: boolean };

function Bar({ bar, weekly, max, label }: BarProps) {
  const total = TYPES.reduce((n, t) => n + bar[t.key], 0);
  const when = weekly ? `Week of ${shortDay(bar.start)}` : shortDay(bar.start);
  return (
    <div
      className="pp-chart__col"
      title={`${when}: ${total} clicks${bar.pending ? " · Pending" : ""}`}
    >
      <div className="pp-chart__stack" style={{ height: `${(total / max) * 100}%` }}>
        {[...TYPES]
          .reverse()
          .filter((t) => bar[t.key] > 0)
          .map((t) => (
            <span
              key={t.key}
              className={`pp-chart__seg ${bar.pending ? PENDING : t.seg}`}
              style={{ flexGrow: bar[t.key] }}
            />
          ))}
      </div>
      {label && <span className="pp-chart__x">{shortDay(bar.start)}</span>}
    </div>
  );
}

function ClicksChart({ stats, label }: { stats: Stats; label: string }) {
  const bars = stats.series;
  const weekly = stats.granularity === "week";
  const totals = bars.map((bar) => TYPES.reduce((n, t) => n + bar[t.key], 0));
  // Headroom over the tallest bar leaves the upper left empty for the inset card.
  const max = Math.max(...totals, 1) * 1.6;
  const every = Math.ceil(bars.length / MOST_LABELS[useIsPhone() ? "phone" : "desktop"]);
  return (
    <figure
      className={bars.length > 8 ? "pp-chart pp-chart--dense pt-chart" : "pp-chart pt-chart"}
      aria-label={`Outbound clicks by type, one bar a ${stats.granularity}`}
    >
      <div className="pp-chart__legend">
        {TYPES.map((t) => (
          <span key={t.key}>
            <TypeKey type={t.css} />
            {t.label}
          </span>
        ))}
        {stats.pending_days.length > 0 && (
          <span>
            <i className={`pp-chart__key ${PENDING}`} />
            Pending
          </span>
        )}
      </div>
      <div className="pt-chart__area">
        <TopInset top={stats.top} label={label} />
        <div className="pp-chart__bars">
          {bars.map((bar, i) => (
            <Bar key={bar.start} bar={bar} weekly={weekly} max={max} label={i % every === 0} />
          ))}
        </div>
      </div>
    </figure>
  );
}

function Tiles({ totals, pending }: { totals: TilesView; pending: number }) {
  const tiles = [
    [totals.pins, "pins posted"],
    [totals.impressions, "impressions"],
    [totals.outbound_clicks, "outbound clicks"],
    [totals.saves, "saves"],
  ] as const;
  return (
    <div className="mb-6">
      <ul className="ps-tiles pp-results__tiles mb-2" aria-label="Totals">
        {tiles.map(([n, what]) => (
          <li key={what} className="card ps-tile">
            <b>{n.toLocaleString("en-US")}</b>
            {what}
          </li>
        ))}
      </ul>
      {pending > 0 && (
        <p className="hint m-0">
          Includes {pending === 1 ? "1 day" : `${pending} days`} Pinterest is still counting.
        </p>
      )}
    </div>
  );
}

const LOADING = <LoadingLine>Loading Pinterest stats…</LoadingLine>;

function StatsShown({ stats, label }: { stats: Stats; label: string }) {
  if (stats.tiles) {
    if (!stats.posted) return <EmptyState>No pins posted in the last 90 days.</EmptyState>;
    return (
      <>
        <Tiles totals={stats.tiles} pending={stats.pending_days.length} />
        <section className="pp-section">
          <h2 className="mt-0 mb-2 text-lg">Outbound clicks by type</h2>
          <ClicksChart stats={stats} label={label} />
        </section>
      </>
    );
  }
  if (!stats.connected) return <EmptyState>Stats load once Pinterest is connected.</EmptyState>;
  if (stats.loading || !stats.error) return LOADING;
  const reason = stats.error.replace(/\.$/, "");
  return (
    <ErrorText>
      {`Couldn't load Pinterest stats: ${reason}. The app tries again in 30 minutes.`}
    </ErrorText>
  );
}

function StatsUpTo({ today }: { today: string }) {
  const [range, setRange] = useState<RangeId>("30");
  const [custom, setCustom] = useState(() => lastDays(30, today));
  const shown =
    range === "custom" ? inside(custom, lastDays(90, today)) : lastDays(Number(range), today);
  const read = useData(statsQuery(shown));
  const failed = loadFailure(read);
  return (
    <>
      <RangePicker
        range={range}
        custom={custom}
        shown={shown}
        today={today}
        onRange={setRange}
        onCustom={setCustom}
      />
      {failed && <ErrorText>{failed}</ErrorText>}
      {!failed && (read.data ? <StatsShown stats={read.data} label={span(shown)} /> : LOADING)}
    </>
  );
}

export function PinStatsTab() {
  const settings = useData(settingsQuery);
  if (settings.data) return <StatsUpTo today={todayIn(settings.data.posting.account_time_zone)} />;
  const failed = loadFailure(settings);
  return failed ? <ErrorText>{failed}</ErrorText> : LOADING;
}
