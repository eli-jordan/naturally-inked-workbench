// jsdom can't measure layout, so this pins the rules that keep the tray inside Etsy's reply
// column and the chip a small control in its toolbar row (real-page check: the column is
// about 560 px on a laptop and narrower in a small window).
import { preprocessCSS, resolveConfig } from "vite";
import { describe, expect, it } from "vitest";
import tokens from "../../../ui/src/tokens.css?raw";
import css from "./panel.css?raw";

const rule = (selector: string) => {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(^|\\n)\\s*${escaped} \\{([^}]*)\\}`).exec(css)?.[2] ?? "";
};

describe("the reply-box assist's layout", () => {
  it("never grows past the reply column and answers to its width", () => {
    expect(rule(":host")).toMatch(/max-width: 100%/);
    expect(rule(".sa-root")).toMatch(/container-type: inline-size/);
    expect(rule(".sa-grid")).toMatch(/minmax\(0, 1fr\)/);
  });

  it("keeps the chip inline and short, so it can't push Etsy's Send out of its row", () => {
    expect(rule(":host(#studio-assist-chip)")).toMatch(/display: inline-flex/);
    expect(rule(".sa-chip")).toMatch(/white-space: nowrap/);
    expect(rule(".sa-chip__label")).toMatch(/max-width: 22ch/);
  });

  it("stacks the tray in a column narrower than 520 px", () => {
    const narrow = /@container \(max-width: 520px\) \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? "";
    expect(narrow).toMatch(/\.sa-grid, \.sa-grid--reply \{[^}]*grid-template-columns: minmax\(0, 1fr\)/);
  });

  it("floats only at the top of the page, away from the reply box", () => {
    expect(rule(".sa-floating")).toMatch(/position: fixed; top: 80px/);
  });
});

describe("the assist's look", () => {
  it.each([
    ["assist", "vite.content.config.ts"],
    ["popup", "vite.config.ts"],
  ])("carries the app's tokens into the %s, a shadow root included", async (_name, configFile) => {
    const built = await resolveConfig({ configFile }, "build");
    const { code } = await preprocessCSS(css, `${built.root}/src/panel.css`, built);
    expect(code).toMatch(/:root, :host \{[^}]*--color-accent: #/);
  });

  it("sets its titles in the app's heading face and its buttons in the body one", () => {
    expect(css).toContain('@import "../../../ui/src/tokens.css";');
    expect(tokens).toContain('--font-heading: "Zilla Slab"');
    expect(rule(".sa-tray__title")).toMatch(/font: 700 .* var\(--font-heading\)/);
    expect(rule(".sa-head__title")).toMatch(/font: 700 .* var\(--font-heading\)/);
    expect(rule("button")).toMatch(/font: 700 .* var\(--font-body\)/);
    expect(rule(".btn-primary")).toMatch(/color: #fff/);
  });
});
