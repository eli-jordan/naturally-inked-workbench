// The service worker and the popup: ES modules, which an MV3 extension page and a
// `"type": "module"` service worker load. The content script is a classic script, so it
// builds separately (vite.content.config.ts). scripts/build_extension.py sets
// EXTENSION_OUT_DIR to its staging folder.
import react from "@vitejs/plugin-react";
import { defineConfig, type UserConfig } from "vite";

export const outDir = process.env.EXTENSION_OUT_DIR ?? "dist";

/** The app's tokens (src/ui/src/tokens.css) are a Tailwind theme; without Tailwind here, they
 * become the custom properties of the popup and of each shadow root. */
export const css: UserConfig["css"] = {
  postcss: {
    plugins: [
      {
        postcssPlugin: "theme-tokens",
        AtRule: {
          theme: (block, { Rule }) =>
            void block.replaceWith(new Rule({ selector: ":root, :host", nodes: block.nodes })),
        },
      },
    ],
  },
};

export default defineConfig({
  css,
  plugins: [react()],
  build: {
    outDir,
    emptyOutDir: true,
    target: "chrome120",
    modulePreload: false,
    rollupOptions: {
      input: { popup: "popup.html", "service-worker": "src/background/service-worker.ts" },
      output: {
        entryFileNames: "[name].js",
        chunkFileNames: "chunks/[name]-[hash].js",
        assetFileNames: "assets/[name][extname]",
      },
    },
  },
});
