import { CheckIcon } from "@phosphor-icons/react/dist/csr/Check";
import { PaintBrushIcon } from "@phosphor-icons/react/dist/csr/PaintBrush";
import { PaperPlaneTiltIcon } from "@phosphor-icons/react/dist/csr/PaperPlaneTilt";
import { TShirtIcon } from "@phosphor-icons/react/dist/csr/TShirt";
import { useState, type MouseEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import type { OrderRow } from "../../api/orders";
import { EXTEND } from "./extension";
import { nextLine } from "./orderText";
import { reviewPath } from "./review";
import { stepActions, type StepAction } from "./stepActions";
import { useReceiptAction } from "./useOrderPage";
import { printifyUrl } from "./links";
import { ErrorText } from "../../components/ui/ErrorText";

const KIND =
  "inline-flex items-center gap-[3px] px-[6px] py-0 align-[2px] text-xs [&_svg]:h-[12px] [&_svg]:w-[12px]";
const MINI_BODY = "overflow-hidden whitespace-normal text-ink-muted line-clamp-2 [line-clamp:2]";

/** Which kind of order a row is, at a glance: a design made per order, or a stock design. */
export function OrderKind({ custom }: { custom: boolean }) {
  return custom ? (
    <span className={`tag tag-accent-2 ${KIND}`} title="Designed per order from the buyer's photo">
      <PaintBrushIcon aria-hidden="true" />
      Custom
    </span>
  ) : (
    <span className={`tag tag-neutral ${KIND}`} title="A stock design, followed up after it ships">
      <TShirtIcon aria-hidden="true" />
      Regular
    </span>
  );
}

/** The row's own click opens the order; a button in the cell does only what it says. */
function stopping(handler: () => void) {
  return (event: MouseEvent) => {
    event.stopPropagation();
    handler();
  };
}

function Mini({
  title,
  body,
  quote = false,
  error,
  children,
}: {
  title: string;
  body: string | null;
  quote?: boolean;
  error?: string;
  children?: ReactNode;
}) {
  return (
    <span className="grid min-w-0 gap-[4px]">
      {title && <span className="font-semibold text-text">{title}</span>}
      {body && (
        <span
          className={
            quote ? `${MINI_BODY} pl-2 [border-left:2px_solid_var(--color-divider)]` : MINI_BODY
          }
        >
          {body}
        </span>
      )}
      {children && (
        <span className="mt-[2px] flex flex-wrap items-center gap-[6px] [&_.btn]:gap-[5px]">
          {children}
        </span>
      )}
      {error && <ErrorText inline>{error}</ErrorText>}
    </span>
  );
}

/** The step's message: one to send opens the order at it, at the end of its timeline, where
 * the seller reads the conversation before pressing Send; an approved one says how it's going. */
function MessageLine({ row, look }: { row: OrderRow; look: "primary" | "secondary" }) {
  const message = row.next_step.message;
  if (!message) return null;
  if (message.does === "review" || message.does === "hand_off")
    return (
      <Link
        className={`btn btn-${look} btn-sm`}
        to={reviewPath(row.receipt)}
        onClick={(event) => event.stopPropagation()}
      >
        <PaperPlaneTiltIcon aria-hidden="true" />
        Review & send
      </Link>
    );
  return (
    <span className={message.does === "settle" ? "text-sm text-danger" : "text-sm text-ink-muted"}>
      {message.says}
    </span>
  );
}

function PrintifyButton({ label, url, look }: { label: string; url: string; look: string }) {
  const [opened, setOpened] = useState(false);
  return (
    <button
      type="button"
      className={`btn btn-${look} btn-sm`}
      onClick={stopping(() => {
        window.open(url, "_blank", "noopener");
        setOpened(true);
      })}
    >
      {opened && <CheckIcon aria-hidden="true" />}
      {opened ? "Opened" : label}
    </button>
  );
}

/** A step's title and body, as the cell condenses them. */
function wordsOf(row: OrderRow): { title: string; body: string | null } {
  const { kind, title, body } = row.next_step;
  if (kind === "custom" || kind === "printify_approval" || kind === "reply") return { title, body };
  if (kind === "due_message" && row.follow_up?.due) return { title, body };
  if (kind === "ship_by" || kind === "due_message") return { title: row.next, body: null };
  if (kind === "on_its_way") return { title, body: null };
  return { title: kind === "review_request" ? body : nextLine(row), body: null };
}

/** The Next column: a condensed Next card, by the step the server picked, with the buttons the
 * list can press (`stepActions`). The rest open the order. */
export function NextCell({ row }: { row: OrderRow }) {
  const { kind, message } = row.next_step;
  const { busy, refusal, run } = useReceiptAction(row.receipt);
  const words = wordsOf(row);
  if (kind === "due_message" && !row.follow_up?.due) return <Mini {...words} />;
  const custom = kind === "custom" || kind === "printify_approval";
  const look = custom && row.group !== "needs_you" ? "secondary" : "primary";
  const line = <MessageLine row={row} look={look} />;
  const messageLeads = custom || kind === "due_message";
  const button = ({ label, write, printify, cell }: StepAction) => {
    if (!cell) return null;
    if (!write)
      return (
        <PrintifyButton
          key={label}
          label={label}
          url={printifyUrl(printify, row.receipt)}
          look={cell.look}
        />
      );
    return (
      <button
        key={label}
        type="button"
        className={`btn btn-${cell.look} btn-sm`}
        disabled={busy}
        title={cell.title}
        onClick={stopping(() => void run(write))}
      >
        {cell.icon}
        {label}
      </button>
    );
  };
  return (
    <Mini {...words} quote={kind === "reply"} error={refusal}>
      {messageLeads && line}
      {kind === "ship_by" && !message && (
        <Link
          className="btn btn-primary btn-sm"
          to={`/orders/${row.receipt}?${EXTEND}`}
          onClick={(event) => event.stopPropagation()}
        >
          Extend ship-by date
        </Link>
      )}
      {stepActions(row).map(button)}
      {!messageLeads && line}
    </Mini>
  );
}
