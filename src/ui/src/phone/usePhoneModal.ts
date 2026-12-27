import { type RefObject, useEffect, useEffectEvent } from "react";
import { pushSheetEntry } from "./sheetHistory";
import { useIsPhone } from "./usePhone";

let locks = 0;
let unlockTo: { overflow: string; x: number; y: number } | null = null;

function lockPageScroll(): () => void {
  if (locks === 0) {
    unlockTo = { overflow: document.body.style.overflow, x: window.scrollX, y: window.scrollY };
    document.body.style.overflow = "hidden";
  }
  locks += 1;
  return () => {
    locks -= 1;
    if (locks > 0 || unlockTo === null) return;
    const { overflow, x, y } = unlockTo;
    unlockTo = null;
    document.body.style.overflow = overflow;
    if (window.scrollX !== x || window.scrollY !== y) window.scrollTo(x, y);
  };
}

/** What an open modal adds on a phone: the page behind stays put, focus moves in and back out,
 * and the phone's Back closes it. `useModal`, which every caller has too, keeps Tab inside. */
export function usePhoneModal(
  box: RefObject<HTMLElement | null>,
  { onClose }: { onClose: (() => void) | null },
): void {
  const isPhone = useIsPhone();
  const dismissible = onClose !== null;
  const close = useEffectEvent(() => onClose?.());

  useEffect(() => {
    const element = box.current;
    if (!isPhone || element === null) return;
    const unlock = lockPageScroll();
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    element.setAttribute("data-phone-sheet", "");
    if (!element.contains(document.activeElement)) {
      if (!element.hasAttribute("tabindex")) element.setAttribute("tabindex", "-1");
      element.focus({ preventScroll: true });
    }

    return () => {
      element.removeAttribute("data-phone-sheet");
      unlock();
      const active = document.activeElement;
      const lost = active === null || active === document.body || element.contains(active);
      if (lost && opener?.isConnected) opener.focus({ preventScroll: true });
    };
  }, [isPhone, box]);

  useEffect(() => {
    if (!isPhone || !dismissible) return;
    return pushSheetEntry(close);
  }, [isPhone, dismissible]);
}
