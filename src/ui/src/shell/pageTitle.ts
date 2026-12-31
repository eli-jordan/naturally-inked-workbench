import type { Params } from "react-router-dom";

/** The app's short name, for a tab or a Home Screen label. In full it is Naturally Inked
 * Workbench, as the sidebar says. */
export const APP_NAME = "Workbench";

/** A route's `handle`: its page's name, worked out from the address when it names a thing. */
export type PageTitle = string | ((params: Params) => string);

const isPageTitle = (handle: unknown): handle is PageTitle =>
  typeof handle === "string" || typeof handle === "function";

/** The browser tab's title for the deepest matched route: the page first, so a row of tabs
 * stays tellable apart once they narrow, then the app. */
export function pageTitle(matches: readonly { params: Params; handle: unknown }[]): string {
  const match = matches.at(-1);
  if (match === undefined || !isPageTitle(match.handle)) return APP_NAME;
  const page = typeof match.handle === "string" ? match.handle : match.handle(match.params);
  return `${page} · ${APP_NAME}`;
}
