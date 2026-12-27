import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { type ComponentProps, useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fakeCalibrator } from "../../test/calibrator";
import { fakeApi, refusal } from "../../test/api";
import type { CustomListing, CustomQuestion } from "../../api/customListings";
import type { Sample } from "../../api/samples";
import { must } from "../../test/helpers";
import { listingDetail } from "../../test/listings";
import { onPhone } from "../../test/touch";
import type { ListingDetail, TemplateSummary } from "../../types";
import { CustomisationTab } from "./CustomisationTab";

// The picker has its own tests (MockupPicker.test.tsx); here only what the tab passes and saves.
vi.mock("../../mockups/MockupPicker", () => ({
  MockupPicker: (props: { colours: string[]; design: string; onChange: (c: unknown) => void }) => (
    <button type="button" onClick={() => props.onChange({ template: "porch", position: null })}>
      {`Use porch on ${props.colours.join(", ")} with ${props.design}`}
    </button>
  ),
}));

const PHOTO: CustomQuestion = {
  id: "q1",
  type: "photo",
  label: "Upload a clear photo of your pet's face",
  required: true,
  max_length: null,
  options: [],
  fills: "subject",
};
const NAME: CustomQuestion = {
  id: "q2",
  type: "text",
  label: "Name on the shirt",
  required: false,
  max_length: 12,
  options: [],
  fills: "name",
};
const CUSTOM: CustomListing = {
  brief: "A woodcut badge of the {subject}.",
  style_reference: "./style-reference.png",
  messages: {},
  questions: [PHOTO, NAME],
  proofs: [{ model: "nano-banana-2.1" }, { model: "gpt-image-2" }],
  proof_mockup: null,
};
const FOLDED = { proof_mockup: { template: "folded", position: null } };

type SamplesPanel = ComponentProps<typeof CustomisationTab>["samples"];

/** The tab inside a parent that keeps the listing, as the editor's autosave does. */
function renderTab(
  over: Partial<CustomListing> = {},
  listing: Partial<ListingDetail> = {},
  samples: SamplesPanel = () => null,
) {
  const saves: CustomListing[] = [];
  function Harness() {
    const [detail, setDetail] = useState(
      listingDetail({
        name: "western-pet-tee",
        kind: "custom",
        colors: ["ivory", "black"],
        custom: { ...CUSTOM, ...over },
        ...listing,
      }),
    );
    return (
      <CustomisationTab
        detail={detail}
        onUpdate={(patch) => {
          saves.push(patch.custom as CustomListing);
          setDetail((d) => ({ ...d, ...patch }));
        }}
        onFlush={vi.fn()}
        samples={samples}
      />
    );
  }
  render(<Harness />);
  return { saves, last: () => must(saves.at(-1)) };
}

beforeEach(() => {
  fakeCalibrator().listTemplates.mockResolvedValue([]);
  fakeApi().on("GET", "/api/proof-models", () => [
    { id: "nano-banana-2.1", cost: "0.03" },
    { id: "gpt-image-2", cost: "0.05" },
  ]);
});

afterEach(() => vi.unstubAllGlobals());

const region = (name: string) => screen.getByRole("region", { name });
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const click = (name: string | RegExp) => fireEvent.click(button(name));
const type = (name: string) => screen.getByRole("radio", { name });
const change = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

/** Fills in the open question's text and variable. */
function ask(text: string, fills: string) {
  change("Question the buyer sees", text);
  change("Fills", fills);
}

