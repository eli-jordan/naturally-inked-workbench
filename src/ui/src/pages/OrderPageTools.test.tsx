import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fakeCalibrator } from "../test/calibrator";
import type { CustomOrderPage as Page, OrderRun } from "../api/orders";
import { refusal } from "../test/api";
import { deferred, must } from "../test/helpers";
import { answerOrder, fakeOrderPage, renderOrderPage } from "../test/orderPage";
import { serveSettings } from "../test/settings";
import { createLiveRenderer } from "./editor/positions/liveRenderer";
import {
  choosingPage,
  nextCard,
  orderEvent,
  orderPage,
  presentation,
  timelineEntry,
} from "../test/orders";
import type { TemplateSummary } from "../types";

// jsdom has no WebGL; the Mockup dialog's picker previews through it.
vi.mock("./editor/positions/liveRenderer", () => ({ createLiveRenderer: vi.fn() }));

/**
 * The order page's tools (interactions, *Design editor*, *Mockup*, *Timeline*): the Edit
 * pills and the Next card's tool buttons open the dialogs, and "Not right?" re-runs a buyer
 * message's classification.
 */

const RECEIPT = 4271093384;
const LINK = "https://app.t3.codes/threads/abc/mcp%3A7a1c";
const GREENER = "Can her eyes be greener like the photo?";
const FIRST = "Just ordered! That's Pepper.";
const T3_DOWN = {
  cause: "t3_not_running",
  detail: "T3 Code isn't running.",
  resume: "generating",
} as NonNullable<Page["custom"]["order"]["blocked_reason"]>;

const stream = fakeOrderPage();

function run(over: Partial<OrderRun> = {}): OrderRun {
  return {
    id: `${RECEIPT}-3`,
    receipt: RECEIPT,
    job: "edit",
    notes: "",
    state: "running",
    queued_at: "2026-12-02T14:30:00Z",
    started_at: "2026-12-02T14:30:30Z",
    ended_at: null,
    thread_id: null,
    link: null,
    versions: [],
    log: [],
    photo_problem: null,
    messages: [],
    resumed_at: null,
    ...over,
  } as OrderRun;
}

type Tools = Partial<Page["custom"]["presentation"]["tools"]>;

const version = (id: string, made_at: string, role: "sent" | "candidate" = "candidate") => ({
  id,
  model: "nano-banana-2.1",
  made_at,
  role,
});
const VERSIONS = [
  version("v1", "2026-12-01T12:00:00Z", "sent"),
  version("v2", "2026-12-02T14:00:00Z"),
];

/** Marco's order at Review revision: revision 0 sent, the buyer asked for greener eyes. The
 * server presents the versions' names, the reading of the request and the tools (`tools`). */
function revision(
  over: Parameters<typeof orderPage>[0] = {},
  tools: Tools = {},
  custom: Partial<Page["custom"]> = {},
): Page {
  const marco = { who: "Marco", icon: "buyer" as const };
  const reading = { classification: "changes" as const, action: null };
  const page = orderPage(
    {
      buyer_first_name: "Marco",
      variant: { colour: "Crimson", size: "M" },
      status: "awaiting_review",
      versions: VERSIONS,
      current_version: "v2",
      proofs_sent: [{ at: "2026-12-01T13:00:00Z", version: "v1" }],
      ...over,
    },
    {
      entries: [
        timelineEntry("buyer_message", { ...marco, message: FIRST }, "2026-12-01T11:00:00Z"),
        timelineEntry(
          "buyer_message",
          { id: "ask", ...marco, message: GREENER, reading },
          "2026-12-02T12:00:00Z",
        ),
      ],
      change_request: GREENER,
      presentation: presentation({
        label: "Review revision",
        version_labels: { v1: "Revision 0", v2: "Revision 1", v3: "Revision 2" },
        tools: { revision_line: "Sending the result uses 1 of 2 free revisions.", ...tools },
      }),
    },
  );
  return { ...page, custom: { ...page.custom, ...custom } };
}

