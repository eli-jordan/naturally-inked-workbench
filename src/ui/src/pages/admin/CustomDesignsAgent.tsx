import { FolderSimpleIcon } from "@phosphor-icons/react/dist/csr/FolderSimple";
import type { EditedDocument } from "../../hooks/useDocument";
import type { ProviderBalances, T3ProjectStatus } from "../../types";
import { timeAgo } from "../../components/ui/timeAgo";
import {
  Card,
  Columns,
  ReserveMeter,
  Row,
  STATUS,
  STRONG,
  ToneIcon,
  TypedRow,
  UnitInput,
} from "./customDesignsParts";
import { type Reading, useTyped } from "./useTyped";

const BALANCE = "grid gap-2 rounded-sm bg-bg p-3";
const NUMBER = "text-md tabular-nums";
import {
  COUNT,
  kittlPerDay,
  kittlUnderReserve,
  PROVIDER_ORDERS,
  providerChoiceOf,
  type ProviderOrder,
  PROVIDERS,
  RESERVE,
  SPEND,
  WHOLE,
} from "./customDesignsPolicy";
import { Spinner } from "../../components/ui/Spinner";
import { ErrorText } from "../../components/ui/ErrorText";
import { Segmented } from "../../components/ui/Segmented";

// Custom designs → Design agent: the T3 project design runs start in, the image providers
// with the balances the last run saw, and each run's limits.

export type T3State =
  | { kind: "checking" }
  | { kind: "shown"; status: T3ProjectStatus; busy: boolean }
  | { kind: "failed"; message: string };

export function AgentTab({
  doc,
  t3,
  onSetUp,
  balances,
  now,
}: {
  doc: EditedDocument;
  t3: T3State;
  onSetUp: () => void;
  balances: ProviderBalances | null;
  now: number;
}) {
  return (
    <Columns>
      <div>
        <Card title="T3 project" aside="Where design runs start">
          <T3Card state={t3} onSetUp={onSetUp} />
        </Card>
        <Card title="Each design run">
          <div>
            {LIMITS.map((limit) => (
              <LimitRow key={limit.path} doc={doc} limit={limit} />
            ))}
          </div>
        </Card>
      </div>
      <Providers doc={doc} balances={balances} now={now} />
    </Columns>
  );
}

/** The workspace's T3 project: ready, or what it lacks with Set up for what the app can do. */
function T3Card({ state, onSetUp }: { state: T3State; onSetUp: () => void }) {
  if (state.kind === "checking") return <p className="hint">Checking…</p>;
  if (state.kind === "failed") return <ErrorText>{state.message}</ErrorText>;
  const { status, busy } = state;
  const fixable = status.gaps.some((gap) => gap.fixable);
  return (
    <div className="my-2 grid grid-cols-[minmax(0,1fr)] gap-2">
      <div className="flex items-center gap-3 rounded-sm border border-divider bg-bg px-3 py-2">
        <FolderSimpleIcon size={20} />
        <div className="min-w-0 flex-1">
          <span className={`block truncate ${STRONG}`}>{status.project ?? status.title}</span>
          <span className="block truncate text-sm text-ink-soft">{status.root}</span>
        </div>
        <span className={STATUS} role="status">
          {busy ? (
            <>
              <Spinner size={16} /> Setting up…
            </>
          ) : (
            <>
              <ToneIcon tone={status.ready ? "ok" : "warn"} />
              {status.ready ? "Ready" : "Needs setup"}
            </>
          )}
        </span>
      </div>
      {status.ready ? (
        <span className="hint">
          Design runs find the skill, the repo, naturally-inked-workbench, t3 and this app.
        </span>
      ) : (
        <div className="flex items-end justify-between gap-4 phone:flex-col phone:items-stretch">
          <ul className="m-0 grid list-none gap-[4px] p-0 text-md" aria-label="Still needed">
            {status.gaps.map((gap) => (
              <li className="flex items-center gap-[8px]" key={`${gap.key}:${gap.message}`}>
                <ToneIcon tone={gap.fixable ? "warn" : "bad"} size={14} />
                {gap.message}
              </li>
            ))}
          </ul>
          {fixable && (
            <button
              type="button"
              className="btn btn-primary flex-none whitespace-nowrap"
              disabled={busy}
              onClick={onSetUp}
            >
              Set up
            </button>
          )}
        </div>
      )}
    </div>
  );
}

interface Limit {
  path: string;
  name: string;
  hint?: string;
  label: string;
  /** Its unit, one and many. */
  units?: [string, string];
  prefix?: string;
  width: number;
  reading: Reading;
}

