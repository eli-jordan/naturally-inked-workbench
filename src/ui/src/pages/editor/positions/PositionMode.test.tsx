import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as calibrator from "../../../api/calibrator";
import { fakeCalibrator } from "../../../test/calibrator";
import type { PreparationJob } from "../../../api/preparation";
import { serveSettings, workspaceSettings } from "../../../test/settings";
import { listingDetail, fakeListings } from "../../../test/listings";
import type { ListingDetail, TemplateConfigState, TemplateSummary } from "../../../types";
import { must } from "../../../test/helpers";
import { drag as fingerDrag, onPhone } from "../../../test/touch";
import { ImagesTab } from "../ImagesTab";
import { type LiveRenderer, createLiveRenderer } from "./liveRenderer";
import { READINESS_POLL_MS } from "./usePositionReadiness";
import { type Pose, type Quad, compose, decompose } from "./pose";

// jsdom has no WebGL. The shader itself runs in the browser layer.
vi.mock("./liveRenderer", () => ({ createLiveRenderer: vi.fn() }));

/**
 * Position mode on the Listing Images preview pane (interactions: *Entry and
 * the Adjust position switch*, *Adjusting*, *Multiple templates*, *Position
 * outside the limits*). The stage's rectangle is the photo's own size here,
 * so a pointer's client coordinates are photo pixels.
 */

const W = 480;
const H = 576;
/** An upright box from its top-left to its bottom-right corner. */
function rect(left: number, top: number, right: number, bottom: number): Quad {
  return [
    { x: left, y: top },
    { x: right, y: top },
    { x: right, y: bottom },
    { x: left, y: bottom },
  ];
}
const FOLDED_BOX = rect(100, 100, 300, 400);
const LEFT = rect(40, 100, 180, 300);
const RIGHT = rect(280, 100, 420, 300);

const photoWarp = {
  type: "photo-warp",
  config: { shade: { enabled: true, blend: "soft-light", opacity: 0.6 } },
} as TemplateConfigState["renderer"];

const CONFIGS: Record<string, TemplateConfigState> = {
  folded: { kind: "colour-matrix", labels: [], bounding_box: FOLDED_BOX, renderer: photoWarp },
  pair: {
    kind: "multiple",
    labels: [],
    colour_coverage: "exact",
    placements: [
      { id: "left-shirt", colour: "black", bounding_box: LEFT },
      { id: "right-shirt", colour: "white", bounding_box: RIGHT },
    ],
    renderer: photoWarp,
  } as TemplateConfigState,
  glossy: {
    kind: "single",
    labels: [],
    bounding_box: FOLDED_BOX,
    renderer: { type: "marigold" } as TemplateConfigState["renderer"],
  },
};

function summary(name: string): TemplateSummary {
  return {
    name,
    kind: must(CONFIGS[name]).kind,
    colours: ["black", "white"],
    photos: [],
    has_config: true,
    labels: [],
    status: "calibrated",
    status_reason: null,
    width: W,
    height: H,
    renderer: must(CONFIGS[name]).renderer.type,
  };
}

const LIMITS = { scale: { min: 0.8, max: 1.1 }, offset: 0.1, rotation: 15 };

const SIZE_CHART = {
  name: "size-chart.png",
  file: "common-media/size-chart.png",
  ref: "common-media/size-chart.png",
  kind: "image",
} as const;

function detail(over: Partial<ListingDetail> = {}): ListingDetail {
  return listingDetail({
    colors: ["black", "white"],
    design_content_hash: "d1",
    media: [
      { template: "folded", colour: "black" },
      { template: "folded", colour: "white" },
      { template: "pair", colour: null },
      { template: "glossy", colour: null },
      "common-media/size-chart.png",
    ],
    ...over,
  });
}

/** `box` with its design moved by `pose`; the rest of the pose is the template's. */
const posed = (box: Quad, pose: Partial<Pose>) => ({
  bounding_box: compose(box, { scale: 1, offsetX: 0, offsetY: 0, rotation: 0, ...pose }),
});
const folded = (pose: Partial<Pose>) =>
  detail({ template_positions: { folded: posed(FOLDED_BOX, pose) } });

