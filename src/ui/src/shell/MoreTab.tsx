import { DotsThreeIcon } from "@phosphor-icons/react/dist/csr/DotsThree";
import { createPortal } from "react-dom";
import { Link, useLocation } from "react-router-dom";
import { Menu } from "../components/ui/Menu";
import { useMenu } from "../hooks/useMenuDismiss";
import { WarningDot } from "./icons";
import { MORE, PAGES } from "./pages";

/** The phone tab bar's last tab: the pages rarely needed on a phone, in a glass popover above it. */
export function MoreTab({ warning }: { warning: boolean }) {
  const { open, setOpen, close, root } = useMenu();
  const { pathname } = useLocation();
  const here = MORE.some(({ to }) => pathname.startsWith(to));
  return (
    <>
      <button
        type="button"
        className={here ? "nav-item nav-item--active" : "nav-item"}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      >
        <DotsThreeIcon weight="bold" />
        More
        {warning && <WarningDot />}
      </button>
      {open &&
        createPortal(
          <Menu
            menuRef={root}
            className="more-menu glass fixed right-3 bottom-[calc(var(--phone-tabbar-h)+4px)] z-[90] max-h-[calc(100dvh-var(--phone-tabbar-h)-12px)] w-[250px] overflow-y-auto [transform-origin:85%_100%] phone-landscape:right-(--phone-pin-right)"
          >
            {MORE.map(({ to, label, hint }) => {
              const warns = warning && to === "/admin";
              return (
                <Link
                  key={to}
                  to={to}
                  role="menuitem"
                  className={`menu__item flex-none ${pathname.startsWith(to) ? "bg-(--glass-fill-strong)" : ""}`}
                  onClick={close}
                >
                  <span className="relative grid flex-none place-items-center [&_.bk-nav-dot]:absolute [&_.bk-nav-dot]:top-[-1px] [&_.bk-nav-dot]:right-[-1px]">
                    {PAGES[to].icon}
                    {warns && <WarningDot />}
                  </span>
                  <span className="flex min-w-0 flex-col">
                    <span className="text-base font-semibold">{label}</span>
                    <span className="text-xs text-ink-soft">
                      {warns ? "Backups need attention" : hint}
                    </span>
                  </span>
                </Link>
              );
            })}
          </Menu>,
          document.body,
        )}
    </>
  );
}
