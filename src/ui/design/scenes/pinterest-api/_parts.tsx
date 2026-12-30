// Shared pieces of the Pinterest API mockup. They copy the markup and class names of today's
// Pinterest page (src/pages/pinterest/) with fixture data, and draw the new parts: Post now, the
// sandbox test line, the connection banner and section, and Pin stats limited to 90 days.
import { CalendarBlankIcon } from "@phosphor-icons/react/dist/csr/CalendarBlank";
import { CaretDownIcon } from "@phosphor-icons/react/dist/csr/CaretDown";
import { CaretLeftIcon } from "@phosphor-icons/react/dist/csr/CaretLeft";
import { CheckIcon } from "@phosphor-icons/react/dist/csr/Check";
import { CopyIcon } from "@phosphor-icons/react/dist/csr/Copy";
import { DotsSixVerticalIcon } from "@phosphor-icons/react/dist/csr/DotsSixVertical";
import { DotsThreeIcon } from "@phosphor-icons/react/dist/csr/DotsThree";
import { FlaskIcon } from "@phosphor-icons/react/dist/csr/Flask";
import { PaperPlaneTiltIcon } from "@phosphor-icons/react/dist/csr/PaperPlaneTilt";
import { PushPinIcon } from "@phosphor-icons/react/dist/csr/PushPin";
import { SparkleIcon } from "@phosphor-icons/react/dist/csr/Sparkle";
import { StorefrontIcon } from "@phosphor-icons/react/dist/csr/Storefront";
import { TrashIcon } from "@phosphor-icons/react/dist/csr/Trash";
import { XIcon } from "@phosphor-icons/react/dist/csr/X";
import type { ReactNode } from "react";
import { Alert } from "../../../src/components/ui/Alert";
import { PageHead } from "../../../src/components/ui/PageHead";
import { Pill } from "../../../src/components/ui/Pill";
import { Tabs } from "../../../src/components/ui/Tabs";
import { ShellSidebar } from "../../../src/shell/ShellSidebar";
import "../../../src/pages/pinterest/pinterest.css";
import "../../../src/phone/index.css";
import "../../../src/tailwind.css";
import "./_api.css";
import { DAYS, type FixturePin, PINS, TOP, TOP_CLICKS } from "./_fixtures";

export type Tab = "week" | "year" | "stats" | "settings";
const TABS: [Tab, string][] = [
  ["week", "Pins"],
  ["year", "This Year"],
  ["stats", "Pin stats"],
  ["settings", "Settings"],
];
const NAV = [
  "Dashboard",
  "Listings",
  "Orders",
  "Pinterest",
  "Batches",
  "Listing templates",
  "Mockup templates",
  "Graphic components",
];

function PinterestTabs({ active }: { active: Tab }) {
  return (
    <Tabs<Tab>
      label="Pinterest"
      className="pp-tabs"
      value={active}
      onChange={() => undefined}
      tabs={TABS.map(([id, label]) => ({ id, label }))}
    />
  );
}

/** The app shell on a desktop with the Pinterest page's head and tabs. */
export function DesktopPage({
  tab,
  banner,
  children,
}: {
  tab: Tab;
  banner?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="shell">
      <ShellSidebar shopName="Naturally Inked Studio">
        <nav className="sidebar__nav">
          {NAV.map((name) => (
            <span key={name} className={name === "Pinterest" ? "nav-item nav-item--active" : "nav-item"}>
              {name}
            </span>
          ))}
        </nav>
      </ShellSidebar>
      <main className="shell__main">
        <div className="pp-page">
          <div className="pp-sticky-head">
            <PageHead title="Pinterest" />
            <PinterestTabs active={tab} />
          </div>
          {banner}
          {children}
        </div>
      </main>
    </div>
  );
}

/** The Pinterest page on a phone, under its tabs. */
export function PhonePage({ tab, banner, children }: { tab: Tab; banner?: ReactNode; children: ReactNode }) {
  return (
    <div className="shell">
      <main className="shell__main">
        <div className="pp-page">
          <div className="pp-sticky-head">
            <PageHead title="Pinterest" />
            <PinterestTabs active={tab} />
          </div>
          {banner}
          {children}
        </div>
      </main>
    </div>
  );
}

const TYPE_LABEL = { app: "App-made", scene: "AI scene", video: "App-made video" } as const;
const STATUS = {
  pending: ["To review", "warn"],
  approved: ["Approved", "ok"],
  scheduled: ["Scheduled", "neutral"],
  posted: ["Posted", "ok"],
} as const;

