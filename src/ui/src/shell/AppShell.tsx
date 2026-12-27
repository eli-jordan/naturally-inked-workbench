import { useEffect, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation, useMatches } from "react-router-dom";
import { workspaceQuery } from "../api/queries";
import { JumpButton } from "../jump/JumpButton";
import "../pages/admin/backup/backup.css";
import { useOrderList } from "../pages/orders/useOrderList";
import "../pages/orders/orders.css";
import { PullToRefresh } from "../phone/PullToRefresh";
import { useIsPhone } from "../phone/usePhone";
import { useAppBadge } from "../push/useAppBadge";
import { useOpenFromPush } from "../push/useOpenFromPush";
import { useBackupStatus } from "./backupStatus";
import { pageTitle } from "./pageTitle";
import { refreshNow, useData, useRefreshable } from "./query";
import { WarningDot } from "./icons";
import { MoreTab } from "./MoreTab";
import { MORE, PAGES } from "./pages";
import { ShellSidebar } from "./ShellSidebar";
import { SimulatorBanner } from "./SimulatorBanner";
import { Alert } from "../components/ui/Alert";
import { ShownPath } from "../telemetry/usable";

function navClass({ isActive }: { isActive: boolean }): string {
  return isActive ? "nav-item nav-item--active" : "nav-item";
}

/** A page's link, with `badge` after its name; a phone hides one that sits under More. */
function PageLink({ to, badge }: { to: keyof typeof PAGES; badge?: ReactNode }) {
  const rare = MORE.some((page) => page.to === to);
  return (
    <NavLink
      to={to}
      end={to === "/"}
      className={(state) => (rare ? `${navClass(state)} phone:hidden` : navClass(state))}
    >
      {PAGES[to].icon}
      {PAGES[to].label}
      {badge}
    </NavLink>
  );
}

/** Pages whose second segment is a tab of the first, not a page below it. */
const TABBED = /^\/pinterest\/(year|stats|settings)\/?$/;

/** A page below a section's list (an order, a listing, a batch, a pin): a phone hides the tab
 * bar. Pinterest's tabs have addresses of their own and keep it. */
function isDetail(pathname: string): boolean {
  return pathname.split("/").filter(Boolean).length >= 2 && !TABBED.test(pathname);
}

/** A page with a whole window to itself: no sidebar, no tab bar, no search, no gutters. */
const WHOLE = /^\/batches\/[^/]+\/review(\/|$)/;

function shellClass(pathname: string, isPhone: boolean): string {
  if (WHOLE.test(pathname)) return "shell shell--whole";
  return isPhone && isDetail(pathname) ? "shell shell--detail" : "shell";
}

export function AppShell() {
  const shopName = useData(workspaceQuery).data?.shop_name ?? null;
  const { pathname } = useLocation();
  const matches = useMatches();
  const warning = useBackupStatus({ polls: true }).view.banner;
  const isPhone = useIsPhone();
  const loadedNeedsYou = useOrderList({ page: false }).list?.needs_you;
  const needsYou = loadedNeedsYou ?? 0;
  useAppBadge(loadedNeedsYou ?? null);
  useOpenFromPush();
  const refreshable = useRefreshable();

  useEffect(() => {
    document.title = pageTitle(matches);
  }, [matches]);

  return (
    <div className={shellClass(pathname, isPhone)}>
      <ShellSidebar
        shopName={shopName}
        footer={<PageLink to="/admin" badge={warning && <WarningDot className="ml-auto" />} />}
      >
        {!isPhone && !WHOLE.test(pathname) && <JumpButton />}
        <nav className="sidebar__nav">
          <PageLink to="/" />
          <PageLink to="/listings" />
          <PageLink
            to="/orders"
            badge={
              needsYou > 0 &&
              !isPhone && (
                <span
                  className="tab-badge tab-badge--block ml-auto"
                  aria-label={`${needsYou} orders need you`}
                >
                  {needsYou}
                </span>
              )
            }
          />
          <PageLink to="/pinterest" />
          <PageLink to="/batches" />
          <PageLink to="/listing-templates" />
          <PageLink to="/templates" />
          <PageLink to="/graphic-components" />
          {isPhone && <MoreTab warning={Boolean(warning)} />}
        </nav>
      </ShellSidebar>

      <main className="shell__main">
        <PullToRefresh enabled={refreshable} onRefresh={refreshNow} />
        <SimulatorBanner />
        {warning && !pathname.startsWith("/admin") && (
          <Alert tone="warn" className="mb-4">
            {" "}
            <span>
              <strong>Backups need attention.</strong> {warning.message}
            </span>
            <Link
              to="/admin?section=backup"
              className="btn btn-secondary ml-auto flex-none phone:ml-0"
            >
              Open Backup
            </Link>
          </Alert>
        )}
        <ShownPath value={pathname}>
          <Outlet />
        </ShownPath>
      </main>
    </div>
  );
}
