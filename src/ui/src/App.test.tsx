import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CalibratorPage } from "./App";
import { delivered, refusal } from "./test/api";
import { AUTOSAVE_DEBOUNCE_MS } from "./hooks/writeLoop";
import { calibratorServer, summary } from "./test/calibratorServer";
import { controlledClock } from "./test/clock";
import { deferred } from "./test/helpers";
import { PHOTO_WARP } from "./test/marigold";
import type {
  ColourMatrixTemplate,
  MultipleTemplate,
  PhotoWarpTemplate,
  TemplateConfigState,
  TemplateSummary,
} from "./types";

const COLOUR_MATRIX: PhotoWarpTemplate<ColourMatrixTemplate> = {
  kind: "colour-matrix",
  labels: [],
  bounding_box: [
    { x: 0, y: 0 },
    { x: 100, y: 0 },
    { x: 100, y: 100 },
    { x: 0, y: 100 },
  ],
  renderer: PHOTO_WARP,
};

const MULTIPLE: PhotoWarpTemplate<MultipleTemplate> = {
  kind: "multiple",
  labels: [],
  colour_coverage: "exact",
  placements: [],
  renderer: PHOTO_WARP,
};

const FLAT_LAY = summary({ name: "flat-lay-01" });
const CONFIG = "GET /api/templates/flat-lay-01/config";
const POSITIONED = "GET /api/templates/flat-lay-01/positioned-listings";

/** The calibrator server with these templates in its catalog, each with
 * `config` on disk -- or none, a folder with no template.yaml. */
function serving(
  templates: TemplateSummary[] = [FLAT_LAY],
  config: TemplateConfigState | null = COLOUR_MATRIX,
) {
  const server = calibratorServer(templates);
  for (const { name } of templates)
    if (config) server.disk.set(name, { config, revision: "sha256:read" });
  return server;
}

/** The header repeats what the rail row already says, so header assertions
 * have to be scoped or they match twice. */
const header = () => within(screen.getByRole("banner"));
const headerSays = async (text: string | RegExp) =>
  waitFor(() => expect(header().getByText(text)).toBeInTheDocument());

