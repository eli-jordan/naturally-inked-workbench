import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CustomListing, CustomQuestion } from "../../../api/customListings";
import { fakeCalibrator } from "../../../test/calibrator";
import * as samplesApi from "../../../api/samples";
import { fakeSamples } from "../../../test/samples";
import type { Sample, SamplesPage } from "../../../api/samples";
import { must } from "../../../test/helpers";
import { onPhone } from "../../../test/touch";
import type { TemplateSummary } from "../../../types";
import { SamplesPanel } from "./SamplesPanel";

const question = (over: Partial<CustomQuestion> & Pick<CustomQuestion, "id" | "type">) => ({
  label: "",
  required: true,
  max_length: null,
  options: [],
  fills: over.id,
  ...over,
});
const PHOTO = question({
  id: "photo",
  type: "photo",
  label: "Upload a clear photo of your pet's face",
  fills: "subject",
});
const NAME = question({
  id: "name",
  type: "text",
  label: "Name on the shirt",
  required: false,
  max_length: 12,
});
const SHAPE = question({
  id: "shape",
  type: "choice",
  label: "Badge shape",
  options: ["Round", "Oval"],
});

const TEE = "western-pet-tee";
const custom = (questions: CustomQuestion[] = [PHOTO, NAME]): CustomListing => ({
  brief: "A woodcut of the {subject}.",
  style_reference: null,
  messages: {},
  questions,
  proofs: [{ model: "nano-banana-2.1" }, { model: "gpt-image-2" }],
  proof_mockup: { template: "folded", position: null },
});

const AT = "2026-12-03T09:00:00Z";
const proof = (id: string, model: string, warning: string | null = null) => ({
  id,
  model,
  made_at: AT,
  verdict: "ok",
  warning,
  role: "candidate" as const,
});
const sample = (id: string, label: string, over: Partial<Sample> = {}): Sample => ({
  id,
  label,
  answers: { photo: "photo.jpg", name: label.toUpperCase() },
  proofs: [proof("v1", "nano-banana-2.1"), proof("v2", "gpt-image-2")],
  run: "samples-western-pet-tee-1",
  saved_at: AT,
  ...over,
});
const GOLDEN = sample("s1", "Golden");
const CALICO = sample("s2", "Calico");

const pageOf = (samples: Sample[], over: Partial<SamplesPage> = {}): SamplesPage => ({
  samples,
  run: null,
  thread: null,
  max_spend: "0.60",
  ...over,
});

type Run = NonNullable<SamplesPage["run"]>;

/** The listing's samples run, queued until `over` says otherwise. */
const run = (over: Partial<Run> = {}): Run => ({
  id: "samples-western-pet-tee-2",
  listing: TEE,
  job: "samples",
  notes: "",
  state: "queued",
  queued_at: AT,
  started_at: null,
  ended_at: null,
  thread_id: null,
  link: null,
  versions: [],
  log: [],
  summary: null,
  spend: null,
  error: null,
  ...over,
});

/** The panel over `samples`, or what the test has the server answer. */
function renderPanel(
  samples: Sample[] | SamplesPage | null,
  {
    questions,
    ...props
  }: Partial<ComponentProps<typeof SamplesPanel>> & {
    questions?: CustomQuestion[];
  } = {},
) {
  if (samples !== null)
    fakeSamples().listSamples.mockResolvedValue(Array.isArray(samples) ? pageOf(samples) : samples);
  const panel = (asked?: CustomQuestion[]) => (
    <SamplesPanel listing={TEE} custom={custom(asked)} colours={["ivory"]} {...props} />
  );
  const { rerender } = render(panel(questions));
  return { ask: (next: CustomQuestion[]) => rerender(panel(next)) };
}

