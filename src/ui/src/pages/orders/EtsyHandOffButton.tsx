import { ArrowSquareOutIcon } from "@phosphor-icons/react/dist/csr/ArrowSquareOut";
import { DesktopIcon } from "@phosphor-icons/react/dist/csr/Desktop";
import { PaperPlaneTiltIcon } from "@phosphor-icons/react/dist/csr/PaperPlaneTilt";
import type { MouseEvent } from "react";
import type { EtsyHandOff } from "./etsyHandOff";
import { Steady } from "./Steady";

const ICON = {
  open: PaperPlaneTiltIcon,
  copy_and_open: ArrowSquareOutIcon,
  on_computer: DesktopIcon,
} as const;

/** The hand-off's button: a link to Etsy's app when it copies on the way, else a button. */
export function EtsyHandOffButton({
  sending,
  className,
  disabled,
}: {
  sending: EtsyHandOff;
  className: string;
  disabled?: boolean;
}) {
  const { handOff, press, others } = sending;
  const Icon = ICON[handOff.how];
  const onClick = (event: MouseEvent) => {
    event.stopPropagation();
    press();
  };
  if (handOff.how === "copy_and_open" && handOff.url)
    return (
      <a
        className={className}
        href={handOff.url}
        target="_blank"
        rel="noreferrer"
        onClick={onClick}
      >
        <Icon aria-hidden="true" />
        {handOff.label}
      </a>
    );
  return (
    <button type="button" className={className} disabled={disabled} onClick={onClick}>
      <Icon aria-hidden="true" />
      <Steady text={handOff.label} others={others.map((other) => other.label)} />
    </button>
  );
}