const LIMITS: Limit[] = [
  {
    path: "custom_designs.design_runs.max_concurrent",
    name: "Runs at once",
    hint: "Raise it once parallel T3 runs are proven.",
    label: "Runs at once",
    units: ["run", "runs"],
    width: 2,
    reading: COUNT,
  },
  {
    path: "custom_designs.design_runs.timeout_minutes",
    name: "Time limit",
    label: "Time limit, minutes",
    units: ["minute", "minutes"],
    width: 3,
    reading: COUNT,
  },
  {
    path: "custom_designs.budget.max_generations",
    name: "Images per run",
    hint: "The editor can change it for one run.",
    label: "Images per run",
    units: ["image", "images"],
    width: 2,
    reading: COUNT,
  },
  {
    path: "custom_designs.budget.max_spend",
    name: "Spend per run",
    hint: "US dollars, as Kie and Kittl bill.",
    label: "Spend per run, US dollars",
    prefix: "$",
    width: 4,
    reading: SPEND,
  },
];

function LimitRow({ doc, limit }: { doc: EditedDocument; limit: Limit }) {
  const { path, units, reading, ...row } = limit;
  const field = useTyped(doc, path, reading);
  return (
    <TypedRow
      {...row}
      field={field}
      {...(units && { unit: units[field.value === 1 ? 0 : 1] })}
      error={field.valid ? null : reading.problem}
      onLeave={() => field.valid && doc.commit(path)}
    />
  );
}

const renewal = (iso: string) =>
  new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short" });

function Providers({
  doc,
  balances,
  now,
}: {
  doc: EditedDocument;
  balances: ProviderBalances | null;
  now: number;
}) {
  const choice = providerChoiceOf(doc);
  const { order, reserve } = choice;
  const kept = useTyped(doc, RESERVE, WHOLE);
  const kittlFirst = order === "kittl,kie";
  const perDay = kittlPerDay(balances, now);
  const low = kittlUnderReserve(choice, balances, now);
  const seen = balances?.seen_at
    ? `seen in the last run, ${timeAgo(Date.parse(balances.seen_at), now)}`
    : null;
  const kittl = balances?.kittl;
  return (
    <Card title="Image providers">
      <div>
        <Row name="Order" hint="The next is tried when one runs out of credits." stack>
          <Segmented
            label="Provider order"
            className="phone:grid phone:w-full phone:grid-cols-2"
            value={order}
            options={PROVIDER_ORDERS}
            onChange={(next) => doc.set({ [PROVIDERS]: next.split(",") })}
          />
        </Row>
      </div>
      <div className="mt-2 grid gap-2">
        {order !== "kie" && (
          <div className={BALANCE} role="group" aria-label="Kittl">
            <div className="flex items-center justify-between">
              <span className={STRONG}>Kittl</span>
              <span className={STATUS}>
                <ToneIcon tone={low ? "warn" : "ok"} size={14} />
                {low ? "Kie goes first today" : kittlRank(order)}
              </span>
            </div>
            <span className={NUMBER}>
              {kittl ? (
                <>
                  <strong>{kittl.remaining.toLocaleString("en-US")}</strong> credits left
                  {kittl.expires && `, renews ${renewal(kittl.expires)}`}
                  {perDay !== null && ` · ${Math.floor(perDay)} a day`}
                </>
              ) : (
                "Credits not seen yet: the next design run reads them from Kittl."
              )}
            </span>
            {kittl && seen && <span className="hint">{`Kittl ${seen}.`}</span>}
            {kittlFirst && (
              <>
                {perDay !== null && <ReserveMeter perDay={perDay} reserve={reserve} />}
                <span className="inline-flex flex-wrap items-center gap-2 text-md">
                  Keep
                  <UnitInput
                    label="Kittl credits kept a day"
                    text={kept.text}
                    onText={kept.onText}
                    onBlur={() => kept.valid && doc.commit(RESERVE)}
                    unit="a day"
                    invalid={!kept.valid}
                  />
                  for using Kittl yourself. 0 turns it off.
                </span>
                {!kept.valid && <ErrorText inline>{WHOLE.problem}</ErrorText>}
              </>
            )}
          </div>
        )}
        {order !== "kittl" && (
          <div className={BALANCE} role="group" aria-label="Kie">
            <div className="flex items-center justify-between">
              <span className={STRONG}>Kie</span>
              <span className={STATUS}>
                <ToneIcon tone={kieConnected(balances) ? "ok" : "bad"} size={14} />
                {kieConnected(balances) ? "Connected" : "No key"}
              </span>
            </div>
            <span className={NUMBER}>{kieLine(balances)}</span>
            {balances?.kie_credits != null && seen && (
              <span className="hint">{`Kie ${seen}.`}</span>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}

function kittlRank(order: ProviderOrder): string {
  return order === "kie,kittl" ? "Second" : "Goes first";
}

/** A key the app sees, or credits a run read with one. Unknown until the balances load. */
function kieConnected(balances: ProviderBalances | null): boolean {
  return balances === null || balances.kie_key_set || balances.kie_credits != null;
}

function kieLine(balances: ProviderBalances | null) {
  if (balances?.kie_credits != null)
    return (
      <>
        <strong>{balances.kie_credits.toLocaleString("en-US")}</strong> credits left
      </>
    );
  if (!kieConnected(balances)) return "Put KIE_API_KEY in the workspace .env.";
  return "Key in the workspace .env · credits not seen yet.";
}
