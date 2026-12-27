import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as calibrator from "../api/calibrator";
import { fakeCalibrator } from "../test/calibrator";
import * as preparation from "../api/preparation";
import { PREVIEW_DEBOUNCE_MS } from "../hooks/usePreview";
import { BOX, MARIGOLD, READY, SINGLE } from "../test/marigold";
import { must } from "../test/helpers";
import type { Renderer, TemplateConfigState } from "../types";
import { MarigoldEditor } from "./MarigoldEditor";

beforeEach(() => {
  fakeCalibrator().listDesigns.mockResolvedValue([]);
  vi.spyOn(preparation, "getMaskHistory").mockResolvedValue({
    checksum: "mask",
    undo_count: 0,
    strokes: [],
  });
  vi.spyOn(calibrator, "renderPreview").mockResolvedValue("blob:full");
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const MATRIX = {
  kind: "colour-matrix" as const,
  labels: [],
  bounding_box: BOX,
  renderer: MARIGOLD,
};
const MULTIPLE: TemplateConfigState = {
  kind: "multiple",
  labels: [],
  colour_coverage: "exact",
  placements: [
    { id: "first", colour: "black", bounding_box: BOX },
    { id: "second", colour: "white", bounding_box: BOX },
  ],
  renderer: MARIGOLD,
};
const MULTIPLE_READY = {
  ...READY,
  placements: ["first", "second"].map((placement_id) => ({
    placement_id,
    mask_available: true,
    mask_reason: null,
    undo_count: 0,
  })),
};

function setup(
  config: TemplateConfigState = SINGLE,
  ready: preparation.Preparation = READY,
  colours = ["black", "white"],
) {
  let current: TemplateConfigState = config;
  let edits: preparation.MaskEdit[] = [];
  function Harness() {
    const [value, setValue] = useState(config);
    const [mask, setMask] = useState<preparation.MaskEdit[]>([]);
    return (
      <MarigoldEditor
        templateName="tee"
        config={{ ...value, renderer: value.renderer as Extract<Renderer, { type: "marigold" }> }}
        savedConfig={config}
        space={[400, 200]}
        colours={colours}
        knownColours={["black", "white"]}
        design="bundled-grid"
        onDesignChange={vi.fn()}
        onChange={(next) => {
          current = next;
          setValue(next);
        }}
        preparation={ready}
        rendererControls={<span>Renderer controls</span>}
        maskEdits={mask}
        onMaskEdits={(next) => {
          edits = next;
          setMask(next);
        }}
        onPrepare={vi.fn()}
      />
    );
  }
  const { container } = render(<Harness />);
  fireEvent.load(photo());
  return {
    container,
    config: () => current,
    edits: () => edits,
    placements: () =>
      current.kind === "multiple" ? current.placements.map((placement) => placement.id) : [],
    boxes: () => [...container.querySelectorAll(".quad-editor__box")],
  };
}

const photo = () => screen.getByAltText("Rendered preview");
const press = (name: string, role = "button") => fireEvent.click(screen.getByRole(role, { name }));
const pickColour = (value: string) =>
  fireEvent.change(screen.getByRole("combobox", { name: "Colour" }), { target: { value } });
const brushes = () => screen.queryByRole("toolbar", { name: "Mask brushes" });
const escape = (from: Element = document.body) => fireEvent.keyDown(from, { key: "Escape" });

/** Starts Edit mask, the photo drawn at half its size, and answers a brush over it. */
function editMask(container: HTMLElement) {
  Object.assign(must(container.querySelector("svg.quad-editor__overlay")), {
    getScreenCTM: () => ({ inverse: () => ({}) }),
    createSVGPoint: () => ({
      x: 0,
      y: 0,
      matrixTransform() {
        return { x: this.x * 2, y: this.y * 2 };
      },
    }),
  });
  press("Edit mask");
  const area = screen.getByLabelText("Mask drawing area");
  return {
    area,
    draw: (...points: [x: number, y: number][]) =>
      points.forEach(([clientX, clientY], i) =>
        i === 0
          ? fireEvent.pointerDown(area, { clientX, clientY, button: 0 })
          : fireEvent.pointerMove(area, { clientX, clientY }),
      ),
  };
}
const stroke = (...points: [x: number, y: number][]) => ({
  type: "stroke",
  mode: "mask",
  diameter_px: 24,
  points,
});

describe("MarigoldEditor", () => {
  it("keeps the saved single colour without showing a garment colour field", () => {
    const view = setup({ ...SINGLE, colour: "navy" });
    expect(screen.queryByLabelText("Garment colour (optional)")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Fabric texture"), { target: { value: "62" } });
    expect(view.config()).toMatchObject({ colour: "navy" });
  });

  it("calibrates locally without making a render request and hides only box chrome", () => {
    const { container, boxes } = setup();
    expect(calibrator.renderPreview).not.toHaveBeenCalled();
    const design = () => container.querySelector("foreignObject img");
    expect(design()).toHaveAttribute("src", "/api/designs/bundled-grid/image");
    press("Show design box", "switch");
    expect(boxes()).toHaveLength(0);
    expect(design()).toBeInTheDocument();
  });

  it("docks only Edit mask until editing starts, then the brushes and Done", () => {
    setup();
    expect(brushes()).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();
    press("Edit mask");
    const dock = within(must(brushes()));
    expect(dock.getByRole("button", { name: "Undo brush stroke" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit mask" })).not.toBeInTheDocument();
    fireEvent.click(dock.getByRole("button", { name: "Done" }));
    expect(screen.getByRole("button", { name: "Edit mask" })).toBeInTheDocument();
  });

  it("keeps whole photo-coordinate strokes on Done and Escape; Undo and Reset change only the mask", () => {
    const view = setup();
    const { area, draw } = editMask(view.container);
    draw([20, 25], [30, 35]);
    fireEvent.pointerUp(area);
    const operations = [stroke([40, 50], [60, 70])];
    expect(view.edits()).toEqual([{ placement_id: null, operations }]);
    press("Done");
    expect(screen.queryByText("Red = hidden print")).not.toBeInTheDocument();
    press("Edit mask");
    escape();
    expect(brushes()).not.toBeInTheDocument();
    expect(view.edits()[0]?.operations).toHaveLength(1);
    press("Edit mask");
    press("Undo brush stroke");
    expect(view.edits()[0]?.operations.at(-1)).toEqual({ type: "undo" });
    expect(screen.getByRole("button", { name: "Undo brush stroke" })).toBeDisabled();
    press("Reset mask");
    expect(view.edits()[0]?.operations.at(-1)).toEqual({ type: "reset" });
    expect(view.config()).toEqual(SINGLE);
  });

  it("commits complete cancelled and Escape-ended gestures once", () => {
    const view = setup();
    const { area, draw } = editMask(view.container);
    draw([20, 25], [30, 35]);
    fireEvent.pointerCancel(area);
    fireEvent.lostPointerCapture(area);
    expect(view.edits()[0]?.operations).toHaveLength(1);
    draw([40, 25], [45, 30]);
    escape();
    expect(view.edits()[0]?.operations.slice(1)).toEqual([stroke([80, 50], [90, 60])]);
    expect(brushes()).not.toBeInTheDocument();
  });

  it("shows a persisted stroke checkpoint immediately when Undo is drafted", async () => {
    const operation = {
      type: "stroke" as const,
      mode: "mask" as const,
      diameter_px: 10,
      points: [[20, 20]] as [number, number][],
    };
    vi.mocked(preparation.getMaskHistory).mockResolvedValue({
      checksum: "mask",
      undo_count: 1,
      strokes: [{ before: "previouspng", operation }],
    });
    const placements = [{ ...must(READY.placements[0]), undo_count: 1 }];
    const { container } = setup(SINGLE, { ...READY, placements });
    await waitFor(() => expect(preparation.getMaskHistory).toHaveBeenCalled());
    await act(async () => {});
    press("Edit mask");
    press("Undo brush stroke");
    const before = "data:image/png;base64,previouspng";
    expect(container.querySelector("mask image")).toHaveAttribute("href", before);
  });

  describe("on several placements", () => {
    it("keeps stable placement IDs when duplicated, reordered and removed", () => {
      const { container, placements, boxes } = setup(MULTIPLE, MULTIPLE_READY);
      fireEvent.contextMenu(must(boxes()[0]));
      fireEvent.click(screen.getByText("Duplicate"));
      const copy = placements()[1];
      expect(placements()).toEqual(["first", expect.any(String), "second"]);
      expect(copy).not.toBe("first");
      fireEvent.contextMenu(must(boxes()[1]));
      fireEvent.click(screen.getByText("Bring to front"));
      expect(placements()).toEqual(["first", "second", copy]);
      fireEvent.keyDown(must(container.querySelector(".quad-editor")), { key: "Delete" });
      expect(placements()).toEqual(["first", "second"]);
    });

    it("has one drawing area and assigns a stroke to the selected stable ID", () => {
      const view = setup(MULTIPLE, MULTIPLE_READY);
      fireEvent.click(must(view.boxes()[1]));
      const { area, draw } = editMask(view.container);
      expect(view.container.querySelectorAll('[aria-label="Mask drawing area"]')).toHaveLength(1);
      draw([250, 250]);
      fireEvent.pointerUp(area);
      const edits = [{ placement_id: "second", operations: [stroke([399, 199])] }];
      expect(view.edits()).toEqual(edits);
      escape(must(brushes()));
      expect(brushes()).not.toBeInTheDocument();
      expect(view.edits()).toEqual(edits);
    });

    it("keeps an interrupted stroke on its starting placement when selection changes", () => {
      const view = setup(MULTIPLE, MULTIPLE_READY);
      editMask(view.container).draw([20, 25], [30, 35]);
      press("white");
      const operations = [stroke([40, 50], [60, 70])];
      expect(view.edits()).toEqual([{ placement_id: "first", operations }]);
      expect(screen.queryByLabelText("Mask drawing area")).not.toBeInTheDocument();
    });
  });

  it("browses colour photos when composition is unavailable without editing shared preparation", async () => {
    vi.mocked(calibrator.renderPreview).mockRejectedValue(new Error("Prepare first"));
    const view = setup(MATRIX);
    expect(screen.queryByText(/Main photo/)).not.toBeInTheDocument();
    expect(photo()).toHaveAttribute("src", "/api/files/templates/tee/black");
    pickColour("white");
    const white = expect.objectContaining({ colour: "white" });
    const asked = ["tee", white, "bundled-grid", "editor"];
    await waitFor(() => expect(calibrator.renderPreview).toHaveBeenCalledWith(...asked));
    expect(photo()).toHaveAttribute("src", "/api/files/templates/tee/white");
    expect(view.config()).toEqual(MATRIX);
    expect(view.edits()).toEqual([]);
  });

  it("composites the selected colour and still renders every colour in Preview", async () => {
    vi.mocked(calibrator.renderPreview).mockImplementation(
      async (_name, body) => "blob:" + ("colour" in body ? body.colour : "scene"),
    );
    const view = setup(MATRIX);
    await waitFor(() => expect(photo()).toHaveAttribute("src", "blob:black"));
    pickColour("white");
    await waitFor(() => expect(photo()).toHaveAttribute("src", "blob:white"));
    expect(view.config()).toEqual(MATRIX);
    press("Preview", "tab");
    const full = (colour: string) => [
      "tee",
      expect.objectContaining({ colour }),
      "bundled-grid",
      "full",
    ];
    await waitFor(() => expect(calibrator.renderPreview).toHaveBeenCalledWith(...full("black")));
    expect(calibrator.renderPreview).toHaveBeenCalledWith(...full("white"));
    expect(screen.queryByRole("combobox", { name: "Colour" })).not.toBeInTheDocument();
  });

  it.each([
    ["a set with no colours", MATRIX, []],
    ["a set with one", MATRIX, ["black"]],
    ["a single scene", SINGLE, undefined],
  ])("offers no colour choice for %s", (_, config, colours) => {
    setup(config, READY, colours);
    expect(screen.queryByRole("combobox", { name: "Colour" })).not.toBeInTheDocument();
  });

  it("allows unsaved appearance preview but blocks unsaved mask edits", async () => {
    const view = setup();
    fireEvent.change(screen.getByLabelText("Fabric texture"), { target: { value: "60" } });
    press("Preview", "tab");
    await waitFor(() => expect(calibrator.renderPreview).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("button", { name: "Re-render" })).toBeEnabled();
    press("Calibrate", "tab");
    press("Edit mask");
    press("Reset mask");
    press("Preview", "tab");
    expect(screen.getByRole("button", { name: "Re-render" })).toBeDisabled();
    expect(view.edits()).toHaveLength(1);
  });

  it("blocks full-quality Preview with missing maps while allowing transient editor frames", async () => {
    vi.useFakeTimers();
    const message = "Prepare the template first.";
    const maps = { can_render: false, state: "needs_preparation" as const, message };
    setup(SINGLE, { ...READY, maps: { ...READY.maps, ...maps } });
    press("Preview", "tab");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PREVIEW_DEBOUNCE_MS);
    });
    const sizes = vi.mocked(calibrator.renderPreview).mock.calls.map(([, , , size]) => size);
    expect(sizes).toEqual(["editor"]);
    expect(screen.getByText(message)).toBeInTheDocument();
  });

  it("refuses an automatic full preview from Photo warp not-required status", async () => {
    setup(SINGLE, { ...READY, maps: { state: "not_required", can_render: true } });
    await act(async () => {});
    expect(calibrator.renderPreview).not.toHaveBeenCalled();
  });
});
