import { ArrowSquareOutIcon } from "@phosphor-icons/react/dist/csr/ArrowSquareOut";
import { SparkleIcon } from "@phosphor-icons/react/dist/csr/Sparkle";
import { WarningIcon } from "@phosphor-icons/react/dist/csr/Warning";
import { useState } from "react";
import type { ReturnPolicyTerms, ShopField } from "../../api/shop";
import type { EditedDocument } from "../../hooks/useDocument";
import { Info, type InfoState } from "./Info";
import {
  CREATE_LINKS,
  type Creatable,
  describeTerms,
  IS_SUPPLY,
  isPrintOnDemand,
  labelOf,
  type Option,
  policyKey,
  policyTerms,
  PRINT_ON_DEMAND,
  RENEWAL,
  WHEN_MADE,
  WHO_MADE,
} from "./shopFields";
import type { useShopLookups } from "./useShopLookups";
import { DISCOVERY, Panel, SELECT } from "./Panel";
import { Alert } from "../../components/ui/Alert";
import { ErrorText } from "../../components/ui/ErrorText";

type Lookups = ReturnType<typeof useShopLookups>;

/** A select over one shop.yaml value. `text` and `read`: the value as an option's and back;
 * `word`: the value as the seller reads it when no option has it. */
interface FieldSpec {
  field: ShopField;
  label: string;
  options?: Option[];
  text?: (value: unknown) => string;
  read?: (text: string) => unknown;
  word?: (value: unknown) => string;
}
/** Its options are a list Etsy or Printify returns. */
interface ListSpec extends FieldSpec {
  field: Creatable;
  empty: string;
  source: "etsy" | "printify";
}

const MADE: FieldSpec[] = [
  { field: "who_made", label: "Who made it", options: WHO_MADE },
  { field: "when_made", label: "When it was made", options: WHEN_MADE },
  {
    field: "is_supply",
    label: "What it is",
    options: IS_SUPPLY,
    read: (text) => text === "true",
  },
];
const RENEWS: FieldSpec = { field: "renewal", label: "Renewal", options: RENEWAL };

const LISTS: ListSpec[] = [
  { field: "production_partner", label: "Production partner", empty: "Not set", source: "etsy" },
  {
    field: "preferred_print_provider",
    label: "Preferred print provider",
    empty: "No preference",
    source: "printify",
  },
  { field: "shipping_profile", label: "Shipping profile", empty: "Not set", source: "etsy" },
  {
    field: "return_policy",
    label: "Return policy",
    empty: "Not set",
    source: "etsy",
    text: (value) => policyKey(value as ReturnPolicyTerms | null),
    read: policyTerms,
    word: (value) => describeTerms(value as ReturnPolicyTerms),
  },
];

const LABEL_NAME = "inline-flex items-center gap-[2px] text-md font-semibold";
const TIER =
  "flex cursor-pointer items-center gap-[8px] rounded-sm border px-[14px] py-[8px] font-[inherit] text-md leading-[inherit] font-semibold";

