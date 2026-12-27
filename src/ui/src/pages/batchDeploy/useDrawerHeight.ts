import {
  type PointerEvent,
  type RefObject,
  useEffect,
  useEffectEvent,
  useRef,
  useState,
} from "react";
import { useIsPhone } from "../../phone/usePhone";
import { useSheetDrag } from "../../phone/useSheetDrag";
import { type DrawerBounds, fittedHeight, isExpandedHeight } from "./drawerSheet";

const FALLBACK_COLLAPSED_GAP = 32;
const FALLBACK_EXPANDED_GAP = 16;
const MINIMUM_HEIGHT_RATIO = 0.3;

function cssPixels(element: HTMLElement, property: string, fallback: number): number {
  const value = Number.parseFloat(getComputedStyle(element).getPropertyValue(property));
  return Number.isFinite(value) ? value : fallback;
}

function drawerBounds(panel: HTMLElement): DrawerBounds {
  const viewportHeight = window.innerHeight;
  const collapsedGap = cssPixels(panel, "--space-8", FALLBACK_COLLAPSED_GAP);
  const expandedGap = cssPixels(panel, "--space-4", FALLBACK_EXPANDED_GAP);
  const collapsed = Math.min(viewportHeight * 0.74, viewportHeight - collapsedGap);
  return {
    minimum: Math.min(viewportHeight * MINIMUM_HEIGHT_RATIO, collapsed),
    collapsed,
    expanded: Math.min(viewportHeight * 0.92, viewportHeight - expandedGap),
  };
}

/** The drawer's height, set by its handle on a laptop and by a finger anywhere on a phone. */
export function useDrawerHeight(
  panelRef: RefObject<HTMLElement | null>,
  { open, onDismiss }: { open: boolean; onDismiss: () => void },
) {
  const isPhone = useIsPhone();
  const [height, setHeight] = useState<number | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [dragging, setDragging] = useState(false);
  const swipedFrom = useRef<number | null>(null);
  const grabbed = useRef<{ y: number; height: number } | null>(null);
  const suppressClick = useRef(false);

  const resize = (to: number) => {
    if (panelRef.current === null) return;
    const bounds = drawerBounds(panelRef.current);
    const fitted = fittedHeight(to, bounds);
    setHeight(fitted);
    setExpanded(isExpandedHeight(fitted, bounds));
  };
  const rest = (expand: boolean) => {
    if (panelRef.current === null) return;
    setHeight(drawerBounds(panelRef.current)[expand ? "expanded" : "collapsed"]);
    setExpanded(expand);
  };
  const measure = () => panelRef.current?.getBoundingClientRect().height ?? 0;

  const refit = useEffectEvent(() => {
    if (height !== null) resize(height);
  });
  useEffect(() => {
    if (!open || !isPhone) return;
    refit();
    window.addEventListener("resize", refit);
    return () => window.removeEventListener("resize", refit);
  }, [open, isPhone]);

  useSheetDrag(panelRef, {
    enabled: open,
    onDismiss,
    grow: {
      onDrag: (by) => {
        swipedFrom.current ??= measure();
        setDragging(true);
        resize(swipedFrom.current + by);
      },
      onRelease: (swiped) => {
        swipedFrom.current = null;
        setDragging(false);
        if (swiped) rest(true);
      },
    },
  });

  const release = (event: PointerEvent<HTMLButtonElement>) => {
    grabbed.current = null;
    setDragging(false);
    event.currentTarget.releasePointerCapture?.(event.pointerId);
  };
  const handle = {
    onClick: () => {
      if (!suppressClick.current) rest(!expanded);
      suppressClick.current = false;
    },
    onPointerDown: (event: PointerEvent<HTMLButtonElement>) => {
      // useSheetDrag owns a finger's drag on a phone.
      if (event.button !== 0 || (isPhone && event.pointerType === "touch")) return;
      if (panelRef.current === null) return;
      grabbed.current = {
        y: event.clientY,
        height: fittedHeight(measure(), drawerBounds(panelRef.current)),
      };
      suppressClick.current = false;
      setDragging(true);
      event.currentTarget.setPointerCapture?.(event.pointerId);
    },
    onPointerMove: (event: PointerEvent<HTMLButtonElement>) => {
      if (grabbed.current === null) return;
      const down = event.clientY - grabbed.current.y;
      resize(grabbed.current.height - down);
      if (Math.abs(down) >= 4) suppressClick.current = true;
    },
    onPointerUp: release,
    onPointerCancel: release,
  };
  return { height, expanded, dragging, handle };
}
