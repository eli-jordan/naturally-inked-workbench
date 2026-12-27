import { ArrowRightIcon } from "@phosphor-icons/react/dist/csr/ArrowRight";
import { ArrowSquareOutIcon } from "@phosphor-icons/react/dist/csr/ArrowSquareOut";
import { ArrowsClockwiseIcon } from "@phosphor-icons/react/dist/csr/ArrowsClockwise";
import { PaperPlaneTiltIcon } from "@phosphor-icons/react/dist/csr/PaperPlaneTilt";
import { SmileyIcon } from "@phosphor-icons/react/dist/csr/Smiley";
import { SmileySadIcon } from "@phosphor-icons/react/dist/csr/SmileySad";
import { StarIcon } from "@phosphor-icons/react/dist/csr/Star";
import type { ReactNode } from "react";
import { markSent, prepareReviewRequest, readAs } from "../../api/followUps";
import type { NextAction, OrderRow } from "../../api/orders";
import type { SwipeAction } from "../../phone/ListCard";
import { printifyOrderLink, retryOrder } from "./nextPress";
import { writeReceipt } from "./useOrderPage";

/** A button of an order's Next step, on the laptop's row (`cell`), the phone's swiped card
 * (`swipe`) or both. */
export interface StepAction {
  label: string;
  write?: Parameters<typeof writeReceipt>[1];
  /** The order in Printify, opened instead of a write. */
  printify?: string | null;
  cell?: { look: "primary" | "secondary" | "ghost"; icon?: ReactNode; title?: string };
  swipe?: Pick<SwipeAction, "short" | "icon" | "tone">;
}

function customActions(row: OrderRow, { does, label, url }: NextAction): StepAction[] {
  if (does === "retry")
    return [
      {
        label,
        write: () => retryOrder(row.receipt),
        swipe: { short: "Retry", icon: <ArrowsClockwiseIcon weight="bold" />, tone: "ok" },
      },
    ];
  if (does === "printify")
    return [
      {
        label,
        printify: url ?? null,
        cell: { look: row.group === "needs_you" ? "primary" : "secondary" },
        swipe: { short: "Printify", icon: <ArrowSquareOutIcon weight="bold" />, tone: "link" },
      },
    ];
  return [];
}

/** The buttons of the order's Next step but for its message, which each place shows its own
 * way. */
export function stepActions(row: OrderRow): StepAction[] {
  const { receipt } = row;
  const { kind, primary } = row.next_step;
  const due = row.follow_up?.due;
  if (kind === "custom" || kind === "printify_approval")
    return primary ? customActions(row, primary) : [];
  if (kind === "due_message" && due)
    return [
      {
        label: "Mark as sent",
        write: () => markSent(receipt, due),
        cell: { look: "ghost", title: "You sent it another way" },
      },
    ];
  if (kind === "reply")
    return [
      {
        label: "They're happy",
        write: () => readAs(receipt, "happy"),
        cell: { look: "primary", icon: <SmileyIcon aria-hidden="true" /> },
        swipe: { short: "Happy", icon: <SmileyIcon weight="bold" />, tone: "ok" },
      },
      {
        label: "Not happy",
        write: () => readAs(receipt, "unhappy"),
        cell: { look: "secondary", icon: <SmileySadIcon aria-hidden="true" /> },
        swipe: { icon: <SmileySadIcon weight="bold" />, tone: "bad" },
      },
    ];
  if (kind === "review_request")
    return [
      {
        label: "Prepare review request",
        write: () => prepareReviewRequest(receipt),
        cell: { look: "secondary" },
        swipe: { short: "Review", icon: <StarIcon weight="bold" />, tone: "ok" },
      },
    ];
  return [];
}

/** Runs a write the card offers (`writeReceipt`), and says what went wrong. */
export type Run = (action: () => Promise<unknown>) => void;

/** What a swiped card's actions need from the list: run a request, open the order (`review`:
 * at the message to send), or say what just happened where the order page's Next card
 * would. */
export type ListActs = {
  run: Run;
  open: () => void;
  review: () => void;
  notify: (text: string) => void;
};

/** An order card's swipe actions: its Next step's buttons, doing what they do on the order
 * page. A message leads alone: one to send opens the order at it, one that failed opens the
 * order. Any other step that needs the seller opens the order; nothing to do, no swipe. */
export function orderActions(row: OrderRow, { run, open, review }: ListActs): SwipeAction[] {
  const { kind, primary, message } = row.next_step;
  const opens = (label: string): SwipeAction[] => [
    { label, short: "Open", icon: <ArrowRightIcon weight="bold" />, tone: "plain", onPress: open },
  ];
  if (message?.does === "review" || message?.does === "hand_off") {
    const icon = <PaperPlaneTiltIcon weight="fill" />;
    return [{ label: "Review & send", short: "Send", icon, tone: "ok", onPress: review }];
  }
  if (message?.review) return opens("Open the order");
  const actions = stepActions(row).flatMap(({ label, write, printify, swipe }): SwipeAction[] => {
    if (!swipe) return [];
    if (!write) {
      const { href, newTab } = printifyOrderLink(printify, row.receipt, true);
      return [{ label, ...swipe, href, newTab }];
    }
    return [{ label, ...swipe, onPress: () => run(() => writeReceipt(row.receipt, write)) }];
  });
  if (actions.length > 0) return actions;
  // Tracking needs the parcels, which only the order page has (and a shipped order is past its
  // custom phase anyway).
  if ((kind === "custom" || kind === "printify_approval") && primary && primary.does !== "wait")
    return opens(primary.label);
  return row.group === "needs_you" ? opens(row.next || row.label) : [];
}