describe("Buyer questions", () => {
  it("lists each question's type, text, required, limit and variable, and opens one", () => {
    renderTab();
    const rows = within(region("Buyer questions")).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("Photo upload · Required · fills {subject}");
    expect(rows[1]).toHaveTextContent("Text · up to 12 · Optional · fills {name}");
    expect(region("Buyer questions")).toHaveTextContent("2 of 5 · Etsy allows one photo upload");

    click(/Upload a clear photo/);
    expect(type("Photo upload")).toBeEnabled();
    expect(screen.getByLabelText("Question the buyer sees")).toHaveValue(PHOTO.label);
  });

  it("adds a photo question first, only one, then a text one with its limit", () => {
    const { last } = renderTab({ questions: [] });
    click("Add question");
    expect(type("Photo upload")).toBeChecked();
    ask("Your pet's photo", "subject");
    click("Save question");

    click("Add question");
    expect(type("Photo upload")).toBeDisabled();
    expect(type("Text")).toBeChecked();
    ask(NAME.label, "name");
    change("Max characters", "12");
    click("Save question");

    const id = expect.stringMatching(/^q/) as string;
    expect(last().questions).toEqual([
      { ...PHOTO, id, label: "Your pet's photo", required: false },
      { ...NAME, id },
    ]);
  });

  it("makes a question a choice, which has no limit, dropping its blank options", () => {
    const { last } = renderTab();
    click(/Name on the shirt/);
    fireEvent.click(type("Choice"));
    click("+ Add option");
    expect(screen.getByLabelText("Option 3")).toHaveValue("");
    change("Option 1", "Desert");
    fireEvent.click(screen.getByRole("checkbox", { name: "Required" }));
    click("Save question");

    expect(last().questions).toEqual([
      PHOTO,
      { ...NAME, type: "choice", required: true, max_length: null, options: ["Desert"] },
    ]);
  });

  it("never gives a new question the id of one removed, whose sample answers remain", () => {
    const { last } = renderTab();
    click("Remove question 2");
    expect(last().questions).toEqual([PHOTO]);
    click("Add question");
    ask("Pet's name", "name");
    click("Save question");

    expect(last().questions.map((q) => q.id)).not.toContain("q2");
  });

  it("refuses a variable another question already fills", () => {
    renderTab();
    click("Add question");
    ask("Nickname", "name");
    expect(button("Save question")).toBeDisabled();
    expect(screen.getByText("Another question fills {name}")).toBeInTheDocument();
  });

  it("stops at five questions", () => {
    renderTab({ questions: [1, 2, 3, 4, 5].map((n) => ({ ...NAME, id: `q${n}` })) });
    expect(button("Add question")).toBeDisabled();
    expect(region("Buyer questions")).toHaveTextContent("5 of 5");
  });
});

describe("Style reference", () => {
  const UPLOAD = "/api/listings/{name}/style-reference";
  const image = (name: string, mime: string) => new File(["x"], name, { type: mime });
  const drop = (on: HTMLElement, files: File[], types = ["Files"]) =>
    fireEvent.drop(on, { dataTransfer: { files, types } });

  it("shows the reference with Replace and Remove, and Remove clears it", () => {
    const { last } = renderTab();
    const img = screen.getByRole("img", { name: "Style reference" });
    expect(img.getAttribute("src")).toContain("/api/files/style-references/western-pet-tee/");
    expect(screen.getByText("style-reference.png")).toBeInTheDocument();
    expect(screen.getByText(/No lettering in the image/)).toBeInTheDocument();
    expect(button("Replace")).toBeInTheDocument();
    click("Remove");
    expect(last().style_reference).toBeNull();
    expect(screen.getByText("Drop an image here or click to upload")).toBeInTheDocument();
  });

  it("uploads a dropped image, keeping the brief typed while it uploads", async () => {
    let answer: (ref: { ref: string }) => void = () => {};
    const server = fakeApi().on("PUT", UPLOAD, () => new Promise((done) => (answer = done)));
    const { last } = renderTab({ style_reference: null });
    drop(button(/Drop an image here/), [image("badge.jpg", "image/jpeg")]);
    change("Style brief", "Bold {name}");
    expect(last().brief).toBe("Bold {name}");
    await waitFor(() =>
      expect(server.sent("PUT", "/api/listings/western-pet-tee/style-reference")).toHaveLength(1),
    );
    answer({ ref: "./style-reference.jpg" });

    expect(await screen.findByText("style-reference.jpg")).toBeInTheDocument();
    expect(last()).toMatchObject({
      style_reference: "./style-reference.jpg",
      brief: "Bold {name}",
    });
  });

  it.each<[string, () => void]>([
    ["dropped on it", () => drop(screen.getByRole("img"), [image("new.png", "image/png")])],
    [
      "chosen",
      () =>
        fireEvent.change(screen.getByLabelText("Upload a style reference", { selector: "input" }), {
          target: { files: [image("a.png", "image/png")] },
        }),
    ],
  ])("says why a replacement %s was refused", async (_how, replace) => {
    fakeApi().on("PUT", UPLOAD, () => refusal(422, "a style reference must be a PNG or JPEG"));
    renderTab();
    replace();
    expect(await screen.findByRole("alert")).toHaveTextContent("must be a PNG or JPEG");
  });

  it("says why a drop didn't upload", () => {
    const server = fakeApi();
    renderTab({ style_reference: null });

    drop(button(/Drop an image here/), [], ["text/uri-list"]);
    expect(screen.getByRole("alert")).toHaveTextContent("That drop had no image file");
    drop(button(/Drop an image here/), [image("a.gif", "image/gif")]);
    expect(screen.getByRole("alert")).toHaveTextContent("a.gif isn't a PNG or JPG.");
    expect(server.sent("PUT", "/api/listings/western-pet-tee/style-reference")).toEqual([]);
  });

  it("waits for a name before it can upload", () => {
    renderTab({ style_reference: null }, { name: "" });
    expect(button(/Drop an image here/)).toBeDisabled();
    expect(screen.getByText("Name the listing to upload a reference.")).toBeInTheDocument();
  });

  it("grows the brief with its text on a phone", () => {
    renderTab();
    expect(screen.getByLabelText("Style brief")).toHaveClass("phone:[field-sizing:content]");
  });
});

