import { act, renderHook } from "@testing-library/react";
import { useState } from "react";
import { expect, it } from "vitest";
import type { BoundingBox, Placement } from "../types";
import { usePlacements } from "./usePlacements";

const boxAt = (x: number): BoundingBox => [
  { x, y: 0 },
  { x: x + 10, y: 0 },
  { x: x + 10, y: 10 },
  { x, y: 10 },
];
const placed = (id: string, x: number): Placement => ({
  id,
  colour: id,
  bounding_box: boxAt(x),
});

function boxes(start: Placement[]) {
  const { result } = renderHook(() => {
    const [placements, onChange] = useState(start);
    const offset = () => ({ x: 100, y: 0 });
    return { placements, ...usePlacements({ placements, onChange, knownColours: [], offset }) };
  });
  const run = (step: (now: typeof result.current) => void) => act(() => step(result.current));
  const colours = () => result.current.placements.map(({ colour }) => colour);
  return { now: () => result.current, run, colours };
}

it("adds an unnamed box beside the selected one, copies it and brings it forward", () => {
  const { now, run, colours } = boxes([placed("a", 0), placed("b", 50)]);
  run(({ editing }) => editing.onAddBox());
  expect(now().selected).toMatchObject({ colour: "", bounding_box: boxAt(100) });
  run(({ select }) => select(0));
  run(({ editing }) => editing.onDuplicateSelected());
  expect(colours()).toEqual(["a", "a", "b", ""]);
  expect([now().index, now().selected?.bounding_box]).toEqual([1, boxAt(100)]);
  run(({ editing }) => editing.onBringSelectedToFront());
  expect([colours(), now().index]).toEqual([["a", "b", "", "a"], 3]);
});

it("selects the box before a deleted one, and starts again in the middle once none is left", () => {
  const { now, run, colours } = boxes([placed("a", 0), placed("b", 50), placed("c", 90)]);
  run(({ select }) => select(2));
  run(({ editing }) => editing.onDeleteSelected());
  expect([colours(), now().index]).toEqual([["a", "b"], 1]);
  run(({ editing }) => editing.onDeleteSelected());
  run(({ editing }) => editing.onDeleteSelected());
  expect(now().placements).toEqual([]);
  run(({ editing }) => editing.onAddBox());
  expect(now().selected?.bounding_box[0]).toEqual({ x: 200, y: 150 });
});
