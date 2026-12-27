import { useState } from "react";
import type { BoundingBox, Placement } from "../types";

const CENTRED_BOX: BoundingBox = [
  { x: 200, y: 150 },
  { x: 400, y: 150 },
  { x: 400, y: 350 },
  { x: 200, y: 350 },
];

interface Options {
  placements: Placement[];
  onChange: (placements: Placement[]) => void;
  knownColours: string[];
  /** How far a new or duplicated box lands from the one it copies. */
  offset: (box: BoundingBox) => { x: number; y: number };
}

/** A template's boxes: which one is selected, and `QuadEditor`'s controls for adding, copying,
 * deleting, reordering and captioning them. */
export function usePlacements({ placements, onChange, knownColours, offset }: Options) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const index = Math.max(
    0,
    placements.findIndex((p) => p.id === selectedId),
  );
  const selected = placements[index];
  const others = placements.filter((p) => p !== selected);

  function put(next: Placement[], select: Placement | undefined) {
    onChange(next);
    setSelectedId(select?.id ?? null);
  }
  function edit(at: number, change: Partial<Placement>) {
    onChange(placements.map((p, i) => (i === at ? { ...p, ...change } : p)));
  }
  function insert(at: number, placement: Omit<Placement, "id" | "bounding_box">) {
    const added = { ...placement, id: crypto.randomUUID(), bounding_box: besideSelected() };
    put([...placements.slice(0, at), added, ...placements.slice(at)], added);
  }
  function besideSelected(): BoundingBox {
    if (!selected) return CENTRED_BOX;
    const by = offset(selected.bounding_box);
    return selected.bounding_box.map((p) => ({ x: p.x + by.x, y: p.y + by.y })) as BoundingBox;
  }

  return {
    index,
    selected,
    select: (at: number) => setSelectedId(placements[at]?.id ?? null),
    onChangeBox: (at: number, bounding_box: BoundingBox) => edit(at, { bounding_box }),
    editing: {
      labels: placements.map((p) => p.colour),
      labelSuggestions: knownColours,
      onLabelChange: (at: number, colour: string) => edit(at, { colour }),
      onAddBox: () => insert(placements.length, { colour: "" }),
      onDuplicateSelected: () => selected && insert(index + 1, selected),
      onDeleteSelected: () => selected && put(others, placements[index - 1]),
      onBringSelectedToFront: () => selected && put([...others, selected], selected),
    },
  };
}
