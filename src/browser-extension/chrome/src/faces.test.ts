import { afterEach, expect, it, vi } from "vitest";
import { addFaces } from "./faces";
import tokens from "../../../ui/src/tokens.css?raw";

afterEach(() => vi.unstubAllGlobals());

it("gives the page every face the app's tokens name, from the bundle", () => {
  const added: { family: string; weight?: string; bytes: Uint8Array }[] = [];
  vi.stubGlobal(
    "FontFace",
    class {
      weight: string | undefined;
      constructor(
        readonly family: string,
        readonly bytes: Uint8Array,
        options: FontFaceDescriptors,
      ) {
        this.weight = options.weight;
      }
    },
  );
  addFaces({ add: (face: never) => added.push(face) } as unknown as FontFaceSet);

  expect(added.map(({ family, weight }) => `${family} ${weight}`)).toEqual([
    "Zilla Slab 700",
    "Figtree 400",
    "Figtree 600",
    "Figtree 700",
  ]);
  for (const { family, bytes } of added) {
    expect(tokens).toContain(`"${family}"`);
    expect(String.fromCharCode(...bytes.slice(0, 4))).toBe("wOF2");
  }
});
