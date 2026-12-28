import { expect, it } from "vitest";
import { filesOfTheApp } from "../../appFiles";

it("the files a device keeps are every page's code and styles, and not the simulator's", () => {
  const css = (...names: string[]) => ({ importedCss: new Set(names) });
  const bundle = {
    "assets/main.js": {
      imports: ["assets/libraries.js"],
      dynamicImports: ["assets/Review.js"],
      viteMetadata: css("assets/main.css"),
    },
    "assets/libraries.js": {},
    "assets/main.css": {},
    "assets/Review.js": { imports: ["assets/main.js"], viteMetadata: css("assets/Review.css") },
    "assets/Review.css": {},
    "assets/font.woff2": {},
    "assets/simulator.js": { imports: ["assets/libraries.js"] },
  };

  expect(filesOfTheApp(`<script src="/assets/main.js"></script>`, bundle)).toEqual([
    "assets/Review.css",
    "assets/Review.js",
    "assets/libraries.js",
    "assets/main.css",
    "assets/main.js",
  ]);
});
