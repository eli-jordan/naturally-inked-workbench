import { fileURLToPath } from "node:url";

interface Modules {
  getModuleInfo(id: string): { importedIds: string[] } | null;
}

/** What a page loads outright: its first module, what that imports, and what those do. */
function loadedBy(first: string, modules: Modules): Set<string> {
  const found = new Set<string>();
  const add = (id: string) => {
    if (found.has(id)) return;
    found.add(id);
    modules.getModuleInfo(id)?.importedIds.forEach(add);
  };
  // Vite names modules with forward slashes on Windows too.
  add(fileURLToPath(new URL(first, import.meta.url)).replaceAll("\\", "/"));
  return found;
}

const PRELOAD_HELPER = "vite/preload-helper.js";

/** What changes only when a dependency does. The icons don't count: the app starts drawing
 * another one often. The build's own helper does, since the router calls it and a file that
 * imports the app's changes its name with every one of the app's. */
const isLibrary = (id: string) =>
  (id.includes("/node_modules/") && !id.includes("/@phosphor-icons/")) ||
  id.endsWith(PRELOAD_HELPER);

/** Names the file a module goes in: one for what every page loads, one for what the buyer
 * simulator's pages load of it too, and one for the libraries, which a release seldom changes. Left alone, the build makes a file for each set of pages that
 * share a module, so each page with code of its own splits the app further, and every file costs
 * every page a request and the names it passes on. */
export function everyPageFiles() {
  let app: Set<string> | undefined;
  let simulator: Set<string> | undefined;
  return (id: string, modules: Modules): string | null => {
    app ??= loadedBy("src/main.tsx", modules);
    simulator ??= loadedBy("src/simulator/main.tsx", modules);
    if (!app.has(id)) return null;
    if (isLibrary(id)) return "libraries";
    return simulator.has(id) ? "shared" : "main";
  };
}