export function StatusTag({ pin, dated = false }: { pin: FixturePin; dated?: boolean }) {
  const [text, tone] = STATUS[pin.status];
  return (
    <Pill tone={tone} className="pp-status">
      {pin.status === "approved" && <CheckIcon weight="bold" aria-hidden="true" />}
      {dated ? `${text} · ${pin.day} ${pin.date}` : text}
    </Pill>
  );
}

function Chips({ pin }: { pin: FixturePin }) {
  return (
    <span className="pad-chips">
      {pin.status !== "pending" && <StatusTag pin={pin} />}
      <Pill tone="neutral">{pin.why}</Pill>
      <span className={`pp-type pp-type--${pin.type === "app" ? "app_made" : pin.type === "scene" ? "scenes" : "videos"}`}>
        {TYPE_LABEL[pin.type]}
      </span>
      {pin.newBoard && <Pill tone="accent">New board · {pin.board}</Pill>}
    </span>
  );
}

function Img({ pin, className = "" }: { pin: FixturePin; className?: string }) {
  const square = pin.type !== "scene";
  return (
    <span className={`pp-img ${square ? "pp-img--square" : ""} ${className}`.trim()}>
      <img className="pp-img__photo" src={pin.image} alt="" />
    </span>
  );
}

/** One week's list, as the desktop draws it. */
export function WeekList({ selected = 0 }: { selected?: number }) {
  return (
    <section className="pp-week" aria-label="Next week">
      <div className="pp-week__head">
        <h2 className="pp-week__name">Next week</h2>
        <span className="pp-week__meta">Dec 28 – Jan 3 · Every day, 8 pm ET · 3 of 7 approved</span>
      </div>
      <ul className="pad-list">
        {PINS.map((pin, i) => (
          <li key={pin.date} className="pad-slot">
            <span className="pad-date">
              <b>{pin.day}</b> {pin.date}
            </span>
            <div className={`pad-row is-${pin.status} is-movable ${i === selected ? "is-sel" : ""}`}>
              <span className="pad-grip" aria-hidden="true">
                <DotsSixVerticalIcon weight="bold" />
              </span>
              <Img pin={pin} />
              <span className="pad-main">
                <span className="pad-title">{pin.title}</span>
                <Chips pin={pin} />
              </span>
              <span className="pad-act">
                {pin.status === "pending" ? (
                  <>
                    <button type="button" className="btn btn-secondary btn-sm">Skip</button>
                    <button type="button" className="btn btn-primary btn-sm">Approve</button>
                  </>
                ) : (
                  <button type="button" className="btn-quiet">Undo</button>
                )}
              </span>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Post now and what goes under it during Trial (interactions, *Post now*). */
export function PostNow({
  state = "idle",
  full = false,
  standard = false,
}: {
  state?: "idle" | "made" | "posting";
  full?: boolean;
  standard?: boolean;
}) {
  return (
    <div className={full ? "pa-postnow pa-postnow--full" : "pa-postnow"}>
      <button type="button" className="btn btn-secondary" aria-busy={state === "posting" || undefined}>
        <PaperPlaneTiltIcon aria-hidden="true" />
        {state === "posting" ? "Posting…" : "Post now"}
      </button>
      {!standard && (
        <p className="hint m-0">
          Trial: makes a private test copy in Pinterest's sandbox. The real pin still posts Mon Dec 28, 8:00 pm
          ET.
        </p>
      )}
      {state === "made" && (
        <p className="pa-made m-0">
          <FlaskIcon aria-hidden="true" />
          Sandbox test made 8:14 pm
        </p>
      )}
    </div>
  );
}

/** The selected pin in the panel, Pin tab. */
export function Panel({ pin, children }: { pin: FixturePin; children?: ReactNode }) {
  return (
    <aside className="card pp-panel" aria-label="Pin">
      <div className="pp-panel__tabrow">
        <Tabs<"pin" | "details">
          label="Pin"
          className="pp-panel__tabs"
          value="pin"
          onChange={() => undefined}
          tabs={[
            { id: "pin", label: "Pin" },
            { id: "details", label: "Details" },
          ]}
        />
        <StatusTag pin={pin} dated />
        <button type="button" className="btn btn-secondary btn-sm">
          <TrashIcon aria-hidden="true" />
          Remove
        </button>
      </div>
      <div className="pp-pane">
        <Img pin={pin} className="pp-pane__pic" />
        <p className="pp-pattern">Plain mockup · App-made · {pin.why}</p>
        {children}
      </div>
    </aside>
  );
}

/** "Pinterest needs you" under the tabs (interactions, *Pinterest needs you*). */
export function ConnectionAlert() {
  return (
    <Alert tone="danger" className="mb-4">
      <span className="pa-alert">
        <span>
          <b>Pinterest needs you:</b> run <code className="pa-code">etsy-listings pinterest auth</code> on the PC.
          <button type="button" className="btn-icon pa-copy" aria-label="Copy the command">
            <CopyIcon aria-hidden="true" />
          </button>
        </span>
        <span className="pa-alert__more">Until then the app can't check uploads, read Monday's links or load stats.</span>
      </span>
    </Alert>
  );
}

export function RangeButton({ label = "Last 30 days · Dec 1 – Dec 30, 2026" }: { label?: string }) {
  return (
    <button type="button" className="btn btn-secondary" aria-haspopup="menu">
      {label}
      <CaretDownIcon aria-hidden="true" />
    </button>
  );
}

/** The range menu, open: the last 7, 30 or 90 days, or custom dates inside them. */
export function RangeMenu() {
  return (
    <div className="pt-range">
      <div className="relative">
        <RangeButton />
        <div className="menu pt-range__menu pa-menu" role="menu" aria-label="Time range">
          {[
            ["Last 7 days", "Dec 24 – Dec 30"],
            ["Last 30 days", "Dec 1 – Dec 30"],
            ["Last 90 days", "Oct 2 – Dec 30"],
            ["Custom dates…", "Within the last 90 days"],
          ].map(([name, dates]) => (
            <div key={name} role="menuitem" className={name === "Last 30 days" ? "menu__item is-on" : "menu__item"}>
              <span>{name}</span>
              <span className="pa-menu__dates">{dates}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function Tiles() {
  const tiles = [
    [21, "pins posted"],
    [14_382, "impressions"],
    [146, "outbound clicks"],
    [233, "saves"],
  ] as const;
  return (
    <>
      <ul className="ps-tiles pp-results__tiles" aria-label="Totals">
        {tiles.map(([n, what]) => (
          <li key={what} className="card ps-tile">
            <b>{n.toLocaleString("en-US")}</b>
            {what}
          </li>
        ))}
      </ul>
      <p className="hint mt-2 mb-0">Includes 3 days Pinterest is still counting.</p>
    </>
  );
}

/** Outbound clicks by type, a bar a day, the pending days pale and hatched. */
export function DailyChart({ every = 1, inset = true }: { every?: number; inset?: boolean }) {
  const totals = DAYS.map((d) => d.app + d.scene + d.video);
  const max = Math.max(...totals) * 1.6;
  return (
    <section className="pp-section">
      <h2 className="mt-0 mb-2 text-lg">Outbound clicks by type</h2>
      <figure className="pp-chart pp-chart--dense pt-chart" aria-label="Outbound clicks by type, one bar a day">
        <div className="pp-chart__legend">
          <span><i className="pp-chart__key pp-chart__key--app" />App-made</span>
          <span><i className="pp-chart__key pp-chart__key--scene" />AI scene</span>
          <span><i className="pp-chart__key pp-chart__key--video" />Video</span>
          <span><i className="pp-chart__key pa-key--pending" />Pending</span>
        </div>
        <div className="pt-chart__area">
          {inset && (
            <aside className="card pt-inset" aria-label="Clicks per pin">
              <p className="pt-inset__head">Clicks per pin · Dec 1 – Dec 30</p>
              <ul>
                {TOP.map((pin, i) => (
                  <li key={pin.date}>
                    <img className={pin.type === "scene" ? undefined : "pt-inset__square"} src={pin.image} alt="" />
                    <span className="pt-inset__title">{pin.title}</span>
                    <b>{TOP_CLICKS[i]}</b>
                  </li>
                ))}
              </ul>
            </aside>
          )}
          <div className="pp-chart__bars">
            {DAYS.map((d, i) => (
              <div
                key={d.label}
                className={d.pending ? "pp-chart__col pa-col--pending" : "pp-chart__col"}
                title={`${d.label}: ${totals[i]} clicks${d.pending ? " · Pending" : ""}`}
              >
                <div className="pp-chart__stack" style={{ height: `${((totals[i] ?? 0) / max) * 100}%` }}>
                  <span className="pp-chart__seg pp-chart__seg--video" style={{ flexGrow: d.video }} />
                  <span className="pp-chart__seg pp-chart__seg--scene" style={{ flexGrow: d.scene }} />
                  <span className="pp-chart__seg pp-chart__seg--app" style={{ flexGrow: d.app }} />
                </div>
                <span className="pp-chart__x">{i % every === 0 ? d.label : ""}</span>
              </div>
            ))}
          </div>
        </div>
      </figure>
    </section>
  );
}

/** Settings' new first section, read only (interactions, *Settings: Pinterest connection*). */
export function ConnectionSection() {
  return (
    <section className="card pa-conn" aria-labelledby="pa-conn">
      <h2 id="pa-conn" className="mt-0 mb-3 text-lg">Pinterest connection</h2>
      <dl className="pp-facts">
        <div>
          <dt>Account</dt>
          <dd>
            <Pill tone="ok">
              <CheckIcon weight="bold" aria-hidden="true" />
              Connected
            </Pill>
          </dd>
        </div>
        <div>
          <dt>Access</dt>
          <dd>Trial: pins post by bulk CSV; sandbox tests until Jan 13</dd>
        </div>
        <div>
          <dt>Stats</dt>
          <dd>Read today at 6:02 am · 87 pins</dd>
        </div>
      </dl>
      <p className="hint mb-0 mt-3">
        Disconnect with <code className="pa-code">etsy-listings pinterest disconnect</code>. It deletes the sign-in and the
        stats.
      </p>
    </section>
  );
}

/** A collapsed stand-in for today's Settings sections under the new one. */
export function TodaySettings() {
  return (
    <>
      {["Schedule", "Adjusted from clicks", "AI scenes"].map((name) => (
        <section key={name} className="card pa-conn pa-conn--muted">
          <h2 className="mt-0 mb-0 text-lg">{name}</h2>
          <p className="hint mb-0 mt-1">Unchanged.</p>
        </section>
      ))}
    </>
  );
}

/** A pin's page on a phone, with Post now under the status chip. */
export function PhonePinPage({ pin }: { pin: FixturePin }) {
  return (
    <div className="phone-screen pa-phone-screen">
      <div className="phone-screen__bar">
        <button type="button" className="phone-screen__back pa-back">
          <CaretLeftIcon aria-hidden="true" />
          The week
        </button>
        <h2 className="phone-screen__title">
          {pin.day} {pin.date} · 1 of 7
        </h2>
        <button type="button" className="btn-icon" aria-label="More">
          <DotsThreeIcon weight="bold" aria-hidden="true" />
        </button>
      </div>
      <div className="phone-screen__body">
        <div className="pd-page">
          <div className="pd-scroll">
            <div className="pd-pic">
              <Img pin={pin} />
            </div>
            <div className="pd-body">
              <p className="pp-pattern">Plain mockup · App-made · {pin.why}</p>
              <span>
                <StatusTag pin={pin} dated />
              </span>
              <PostNow full state="made" />
              <dl className="pp-facts">
                <div>
                  <dt>
                    <StorefrontIcon aria-hidden="true" />
                    Links to
                  </dt>
                  <dd>After the Rain Botanical Shirt</dd>
                </div>
                <div>
                  <dt>
                    <PushPinIcon aria-hidden="true" />
                    Board
                  </dt>
                  <dd>{pin.board}</dd>
                </div>
                <div>
                  <dt>
                    <CalendarBlankIcon aria-hidden="true" />
                    Posts
                  </dt>
                  <dd>Mon Dec 28, 8:00 pm ET</dd>
                </div>
                <div>
                  <dt>
                    <FlaskIcon aria-hidden="true" />
                    Sandbox test
                  </dt>
                  <dd>Made Dec 30, 8:14 pm</dd>
                </div>
                <div>
                  <dt>
                    <SparkleIcon aria-hidden="true" />
                    AI label
                  </dt>
                  <dd>AI-modified</dd>
                </div>
              </dl>
            </div>
          </div>
          <div className="pd-bar">
            <button type="button" className="btn btn-secondary min-h-[52px]">
              <XIcon weight="bold" aria-hidden="true" />
              Skip
            </button>
            <button type="button" className="btn btn-secondary min-h-[52px] text-accent-2-700" aria-pressed>
              <CheckIcon weight="bold" aria-hidden="true" />
              Approved
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
