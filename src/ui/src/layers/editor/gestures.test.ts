import { describe, expect, it } from "vitest";
import { newArt, newComponent, newImage, newShape, newText } from "../core/model";
import type { Component, Element, Layer, Resolved } from "../core/types";
import {
  aligned,
  canDrag,
  changesOf,
  type Drawn,
  handlesFor,
  moved,
  newLayersOn,
  type Surface,
} from "./gestures";

const AT = { x: 100, y: 200 };
const BOUND = "{listing.field.size}";
const text = { ...newText({ width: 300, fontSize: 48 }, AT), id: "text" };
const curved = { ...text, arc: 120 };
const shape = { ...newShape("rect", AT, { width: 200, height: 100 }), id: "shape" };
const image = { ...newImage("photo.png", AT), id: "image" };
const art = { ...newArt("sticker:heart", AT), id: "art" };
const copy = { ...newComponent({ id: "badge" }, AT, 0.5), id: "copy" };
const group: Resolved = {
  id: "copy",
  type: "group",
  ...AT,
  rotation: 0,
  scale: 0.5,
  width: 400,
  height: 200,
  children: [],
};

const CORNERS = ["bottom-left", "bottom-right", "top-left", "top-right"];
const SIDES = ["middle-left", "middle-right"];
const ALL = [...CORNERS, ...SIDES, "bottom-center", "top-center"];

it("moves layers by a step, and not along an axis that follows a reference", () => {
  expect(moved([copy, { ...shape, y: BOUND }], 10, -1)).toEqual({
    copy: { x: 110, y: 199 },
    shape: { x: 110 },
  });
});

describe("the handles a selection gets", () => {
  it.each<[string, Layer[], string[]]>([
    ["a straight text: its corners and its wrap width", [text], [...CORNERS, ...SIDES]],
    ["a text curved down", [{ ...text, arc: -1 }], CORNERS],
    ["a text with too little curve to draw", [{ ...text, arc: 0.5 }], [...CORNERS, ...SIDES]],
    ["a text whose curve follows a reference", [{ ...text, arc: BOUND }], CORNERS],
    ["a shape", [shape], ALL],
    ["a picture", [image], ALL],
    ["a sticker", [art], CORNERS],
    ["a component copy", [copy], CORNERS],
    ["two texts", [text, curved], ALL],
    ["one of every type", [text, shape, image, art, copy], ALL],
  ])("%s", (_name, layers, anchors) => {
    const handles = handlesFor(layers);
    expect([...handles.anchors].sort()).toEqual([...anchors].sort());
    expect(handles.rotate).toBe(true);
  });

  it.each([
    ["x", ["turn"]],
    ["y", ["turn"]],
    ["width", ["drag", "turn", "turn with others"]],
    ["height", ["drag", "turn", "turn with others"]],
    ["fontSize", ["drag", "turn", "turn with others"]],
    // With another layer it turns around their shared centre, which moves it.
    ["rotation", ["drag", "resize", "resize with others"]],
    ["fill", ["drag", "resize", "resize with others", "turn", "turn with others"]],
  ])("with %s bound to a reference, can still %j", (key, can) => {
    const layer = { ...shape, [key]: BOUND } as Element;
    const [alone, together] = [handlesFor([layer]), handlesFor([text, layer])];
    const allowed: [string, boolean][] = [
      ["drag", canDrag(layer)],
      ["resize", alone.anchors.length > 0],
      ["resize with others", together.anchors.length > 0],
      ["turn", alone.rotate],
      ["turn with others", together.rotate],
    ];
    expect(allowed.filter(([, allows]) => allows).map(([gesture]) => gesture)).toEqual(can);
  });

  it("gives a locked layer none", () => {
    expect(handlesFor([{ ...shape, locked: true }])).toMatchObject({ anchors: [], rotate: false });
  });
});

const still = (el: Element): Drawn => ({
  ...AT,
  rotation: 0,
  scaleX: Number(el.scaleX ?? 1),
  scaleY: Number(el.scaleY ?? 1),
  width: Number(el.width),
});