beforeEach(() => {
  vi.spyOn(window, "open").mockReturnValue(null);
  fakeCalibrator().listTemplates.mockResolvedValue([]);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const button = (name: string | RegExp) => screen.findByRole("button", { name });
const press = async (name: string | RegExp) => fireEvent.click(await button(name));
const savesTo = (page: SamplesPage) => vi.spyOn(samplesApi, "saveSample").mockResolvedValue(page);

/** Opens the sample form from the button named `opener`. */
async function openForm(opener = "Add sample", dialog = "Add sample") {
  await press(opener);
  const element = screen.getByRole("dialog", { name: dialog });
  const form = within(element);
  return {
    ...form,
    element,
    answer: (label: RegExp, value: string) =>
      fireEvent.change(form.getByLabelText(label), { target: { value } }),
  };
}

describe("the sample form", () => {
  it("asks each current question as the buyer would answer it, the required ones first", async () => {
    const save = savesTo(pageOf([sample("s1", "Sample 1", { proofs: [] })]));
    const { ask } = renderPanel([]);
    const form = await openForm();
    expect(form.getByRole("button", { name: /Drop a photo here/ })).toBeInTheDocument();
    expect(form.getByLabelText(/Name on the shirt/)).toHaveAttribute("maxlength", "12");
    ask([PHOTO, NAME, SHAPE]);
    const choices = within(form.getByLabelText(/Badge shape/)).getAllByRole("option");
    expect(choices.map((o) => o.textContent)).toEqual(["Choose…", "Round", "Oval"]);

    const saving = form.getByRole("button", { name: "Save sample" });
    expect(saving).toBeDisabled();
    expect(form.getByText("Answer the required questions first")).toBeInTheDocument();
    const photo = new File(["x"], "pet.jpg", { type: "image/jpeg" });
    fireEvent.change(form.getByLabelText(/Photo for/), { target: { files: [photo] } });
    expect(saving).toBeDisabled();
    form.answer(/Badge shape/, "Oval");
    expect(saving).toBeEnabled();
    fireEvent.click(saving);
    const sent = { id: null, label: "Sample 1", answers: { shape: "Oval" }, photo };
    await waitFor(() => expect(save).toHaveBeenCalledWith(TEE, sent));
    expect(await screen.findByText("Not run")).toBeInTheDocument();
  });

  it("takes a photo dropped on the empty photo field, and ignores a file that isn't one", async () => {
    renderPanel([]);
    const form = await openForm();
    const drop = form.getByRole("button", { name: /Drop a photo here/ });
    const dropped = (name: string, type: string) => ({
      dataTransfer: { files: [new File(["x"], name, { type })] },
    });
    fireEvent.drop(drop, dropped("notes.txt", "text/plain"));
    expect(form.queryByRole("img", { name: "Sample photo" })).toBeNull();
    fireEvent.dragOver(drop, dropped("pet.png", "image/png"));
    fireEvent.drop(drop, dropped("pet.png", "image/png"));
    expect(await form.findByRole("img", { name: "Sample photo" })).toBeInTheDocument();
  });

  it("edits a sample's inputs, keeping its photo", async () => {
    const save = savesTo(pageOf([]));
    renderPanel([GOLDEN]);
    const form = await openForm("Edit inputs", "Edit sample");
    expect(form.getByRole("button", { name: "Save sample" })).toBeEnabled();
    form.answer(/Name on the shirt/, "WAFFLES");
    await press("Save sample");
    const sent = { id: "s1", label: "Golden", answers: { name: "WAFFLES" }, photo: null };
    await waitFor(() => expect(save).toHaveBeenCalledWith(TEE, sent));
  });
});

describe("the strip", () => {
  it("marks a sample not yet generated and one with a failed check", async () => {
    const warning = "Stray letters in the corner";
    renderPanel([
      sample("s1", "Frenchie", { proofs: [], run: null }),
      sample("s2", "Calico", { proofs: [proof("v1", "nano-banana-2.1", warning)] }),
      sample("s3", "Golden"),
    ]);
    const strip = within(await screen.findByRole("listbox", { name: "Samples" }));
    const options = strip.getAllByRole("option");
    const marks = options.map((option) => [
      within(option).queryAllByText("Not run").length,
      within(option).queryAllByLabelText("A proof failed a check").length,
    ]);
    expect(marks).toEqual([
      [1, 0],
      [0, 1],
      [0, 0],
    ]);
    expect(strip.getByRole("button", { name: "Add sample" })).toBeInTheDocument();
    fireEvent.click(must(options[1]));
    expect(options[1]).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText(warning)).toBeInTheDocument();
  });
});

describe("the selected sample", () => {
  const MOCKUP = "Open GPT Image 2 mockup";
  const following = (first: HTMLElement, second: HTMLElement) =>
    first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING;

  it("shows its inputs, then each proof as design beside mockup, all of them in the lightbox", async () => {
    renderPanel([sample("s1", "Frenchie, no name"), CALICO]);
    const answer = await screen.findByText("FRENCHIE, NO NAME");
    const design = await button("Open GPT Image 2 design");
    const mockup = await button(MOCKUP);
    expect(following(answer, design)).toBeTruthy();
    expect(following(design, mockup)).toBeTruthy();
    const file = "design=listings%2Fwestern-pet-tee%2Fsamples%2Fs1%2Fproofs%2Fv2.png";
    expect(mockup.querySelector("img")).toHaveAttribute("src", expect.stringContaining(file));

    fireEvent.click(mockup);
    const box = within(screen.getByRole("dialog"));
    expect(box.getByText("Frenchie, no name · GPT Image 2 · mockup on Ivory")).toBeVisible();
    expect(box.getByText("4 / 8")).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(box.getByText("Calico · Nano Banana 2.1 · design")).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(box.getByText("Calico · Nano Banana 2.1 · mockup on Ivory")).toBeInTheDocument();
  });

  it.each([
    [
      "the first listing colour the proof mockup's template has a photo for",
      ["comfort-colors-ivory", "comfort-colors-moss"],
      "moss",
      "Moss",
    ],
    ["the first colour when the template has none of them", ["crimson"], "blue-jean", "Blue Jean"],
  ])("draws the mockup on %s", async (_, colours, colour, named) => {
    const file = (name: string) => `mockup-templates/folded/${name}.png`;
    const folded = {
      name: "folded",
      kind: "colour-matrix",
      colours,
      photos: colours.map((name) => ({ colour: name, file: file(name) })),
      has_config: true,
      labels: [],
      status: "calibrated",
      status_reason: null,
      width: 1000,
      height: 1000,
      renderer: "photo-warp",
    } as unknown as TemplateSummary;
    fakeCalibrator().listTemplates.mockResolvedValue([folded]);
    renderPanel([GOLDEN], { colours: ["blue-jean", "moss"] });
    const mockup = await button(MOCKUP);
    const drawn = expect.stringContaining(`colour=${colour}`);
    await waitFor(() => expect(mockup.querySelector("img")).toHaveAttribute("src", drawn));
    fireEvent.click(mockup);
    expect(screen.getByText(`Golden · GPT Image 2 · mockup on ${named}`)).toBeInTheDocument();
  });
});

describe("the run bar", () => {
  const session = () => screen.queryByRole("link", { name: /Agent session/ });

  it("Generate starts a run with the cap and shows the proofs being made", async () => {
    const both = [GOLDEN, CALICO];
    const generate = fakeSamples().generateSamples.mockResolvedValue(pageOf(both, { run: run() }));
    renderPanel(both);
    const cap = await screen.findByLabelText("Spending cap for this run");
    expect(cap).toHaveValue("0.60");
    fireEvent.change(cap, { target: { value: "0.45" } });
    await press("Generate");
    await waitFor(() => expect(generate).toHaveBeenCalledWith(TEE, "0.45"));
    expect(await screen.findByText("2 × 2 proofs")).toBeInTheDocument();
    expect(await button("Generating…")).toBeDisabled();
  });

  it("links the agent session once the working run's turn has started the thread", async () => {
    const working = run({ id: "samples-western-pet-tee-1", state: "running", started_at: AT });
    const link = "https://app.t3.codes/threads/t2";
    const thread = { thread_id: "t2", link, started_at: AT };
    fakeSamples()
      .listSamples.mockResolvedValueOnce(pageOf([GOLDEN], { run: working }))
      .mockResolvedValue(pageOf([GOLDEN], { run: working, thread }));
    renderPanel(null);
    expect(await screen.findByText("1 × 2 proofs")).toBeInTheDocument();
    expect(session()).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Agent session/ })).not.toBeInTheDocument();
    await waitFor(() => expect(session()).toHaveAttribute("href", link), { timeout: 4000 });
  });

  it("keeps the link to the listing's thread between runs", async () => {
    const link = "https://app.t3.codes/threads/t";
    renderPanel(pageOf([GOLDEN], { thread: { thread_id: "t", link, started_at: AT } }));
    expect(await button("Generate")).toBeInTheDocument();
    expect(session()).toHaveAttribute("href", link);
  });
});