export function ListingDefaults({
  doc,
  lookups,
  info,
}: {
  doc: EditedDocument;
  lookups: Lookups;
  info: InfoState;
}) {
  const [customChosen, setCustomChosen] = useState(false);
  const custom = customChosen || !isPrintOnDemand(madeOf(doc));
  const choose = (toCustom: boolean) => {
    setCustomChosen(toCustom);
    if (!toCustom) doc.set(PRINT_ON_DEMAND);
  };
  return (
    <Panel
      id="sp-defaults"
      title="Listing defaults"
      lede="What every listing is set up with on Etsy, unless its own file says otherwise."
    >
      <span className={LABEL_NAME}>
        How your items are made <Info field="tier" info={info} />
      </span>
      <div className="mt-2 mb-3 flex gap-2" role="radiogroup" aria-label="How your items are made">
        {[false, true].map((it) => (
          <button
            key={String(it)}
            type="button"
            role="radio"
            aria-checked={custom === it}
            disabled={doc.locked}
            className={`${TIER} ${custom === it ? "border-accent-500 text-accent-800 [background:var(--color-accent-100)]" : "border-divider text-inherit [background:var(--color-bg)]"}`}
            onClick={() => custom !== it && choose(it)}
          >
            <span
              className={`inline-grid h-[14px] w-[14px] flex-none place-items-center rounded-[50%] [border:1.5px_solid_currentColor] ${custom === it ? "after:h-[6px] after:w-[6px] after:rounded-[50%] after:bg-current" : ""}`}
            />
            {it ? "Custom" : "Print on demand"}
            {!it && (
              <span className="rounded-pill bg-accent-2-700 px-[6px] py-[1px] text-2xs font-bold tracking-[0.04em] text-bg uppercase">
                Recommended
              </span>
            )}
          </button>
        ))}
      </div>

      {custom ? (
        <div className="grid grid-cols-3 gap-x-6 gap-y-3 rounded-sm border border-divider bg-bg px-4 pt-3 pb-4 phone:grid-cols-[minmax(0,1fr)]">
          {MADE.map((spec) => (
            <SelectField
              key={spec.field}
              spec={spec}
              doc={doc}
              info={info}
              onLeave={() => setCustomChosen(true)}
            />
          ))}
        </div>
      ) : (
        <dl
          className="m-0 rounded-sm border border-divider bg-bg"
          aria-label="What Print on demand sets"
        >
          {MADE.map(({ field, label, options = [] }) => (
            <div
              key={field}
              className="grid grid-cols-[220px_minmax(0,1fr)] items-center px-4 py-[6px] not-first:border-t not-first:border-t-divider phone:grid-cols-[minmax(0,1fr)]"
            >
              <dt>
                <span className="inline-flex items-center gap-[2px] text-md font-medium text-ink-muted">
                  {label} <Info field={field} info={info} />
                </span>
              </dt>
              <dd className="m-0 text-md font-semibold">
                {labelOf(options, String(doc.saved(field)))}
              </dd>
            </div>
          ))}
        </dl>
      )}

      <h3 className="mt-6 mb-2 text-base">Fulfilment and policies</h3>
      <div className={DISCOVERY}>
        <span role="status">{lookupStatus(lookups)}</span>
        <button
          type="button"
          className="btn btn-ghost"
          disabled={lookups.pending}
          onClick={() => void lookups.refresh()}
        >
          {lookupAction(lookups)}
        </button>
      </div>
      {lookups.failed && !lookups.pending && (
        <Alert tone="warn" className="mb-4">
          <span>
            Your defaults have not changed. Retry to load available choices. You can still edit
            renewal and how your items are made.
            {lookups.problems.length > 0 && (
              <details className="mt-1 block text-sm">
                <summary className="cursor-pointer font-semibold">Details</summary>
                {lookups.problems.map((problem) => (
                  <p key={problem} className="m-0 mt-1 [overflow-wrap:anywhere]">
                    {problem}
                  </p>
                ))}
              </details>
            )}
          </span>
        </Alert>
      )}

      <div className="grid grid-cols-2 gap-x-6 gap-y-3 phone:grid-cols-[minmax(0,1fr)]">
        {LISTS.map((spec) => (
          <ListField key={spec.field} spec={spec} doc={doc} info={info} lookups={lookups} />
        ))}
        <SelectField spec={RENEWS} doc={doc} info={info} />
      </div>
      <p className="m-0 mt-3 text-sm text-ink-soft">
        Made something new on Etsy? The lists refresh when you come back to this tab.
      </p>
    </Panel>
  );
}

const madeOf = (doc: EditedDocument) =>
  Object.fromEntries(MADE.map(({ field }) => [field, doc.saved(field)])) as typeof PRINT_ON_DEMAND;

function lookupStatus(lookups: Lookups): string {
  if (lookups.pending) return "Refreshing Etsy and Printify lists…";
  if (lookups.failed) return `Could not reach ${unreachable(lookups)}. Saved choices are shown.`;
  return "Lists refresh when you return to this window.";
}

function lookupAction(lookups: Lookups): string {
  if (lookups.pending) return "Refreshing…";
  return lookups.failed ? "Retry lookups" : "Refresh lists";
}

function unreachable(lookups: Lookups): string {
  if (lookups.lookups === null || (!lookups.etsyAvailable && !lookups.printifyAvailable))
    return "Etsy or Printify";
  return lookups.etsyAvailable ? "Printify" : "Etsy";
}

