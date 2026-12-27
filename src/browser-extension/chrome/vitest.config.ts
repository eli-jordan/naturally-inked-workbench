import { defineConfig } from "vitest/config";

export default defineConfig({
  // The app's tokens, src/ui/src/tokens.css, are outside this package.
  server: { fs: { allow: [".", "../../ui/src"] } },
  test: { environment: "jsdom", include: ["src/**/*.test.{ts,tsx}"], css: true },
});
