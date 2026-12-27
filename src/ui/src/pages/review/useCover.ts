import { type RefObject, useEffect, useRef } from "react";
import { useModal } from "../../hooks/useModal";

/** The ref of what is open over the page: Esc closes it, Tab stays in it, and the focus is in it
 * until it goes, then back where it was. */
export function useCover(onClose: () => void): RefObject<HTMLDivElement | null> {
  const panel = useRef<HTMLDivElement>(null);
  useModal(panel, onClose);
  useEffect(() => {
    const opener = document.activeElement;
    panel.current?.focus({ preventScroll: true });
    return () => {
      if (opener instanceof HTMLElement) opener.focus({ preventScroll: true });
    };
  }, [panel]);
  return panel;
}