const LOCKED = { can_edit: false, can_generate: false };

const press = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));

/** The page, its Design editor open. */
async function openDesignEditor(page: Page = revision()) {
  const server = renderOrderPage(page);
  await press("Edit design");
  return { editor: within(screen.getByRole("dialog", { name: "Design editor" })), server };
}
type Server = ReturnType<typeof renderOrderPage>;
const posts = (server: Server, action: string) =>
  server.sent("POST", `/api/orders/${RECEIPT}/${action}`).map((request) => request.body);

const RUN = "Run design agent";
const working = { name: "Design agent working" };

const template = (name: string, colours: string[]) =>
  ({
    name,
    kind: "colour-matrix",
    colours,
    photos: colours.map((colour) => ({
      colour,
      file: `mockup-templates/${name}/${colour}.png`,
    })),
    has_config: true,
    labels: [],
    status: "calibrated",
    status_reason: null,
    width: 480,
    height: 576,
    renderer: "photo-warp",
  }) as TemplateSummary;

beforeEach(() => {
  vi.mocked(createLiveRenderer).mockReturnValue(null);
  const templates = [template("flat-lay-01", ["ivory", "crimson"]), template("porch", ["ivory"])];
  fakeCalibrator().listTemplates.mockResolvedValue(templates);
  serveSettings();
});