beforeEach(() => {
  vi.mocked(createLiveRenderer).mockReturnValue(null);
  fakeListings();
  fakeCalibrator().listTemplates.mockResolvedValue(Object.keys(CONFIGS).map(summary));
  vi.spyOn(calibrator, "getTemplateConfig").mockImplementation((name) =>
    Promise.resolve({ config: must(CONFIGS[name]), modifiedAt: "", revision: "r1" }),
  );
  serveSettings(workspaceSettings({ template_positions: LIMITS }));
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, W, H));
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function mount(listing: ListingDetail = detail()) {
  const onUpdate = vi.fn<(patch: Partial<ListingDetail>) => void>();
  const onFlush = vi.fn(() => Promise.resolve());
  const tab = (shown: ListingDetail) => (
    <ImagesTab detail={shown} onUpdate={onUpdate} onFlush={onFlush} />
  );
  const { rerender, unmount } = render(tab(listing));
  return { onUpdate, onFlush, unmount, rerender: (next: ListingDetail) => rerender(tab(next)) };
}

async function selectTile(label: string) {
  const reel = document.querySelector<HTMLElement>(".reel__track");
  if (reel === null) throw new Error("no reel");
  fireEvent.click(await within(reel).findByRole("img", { name: label }));
}

/** The picture the preview pane is showing, whichever element draws it. */
function stagePicture(): string | null {
  const stage = document.querySelector(".preview-stage");
  const img = stage?.querySelector("img");
  return img?.getAttribute("src") ?? stage?.querySelector("image")?.getAttribute("href") ?? null;
}

const adjustSwitch = () => screen.findByRole("switch", { name: "Adjust position" });
const adjusting = async () => (await adjustSwitch()).getAttribute("aria-checked") === "true";
const BOX = { name: /position — drag to move/ };

async function adjust(label: string) {
  await selectTile(label);
  fireEvent.click(await adjustSwitch());
  return screen.findByRole("button", BOX);
}

/** A pointer pressed on `target` at `from`, then moved through `moves`. */
function drag(target: Element, from: [number, number], ...moves: [number, number][]) {
  fireEvent.pointerDown(target, { clientX: from[0], clientY: from[1], pointerId: 1, button: 0 });
  for (const [x, y] of moves) {
    fireEvent.pointerMove(target, { clientX: x, clientY: y, pointerId: 1 });
  }
}

function release(target: Element, [x, y]: [number, number]) {
  fireEvent.pointerUp(target, { clientX: x, clientY: y, pointerId: 1 });
}

/** One arrow-key nudge, run past its debounce on fake timers. */
function nudge(box: HTMLElement, key: string) {
  vi.useFakeTimers();
  fireEvent.keyDown(box, { key });
  act(() => vi.advanceTimersByTime(400));
}

/** The pose the last save wrote for `template` (or a placement of it), over what it leaves alone. */
function expectSaved(
  onUpdate: ReturnType<typeof mount>["onUpdate"],
  pose: Partial<Pose>,
  box = FOLDED_BOX,
  path = ["folded"],
) {
  const saved = path.reduce<unknown>(
    (at, key) => (at as Record<string, unknown>)[key],
    onUpdate.mock.lastCall?.[0].template_positions,
  );
  const written = decompose(box, (saved as { bounding_box: Quad }).bounding_box).pose;
  for (const [key, value] of Object.entries(pose))
    expect(written[key as keyof Pose], key).toBeCloseTo(value, 6);
}

