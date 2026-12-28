import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as calibrator from "../../api/calibrator";
import type { ReviewImage, ReviewListing } from "../../api/batches";
import { refusal } from "../../test/api";
import { fakeCalibrator } from "../../test/calibrator";
import { openOnPhone } from "../../test/phoneReview";
import { image, passes, picturesCome, reviewListing } from "../../test/review";
import { allSaved, openEnd, openReview, press } from "../../test/reviewPage";
import { serveSettings } from "../../test/settings";
import type { TemplateConfigState, TemplateSummary } from "../../types";
import { createLiveRenderer } from "../editor/positions/liveRenderer";
import { READINESS_POLL_MS } from "../editor/positions/usePositionReadiness";
import { NUDGE_DEBOUNCE_MS } from "../editor/positions/usePositioning";

// jsdom has no WebGL.
vi.mock("../editor/positions/liveRenderer", () => ({ createLiveRenderer: vi.fn() }));

/** The stage has the photo's own size, so the pointer counts in the photo's pixels. */
const SIDE = 400;
const BOX = [
  { x: 100, y: 100 },
  { x: 300, y: 100 },
  { x: 300, y: 300 },
  { x: 100, y: 300 },
] as const;

const configOf = (kind: "single" | "colour-matrix", renderer: "photo-warp" | "marigold") =>
  ({
    kind,
    labels: [],
    bounding_box: BOX,
    renderer: {
      type: renderer,
      config: { shade: { enabled: true, blend: "soft-light", opacity: 0.6 } },
    },
  }) as unknown as TemplateConfigState;

const summaryOf = (name: string) =>
  ({ name, colours: [], photos: [], width: SIDE, height: SIDE }) as unknown as TemplateSummary;

const folded = (colour: string): ReviewImage => {
  const id = `folded-${colour.toLowerCase()}`;
  return {
    ...image("colour", "Folded", colour),
    id,
    entry: { template: "folded", colour: colour.toLowerCase(), id },
  };
};
const CAFE = { ...image("photo", "Cafe"), entry: { template: "cafe", colour: null, id: "cafe" } };
const IMAGES = [
  folded("Ivory"),
  image("video", "Clip"),
  image("shared", "Size guide"),
  CAFE,
  folded("Crimson"),
];
const listings = (over: Partial<ReviewListing> = {}) => [
  reviewListing("slow-mornings", { images: IMAGES, ...over }),
  reviewListing("rain", { images: IMAGES }),
];

let templates: ReturnType<typeof fakeCalibrator>;

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.mocked(createLiveRenderer).mockReturnValue(null);
  templates = fakeCalibrator();
  templates.listTemplates.mockResolvedValue(["folded", "cafe"].map(summaryOf));
  serveSettings();
  vi.spyOn(calibrator, "getTemplateConfig").mockImplementation(async (name) => ({
    config: configOf(name === "folded" ? "colour-matrix" : "single", "photo-warp"),
    modifiedAt: "",
    revision: "r1",
  }));
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue(
    new DOMRect(0, 0, SIDE, SIDE),
  );
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const SPACE = " ";
const PRINT = /^Design position/;
const left = () => within(screen.getByRole("group", { name: "The image" }));
const large = () => within(screen.getByRole("dialog"));
const print = () => screen.findByRole("button", { name: PRINT });
const isAdjusting = () => screen.queryByRole("button", { name: PRINT }) !== null;

function drag(on: Element, dx: number, dy = 0) {
  const stage = on.closest("svg") as Element;
  fireEvent.pointerDown(on, { clientX: 200, clientY: 200 });
  fireEvent.pointerMove(stage, { clientX: 200 + dx, clientY: 200 + dy });
  fireEvent.pointerUp(stage);
}

type Batch = Awaited<ReturnType<typeof openReview>>;