describe("removing a sample", () => {
  const printing = (colour: string, id: string) => ({
    template: "flat-lay-01",
    colour,
    sample: { id, proof: "v1" },
  });

  it.each([
    ["warns which listing images print it before removing it", [printing("black", "s1")]],
    ["removes one no listing image prints at once", []],
  ])("%s", async (_, media) => {
    const remove = fakeSamples().removeSample.mockResolvedValue(pageOf([CALICO]));
    renderPanel([GOLDEN, CALICO], { media: [...media, printing("ivory", "s2")] });
    await press("Remove");
    if (media.length > 0) {
      const dialog = screen.getByRole("dialog", { name: "Remove Golden?" });
      expect(dialog).toHaveTextContent("1 listing image prints its proof: flat-lay-01 · black.");
      expect(remove).not.toHaveBeenCalled();
      await press("Remove sample");
    }
    await waitFor(() => expect(remove).toHaveBeenCalledWith(TEE, "s1"));
    if (media.length === 0) expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("preferring a proof", () => {
  it("marks the first proof preferred until another is chosen, saving the listing first", async () => {
    const order: string[] = [];
    const prefer = fakeSamples().preferProof.mockImplementation(async () => {
      order.push("prefer");
      return pageOf([sample("s1", "Golden", { preferred: "v2" })]);
    });
    renderPanel([GOLDEN], {
      beforePrefer: async () => void order.push("flush"),
      onPreferred: () => void order.push("refresh"),
    });
    const preferred = async (model: string) =>
      expect(await button(`${model} is preferred`)).toHaveAttribute("aria-pressed", "true");
    await preferred("Nano Banana 2.1");
    await press("Prefer GPT Image 2");
    await waitFor(() => expect(order).toEqual(["flush", "prefer", "refresh"]));
    expect(prefer).toHaveBeenCalledWith(TEE, "s1", "v2");
    await preferred("GPT Image 2");
  });

  it("offers no choice for a sample with one proof", async () => {
    renderPanel([sample("s1", "Golden", { proofs: [proof("v1", "gpt-image-2")] })]);
    await button(/Open .* design/);
    expect(screen.queryByRole("button", { name: /prefer/i })).toBeNull();
  });
});

/** On a phone (interactions, *Phone*): Add sample and Edit inputs open the form as a
 * full-screen sheet over the panel. */
describe.each([
  ["upright", false],
  ["on its side", true],
])("on a phone held %s", (_held, sideways) => {
  const questions = [{ ...NAME, required: true }];
  const answers = { name: "BISCUIT" };
  const golden = sample("s1", "Golden", { answers, proofs: [], run: null });

  beforeEach(() => onPhone({ sideways }));

  it("adds a sample in a full-screen sheet, the panel kept behind it", async () => {
    const save = savesTo(pageOf([golden]));
    renderPanel([], { questions });
    const sheet = await openForm();
    expect(sheet.element).toHaveClass("phone-screen");
    expect(sheet.queryByRole("button", { name: "Done" })).toBeNull();
    expect(screen.getByRole("listbox", { name: "Samples" })).toBeInTheDocument();
    sheet.answer(/Name on the shirt/, "BISCUIT");
    await press("Save sample");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const sent = { id: null, label: "Sample 1", answers, photo: null };
    expect(save).toHaveBeenCalledWith(TEE, sent);
  });

  it("edits a sample's inputs in the sheet, which Cancel closes", async () => {
    renderPanel([golden], { questions });
    const sheet = await openForm("Edit inputs", "Edit sample");
    expect(sheet.element).toHaveClass("phone-screen");
    expect(sheet.getByLabelText(/Name on the shirt/)).toHaveValue("BISCUIT");
    await press("Cancel");
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