describe("the Adjust position switch", () => {
  it("is offered for every template, off on each until pressed, and never for a file", async () => {
    fakeListings().listCommonMedia.mockResolvedValue([SIZE_CHART]);
    mount();
    await selectTile("folded · black");
    expect(await adjusting()).toBe(false);
    expect(screen.queryByRole("button", BOX)).toBeNull();
    expect(document.querySelector(".tp-overlay")).toBeNull();
    expect(screen.queryAllByLabelText("Drag to resize")).toHaveLength(0);
    fireEvent.click(await adjustSwitch());
    expect(await adjusting()).toBe(true);
    await selectTile("folded · white");
    expect(await adjusting()).toBe(false);
    await selectTile("glossy");
    expect(await adjusting()).toBe(false);
    await selectTile("size-chart");
    await waitFor(() =>
      expect(screen.queryByRole("switch", { name: "Adjust position" })).toBeNull(),
    );
  });

  describe("on the image the tab was opened on", () => {
    function open(template: string, colour: string | null) {
      const media = [
        { template: "folded", colour: "black" },
        { template, colour, id: "asked" },
      ];
      const opensOn = { image: "asked", visit: "one" };
      render(<ImagesTab detail={detail({ media })} onUpdate={vi.fn()} opensOn={opensOn} />);
    }

    it("is on from the start, until another image or a press turns it off", async () => {
      open("folded", "white");
      expect(await adjusting()).toBe(true);
      await selectTile("folded · black");
      expect(await adjusting()).toBe(false);
      await selectTile("folded · white");
      expect(await adjusting()).toBe(true);
      fireEvent.click(await adjustSwitch());
      expect(await adjusting()).toBe(false);
      await selectTile("folded · black");
      await selectTile("folded · white");
      expect(await adjusting()).toBe(false);
    });

    it("waits for a template that is still being prepared", async () => {
      fakeCalibrator().getPositionReadiness.mockResolvedValue({ ready: false, preparing: true });
      open("glossy", null);
      const control = await adjustSwitch();
      await waitFor(() => expect(control).toHaveAttribute("aria-checked", "false"));
      expect(control).toHaveAttribute("aria-disabled", "true");
    });
  });

  it("shows the composite of the saved listing, signed by the saved position", async () => {
    const { rerender } = mount();
    await selectTile("folded · black");
    const before = stagePicture();
    expect(before).toContain("scene-preview");
    rerender({ ...folded({ scale: 0.9 }), modified_at: "2026-09-17T10:05:00Z" });
    expect(stagePicture()).not.toEqual(before);
  });
});

describe("a Marigold template not ready for positions", () => {
  const ready = { ready: true, preparing: false };
  const preparing = { ready: false, preparing: true };
  const note = "This template is being prepared. Adjusting will be available soon.";
  const poll = () => act(() => vi.advanceTimersByTimeAsync(READINESS_POLL_MS));

  beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }));

  async function refusedSwitch() {
    mount();
    await selectTile("glossy");
    const control = await adjustSwitch();
    await waitFor(() => expect(control).toHaveAttribute("aria-disabled", "true"));
    fireEvent.click(control);
    return control;
  }

  it("stays off and says why while preparation runs, then works once it is ready", async () => {
    const { getPositionReadiness, queueCoverage } = fakeCalibrator();
    getPositionReadiness.mockResolvedValue(preparing);
    const control = await refusedSwitch();
    expect(await screen.findByText(note)).toBeInTheDocument();
    expect(await adjusting()).toBe(false);
    expect(screen.queryByRole("button", BOX)).toBeNull();
    expect(queueCoverage).not.toHaveBeenCalled();

    getPositionReadiness.mockResolvedValue(ready);
    await poll();
    await waitFor(() => expect(control).not.toHaveAttribute("aria-disabled"));
    expect(screen.queryByText(note)).toBeNull();
    fireEvent.click(control);
    expect(await adjusting()).toBe(true);
  });

  it.each([
    ["starts the preparation it waits for", { id: "job" } as PreparationJob, note],
    ["says so when the preparation cannot start", null, /could not start/],
  ])("%s when nothing is running", async (_, job, says) => {
    fakeCalibrator().getPositionReadiness.mockResolvedValue({ ready: false, preparing: false });
    fakeCalibrator().queueCoverage.mockResolvedValue(job);
    await refusedSwitch();
    expect(await screen.findByText(says)).toBeInTheDocument();
    expect(fakeCalibrator().queueCoverage).toHaveBeenCalledExactlyOnceWith("glossy");
  });

  it("lets the switch work when the template's status cannot be read", async () => {
    const read = fakeCalibrator().getPositionReadiness.mockRejectedValue(new Error("offline"));
    mount();
    await selectTile("glossy");
    const control = await adjustSwitch();
    await waitFor(() => expect(read).toHaveBeenCalled());
    await act(async () => undefined);
    fireEvent.click(control);
    expect(await adjusting()).toBe(true);
    expect(screen.queryByText(note)).toBeNull();
  });

  it.each([
    ["shows a placeholder while it is prepared, then tries it again", preparing],
    ["says so when nothing is being prepared", ready],
  ])(
    "a picture it cannot load: %s",
    async (_, now) => {
      const read = fakeCalibrator().getPositionReadiness.mockResolvedValue(ready);
      mount();
      await selectTile("glossy");
      await adjustSwitch();
      read.mockResolvedValue(now);
      fireEvent.error(must(document.querySelector(".preview-stage img")));
      if (now.ready) {
        expect(await screen.findByText("This picture could not load")).toBeInTheDocument();
        return;
      }
      const waits = "This picture will appear when preparation finishes";
      expect(await screen.findByText(waits)).toBeInTheDocument();
      read.mockResolvedValue(ready);
      await poll();
      await waitFor(() => expect(stagePicture()).not.toBeNull());
    },
    8000,
  );
});