describe("the Edit pills", () => {
  it("open the Design editor and the Mockup dialogs, focus inside, which Done closes", async () => {
    const { editor } = await openDesignEditor(orderPage());
    expect(editor.getByText("#4271093384 · Hannah · Ivory · L")).toBeInTheDocument();
    expect(editor.getByRole("button", { name: "Close" })).toHaveFocus();
    await press("Done");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await press("Edit mockup");
    expect(screen.getByRole("dialog", { name: "Mockup" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("are hidden once the server says the design is settled", async () => {
    const settled = { presentation: presentation({ tools: { edit_pills: false } }) };
    renderOrderPage(orderPage({ status: "on_hold_in_printify" }, settled));
    await screen.findByRole("region", { name: "Design" });
    expect(screen.queryByRole("button", { name: "Edit design" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit mockup" })).not.toBeInTheDocument();
  });
});

describe("the Next card's tools", () => {
  it.each([
    ["Refine design", "Design editor"],
    ["Adjust mockup", "Mockup"],
  ])("%s opens the %s", async (tool, dialog) => {
    renderOrderPage();
    const card = within(await screen.findByRole("region", { name: "Next step" }));
    await userEvent.click(card.getByRole("button", { name: tool }));
    expect(screen.getByRole("dialog", { name: dialog })).toBeInTheDocument();
  });

  it("Generate anyway opens the Design editor on Generate new", async () => {
    const next = nextCard({ secondary: [{ label: "Generate anyway", tool: "design" }] });
    renderOrderPage(
      orderPage(
        { status: "needs_photo", versions: [], current_version: null },
        { presentation: presentation({ tools: { can_edit: false }, next }) },
      ),
    );
    await press("Generate anyway");
    const editor = within(screen.getByRole("dialog", { name: "Design editor" }));
    expect(editor.getByRole("radio", { name: "Generate new" })).toBeChecked();
    expect(editor.getByRole("radio", { name: /^Edit/ })).toBeDisabled();
  });
});

describe("the Design editor", () => {
  it("picks the version it refines", async () => {
    const server = renderOrderPage(choosingPage()).on(
      "POST",
      "/api/orders/{receipt}/current-version",
      () => choosingPage("v2"),
    );
    await press("Refine Candidate A");
    const editor = within(screen.getByRole("dialog", { name: "Design editor" }));
    expect(editor.getByRole("img", { name: "Candidate A" })).toBeInTheDocument();
    const strip = within(editor.getByRole("radiogroup", { name: "Versions" }));
    await userEvent.click(strip.getByRole("radio", { name: /Candidate B/ }));
    expect(editor.getByRole("img", { name: "Candidate B" })).toBeInTheDocument();
    expect(strip.getByRole("radio", { name: /Candidate B/ })).toBeChecked();
    expect(posts(server, "current-version")).toEqual([{ version: "v2" }]);
  });

  it("shows the buyer's photo and words, the style reference and the order's T3 thread", async () => {
    const page = revision(
      {},
      {},
      { thread: { thread_id: "mcp:7a1c", link: LINK, started_at: null } },
    );
    page.custom.editor.style_reference = true;
    const { editor } = await openDesignEditor(page);
    for (const [name, src] of [
      ["The buyer's photo", `/api/files/orders/${RECEIPT}/photo%2F1.jpg?editor=1`],
      [
        "The listing's style reference",
        "/api/files/style-references/Western%20Pet%20Portrait%20Tee/?editor=1",
      ],
    ] as const)
      expect(editor.getByRole("img", { name })).toHaveAttribute("src", src);
    for (const [name, href] of [
      ["set on the listing", "/listings/Western%20Pet%20Portrait%20Tee"],
      ["Open agent session", LINK],
    ] as const)
      expect(editor.getByRole("link", { name })).toHaveAttribute("href", href);
    for (const text of ["What Marco said", FIRST, "Name on shirt: Biscuit"])
      expect(editor.getByText(text)).toBeInTheDocument();
    // The app links the thread; it starts nothing in it itself.
    const start = { name: "Work on this with an agent" };
    expect(editor.queryByRole("button", start)).not.toBeInTheDocument();
  });

  it("starts on an edit of the current version with the buyer's change request as notes", async () => {
    const { editor } = await openDesignEditor();
    expect(editor.queryByRole("img", { name: "The listing's style reference" })).toBeNull();
    expect(editor.getByText("No style reference yet")).toBeInTheDocument();
    expect(editor.queryByRole("link", { name: "Open agent session" })).toBeNull();

    expect(editor.getByRole("radio", { name: "Edit Revision 1" })).toBeChecked();
    expect(editor.getByLabelText("Notes for the agent")).toHaveValue(GREENER);
    const model = (name: RegExp) => editor.getByRole("checkbox", { name });
    expect(model(/Nano Banana 2\.1/)).toBeChecked();
    expect(model(/GPT Image 2/)).not.toBeChecked();
    expect(editor.getByLabelText("Generations")).toHaveValue(2);
    const budget = "At most $0.06. A failed check is regenerated within this.";
    expect(editor.getByText(budget)).toBeInTheDocument();

    // A new design is priced by the dearest model ticked.
    await userEvent.click(editor.getByRole("radio", { name: "Generate new" }));
    expect(model(/GPT Image 2/)).toBeChecked();
    expect(editor.getByLabelText("Generations")).toHaveValue(4);
    expect(editor.getByText(/^At most \$0\.20\./)).toBeInTheDocument();
  });

  it("runs the design agent as asked, unless the order refuses, then shows it working", async () => {
    const { editor, server } = await openDesignEditor();
    const refused = "the listing doesn't allow gpt-image-2";
    server.on("POST", "/api/orders/{receipt}/runs", () => refusal(422, refused));
    await press(RUN);
    expect(await editor.findByRole("alert")).toHaveTextContent(refused);

    const runs = [run({ state: "queued", started_at: null })];
    const queued = revision({ status: "generating" }, LOCKED, { runs });
    server.on("POST", "/api/orders/{receipt}/runs", () => queued);
    await press(RUN);
    expect(posts(server, "runs").at(-1)).toEqual({
      job: "edit",
      notes: GREENER,
      models: ["nano-banana-2.1"],
      budget: { max_generations: 2, max_spend: "0.06" },
    });
    expect(await editor.findByRole("status", working)).toHaveTextContent("Waiting to start");
    expect(editor.queryByRole("button", { name: RUN })).toBeNull();
  });

  it("follows the run's steps on the order's stream, then shows the new version current", async () => {
    const generating = (over: Partial<OrderRun> = {}) =>
      revision({ status: "generating" }, {}, { runs: [run(over)] });
    const { editor, server } = await openDesignEditor(generating());
    expect(await editor.findByRole("status", working)).toHaveTextContent("Starting");

    const text = "Editing with Nano Banana 2.1";
    answerOrder(server, generating({ log: [{ at: "2026-12-02T14:31:00Z", text }] }));
    act(() => stream.send({ ...orderEvent("app", { run: `${RECEIPT}-3`, step: "x" }), seq: 3 }));
    expect(await editor.findByText(text)).toBeInTheDocument();

    const versions = [...VERSIONS, version("v3", "2026-12-02T14:35:00Z")];
    const runs = [run({ state: "finished", versions: ["v3"] })];
    answerOrder(server, revision({ versions, current_version: "v3" }, {}, { runs }));
    act(() => stream.send({ ...orderEvent("status", {}), seq: 4 }));
    await waitFor(() => expect(editor.queryByRole("status", working)).toBeNull());
    expect(editor.getByRole("img", { name: "Revision 2" })).toBeInTheDocument();
    expect(editor.getByRole("button", { name: RUN })).toBeEnabled();
  });

  it("counts revisions in its footer, and locks, as the server words it", async () => {
    const revision_line = "Sending the result goes past the 2 free revisions, at no extra cost.";
    const design_lock = "T3 Code isn't running, so the design agent can't start.";
    const { editor } = await openDesignEditor(
      revision(
        { status: "blocked", blocked_reason: T3_DOWN },
        { revision_line, design_lock, ...LOCKED },
      ),
    );
    expect(editor.getByText(revision_line)).toBeInTheDocument();
    expect(editor.getByText(design_lock)).toBeInTheDocument();
    expect(editor.getByRole("button", { name: RUN })).toBeDisabled();
  });

  it("locks when the buyer approves while it is open", async () => {
    const { editor, server } = await openDesignEditor();
    const design_lock = "Locked: the buyer approved this design.";
    answerOrder(server, revision({ status: "approved" }, { design_lock, ...LOCKED }));
    act(() => stream.send({ ...orderEvent("status", {}), seq: 3 }));
    expect(await editor.findByText(design_lock)).toBeInTheDocument();
    expect(editor.getByRole("button", { name: RUN })).toBeDisabled();
  });
});

describe("the Mockup dialog", () => {
  const PORCH = { template: "porch", position: null };

  async function openMockup(page: Page = orderPage()) {
    const server = renderOrderPage(page).on("DELETE", "/api/orders/{receipt}/mockup", () =>
      orderPage(),
    );
    await press("Edit mockup");
    const dialog = screen.getByRole("dialog", { name: "Mockup" });
    /** Takes the porch template for this order. */
    const usePorch = async () => {
      const name = await within(dialog).findByText("porch", { selector: ".loc-tmpl__name" });
      const row = must(name.closest<HTMLElement>(".loc-tmpl"));
      fireEvent.click(must(row.querySelector(".loc-tmpl__head")));
      const use = within(row).getByRole("button", { name: "Use for this order" });
      await userEvent.click(use);
    };
    return { dialog, server, usePorch };
  }

  /** What each mockup save sent: the template and position, or `null` for a reset. */
  const saves = (server: Server) =>
    server.taken
      .filter((t) => t.path === `/api/orders/${RECEIPT}/mockup`)
      .map((t) => (t.method === "DELETE" ? null : t.body));

  it("previews the current design on the listing's mockup in the ordered colour", async () => {
    const { dialog } = await openMockup();
    await waitFor(() => {
      const img = dialog.querySelector(".preview-stage img");
      const url = new URL(img?.getAttribute("src") ?? "", window.location.origin);
      expect(Object.fromEntries(url.searchParams)).toMatchObject({
        design: `orders/${RECEIPT}/versions/v1.png`,
        template: "flat-lay-01",
        colour: "ivory",
      });
    });
    expect(within(dialog).getByText("Listing default")).toBeInTheDocument();
  });

  it("shows a template for this order while it saves, and sends a reset after that", async () => {
    const landing = deferred<Page>();
    const { dialog, server, usePorch } = await openMockup();
    server.on("PUT", "/api/orders/{receipt}/mockup", () => landing.promise);
    await usePorch();
    expect(await within(dialog).findByText("This order")).toBeInTheDocument();
    await press("Reset to listing");
    expect(saves(server)).toEqual([PORCH]);
    expect(within(dialog).getByText("Listing default")).toBeInTheDocument();
    landing.resolve(orderPage({ mockup: PORCH }));
    await waitFor(() => expect(saves(server)).toEqual([PORCH, null]));
    expect(within(dialog).getByText("Listing default")).toBeInTheDocument();
  });

  it("shows the template the server saved", async () => {
    const { dialog, server, usePorch } = await openMockup();
    server.on("PUT", "/api/orders/{receipt}/mockup", () => orderPage({ mockup: PORCH }));
    await usePorch();
    await waitFor(() => expect(saves(server)).toEqual([PORCH]));
    expect(await within(dialog).findByText("This order")).toBeInTheDocument();
  });

  it("is locked with the reason the server gives", async () => {
    const mockup_lock = "Locked while the order is blocked: start T3 Code, then retry the order.";
    const { dialog } = await openMockup(
      orderPage(
        { status: "blocked", blocked_reason: T3_DOWN },
        { presentation: presentation({ tools: { mockup_lock } }) },
      ),
    );
    expect(within(dialog).getByText(mockup_lock)).toBeInTheDocument();
  });
});

describe("Not right?", () => {
  it("re-runs a classified buyer message as the seller says, once they confirm", async () => {
    const page = revision();
    const reading = { classification: "question" as const, action: null };
    // The server appends the re-run naming the message; the chip shows the latest.
    const entries = [
      ...page.entries.map((entry) => (entry.id === "ask" ? { ...entry, reading } : entry)),
      timelineEntry("app", { title: "Re-run as Question." }, "2026-12-02T14:50:00Z"),
    ];
    const server = renderOrderPage(page).on(
      "POST",
      "/api/orders/{receipt}/messages/{message}/classification",
      () => ({ ...page, entries }),
    );
    const reclassified = () => posts(server, "messages/ask/classification");
    const item = within(must((await screen.findByText(GREENER)).closest("li")));
    expect(item.getByText("Changes requested")).toBeInTheDocument();
    // The buyer's first message has no reading to correct.
    expect(screen.getAllByRole("button", { name: "Not right?" })).toHaveLength(1);

    await press("Not right?");
    const choices = item.getAllByRole("menuitem").map((choice) => choice.textContent);
    const offered = ["Mark as approval", "Mark as question", "Mark as note, no reply needed"];
    expect(choices).toEqual(offered);
    await userEvent.click(item.getByRole("menuitem", { name: "Mark as approval" }));
    await press("Cancel");
    expect(item.getByText("Changes requested")).toBeInTheDocument();

    await press("Not right?");
    await userEvent.click(item.getByRole("menuitem", { name: "Mark as question" }));
    const asks = /Re-run as question: the order updates when you confirm\./;
    expect(item.getByText(asks)).toBeInTheDocument();
    expect(reclassified()).toEqual([]);
    await press("Confirm");
    expect(reclassified()).toEqual([{ classification: "question" }]);
    expect(await item.findByText("Question")).toBeInTheDocument();
    expect(screen.getByText("Re-run as Question.")).toBeInTheDocument();
  });
});