describe("Proofs per order", () => {
  const proofs = () => region("Proofs per order");

  it("shows each proof's model, why and cost, and deletes all but the last", async () => {
    const { last } = renderTab();
    await within(proofs()).findByText("Follows the style reference closely");
    expect(screen.getByLabelText("Model for proof 2")).toHaveValue("gpt-image-2");
    expect(proofs()).toHaveTextContent("$0.05");
    expect(proofs()).toHaveTextContent("2 proofs to pick from · about $0.08 per order");

    click("Remove proof 1");
    expect(last().proofs).toEqual([{ model: "gpt-image-2" }]);
    expect(button("Remove proof 1")).toBeDisabled();
    expect(proofs()).toHaveTextContent("1 proof to pick from · about $0.05 per order");
  });

  it("adds a proof up to four, and changes one's model", async () => {
    const { last } = renderTab({ proofs: [{ model: "gpt-image-2" }] });
    const add = await screen.findByRole("button", { name: "Add proof" });
    fireEvent.click(add);
    expect(last().proofs).toEqual([{ model: "gpt-image-2" }, { model: "nano-banana-2.1" }]);
    change("Model for proof 1", "nano-banana-2.1");
    expect(last().proofs).toEqual([{ model: "nano-banana-2.1" }, { model: "nano-banana-2.1" }]);
    fireEvent.click(add);
    fireEvent.click(add);
    expect(last().proofs).toHaveLength(4);
    expect(add).toBeDisabled();
    expect(proofs()).toHaveTextContent("4 proofs to pick from");
  });

  it("says when the proof models couldn't be loaded", async () => {
    fakeApi().on("GET", "/api/proof-models", () => refusal(500, "the price list is unreadable"));
    renderTab();
    expect(await within(proofs()).findByRole("alert")).toHaveTextContent(
      "the price list is unreadable",
    );
  });
});

