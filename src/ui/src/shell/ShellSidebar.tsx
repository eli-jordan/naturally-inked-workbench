import type { ReactNode } from "react";
import { LineIcon } from "./icons";

/**
 * The app shell's presentational half: design fixtures pass inert navigation
 * without a router or the workspace API. Without `footer` (the app passes its
 * Admin link), the placeholder Setup entry stays.
 */
export function ShellSidebar({
  shopName,
  footer,
  children,
}: {
  shopName: string | null;
  footer?: ReactNode;
  children: ReactNode;
}) {
  return (
    <aside className="sidebar">
      <div className="sidebar__brand">
        <div className="flex items-center gap-[11px]">
          <span className="sidebar__shirt" aria-hidden="true" />
          <div className="font-heading">
            <div className="text-[14px] leading-[1.1] text-accent-100">Naturally Inked</div>
            <div className="text-[27px] leading-[1.02]">Workbench</div>
          </div>
        </div>
        {shopName !== null && (
          <div className="flex items-center gap-[5px] mt-[10px] text-xs text-accent-100">
            <span
              className="size-[6px] flex-none rounded-pill bg-accent-2-200"
              aria-hidden="true"
            />
            <span className="truncate">{shopName}</span>
          </div>
        )}
      </div>

      {children}

      {footer !== undefined ? (
        <div className="mt-auto pt-3 border-t border-t-divider phone:hidden">{footer}</div>
      ) : (
        <div className="mt-auto pt-3 border-t border-t-divider phone:hidden">
          <div className="nav-item nav-item--secondary">
            <LineIcon>
              <line x1="4" y1="6" x2="20" y2="6" />
              <circle cx="9" cy="6" r="2" fill="var(--color-surface)" />
              <line x1="4" y1="12" x2="20" y2="12" />
              <circle cx="15" cy="12" r="2" fill="var(--color-surface)" />
              <line x1="4" y1="18" x2="20" y2="18" />
              <circle cx="11" cy="18" r="2" fill="var(--color-surface)" />
            </LineIcon>
            Setup
          </div>
        </div>
      )}
    </aside>
  );
}