const textOf = (spec: FieldSpec, value: unknown) => (spec.text ?? String)(value ?? "");
const wordOf = (spec: FieldSpec, value: unknown) => (spec.word ?? String)(value);

/** A field's select: a pick is an edit, and leaving it saves. */
function SelectField({
  spec,
  doc,
  info,
  options = spec.options ?? [],
  disabled = false,
  onLeave,
  children,
}: {
  spec: FieldSpec;
  doc: EditedDocument;
  info: InfoState;
  options?: Option[];
  disabled?: boolean;
  onLeave?: () => void;
  children?: React.ReactNode;
}) {
  const { field, label, read = (text: string) => text || null } = spec;
  const create = CREATE_LINKS[field as Creatable];
  // What is saved and what is picked are always there, whatever the options are now.
  const kept = [doc.saved(field), doc.value(field)].filter((v) => textOf(spec, v) !== "");
  const shown = [...options];
  for (const value of kept)
    if (!shown.some((o) => o.value === textOf(spec, value)))
      shown.push({ value: textOf(spec, value), label: wordOf(spec, value) });
  return (
    <div className="relative">
      <span className="mb-[4px] flex items-center justify-between gap-2 phone:flex-wrap">
        <span className={LABEL_NAME}>
          {label} <Info field={field} info={info} />
        </span>
        {create && (
          <a
            className="inline-flex items-center gap-[4px] text-sm font-semibold whitespace-nowrap text-accent-700 no-underline hover:underline"
            href={create.href}
            target="_blank"
            rel="noopener noreferrer"
          >
            {create.label} <ArrowSquareOutIcon size={12} weight="bold" />
          </a>
        )}
      </span>
      <select
        className={SELECT}
        aria-label={label}
        disabled={doc.locked || disabled}
        value={textOf(spec, doc.value(field))}
        onChange={(e) => doc.edit({ [field]: read(e.target.value) })}
        onBlur={() => {
          onLeave?.();
          doc.commit(field);
        }}
      >
        {shown.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
      {children}
      {doc.fieldErrors[field] && <ErrorText>{doc.fieldErrors[field]}</ErrorText>}
    </div>
  );
}

function ListField({
  spec,
  doc,
  info,
  lookups,
}: {
  spec: ListSpec;
  doc: EditedDocument;
  info: InfoState;
  lookups: Lookups;
}) {
  const { field, empty, source } = spec;
  const available = source === "etsy" ? lookups.etsyAvailable : lookups.printifyAvailable;
  const found = available ? lookups.found[field] : undefined;
  const options = (available ? lookups.choices(field) : []).map(({ value, label }) => ({
    value,
    label: found?.value === value ? `${label}  · new` : label,
  }));
  const saved = doc.saved(field);
  const isSaved = (value: string) => value === textOf(spec, saved);
  const { where } = CREATE_LINKS[field];
  return (
    <SelectField
      spec={spec}
      doc={doc}
      info={info}
      options={isSaved("") ? [{ value: "", label: empty }, ...options] : options}
      disabled={!available}
      onLeave={() => found?.value === textOf(spec, doc.value(field)) && lookups.dismiss(field)}
    >
      {available && !isSaved("") && !options.some(({ value }) => isSaved(value)) && (
        <span className="flex items-center gap-[4px] text-sm text-danger-700">
          <WarningIcon size={12} weight="bold" /> {wordOf(spec, saved)} is not in the list {where}{" "}
          returned. It stays saved until you choose another.
        </span>
      )}
      {found && !isSaved(found.value) && (
        <span className="mt-[5px] inline-flex items-center gap-[5px] text-sm font-semibold text-accent-2-700">
          <SparkleIcon size={13} weight="fill" /> New from {where}: {found.label}
          <button
            type="button"
            className="ml-[6px] cursor-pointer rounded-pill px-[8px] py-0 font-[inherit] text-sm leading-[inherit] [font-weight:inherit] text-inherit [background:none] [border:1px_solid_currentColor]"
            disabled={doc.locked}
            onClick={() => {
              lookups.dismiss(field);
              doc.set({ [field]: (spec.read ?? String)(found.value) });
            }}
          >
            Use it
          </button>
        </span>
      )}
    </SelectField>
  );
}