describe("what a finished gesture changes", () => {
  it.each<[string, Element, Partial<Drawn>, Partial<Layer>]>([
    ["a move", shape, { x: 130.5, y: 180 }, { x: 130.5, y: 180 }],
    ["a resize by a side", shape, { scaleX: 1.5 }, { width: 300, height: 100 }],
    ["a resize by the top", shape, { scaleY: 0.5 }, { width: 200, height: 50 }],
    ["a sticker's resize", art, { scaleX: 2, scaleY: 2 }, { width: 720, height: 720 }],
    ["a resize to nothing", shape, { scaleX: 0.001, scaleY: 0.001 }, { width: 8, height: 8 }],
    [
      "the resize of a layer with a scale of its own",
      { ...shape, scaleX: 0.5, scaleY: 2 },
      { scaleX: 1, scaleY: 3 },
      { width: 400, height: 150 },
    ],
    ["a text's new wrap width", text, { width: 180 }, { width: 180, fontSize: 48 }],
    [
      "a text's resize to nothing",
      text,
      { scaleX: 0.01, scaleY: 0.01 },
      { width: 40, fontSize: 6 },
    ],
    ["a small text's move", { ...text, width: 30, fontSize: 4 }, { x: 130 }, { x: 130 }],
    [
      "a turn, with the rounding it leaves",
      { ...shape, width: 466.67 },
      { rotation: 45, scaleX: 0.9999999999, scaleY: 1.0000000001 },
      { rotation: 45 },
    ],
    // Konva measures a curved text's path, not the layer's width.
    ["a curved text's move", curved, { x: 130, width: 0 }, { x: 130 }],
    [
      "a curved text's resize",
      curved,
      { scaleX: 1.5, scaleY: 1.5, width: 116 },
      { width: 450, fontSize: 72 },
    ],
  ])("%s", (_name, layer, drawn, changes) => {
    expect(changesOf(layer, layer, { ...still(layer), ...drawn })).toEqual({
      ...AT,
      rotation: 0,
      ...changes,
    });
  });

  it("gives a copy one scale, never a size, and leaves it alone when it only moved", () => {
    const drawn = { ...AT, rotation: 15, scaleX: 0.5, scaleY: 0.5, width: 0 };
    expect(changesOf(copy, group, drawn)).toEqual({ ...AT, rotation: 15 });
    expect(changesOf(copy, group, { ...drawn, scaleX: 0.75049 })).toEqual({
      ...AT,
      rotation: 15,
      scale: 0.75,
    });
  });

  it.each<[string, Element, string[]]>([
    ["x", shape, ["y", "rotation", "width", "height"]],
    ["y", shape, ["x", "rotation", "width", "height"]],
    ["rotation", shape, ["x", "y", "width", "height"]],
    ["width", shape, ["x", "y", "rotation", "height"]],
    ["height", shape, ["x", "y", "rotation", "width"]],
    ["fontSize", text, ["x", "y", "rotation", "width"]],
  ])("leaves %s alone when it follows a reference", (key, layer, changed) => {
    const bound = { ...layer, [key]: BOUND };
    const drawn = { x: 1, y: 2, rotation: 3, scaleX: 2, scaleY: 2, width: 300 };
    expect(Object.keys(changesOf(bound, layer, drawn)).sort()).toEqual([...changed].sort());
  });
});

describe("aligning a selection", () => {
  const layers = [text, { ...shape, x: 300, y: 500 }, { ...copy, x: 150, y: 250 }];

  it("puts every centre halfway between the outermost two", () => {
    expect(aligned(layers, "x")).toEqual({ text: { x: 200 }, shape: { x: 200 }, copy: { x: 200 } });
    expect(aligned(layers, "y")).toEqual({ text: { y: 350 }, shape: { y: 350 }, copy: { y: 350 } });
  });

  it("lines the others up with the locked ones, which stay", () => {
    const [first, ...others] = layers;
    const held = { ...first, locked: true } as Layer;
    expect(aligned([held, ...others], "x")).toEqual({ shape: { x: 100 }, copy: { x: 100 } });
  });

  it("is refused only along the axis where a layer follows a reference", () => {
    const bound = [...layers, { ...shape, x: BOUND } as Element];
    expect(aligned(bound, "x")).toBeNull();
    expect(aligned(bound, "y")).not.toBeNull();
  });
});