describe("adjusting a position", () => {
  it("shows handles, no ghost or Reset, and saves a move once, on pointer release", async () => {
    const { onUpdate, onFlush } = mount();
    const box = await adjust("folded · black");
    expect(screen.getAllByLabelText("Drag to resize")).toHaveLength(4);
    expect(document.querySelector(".tp-ghost")).toBeNull();
    expect(screen.queryByRole("button", { name: "Reset to template" })).toBeNull();
    expect(screen.getByText("Applies to all 2 folded colours in this listing")).toBeInTheDocument();

    drag(box, [200, 250], [210, 250], [220, 235]);
    expect(onUpdate).not.toHaveBeenCalled();
    expect(document.querySelector(".tp-overlay")).not.toBeNull();
    release(box, [220, 235]);
    expect(onUpdate).toHaveBeenCalledTimes(1);
    expect(onFlush).toHaveBeenCalledTimes(1);
    expectSaved(onUpdate, { offsetX: 0.1, offsetY: -0.05 });
  });

  it.each([
    [
      "resizes from a corner up to the limit",
      "Drag to resize",
      [300, 400],
      [400, 550],
      { scale: 1.1 },
    ],
    // 20 px right of the centre and 150 px above it: 7.59 degrees, rounded to 8.
    ["tilts in whole degrees", "Drag to tilt", [200, 80], [220, 100], { rotation: 8 }],
  ] as [string, string, [number, number], [number, number], Partial<Pose>][])(
    "%s",
    async (_, label, from, to, pose) => {
      const { onUpdate } = mount();
      await adjust("folded · black");
      const handles = screen.getAllByLabelText(label);
      const handle = must(handles[2] ?? handles[0]);
      drag(handle, from, to);
      release(handle, to);
      expectSaved(onUpdate, pose);
    },
  );

  it("saves arrow-key nudges once, after their debounce or when the tab closes", async () => {
    const { onUpdate, onFlush, unmount } = mount();
    const box = await adjust("folded · black");
    vi.useFakeTimers();
    fireEvent.keyDown(box, { key: "ArrowRight" });
    fireEvent.keyDown(box, { key: "ArrowRight" });
    fireEvent.keyDown(box, { key: "ArrowDown", shiftKey: true });
    expect(onUpdate).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(400));
    expect(onUpdate).toHaveBeenCalledTimes(1);
    expectSaved(onUpdate, { offsetX: 0.02, offsetY: 0.05 });

    fireEvent.keyDown(box, { key: "ArrowLeft" });
    unmount();
    act(() => vi.advanceTimersByTime(400));
    expect(onUpdate).toHaveBeenCalledTimes(2);
    expect(onFlush).toHaveBeenCalledTimes(2);
    expectSaved(onUpdate, { offsetX: -0.01 });
  });

  it("writes the template's own box as no entry", async () => {
    const { onUpdate } = mount(folded({ offsetX: 0.01 }));
    nudge(await adjust("folded · black"), "ArrowLeft");
    expect(onUpdate).toHaveBeenCalledWith({ template_positions: null });
  });

  it("shows the ghost and resets to the template by removing the entry", async () => {
    const pair = { placements: {} };
    const moved = posed(FOLDED_BOX, { scale: 0.9, offsetX: 0.05, rotation: 4 });
    const { onUpdate, onFlush } = mount(detail({ template_positions: { folded: moved, pair } }));
    await adjust("folded · black");
    expect(document.querySelector(".tp-ghost")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Reset to template" }));
    expect(onUpdate).toHaveBeenCalledWith({ template_positions: { pair } });
    expect(onFlush).toHaveBeenCalled();
  });
});