/** The first corner of each move sent, or `null` for the template's place. */
const moves = ({ server }: Pick<Batch, "server">) =>
  server.taken
    .filter(({ method, path }) => method === "PUT" && path.endsWith("/position"))
    .map(({ path, body }) => {
      const { template, position } = body as {
        template: string;
        position: { bounding_box: { x: number; y: number }[] } | null;
      };
      const corner = position?.bounding_box[0];
      return { row: path.split("/").at(-2), template, at: corner && [corner.x, corner.y] };
    });

describe("adjusting a print in the review", () => {
  it("starts with E on the image at the left, and ends with it", async () => {
    const { router } = await openReview(listings());
    press("e");
    expect(await print()).toHaveFocus();
    expect(left().getByRole("button", { name: "Done" })).toBeInTheDocument();
    expect(left().queryByRole("button", { name: "Flag" })).not.toBeInTheDocument();
    press("e");
    expect(isAdjusting()).toBe(false);
    expect(left().getByRole("button", { name: "Adjust" })).toBeInTheDocument();
    expect(left().getByRole("link", { name: "Edit" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/batches/spring/review/row-slow-mornings");
  });

  it("starts with a button, which keeps the focus it was pressed with", async () => {
    await openReview(listings());
    const button = left().getByRole("button", { name: "Adjust" });
    button.focus();
    fireEvent.click(button);
    expect(await print()).toHaveFocus();
    press("Escape");
    expect(button).toHaveFocus();
    expect(button).toHaveTextContent("Adjust");
  });

  it("saves where the print was dragged, for its mockup alone", async () => {
    const batch = await openReview(listings());
    press("e");
    drag(await print(), 10, 5);
    await allSaved();
    expect(moves(batch)).toEqual([
      { row: "row-slow-mornings", template: "folded", at: [110, 105] },
    ]);
    expect(batch.listings()[1]?.template_positions).toBeNull();

    fireEvent.click(await screen.findByRole("button", { name: "Reset to template" }));
    await allSaved();
    expect(moves(batch).at(-1)).toMatchObject({ template: "folded", at: undefined });
    expect(batch.listings()[0]?.template_positions).toBeNull();
  });

  it("nudges with the arrows, whatever has the focus, and stays on the image", async () => {
    const batch = await openReview(listings());
    press("e");
    await print();
    press("ArrowRight");
    press("ArrowDown", { shiftKey: true });
    await passes(NUDGE_DEBOUNCE_MS);
    await allSaved();
    const [move, ...more] = moves(batch);
    expect(more).toEqual([]);
    const [x = 0, y = 0] = move?.at ?? [];
    expect(x).toBeGreaterThan(100);
    expect(y - 100).toBeGreaterThan(x - 100);
    expect(left().getByRole("img", { name: "Folded, Ivory" })).toBeInTheDocument();
  });

  it("saves the last nudge when it ends right after", async () => {
    const batch = await openReview(listings());
    press("e");
    await print();
    press("ArrowRight");
    press("j");
    await allSaved();
    expect(moves(batch)).toMatchObject([{ row: "row-slow-mornings", template: "folded" }]);
  });

  it("ends with Enter, which approves only when pressed again", async () => {
    const batch = await openReview(listings());
    press("e");
    await print();
    await passes(500);
    press("Enter");
    expect(isAdjusting()).toBe(false);
    await passes(500);
    expect(batch.listings()[0]?.reviewed).toBe(false);
    press("Enter");
    await allSaved();
    expect(batch.listings()[0]?.reviewed).toBe(true);
  });

  it("ends with Esc, which leaves the image where it is", async () => {
    await openReview(listings());
    fireEvent.click(screen.getByRole("button", { name: "Look at Cafe" }));
    press("e");
    await print();
    press("Escape");
    expect(isAdjusting()).toBe(false);
    expect(left().getByRole("img", { name: "Cafe" })).toBeInTheDocument();
    press("Escape");
    expect(left().getByRole("img", { name: "Folded, Ivory" })).toBeInTheDocument();
  });

  it("has nothing to adjust on a video or an image every listing has", async () => {
    await openReview(listings());
    for (const name of [/^Look at Clip/, /Size guide/]) {
      fireEvent.click(screen.getAllByRole("button", { name })[0] as Element);
      expect(left().queryByRole("button", { name: "Adjust" })).not.toBeInTheDocument();
      press("e");
      await passes(50);
      expect(left().queryByRole("button", { name: "Done" })).not.toBeInTheDocument();
    }
  });

  it("is off again after another image or listing", async () => {
    await openReview(listings());
    press("e");
    await print();
    fireEvent.click(screen.getByRole("button", { name: "Look at Cafe" }));
    expect(isAdjusting()).toBe(false);
    press("Escape");
    expect(left().getByRole("img", { name: "Folded, Ivory" })).toBeInTheDocument();
    expect(isAdjusting()).toBe(false);

    press("e");
    await print();
    press("j");
    await screen.findByRole("heading", { name: "The title of rain" });
    expect(isAdjusting()).toBe(false);
    press("k");
    await screen.findByRole("heading", { name: "The title of slow-mornings" });
    expect(isAdjusting()).toBe(false);
  });

  it("ends when something else opens over the page", async () => {
    await openReview(listings());
    press("e");
    await print();
    press("?");
    expect(screen.getByRole("dialog", { name: "The whole batch" })).toBeInTheDocument();
    expect(isAdjusting()).toBe(false);
  });

  it("leaves an E that is written to the field", async () => {
    await openReview(listings());
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Title" }), { key: "e" });
    await passes(50);
    expect(left().getByRole("button", { name: "Adjust" })).toBeInTheDocument();
  });

  it("says how many colours a move is for, and nothing of a mockup of one image", async () => {
    await openReview(listings());
    press("e");
    await print();
    expect(left().getByRole("status")).toHaveTextContent("Moves on all 2 colours");
    fireEvent.click(screen.getByRole("button", { name: "Look at Cafe" }));
    press("e");
    await print();
    expect(left().getByRole("status")).toBeEmptyDOMElement();
  });

  it("shows the whole image, and its close-up again after", async () => {
    const close = IMAGES.map((each) => ({ ...each, print: { x: 50, y: 60, width: 20 } }));
    await openReview(listings({ images: close }));
    const isClose = () =>
      left().getByRole("img", { name: "Folded, Ivory" }).parentElement?.style.transform !== "";
    press("z");
    expect(isClose()).toBe(true);
    press("e");
    await print();
    const under = document.querySelector<HTMLElement>("[aria-label='The image'] span:has(> img)");
    expect(under?.style.transform).toBe("");
    press("e");
    expect(isClose()).toBe(true);
  });
});

describe("adjusting in the large view", () => {
  it("goes on there and back, and ends before the view closes", async () => {
    const batch = await openReview(listings());
    press("e");
    await print();
    press(SPACE);
    drag(await large().findByRole("button", { name: PRINT }), 10);
    await allSaved();
    expect(moves(batch)).toHaveLength(1);
    press(SPACE);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(await left().findByRole("button", { name: PRINT })).toBeInTheDocument();

    press(SPACE);
    await large().findByRole("button", { name: PRINT });
    press("Escape");
    expect(large().queryByRole("button", { name: PRINT })).not.toBeInTheDocument();
    press("ArrowRight");
    expect(screen.getByRole("dialog", { name: "Clip" })).toBeInTheDocument();
    press("Escape");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(isAdjusting()).toBe(false);
  });

  it("starts there by the button and by E, on the last screen as well", async () => {
    const flags = [{ image: "folded-ivory", changed: false }];
    const batch = await openEnd([reviewListing("slow-mornings", { images: IMAGES, flags })]);
    fireEvent.click(screen.getByRole("button", { name: /Folded, Ivory.*larger$/ }));
    fireEvent.click(large().getByRole("button", { name: "Adjust" }));
    await print();
    press("e");
    expect(isAdjusting()).toBe(false);
    press("e");
    drag(await print(), 10);
    await allSaved();
    expect(moves(batch)).toMatchObject([{ template: "folded", at: [110, 100] }]);
  });
});

describe("a move that doesn't go through", () => {
  it("is told of, and the print is back where it was", async () => {
    const batch = await openReview(listings());
    batch.server.on("PUT", "/api/batches/{batch_id}/rows/{row}/position", () =>
      refusal(409, "The listing is being deployed"),
    );
    press("e");
    const box = await print();
    const before = box.getAttribute("points");
    drag(box, 10);
    expect(box).not.toHaveAttribute("points", before);
    await waitFor(() =>
      expect(
        screen.getByText("The print wasn't moved. The listing is being deployed."),
      ).toBeInTheDocument(),
    );
    expect(box).toHaveAttribute("points", before);
  });

  it("holds back an approval that went by it", async () => {
    const batch = await openReview(listings());
    let refuse = () => {};
    batch.server.on(
      "PUT",
      "/api/batches/{batch_id}/rows/{row}/position",
      () => new Promise((done) => (refuse = () => done(refusal(409, "It is being deployed")))),
    );
    press("e");
    drag(await print(), 10);
    press("Enter");
    await passes(500);
    press("Enter");
    await screen.findByRole("heading", { name: "The title of rain" });
    refuse();
    await screen.findByText(/^Slow Mornings wasn't approved/);
    expect(batch.listings()[0]?.reviewed).toBe(false);
  });
});

describe("a mockup that isn't ready", () => {
  it("is prepared, and the tool comes by itself", async () => {
    vi.mocked(calibrator.getTemplateConfig).mockResolvedValue({
      config: configOf("colour-matrix", "marigold"),
      modifiedAt: "",
      revision: "r1",
    });
    templates.getPositionReadiness.mockResolvedValue({ ready: false, preparing: false });
    templates.queueCoverage.mockResolvedValue({ id: "job" } as never);
    await openReview(listings());
    press("e");
    expect(await left().findByText(/^This template is being prepared/)).toBeInTheDocument();
    expect(isAdjusting()).toBe(false);
    expect(templates.queueCoverage.mock.calls).toEqual([["folded"]]);

    templates.getPositionReadiness.mockResolvedValue({ ready: true, preparing: false });
    await passes(READINESS_POLL_MS);
    expect(await print()).toBeInTheDocument();
  });

  it("says so when it can't be read", async () => {
    vi.mocked(calibrator.getTemplateConfig).mockRejectedValue(new Error("no such template"));
    await openReview(listings());
    press("e");
    expect(await left().findByText(/^The mockup couldn't be read/)).toBeInTheDocument();
    press("e");
    expect(left().queryByText(/^The mockup couldn't be read/)).not.toBeInTheDocument();
  });
});

describe("adjusting on a phone", () => {
  it("starts over the image that is open, and Done ends it before it closes that", async () => {
    const batch = await openOnPhone(listings());
    fireEvent.click(screen.getByRole("button", { name: "Folded, Ivory, larger" }));
    picturesCome();
    fireEvent.click(large().getByRole("button", { name: "Adjust" }));
    const reset = await large().findByRole("button", { name: "Reset to template" });
    expect(reset).toBeDisabled();
    drag(await print(), 10);
    await allSaved();
    expect(moves(batch)).toMatchObject([{ template: "folded", at: [110, 100] }]);
    expect(reset).toBeEnabled();

    fireEvent.click(large().getByRole("button", { name: "Done" }));
    expect(isAdjusting()).toBe(false);
    expect(large().getByRole("button", { name: "Adjust" })).toBeInTheDocument();
    fireEvent.click(large().getByRole("button", { name: "Done" }));
    await passes(20);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
