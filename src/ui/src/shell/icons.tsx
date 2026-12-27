import type { ReactNode } from "react";

/** An icon Phosphor doesn't draw, in its light line. */
export function LineIcon({ children }: { children: ReactNode }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {children}
    </svg>
  );
}

export function DashboardIcon() {
  return (
    <LineIcon>
      <rect x="3" y="3" width="7.5" height="7.5" rx="1.5" />
      <rect x="13.5" y="3" width="7.5" height="7.5" rx="1.5" />
      <rect x="3" y="13.5" width="7.5" height="7.5" rx="1.5" />
      <rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.5" />
    </LineIcon>
  );
}

export function ListingsIcon() {
  return (
    <LineIcon>
      <circle cx="4.5" cy="6" r="1.1" fill="currentColor" stroke="none" />
      <line x1="8.5" y1="6" x2="20" y2="6" />
      <circle cx="4.5" cy="12" r="1.1" fill="currentColor" stroke="none" />
      <line x1="8.5" y1="12" x2="20" y2="12" />
      <circle cx="4.5" cy="18" r="1.1" fill="currentColor" stroke="none" />
      <line x1="8.5" y1="18" x2="20" y2="18" />
    </LineIcon>
  );
}

export function MockupsIcon() {
  return (
    <LineIcon>
      <rect x="7.5" y="7.5" width="13.5" height="13.5" rx="2" />
      <path d="M3.5 15.5v-10a2 2 0 0 1 2-2h10" />
    </LineIcon>
  );
}

/** On the way to Admin while the backups need attention. */
export function WarningDot({ className = "" }: { className?: string }) {
  return (
    <span
      className={`bk-nav-dot h-[8px] w-[8px] rounded-[50%] bg-warning [box-shadow:0_0_0_2px_var(--color-surface)] ${className}`.trimEnd()}
      role="img"
      aria-label="Backups need attention"
    />
  );
}