describe("Proof mockup", () => {
  const mockup = () => region("Proof mockup");
  const dialog = () => screen.queryByRole("dialog", { name: "Proof mockup" });

  const sample = (label: string, proofs: string[]): Sample => ({
    id: label.toLowerCase(),
    label,
    answers: {},
    saved_at: "2026-12-04T09:00:00Z",
    proofs: proofs.map((id) => ({
      id,
      made_at: "2026-12-04T10:00:00Z",
      model: "nano-banana-2.1",
      role: "candidate",
    })),
  });

  it.each([
    ["the style reference", [], "style-reference.png", ""],
    [
      "Goldie's proof",
      [sample("Goldie", ["v3", "v4"])],
      "samples%2Fgoldie%2Fproofs%2Fv3.png",
      "&v=2026-12-04T10%3A00%3A00Z",
    ],
  ])("is one row, shown on %s, the picker closed", async (on, made, design, version) => {
    const samples = [sample("Pug", []), ...made];
    /** Reports the samples once, as SamplesPanel does when they load. */
    function Reports({ to }: { to: Parameters<SamplesPanel>[1] }) {
      useEffect(() => to(samples), [to]);
      return null;
    }
    renderTab(FOLDED, {}, (_custom, onSamples) => <Reports to={onSamples} />);

    await waitFor(() => expect(mockup()).toHaveTextContent(`Shown on ${on}`));
    expect(within(mockup()).getByText("folded")).toBeInTheDocument();
    expect(within(mockup()).getByRole("img", { name: "folded mockup" })).toHaveAttribute(
      "src",
      `/api/mockup-preview?design=listings%2Fwestern-pet-tee%2F${design}&template=folded&colour=ivory&scale=tile${version}`,
    );
    expect(mockup()).toHaveTextContent("default position");
    expect(dialog()).toBeNull();
  });

  it("asks for a mockup when the listing has none yet, and can't use one before it is picked", () => {
    renderTab();
    expect(within(mockup()).getByText("No proof mockup yet.")).toBeInTheDocument();
    click("Choose a mockup…");
    expect(button("Use this mockup")).toBeDisabled();
  });

  it("picks one in a wide dialog on the listing's colours, saved on Use this mockup", () => {
    const { last, saves } = renderTab(FOLDED);
    click("Change mockup…");
    expect(dialog()).toHaveAttribute("aria-modal", "true");
    click("Use porch on ivory, black with listings/western-pet-tee/style-reference.png");
    expect(saves).toEqual([]);
    click("Use this mockup");

    expect(last().proof_mockup).toEqual({ template: "porch", position: null });
    expect(within(mockup()).getByText("porch")).toBeInTheDocument();
    expect(dialog()).toBeNull();
  });

  it.each([
    ["using the one it has", ["Use this mockup"]],
    ["Cancel", [/^Use porch/, "Cancel"]],
  ])("closes without saving on %s", (_how, presses) => {
    const { saves } = renderTab(FOLDED);
    click("Change mockup…");
    presses.forEach(click);
    expect(dialog()).toBeNull();
    expect(saves).toEqual([]);
    expect(within(mockup()).getByText("folded")).toBeInTheDocument();
  });

  it("says when the position was adjusted", () => {
    const corner = { x: 0, y: 0 };
    renderTab({
      proof_mockup: {
        template: "folded",
        position: { bounding_box: [corner, corner, corner, corner] },
      },
    });
    expect(mockup()).toHaveTextContent("position adjusted");
  });

  it("asks for a reference before it can preview", () => {
    renderTab({ style_reference: null });
    expect(within(mockup()).queryByRole("button")).toBeNull();
    expect(
      screen.getByText(/Upload a style reference or add a sample to preview/),
    ).toBeInTheDocument();
  });

  it("shows the first listing colour the template has a photo for, as samples are", async () => {
    const photos = [{ colour: "comfort-colors-ivory", file: "mockup-templates/folded/ivory.png" }];
    fakeCalibrator().listTemplates.mockResolvedValue([
      { name: "folded", kind: "colour-matrix", photos } as unknown as TemplateSummary,
    ]);
    renderTab(FOLDED, { colors: ["black", "ivory"] });

    const img = screen.getByRole("img", { name: "folded mockup" });
    await waitFor(() =>
      expect(img).toHaveAttribute("src", expect.stringContaining("colour=ivory")),
    );
  });

  it.each([
    ["Choose a mockup…", {}],
    ["Change mockup…", FOLDED],
  ])("%s opens a full-screen sheet on a phone, which saves at once", (open, custom) => {
    onPhone();
    const { last } = renderTab(custom);
    click(open);
    expect(dialog()).toHaveClass("phone-screen");
    click(/^Use porch/);
    expect(last().proof_mockup).toEqual({ template: "porch", position: null });
    expect(within(mockup()).getByText("porch")).toBeInTheDocument();
    click("Done");
    expect(dialog()).toBeNull();
  });
});

it("puts Inputs, then Outputs, then the samples panel, which gets the current questions", () => {
  renderTab({}, {}, ({ questions }) => <p>{questions.map((q) => q.fills).join(", ")}</p>);
  const dock = screen.getByRole("complementary", { name: "Samples" });
  expect(dock).toHaveTextContent(/^subject, name$/);
  click("Remove question 1");
  expect(dock).toHaveTextContent(/^name$/);

  const [inputs, outputs] = ["Inputs", "Outputs"].map((name) =>
    screen.getByRole("heading", { name }),
  );
  expect(must(inputs).compareDocumentPosition(must(outputs))).toBe(
    Node.DOCUMENT_POSITION_FOLLOWING,
  );
  expect(must(outputs).compareDocumentPosition(dock)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
});