const MOCKUP: Surface = {
  size: { width: 2048, height: 2048 },
  visible: { x: 1000, y: 400, width: 500, height: 300 },
  component: false,
};
// Two ninths of the 900 px at which a part is as big as a layer.
const PART: Surface = {
  size: { width: 400, height: 200 },
  visible: { x: 0, y: 0, width: 400, height: 200 },
  component: true,
};
const WIDE = { width: 200, height: 100 };
const badge: Component = {
  id: "badge",
  name: "Badge",
  size: [800, 400],
  variables: [],
  elements: [],
};

describe("placing a new layer", () => {
  type Make = (on: ReturnType<typeof newLayersOn>) => Element;
  const start = { x: 30, y: 40 };

  it.each<[string, Make, Partial<Element>, Partial<Element>]>([
    [
      "the dock's text",
      (on) => on.plainText(),
      { text: "Your text", x: 1250, y: 550, fontSize: 110, width: 900 },
      { text: "Your text", x: 200, y: 100, fontSize: 60, width: 400 },
    ],
    ["a text where the seller clicked", (on) => on.plainText(start), start, start],
    [
      "a text style",
      (on) => on.styledText({ text: "BIG NEWS", fontSize: 150, letterSpacing: 9 }),
      { text: "BIG NEWS", x: 1250, y: 550, fontSize: 150, width: 900, letterSpacing: 9 },
      { text: "BIG NEWS", x: 200, y: 100, fontSize: 33, width: 200, letterSpacing: 2 },
    ],
  ])("%s", (_name, make, onMockup, onPart) => {
    expect(make(newLayersOn(MOCKUP))).toMatchObject(onMockup);
    expect(make(newLayersOn(PART))).toMatchObject(onPart);
  });

  const drawn = (width: number, height: number) => ({ ...start, width, height });
  const slip = drawn(4, 90);
  const boxOf = ({ x, y, width, height }: Element) => [x, y, width, height];
  it.each<[string, Make, number[], number[]]>([
    ["a picture", (on) => on.image("a.png", WIDE), [1250, 550, 700, 350], [200, 100, 156, 78]],
    ["a sticker", (on) => on.sticker("a.png", WIDE), [1250, 550, 360, 180], [200, 100, 80, 40]],
    ["a click", (on) => on.shape("ellipse", start, null), [30, 40, 500, 500], [30, 40, 111, 111]],
    ["a slip", (on) => on.shape("rect", start, slip), [30, 40, 500, 320], [30, 40, 111, 71]],
  ])("%s", (_name, make, onMockup, onPart) => {
    expect(boxOf(make(newLayersOn(MOCKUP)))).toEqual(onMockup);
    expect(boxOf(make(newLayersOn(PART)))).toEqual(onPart);
  });

  it.each([
    ["at the size drawn", "star", drawn(100.4, 60), [80.2, 70, 100, 60]],
    ["never flat", "rect", drawn(100, 0), [80, 40, 100, 8]],
    ["a level line with room to be pressed", "line", drawn(200, 0), [130, 40, 200, 24]],
  ])("a drawn shape, %s", (_name, shape, box, placed) => {
    for (const surface of [MOCKUP, PART]) {
      expect(boxOf(newLayersOn(surface).shape(shape, start, box))).toEqual(placed);
    }
  });

  it("keeps a layer's size on a component's canvas as big as a picture's", () => {
    const large = newLayersOn({ ...PART, size: { width: 1200, height: 900 } });
    expect(large.sticker("a.png", WIDE)).toMatchObject({ width: 360, height: 180 });
  });

  it.each<[string, [number, number], number]>([
    ["shrunk to a third of the picture", [800, 400], 0.82],
    ["never enlarged", [160, 160], 1],
  ])("a component copy, towards the bottom right, %s", (_name, size, scale) => {
    const copied = newLayersOn(MOCKUP).copy({ ...badge, size });
    expect(copied).toMatchObject({ type: "component", component: "badge", x: 1360, y: 616, scale });
  });
});
