import { createHash } from "node:crypto";
import { readdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { promisify } from "node:util";
import { brotliCompress } from "node:zlib";
import type { Plugin } from "vite";

/** What the service worker reads to know which version there is and what to keep (ADR-0081). */
const LIST = "app-files.json";
const PAGE = "index.html";
const CODE = /\.(js|css)$/;

const smaller = promisify(brotliCompress);

interface Built {
  imports?: string[];
  dynamicImports?: string[];
  viteMetadata?: { importedCss: Set<string> };
}

/** The scripts and styles of every page the app has, and none of the buyer simulator's: what the
 * page names, and what those load. */
export function filesOfTheApp(page: string, bundle: Record<string, Built>): string[] {
  const files = new Set<string>();
  const add = (name: string) => {
    if (files.has(name)) return;
    files.add(name);
    const { imports = [], dynamicImports = [], viteMetadata } = bundle[name] ?? {};
    [...imports, ...dynamicImports, ...(viteMetadata?.importedCss ?? [])].forEach(add);
  };
  Object.keys(bundle)
    .filter((name) => page.includes(`/${name}`))
    .forEach(add);
  return [...files].filter((name) => CODE.test(name)).sort();
}

/** Lists the app's files for the service worker, and writes a Brotli copy of every script and
 * style beside it: the level that makes them smallest is too slow for the server to do per
 * request. */
export function appFiles(): Plugin {
  return {
    name: "app-files",
    apply: "build",
    async writeBundle({ dir = "dist" }, bundle) {
      const page = await readFile(join(dir, PAGE), "utf8");
      const files = filesOfTheApp(page, bundle as Record<string, Built>).map((name) => `/${name}`);
      // The files' names carry their contents; the page's doesn't.
      const version = createHash("sha256").update(files.join()).update(page).digest("hex");
      await writeFile(join(dir, LIST), JSON.stringify({ version: version.slice(0, 12), files }));

      const assets = join(dir, "assets");
      const code = (await readdir(assets)).filter((name) => CODE.test(name));
      await Promise.all(
        code.map(async (name) => {
          const file = join(assets, name);
          await writeFile(`${file}.br`, await smaller(await readFile(file)));
        }),
      );
    },
  };
}