describe("the live scene", () => {
  const live = () => document.querySelector(".tp-live--on");

  // jsdom has no `decode`, which is what keeps a real scene from loading here.
  afterEach(() => Reflect.deleteProperty(HTMLImageElement.prototype, "decode"));

  /** Adjust mode over a GPU, with the pictures uploaded. */
  async function adjustLive(label: string) {
    const drawn = {
      setPhoto: vi.fn<LiveRenderer["setPhoto"]>(),
      setLayer: vi.fn<LiveRenderer["setLayer"]>(),
      clearLayers: vi.fn(),
      resize: vi.fn(),
      draw: vi.fn<LiveRenderer["draw"]>(),
      dispose: vi.fn(),
    };
    vi.mocked(createLiveRenderer).mockReturnValue(drawn);
    HTMLImageElement.prototype.decode = () => Promise.resolve();
    const mounted = mount();
    const box = await adjust(label);
    await waitFor(() => expect(drawn.setPhoto).toHaveBeenCalled());
    return { ...mounted, box, drawn };
  }

  it("without a GPU, draws the bare photo and the layer's artwork, not the old print", async () => {
    mount();
    drag(await adjust("folded · black"), [200, 250], [210, 250]);

    const images = [...document.querySelectorAll(".tp-stage image")];
    expect(images.map((i) => i.getAttribute("href"))).toContainEqual(
      expect.stringContaining("/api/files/templates/folded/"),
    );
    const artwork = document.querySelector(".tp-overlay image:last-child")?.getAttribute("href");
    expect(artwork).toMatch(/\/scene-artwork\?.*colour=black/);
  });

  it("draws every move at once, only once a position differs, by the template's own shade", async () => {
    const { box, drawn } = await adjustLive("folded · black");
    drag(box, [200, 250]);
    expect(live()).toBeNull();

    const x = (to: number) => {
      fireEvent.pointerMove(box, { clientX: to, clientY: 250, pointerId: 1 });
      return must(drawn.draw.mock.lastCall?.[2][0]).quad[0].x;
    };
    expect(x(210)).toBeLessThan(x(215));
    expect(document.querySelector(".tp-overlay")).toBeNull();
    const shade = { kind: "photo-warp", blend: "soft-light", opacity: 0.6 };
    expect(drawn.draw.mock.lastCall?.[1]).toEqual(shade);
    expect(drawn.setLayer.mock.lastCall?.[2]).toBeNull();
    // Under the stage's SVG, never inside it, where Safari misplaces it.
    const stage = must(document.querySelector(".tp-stage"));
    expect(live()?.tagName).toBe("CANVAS");
    expect(live()?.nextElementSibling).toBe(stage);
    expect(stage.querySelector("foreignObject")).toBeNull();
  });

  it("stays until the saved composite has loaded, then gives way to it", async () => {
    const { box, onUpdate, rerender } = await adjustLive("folded · black");
    drag(box, [200, 250], [215, 250]);
    release(box, [215, 250]);
    const saved = must(onUpdate.mock.lastCall)[0];

    // The optimistic document, then the response landing.
    rerender(detail(saved));
    expect(live()).not.toBeNull();
    rerender(detail({ ...saved, modified_at: "2026-09-17T10:05:00Z" }));
    expect(live()).not.toBeNull();
    fireEvent.load(must(document.querySelector(".tp-stage image")));
    expect(live()).toBeNull();
  });

  it("cuts a Marigold template's print to its mask", async () => {
    const { drawn } = await adjustLive("glossy");
    expect(drawn.setLayer.mock.lastCall?.[2]).not.toBeNull();
  });

  it("uploads each placement of a multiple template and draws them all", async () => {
    const { box, drawn } = await adjustLive("pair");
    drag(box, [100, 200], [105, 200]);
    const both = ["left-shirt", "right-shirt"];
    expect(drawn.setLayer.mock.calls.map(([id]) => id)).toEqual(both);
    expect(drawn.draw.mock.lastCall?.[2].map((layer) => layer.id)).toEqual(both);
  });
});

