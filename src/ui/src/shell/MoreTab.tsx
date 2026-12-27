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
            className="more-menu glass fixed right-3 bottom-[calc(var(--phone-tabbar-h)+4px)] z-[90] flex max-h-[calc(100dvh-var(--phone-tabbar-h)-12px)] w-[250px] flex-col overflow-y-auto rounded-[26px] p-[6px] [border:0] [transform-origin:85%_100%] phone-landscape:right-(--phone-pin-right)"
          >
            {MORE.map(({ to, label, hint }) => {
              const warns = warning && to === "/admin";
              return (
                <Link
                  key={to}
                  to={to}
                  role="menuitem"
                  className={`menu__item relative flex min-h-[54px] flex-none items-center gap-3 rounded-[20px] px-3 text-text no-underline active:bg-(--glass-fill-strong) [&_svg]:size-[22px] ${pathname.startsWith(to) ? "bg-(--glass-fill-strong)" : ""}`}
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