/** Sets Wrinkle strength, and lets its autosave go. */
async function edit(value: string, clock: ReturnType<typeof controlledClock>) {
  fireEvent.change(await screen.findByLabelText("Wrinkle strength"), { target: { value } });
  await clock.advance(AUTOSAVE_DEBOUNCE_MS);
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the open template", () => {
  it("is named in the header with its state, contents and saved time", async () => {
    const server = serving();
    render(<CalibratorPage />);
    expect(await screen.findByText("Loading preview…")).toBeInTheDocument();
    await headerSays("flat-lay-01");
    await headerSays("calibrated");
    expect(await screen.findByText(/^Saved /)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Mockup Templates" })).toBeInTheDocument();
    // Print realism has the one Reset.
    expect(header().queryByRole("button", { name: "Reset" })).not.toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Reset print realism" })).toBeInTheDocument();
    // No listing holds a position for it.
    await waitFor(() => expect(server.log()).toContain(POSITIONED));
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("changes the editor with its kind, and says why it is unfinished", async () => {
    const unfinished = { status: "needs-calibration", status_reason: "no boxes" } as const;
    const chart = summary({ name: "chart", kind: "multiple", colours: [], ...unfinished });
    const server = serving([FLAT_LAY, chart]);
    server.disk.set("chart", { config: MULTIPLE, revision: "sha256:read" });
    render(<CalibratorPage />);
    await screen.findByText("Loading preview…");
    fireEvent.click(screen.getByRole("button", { name: /chart/ }));
    // Until its config has loaded; the placements take the reason's place.
    await headerSays("no boxes");
    // The multiple editor's toggle, and only its own: a colour set says "Show design box".
    const toggle = { name: "Show all design boxes" };
    expect(await screen.findByRole("switch", toggle)).toBeInTheDocument();
    await headerSays("Multiple · 0 placements");
  });

  it("is replaced by the kind picker when it has no config", async () => {
    const unfinished = { status: "needs-calibration", status_reason: "no kind set" } as const;
    const none = { kind: null, colours: [], has_config: false };
    serving([summary({ name: "brand-new", ...none, ...unfinished })], null);
    render(<CalibratorPage />);
    expect(await screen.findByText("What kind of template is this?")).toBeInTheDocument();
    // A takeover, not a panel: nothing else may be touched until it is answered.
    expect(screen.queryByLabelText("Test design")).not.toBeInTheDocument();
  });
});

describe("the catalog", () => {
  it("is waited for before the workspace is called empty, which says where templates come from", async () => {
    const held = deferred<TemplateSummary[]>();
    serving([]).on("GET", "/api/templates", () => held.promise);
    render(<CalibratorPage />);
    expect(screen.getByText("Loading templates…")).toBeInTheDocument();
    expect(screen.queryByText(/No templates yet/)).not.toBeInTheDocument();
    held.resolve([]);
    expect(await screen.findByText(/No templates yet/)).toBeInTheDocument();
    const how = /add a folder of photos under mockup-templates/;
    expect(screen.getByText(how)).toBeInTheDocument();
  });

  it("says when it fails to load", async () => {
    serving([]).on("GET", "/api/templates", () => {
      throw new TypeError("network");
    });
    render(<CalibratorPage />);
    expect(await screen.findByText("failed to load templates")).toBeInTheDocument();
  });

  it("ignores a list that arrives after a newer one", async () => {
    // Each save asks for the list again, and the first of two requests can be answered last.
    const newest = [summary({ name: "flat-lay-01", colours: ["black", "ivory", "moss"] })];
    const server = serving();
    const held = deferred<undefined>();
    let lists = 0;
    server.on("GET", "/api/templates", async () => {
      lists += 1;
      if (lists === 2) await held.promise;
      return lists < 3 ? [FLAT_LAY] : newest;
    });
    const clock = controlledClock();
    render(<CalibratorPage />);
    await edit("25", clock);
    expect(server.puts).toHaveLength(1);
    await edit("50", clock);
    expect(server.puts).toHaveLength(2);
    await headerSays(/3 colours/);
    // `act` awaits the response itself, so that React flushes the update it would make.
    await act(async () => {
      held.resolve(undefined);
      await delivered();
    });
    expect(header().getByText(/3 colours/)).toBeInTheDocument();
  });

  it("keeps a newer selection when a save's refresh arrives late", async () => {
    const clock = controlledClock();
    const server = serving([summary({ name: "first" }), summary({ name: "second" })]);
    const refresh = deferred<undefined>();
    let lists = 0;
    server.on("GET", "/api/templates", async () => {
      if (++lists > 1) await refresh.promise;
      return server.templates;
    });
    render(<CalibratorPage />);
    await edit("25", clock);
    await waitFor(() => expect(lists).toBeGreaterThan(1));
    await clock.user.click(screen.getByRole("button", { name: /second/ }));
    await headerSays("second");
    await act(async () => {
      refresh.resolve(undefined);
      await delivered();
    });
    expect(header().getByText("second")).toBeInTheDocument();
  });
});

describe("saving", () => {
  it("follows an edit without a button, naming the listings that hold their own position", async () => {
    const server = serving();
    server.positioned = [
      { listing: "take-a-hike", placements: [] },
      { listing: "tote-bag", placements: ["back", "front"] },
    ];
    const write = deferred<undefined>();
    server.onPut = () => write.promise;
    const clock = controlledClock();
    render(<CalibratorPage />);
    expect(await screen.findByRole("note")).toHaveTextContent(
      "2 listings hold their own position on this template: take-a-hike, tote-bag (back, front). " +
        "Changing the box does not move them; the next plan re-checks them against the position limits.",
    );

    const strength = await screen.findByLabelText("Wrinkle strength");
    fireEvent.change(strength, { target: { value: "75" } });
    await clock.advance(AUTOSAVE_DEBOUNCE_MS - 50);
    expect(server.puts).toHaveLength(0);
    await clock.advance(50);
    expect(server.puts).toHaveLength(1);
    const displace = { enabled: false, strength: 0.75 };
    const renderer = { type: "photo-warp", config: expect.objectContaining({ displace }) };
    expect(server.puts[0]).toMatchObject({ name: "flat-lay-01", body: { config: { renderer } } });
    expect(screen.queryByText("Saved a moment ago")).not.toBeInTheDocument();

    server.positioned = [{ listing: "take-a-hike", placements: [] }];
    write.resolve(undefined);
    expect(await screen.findByText("Saved a moment ago")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Save template/ })).not.toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole("note")).toHaveTextContent(
        "1 listing holds its own position on this template: take-a-hike. " +
          "Changing the box does not move it; the next plan re-checks it against the position limits.",
      ),
    );
  });

  it("offers a reload for a conflict, and only for one", async () => {
    const server = serving();
    server.onPut = () => refusal(500, "boom");
    const clock = controlledClock();
    const reload = () => screen.queryByRole("button", { name: "Reload template" });
    render(<CalibratorPage />);
    await edit("75", clock);
    await waitFor(() => expect(header().getByRole("alert")).toHaveTextContent("boom"));
    expect(reload()).not.toBeInTheDocument();
    server.onPut = () => refusal(412, "stale");
    await edit("50", clock);
    await waitFor(() => expect(header().getByRole("alert")).toHaveTextContent("stale"));
    fireEvent.click(screen.getByRole("button", { name: "Reload template" }));
    await waitFor(() => expect(server.log().filter((line) => line === CONFIG)).toHaveLength(2));
    expect(await screen.findByText(/^Saved /)).toBeInTheDocument();
    expect(reload()).not.toBeInTheDocument();
  });
});

describe("renaming the open template", () => {
  /** Renames it to `tee`, which the server answers with `answer`. */
  async function rename(answer: unknown) {
    const server = serving([FLAT_LAY], null).on(
      "POST",
      "/api/templates/{name}/rename",
      () => answer,
    );
    render(<CalibratorPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Rename" }));
    // The new name shows without waiting for the list to load again.
    server.on("GET", "/api/templates", () => new Promise(() => {}));
    const input = screen.getByLabelText("Template name");
    fireEvent.change(input, { target: { value: "tee" } });
    fireEvent.keyDown(input, { key: "Enter" });
    return server;
  }
  const FILE = "listings/a/listing.yaml";

  it.each([
    ["how many files followed", [FILE], [], "Renamed · 1 file updated"],
    ["nothing more when none did", [], [], "Renamed"],
    ["which files it could not update", [], [FILE], `Renamed. Check these by hand: ${FILE}`],
  ])("selects the new name and says %s", async (_, updated, unresolved, says) => {
    const server = await rename({ name: "tee", updated, unresolved });
    expect(await screen.findByText(says)).toBeInTheDocument();
    expect(header().getByText("tee")).toBeInTheDocument();
    const path = "/api/templates/flat-lay-01/rename";
    const sent = server.taken.find((request) => request.path === path);
    expect(sent?.body).toEqual({ new_name: "tee" });
  });

  it("keeps the field open beside the server's refusal", async () => {
    await rename(refusal(409, "a template already exists named 'tee'"));
    expect(await screen.findByRole("alert")).toHaveTextContent("already exists");
    expect(screen.getByLabelText("Template name")).toHaveValue("tee");
  });
});