describe("a multiple template", () => {
  it("edits the first placement and selects another by clicking it", async () => {
    const { onUpdate } = mount();
    await adjust("pair");
    expect(screen.getByText("Click the other shirt to switch")).toBeInTheDocument();
    expect(screen.getByText("right-shirt")).toBeInTheDocument();
    const other = screen.getByRole("button", { name: "Select right-shirt" });
    fireEvent.pointerDown(other, { pointerId: 1, button: 0 });
    expect(screen.getByText("left-shirt")).toBeInTheDocument();
    nudge(screen.getByRole("button", BOX), "ArrowUp");
    expectSaved(onUpdate, { offsetY: -0.01 }, RIGHT, ["pair", "placements", "right-shirt"]);
  });

  it("resets only the selected placement", async () => {
    const right = { "right-shirt": posed(RIGHT, { scale: 0.9 }) };
    const placements = { "left-shirt": posed(LEFT, { scale: 0.9 }), ...right };
    const { onUpdate } = mount(detail({ template_positions: { pair: { placements } } }));
    await adjust("pair");
    fireEvent.click(screen.getByRole("button", { name: "Reset left-shirt" }));
    expect(onUpdate).toHaveBeenCalledWith({ template_positions: { pair: { placements: right } } });
  });
});

describe("a stored position outside the limits", () => {
  const STALE = { scale: 1.2, offsetX: -0.11 };
  const invalid = () => document.querySelector(".tp-box--invalid");

  it("opens in Position mode with a red box, a note and Fit within limits", async () => {
    const { onUpdate } = mount(folded(STALE));
    await selectTile("folded · black");
    expect(await adjusting()).toBe(true);
    expect(invalid()).not.toBeNull();
    expect(screen.getByText("Outside the limits since the template's box moved")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Fit within limits" }));
    expectSaved(onUpdate, { scale: 1.1, offsetX: -0.1 });
    expect(await adjusting()).toBe(true);
  });

  it("stays in Position mode once a nudge brings it within limits", async () => {
    const { onUpdate, rerender } = mount(folded(STALE));
    await selectTile("folded · black");
    const box = await screen.findByRole("button", BOX);
    nudge(box, "ArrowRight");
    // The draft must not unmount the box under the keyboard mid-gesture.
    expect(document.contains(box)).toBe(true);
    rerender(detail(must(onUpdate.mock.lastCall)[0]));
    expect(screen.getByRole("switch")).toHaveAttribute("aria-checked", "true");
    expect(invalid()).toBeNull();
  });

  it("says so when the box is not a plain move, resize or tilt", async () => {
    const [a, b, , d] = FOLDED_BOX;
    const skewed: Quad = [a, b, { x: 330, y: 400 }, d];
    mount(detail({ template_positions: { folded: { bounding_box: skewed } } }));
    await selectTile("folded · black");
    const note = "Not a plain move, resize or tilt of the template's box";
    expect(await screen.findByText(note)).toBeInTheDocument();
  });
});

it("badges every gallery tile of a template this listing positions", async () => {
  mount(folded({ scale: 0.9 }));
  await screen.findAllByRole("img", { name: "folded · black" });
  const badge = "This listing positions the design on this template";
  expect(screen.getAllByTitle(badge)).toHaveLength(2);
});

/** A phone adjusts in place, on the image page Adjust position is on (seller review 5). Held
 * sideways differs only in CSS, which the landscape browser tests cover. */
describe("on a phone", () => {
  beforeEach(() => onPhone({ reducedMotion: true }));
  afterEach(() => vi.unstubAllGlobals());

  const imagePage = () => screen.getByRole("dialog", { name: /^Image \d+ of \d+$/ });
  const card = () => within(within(imagePage()).getByRole("region", { name: "Mockup template" }));
  const press = (name: string) =>
    fireEvent.click(within(imagePage()).getByRole("button", { name }));

  async function openPage(label: string) {
    fireEvent.click(await screen.findByRole("button", { name: `Open ${label}` }));
    return within(imagePage());
  }

  /** The image page of folded · black, adjusting: the box its stage moves. */
  async function adjustInPlace(listing?: ListingDetail) {
    const { onUpdate } = mount(listing);
    const page = await openPage("Folded · Black");
    fireEvent.click(await page.findByRole("button", { name: "Adjust position" }));
    return { page, box: await page.findByRole("button", BOX), onUpdate };
  }

  it("adjusts on the image page itself: the picture turns into the stage, the card holds Done", async () => {
    const { page, box, onUpdate } = await adjustInPlace();
    expect(document.querySelector(".preview-pane")).toBeNull();
    expect(screen.getAllByRole("dialog")).toEqual([imagePage()]);
    expect(page.getByRole("group", { name: "Folded · Black — position" })).toHaveClass("tp-stage");
    expect(page.queryByRole("img", { name: "Folded · Black" })).toBeNull();
    expect(card().getByRole("button", { name: "Reset to template" })).toBeDisabled();
    expect(card().queryByRole("button", { name: "Adjust position" })).toBeNull();
    expect(card().queryByRole("switch")).toBeNull();
    // The card says once that a position is the template's, in every colour.
    const everyColour = "Adjust position applies to every colour of this template.";
    expect(card().getByText(everyColour)).toBeInTheDocument();
    expect(page.queryByText(/^Applies to all/)).toBeNull();

    drag(box, [200, 250], [210, 250], [220, 235]);
    release(box, [220, 235]);
    expectSaved(onUpdate, { offsetX: 0.1, offsetY: -0.05 });

    press("Done");
    expect(page.queryByRole("group", { name: /position$/ })).toBeNull();
    expect(page.getByRole("img", { name: "Folded · Black" })).toBeInTheDocument();
    expect(card().getByRole("button", { name: "Adjust position" })).toBeInTheDocument();
  });

  it("holds the picture's swipe and slideshow off while adjusting, and gives them back on Done", async () => {
    const { page } = await adjustInPlace();
    const stage = page.getByRole("group", { name: /position$/ });
    expect(stage).toHaveAttribute("data-swipe-ignore");
    expect(page.queryByRole("button", { name: /in the slideshow$/ })).toBeNull();

    act(() => fingerDrag(must(stage.parentElement), [400, 300], [60, 300]));
    fireEvent.click(stage);
    expect(imagePage()).toHaveAccessibleName("Image 1 of 5");
    expect(screen.queryByText("1 / 5")).toBeNull();

    press("Done");
    const picture = must(page.getByRole("img", { name: "Folded · Black" }).parentElement);
    act(() => fingerDrag(picture, [400, 300], [60, 300]));
    expect(imagePage()).toHaveAccessibleName("Image 2 of 5");
  });

  it("resets a moved design from the card, and leaves Position mode with its page", async () => {
    const { onUpdate } = await adjustInPlace(folded({ scale: 0.9, offsetX: 0.05, rotation: 4 }));
    press("Reset to template");
    expect(onUpdate).toHaveBeenCalledWith({ template_positions: null });
    expect(screen.getAllByRole("dialog")).toEqual([imagePage()]);

    press("Back to Images");
    expect(screen.queryByRole("dialog")).toBeNull();
    const page = await openPage("Folded · White");
    expect(page.getByRole("img", { name: "Folded · White" })).toBeInTheDocument();
    expect(card().getByRole("button", { name: "Adjust position" })).toBeInTheDocument();
  });

  it("offers no Adjust position for a file, which has no design to position", async () => {
    fakeListings().listCommonMedia.mockResolvedValue([SIZE_CHART]);
    mount();
    const page = await openPage("Size Chart");
    expect(page.queryByRole("button", { name: "Adjust position" })).toBeNull();
  });
});
