import type { ReactNode } from "react";
import type { EditedDocument } from "../../hooks/useDocument";
import type { WorkspaceSettings } from "../../api/workspaceSettings";
import { Card, Columns, Row, STRONG, TypedRow } from "./customDesignsParts";
import { COUNT, PRICE, usd, WHOLE } from "./customDesignsPolicy";
import { useTyped } from "./useTyped";

// Custom designs → Orders: the order policy beside the order's timeline and the revisions,
// which follow the fields as they are typed. A field saves on leaving it, with any other
// field that is now valid and changed (a reply time that waited on a later print-anyway time).

/** Revision cards shown before "Then": past this the row would wrap. */
const MOST_FREE_SHOWN = 6;

function priceTextOf(price: unknown): string {
  if (price === undefined) return "…";
  return price === null ? "a small fee" : usd(Number(price));
}

export function OrdersTab({
  doc,
  processing,
}: {
  doc: EditedDocument;
  processing: WorkspaceSettings["custom_processing"];
}) {
  const reply = useTyped(doc, "custom_designs.reply_within_hours", COUNT);
  const print = useTyped(doc, "custom_designs.print_anyway_after_hours", COUNT);
  const free = useTyped(doc, "custom_designs.free_revisions", WHOLE);
  const price = useTyped(doc, "custom_designs.extra_revision_price", PRICE);
  const r = reply.value as number | undefined;
  const pa = print.value as number | undefined;
  const early = r !== undefined && pa !== undefined && pa < r;
  let printProblem = print.valid ? null : COUNT.problem;
  if (early)
    printProblem = `At least the reply time (${r} hours), so nothing prints before the buyer could reply.`;
  // Every field that now reads: a reply time waits on a later print-anyway time.
  const save = () =>
    doc.commit(
      ...[reply, print, free, price]
        .filter((it) => it.valid && !(early && (it === reply || it === print)))
        .map((it) => it.path),
    );
  const freeCount = Math.min(Number(free.value ?? 0), MOST_FREE_SHOWN);
  return (
    <Columns>
      <Card label="Order settings">
        <div>
          <TypedRow
            field={reply}
            name="Reply within"
            hint="Stated in every proof."
            error={reply.valid ? null : COUNT.problem}
            onLeave={save}
            label="Reply within, hours"
            unit="hours"
          />
          <TypedRow
            field={print}
            name="Print anyway after"
            hint="Never shown to the buyer."
            error={printProblem}
            onLeave={save}
            label="Print anyway after, hours"
            unit="hours"
          />
          <TypedRow
            field={free}
            name="Free revisions"
            hint="The first change after them is still made, free; later ones wait for you."
            error={free.valid ? null : WHOLE.problem}
            onLeave={save}
            label="Free revisions"
            unit={free.value === 1 ? "revision" : "revisions"}
            width={2}
          />
          <TypedRow
            field={price}
            name="Extra revision price"
            hint="US dollars, by Etsy custom order. Empty says “a small fee”."
            error={price.valid ? null : PRICE.problem}
            onLeave={save}
            label="Extra revision price, US dollars"
            prefix="$"
            width={5}
          />
          <Row name="Processing time" hint="The Etsy profile every custom listing deploys with.">
            <span className={STRONG}>
              {processing.min_days} to {processing.max_days} business days
            </span>
          </Row>
        </div>
      </Card>
      <Card title="How an order goes">
        <ol className="mx-0 mt-2 mb-0 grid list-none gap-3 border-l-2 border-l-[color-mix(in_srgb,var(--color-accent)_40%,transparent)] py-0 pr-0 pl-4">
          <FlowStep step="Proof sent">
            The buyer is asked to reply within {r ?? "…"} hours.
          </FlowStep>
          <FlowStep step={<>After {r ?? "…"} hours, no reply</>}>
            A reminder is drafted for you to send.
          </FlowStep>
          <FlowStep step={<>After {pa ?? "…"} hours, still no reply</>}>
            The latest proof prints, and a printing notice is drafted.
          </FlowStep>
        </ol>
        <h4 className="mx-0 mt-4 mb-2 text-base">Revisions</h4>
        <div
          className="grid grid-cols-[repeat(auto-fill,minmax(118px,1fr))] gap-[6px] phone:grid-cols-2"
          aria-label="Revisions and their price"
        >
          {Array.from({ length: freeCount }, (_, i) => (
            <RevisionStep key={i} name={<>Revision {i + 1}</>} price="Free" />
          ))}
          <RevisionStep
            name={<>Revision {freeCount + 1}</>}
            price="Free, with a note that more cost extra"
          />
          <RevisionStep
            paid
            name="Then"
            price={<>{priceTextOf(price.value)} each, by Etsy custom order</>}
          />
        </div>
      </Card>
    </Columns>
  );
}

/** A step of the order's timeline, on the line with its dot. */
function FlowStep({ step, children }: { step: ReactNode; children: ReactNode }) {
  return (
    <li className="relative grid gap-[2px] text-md before:absolute before:top-[4px] before:left-[calc(-1*var(--space-4)-6px)] before:size-[10px] before:rounded-[50%] before:bg-accent before:[box-shadow:0_0_0_3px_var(--color-surface)] before:content-['']">
      <strong className="text-md">{step}</strong>
      <span className="text-ink-muted">{children}</span>
    </li>
  );
}

function RevisionStep({
  name,
  price,
  paid = false,
}: {
  name: ReactNode;
  price: ReactNode;
  paid?: boolean;
}) {
  return (
    <span
      className={`grid gap-[2px] [align-content:start] rounded-sm px-3 py-2 text-md font-semibold ${paid ? "bg-accent-100 text-accent-900" : "bg-accent-2-100 text-accent-2-900"}`}
    >
      {name}
      <small className="text-sm leading-[1.35] font-normal">{price}</small>
    </span>
  );
}
