import {
  useEffect,
  useEffectEvent,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";
import { stageBlocked, type ListingRunView, type PlanDTO, type RenderSnapshot } from "../../types";
import { Callouts, type Relink } from "../deploy/Callouts";
import { ComparisonView } from "../deploy/ComparisonView";
import { buildComparison, type Comparison, type DriftedField } from "../deploy/comparison";
import { scrollToDriftRow } from "../deploy/driftRowAnchor";
import { PriceTable } from "../deploy/PriceTable";
import { StepStrip } from "../deploy/StepStrip";
import { GROUP_LABELS } from "./batchDeployView";
import { useDrawerHeight } from "./useDrawerHeight";
import { useIsPhone } from "../../phone/usePhone";
import { EmptyState } from "../../components/ui/EmptyState";
import { useModal } from "../../hooks/useModal";

export type BatchDrawerMode = "review" | "applying" | "applied";

function dialogIsOpen(dialog: HTMLDialogElement): boolean {
  return dialog.open || dialog.hasAttribute("open");
}

function closeNativeDialog(dialog: HTMLDialogElement) {
  if (!dialogIsOpen(dialog)) return;
  if (typeof dialog.close === "function") dialog.close();
  else dialog.removeAttribute("open");
}

function openNativeDialog(dialog: HTMLDialogElement) {
  if (dialogIsOpen(dialog)) return;
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
}

function drawerSummary(
  listing: ListingRunView | null,
  comparison: ReturnType<typeof buildComparison> | null,
): string {
  const failure = listing?.plan_failure ?? listing?.failure_message ?? null;
  if (failure !== null) return failure;
  const blockedStage = listing?.plan?.stage_plans.find((stage) => stageBlocked(stage) !== null);
  const blocked = blockedStage === undefined ? null : stageBlocked(blockedStage);
  return blocked ?? (comparison?.impacts.join(" · ") || "No changes planned");
}

const STEP_HEADINGS: Record<BatchDrawerMode, string> = {
  applied: "What apply did",
  applying: "Live progress for this listing",
  review: "What apply will do",
};

/** Fixes the drawer offers for a listing's plan while it is under review. */
export interface ListingRemedies {
  /** Pins Printify's placement in the listing, so apply leaves the design where it is. */
  onUsePrintifyPlacement?: (field: DriftedField) => void;
  /** **Create it again** or **Unlink**, for a listing deleted on Etsy. */
  onRelink?: (choice: Relink) => void;
}

function appliedCleanly(listing: ListingRunView): boolean {
  return listing.failure_message === null && listing.plan_failure === null && !listing.stale;
}

function DrawerPlan({
  name,
  listing,
  plan,
  comparison,
  mode,
  renderSnapshot,
  remedies,
}: {
  name: string;
  listing: ListingRunView | null;
  plan: PlanDTO;
  comparison: Comparison;
  mode: BatchDrawerMode;
  renderSnapshot: RenderSnapshot | null;
  remedies: ListingRemedies;
}) {
  const [openDrift, setOpenDrift] = useState<string | null>(null);
  const reviewing = mode === "review";
  const revealDrift = (field: DriftedField) => {
    if (field.expandable) setOpenDrift(field.key);
    scrollToDriftRow(field.key);
  };
  return (
    <>
      <Callouts
        plan={plan}
        comparison={comparison}
        applied={mode === "applied" && listing !== null && appliedCleanly(listing)}
        {...(reviewing && { onRevealDrift: revealDrift, ...remedies })}
      />
      <StepStrip
        plan={plan}
        stageRuntime={listing?.stage_runtime ?? {}}
        heading={STEP_HEADINGS[mode]}
      />
      <ComparisonView
        comparison={comparison}
        listing={{ name }}
        renderSnapshot={renderSnapshot}
        previewsWaiting={new Set(listing?.previews_waiting)}
        etsyListingId={plan.etsy_listing_id}
        openDrift={openDrift}
        onOpenDriftChange={setOpenDrift}
      />
      <PriceTable rows={comparison.priceRows} />
    </>
  );
}

export function BatchListingDrawer({
  open,
  name: shownName,
  listing,
  mode = "review",
  renderSnapshot = null,
  pending = null,
  footer = null,
  onClose,
  ...remedies
}: {
  open: boolean;
  /** Null while the drawer is closed. */
  name: string | null;
  listing: ListingRunView | null;
  mode?: BatchDrawerMode;
  renderSnapshot?: RenderSnapshot | null;
  /** Shown in place of a plan not made yet. */
  pending?: ReactNode;
  /** Under the body: a listing deploy's apply actions. */
  footer?: ReactNode;
  onClose: () => void;
} & ListingRemedies) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  useModal(dialogRef, onClose, open);
  const restoreFocusRef = useRef<HTMLElement | null>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [entered, setEntered] = useState(false);
  const { height, expanded, dragging, handle } = useDrawerHeight(panelRef, {
    open,
    onDismiss: onClose,
  });
  const name = shownName ?? "Listing";
  const plan = listing?.plan ?? listing?.reviewed_plan ?? null;
  const titleId = `batch-drawer-title-${name.replace(/[^a-z0-9]+/gi, "-")}`;
  const comparison = useMemo(() => (plan === null ? null : buildComparison(plan)), [plan]);
  const category = GROUP_LABELS[listing?.group ?? "attention"];
  const summaryText = drawerSummary(listing, comparison);
  const isPhone = useIsPhone();
  const resetSideways = useEffectEvent((dialog: HTMLDialogElement) => {
    if (isPhone) dialog.scrollLeft = 0;
  });
  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog === null) return;

    if (open) {
      restoreFocusRef.current =
        document.activeElement instanceof HTMLElement ? document.activeElement : null;
      openNativeDialog(dialog);
      // Undo showModal()'s scroll to its focused control (sideways too, on a phone).
      dialog.scrollTop = 0;
      resetSideways(dialog);
      closeRef.current?.focus({ preventScroll: true });
      const frame = window.requestAnimationFrame(() => setEntered(true));
      return () => window.cancelAnimationFrame(frame);
    }

    closeNativeDialog(dialog);
    const frame = window.requestAnimationFrame(() => setEntered(false));
    const previous = restoreFocusRef.current;
    restoreFocusRef.current = null;
    previous?.focus();
    return () => window.cancelAnimationFrame(frame);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previousOverflow;
    };
  }, [open]);

  function handleScrimClick(event: MouseEvent<HTMLDialogElement>) {
    if (event.target === event.currentTarget) onClose();
  }

  return (
    <dialog
      ref={dialogRef}
      className="batch-drawer-dialog w-full h-full max-w-none max-h-none m-0 p-0 [border:0] [background:transparent] text-text overflow-hidden backdrop:[background:transparent]"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-hidden={!open}
      onClick={handleScrimClick}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <div
        ref={panelRef}
        className={`batch-drawer-panel absolute right-0 bottom-0 left-[var(--shell-sidebar-width)] flex flex-col [border-top:1px_solid_var(--color-divider)] rounded-t-md bg-bg [box-shadow:var(--shadow-lg)] [@media(max-width:1000px)]:left-0 phone:rounded-t-[18px] motion-reduce:[transition:none] motion-reduce:[&_.spinner]:[animation:none] ${expanded ? "batch-drawer-panel--expanded h-[min(92vh,calc(100vh-var(--space-4)))]" : "h-[min(74vh,calc(100vh-var(--space-8)))]"} ${entered ? "[transform:translateY(0)]" : ""} ${dragging ? "[transition:none]" : ""}`}
        style={height === null ? undefined : { height: `${height}px` }}
        onClick={(event) => event.stopPropagation()}
      >
        <header className="batch-drawer__head flex items-start justify-between gap-3 px-6 pt-6 pb-3 [border-bottom:1px_solid_var(--color-divider)] [&_h2]:[margin:var(--space-1)_0] [&_h2]:text-lg [&_h2]:[overflow-wrap:anywhere] [&_p]:m-0 [&_p]:text-md [&_p]:text-ink-soft phone:px-3 phone:pt-[26px] phone:[&_.btn]:min-h-[40px] phone:[&>div]:min-w-0 phone:[&>div]:[overflow-wrap:anywhere]">
          <div>
            <span className="eyebrow">{category}</span>
            <h2 id={titleId}>{name}</h2>
            <p>{summaryText}</p>
          </div>
          <button ref={closeRef} type="button" className="btn btn-secondary" onClick={onClose}>
            Close
          </button>
        </header>
        <button
          type="button"
          className="batch-drawer__handle group/handle absolute top-0 left-1/2 grid place-items-center w-8 h-6 mt-2 mx-0 mb-0 p-0 [border:0] [background:transparent] cursor-ns-resize touch-none [transform:translateX(-50%)] phone:w-full phone:h-[22px] phone:m-0"
          aria-label={expanded ? "Collapse drawer" : "Expand drawer"}
          aria-expanded={expanded}
          aria-controls={`${titleId}-panel`}
          {...handle}
        >
          <span
            className="block w-8 h-1 rounded-pill bg-neutral-400 [transition:background-color_0.12s_ease] group-hover/handle:bg-text group-focus-visible/handle:bg-text phone:w-[40px] phone:h-[5px] phone:bg-ink-22"
            aria-hidden="true"
          />
        </button>
        <div
          id={`${titleId}-panel`}
          className="batch-drawer__body grid min-h-0 flex-[1_1_auto] auto-rows-max [align-content:start] gap-4 overflow-y-auto px-6 pt-4 pb-6 [overscroll-behavior:contain] [scrollbar-gutter:stable] [touch-action:pan-y] phone:px-3 phone:pb-[calc(var(--space-6)+env(safe-area-inset-bottom,0px))]"
        >
          {plan === null || comparison === null ? (
            (pending ?? <EmptyState>The plan is no longer available for this listing.</EmptyState>)
          ) : (
            <DrawerPlan
              name={name}
              listing={listing}
              plan={plan}
              comparison={comparison}
              mode={mode}
              renderSnapshot={renderSnapshot}
              remedies={remedies}
            />
          )}
        </div>
        {footer !== null && (
          <div className="batch-drawer__foot grid flex-none gap-3 px-6 pt-3 pb-4 [border-top:1px_solid_var(--color-divider)] phone:px-3 phone:pb-[calc(var(--space-3)+env(safe-area-inset-bottom,0px))]">
            {footer}
          </div>
        )}
      </div>
    </dialog>
  );
}
