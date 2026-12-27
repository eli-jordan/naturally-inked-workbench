import type { Reading } from "../../api/followUps";
import { READING_LABEL } from "./followUpText";
import { Pill, type PillTone } from "../../components/ui/Pill";
import { READING_ACTION, READING_ROW } from "../orders/ui";

/** The custom order's chip colours: happy reads like an approval, unhappy like changes. */
const TONE: Record<Reading, PillTone> = {
  happy: "ok",
  unhappy: "accent",
  question: "warn",
  unclear: "neutral",
};

/** How a reply to the check-in reads, and what that did: a happy one asks for a review, any
 * other closes the order. */
export function ReplyReading({ reading }: { reading: Reading }) {
  return (
    <div className={READING_ROW}>
      <Pill tone={TONE[reading]}>{READING_LABEL[reading]}</Pill>
      <span className={READING_ACTION}>
        → {reading === "happy" ? "Ask for a review" : "Order closed, no review request"}
      </span>
    </div>
  );
}
