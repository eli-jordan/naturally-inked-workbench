import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../../api/client";
import type { CustomListing } from "../../../api/customListings";
import * as api from "../../../api/listingMessages";
import * as files from "../../../api/messageFiles";
import type { ListingBuyerMessages, MessageFile, MessageKind } from "../../../api/listingMessages";
import { must } from "../../../test/helpers";
import { onPhone } from "../../../test/touch";
import { listingDetail } from "../../../test/listings";
import type { ListingDetail } from "../../../types";
import { BuyerMessagesTab } from "./BuyerMessagesTab";

const KINDS: [MessageKind, string][] = [
  ["photo-request", "Photo request"],
  ["proof", "Proof"],
  ["revised-proof", "Revised proof"],
  ["extra-revised-proof", "Revised proof, first extra"],
  ["extra-revision-price", "Extra revision price"],
  ["reminder", "Reminder"],
  ["printing-notice", "Printing notice"],
];
const ref = (kind: string) => `common-copy/buyer_messages/default-${kind}.md`;

function file(over: Partial<MessageFile> & { ref: string; title: string }): MessageFile {
  return {
    summary: null,
    targets: ["buyer-message"],
    kinds: [],
    body: "",
    revision: "r1",
    default_body: null,
    edited: false,
    used_by_others: 0,
    ...over,
  };
}

const SEEDED = KINDS.map(([kind, title]) =>
  file({
    ref: ref(kind),
    title,
    targets: ["buyer-message", kind],
    kinds: [kind],
    body: `Hi {buyer_first_name}, the ${title.toLowerCase()}.`,
    default_body: `Hi {buyer_first_name}, the ${title.toLowerCase()}.`,
    used_by_others: 5,
  }),
);
const FILES = [
  ...SEEDED,
  file({
    ref: "common-copy/buyer_messages/reminder-friendly.md",
    title: "Reminder, friendly",
    targets: ["buyer-message", "reminder"],
    kinds: ["reminder"],
    used_by_others: 2,
    body: "Nudge",
  }),
  file({
    ref: "common-copy/buyer_messages/proof-holiday.md",
    title: "Proof, holiday rush",
    targets: ["buyer-message", "proof"],
    kinds: ["proof"],
    summary: "The proof, with the Christmas cut-off date.",
    body: "Approved by 14 December, it arrives before Christmas.",
  }),
];
const OWN_PROOF = "Hi {buyer_first_name}\nThe banner reads {name}.\nThanks";

const DATA: ListingBuyerMessages = {
  kinds: KINDS.map(([kind, title]) => ({ kind, title, default_ref: ref(kind) })),
  messages: [],
  files: FILES,
  placeholders: {
    order: [
      { key: "buyer_first_name", label: "Buyer's first name" },
      { key: "shop_name", label: "Shop name" },
    ],
    questions: [
      { key: "name", label: "Name on the shirt" },
      { key: "badge_colour", label: "Badge colour" },
    ],
  },
  samples: [
    { id: "s1", label: "Golden · BISCUIT" },
    { id: "s2", label: "Frenchie · no name" },
  ],
};

const VALUES: Record<string, Record<string, string>> = {
  s1: { buyer_first_name: "Sarah", name: "BISCUIT", badge_colour: "gold" },
  s2: { buyer_first_name: "Tom", name: "", badge_colour: "silver" },
};

/** The server's fill rule, enough for the tab: a line with an empty placeholder is left out. */
function fakePreview(_listing: string, _kind: MessageKind, text: string, sample: string | null) {
  const values = VALUES[sample ?? ""] ?? {};
  const lines = text.split("\n");
  const kept = lines.filter((line) =>
    [...line.matchAll(/\{([a-z_]+)\}/g)].every((m) => (values[m[1] ?? ""] ?? "") !== ""),
  );
  return Promise.resolve({
    lines: kept.map((line) =>
      line
        .split(/(\{[a-z_]+\})/)
        .filter(Boolean)
        .map((part) => {
          const key = /^\{([a-z_]+)\}$/.exec(part)?.[1] ?? null;
          return { text: key ? (values[key] ?? "") : part, placeholder: key };
        }),
    ),
    dropped: lines.length - kept.length,
  });
}

function renderTab(
  messages: CustomListing["messages"] = {
    proof: { text: OWN_PROOF },
    reminder: { ref: "common-copy/buyer_messages/reminder-friendly.md" },
  },
) {
  const saves: CustomListing[] = [];
  const flush = vi.fn();
  function Harness() {
    const [detail, setDetail] = useState<ListingDetail>(
      listingDetail({
        name: "western-pet-portrait",
        kind: "custom",
        custom: {
          brief: "",
          style_reference: null,
          questions: [],
          proofs: [],
          proof_mockup: null,
          messages,
        },
      }),
    );
    return (
      <BuyerMessagesTab
        detail={detail}
        onUpdate={(patch) => {
          saves.push(patch.custom as CustomListing);
          setDetail((d) => ({ ...d, ...patch }));
        }}
        onFlush={flush}
      />
    );
  }
  render(<Harness />);
  return { last: (): CustomListing => must(saves[saves.length - 1]), flush };
}

beforeEach(() => {
  vi.spyOn(api, "getListingMessages").mockResolvedValue(structuredClone(DATA));
  vi.spyOn(api, "previewMessage").mockImplementation(fakePreview);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const list = () => screen.getByRole("list", { name: "Buyer messages" });
const rowOf = (name: RegExp) => within(list()).getByRole("button", { name });
const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const text = (kind: string) => screen.getByLabelText<HTMLTextAreaElement>(`${kind} text`);
const view = (name: "Preview" | "Edit") =>
  fireEvent.click(
    within(screen.getByRole("radiogroup", { name: "View" })).getByRole("radio", { name }),
  );
/** The tab, once it has opened on the listing's own proof. */
async function openTab() {
  const tab = renderTab();
  await screen.findByRole("button", { name: /Written for this listing/ });
  return tab;
}

/** Selects the message named `name` and switches to Edit. */
function edit(name: RegExp) {
  fireEvent.click(rowOf(name));
  view("Edit");
}

/** Opens where the message's text can come from, and reads the choices. */
function openSource() {
  const name = /common-copy|Written for this listing/;
  fireEvent.click(screen.getByRole("button", { expanded: false, name }));
  const sources = within(screen.getByRole("listbox", { name: "Message text sources" }));
  return () => sources.getAllByRole("option").map((option) => option.textContent ?? "");
}

describe("Buyer messages tab", () => {
  it("opens on the listing's own proof, previewed from its samples", async () => {
    await openTab();
    expect(await screen.findByText("BISCUIT")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "Frenchie · no name" }));
    const left = "1 line left out: this order has no value for it.";
    expect(await screen.findByText(left)).toBeInTheDocument();
    expect(screen.queryByText(/The banner reads/)).toBeNull();
  });

  it("tags each message with where its text comes from, in the desktop's split", async () => {
    await openTab();
    for (const [name, tag] of [
      [/^2 Proof/, "This listing"],
      [/Reminder/, "Reminder, friendly"],
      [/Printing notice/, "Shop default"],
    ] as const)
      expect(within(rowOf(name)).getByText(tag)).toBeInTheDocument();
    expect(list()).not.toHaveClass("rounded-[22px]");
    expect(list().querySelector(".message-row__caret")).toBeNull();
    expect(screen.queryByRole("button", { name: "All messages" })).toBeNull();
  });

  it("inserts a question placeholder at the caret and saves with the listing", async () => {
    const { last, flush } = await openTab();
    view("Edit");
    text("Proof").setSelectionRange(0, 0);
    press("Badge colour");
    expect(text("Proof").value).toBe(`{badge_colour}${OWN_PROOF}`);
    expect(last().messages?.proof?.text).toBe(`{badge_colour}${OWN_PROOF}`);
    expect(flush).toHaveBeenCalled();
  });

  it("warns that a shared file changes other listings, and copies it to this listing", async () => {
    const { last } = await openTab();
    edit(/Reminder/);
    expect(screen.getByRole("note")).toHaveTextContent("3 custom listings use Reminder, friendly.");
    press("Edit for this listing only");
    expect(screen.queryByRole("note")).toBeNull();
    expect(last().messages?.reminder).toEqual({ text: "Nudge" });
    expect(within(rowOf(/Reminder/)).getByText("This listing")).toBeInTheDocument();
  });

  it("finds a file written for the message by search and uses it for this listing", async () => {
    const { last } = await openTab();
    const options = openSource();
    expect(options().some((o) => o.includes("Proof, holiday rush"))).toBe(true);
    expect(options().filter((o) => /Reminder|Revised proof/.test(o))).toEqual([]);
    fireEvent.change(screen.getByLabelText("Search common copy"), { target: { value: "holiday" } });
    expect(options()).toHaveLength(2);
    fireEvent.click(screen.getByRole("option", { name: "Proof, holiday rush" }));
    expect(last().messages?.proof).toEqual({ ref: "common-copy/buyer_messages/proof-holiday.md" });
    expect(await screen.findByText(/arrives before Christmas/)).toBeInTheDocument();
  });

  it("goes back to the shop default from text written for this listing", async () => {
    const { last } = await openTab();
    view("Edit");
    press("Use the shop default");
    expect(last().messages?.proof).toBeUndefined();
    const source = { name: /common-copy\/buyer_messages\/default-proof\.md/ };
    expect(screen.getByRole("button", source)).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("Proof is the shop default");
  });

  it("makes a new common-copy file from the current text", async () => {
    const made = "common-copy/buyer_messages/proof-2.md";
    const create = vi
      .spyOn(files, "createMessageFile")
      .mockResolvedValue(file({ ref: made, title: "Proof 2", body: OWN_PROOF }));
    const { last } = await openTab();
    openSource();
    press("New common-copy file from this text");
    const source = { name: /buyer_messages\/proof-2\.md/ };
    expect(await screen.findByRole("button", source)).toBeInTheDocument();
    const asked = ["buyer-messages", "proof", OWN_PROOF, "western-pet-portrait"];
    expect(create).toHaveBeenCalledWith(...asked);
    expect(last().messages?.proof).toEqual({ ref: made });
    expect(screen.getByRole("radio", { name: "Edit" })).toHaveAttribute("aria-checked", "true");
  });

  it("saves an edited file when the text is left; a stale write overwrites nothing and reloads", async () => {
    const save = vi
      .spyOn(files, "saveMessageFile")
      .mockImplementationOnce(async (_family, f, body) => ({
        ...(f as MessageFile),
        body,
        revision: "r2",
      }))
      .mockRejectedValue(new ApiError(412, "changed on disk, nothing overwritten"));
    await openTab();
    edit(/Reminder/);
    const written = "Any thoughts, {buyer_first_name}?";
    fireEvent.change(text("Reminder"), { target: { value: written } });
    expect(screen.getByRole("status")).toHaveTextContent("Saves when you leave the text");
    fireEvent.blur(text("Reminder"));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Saved"));
    const reminder = { ref: "common-copy/buyer_messages/reminder-friendly.md" };
    const asked = ["buyer-messages", expect.objectContaining(reminder), written];
    expect(save.mock.calls).toEqual([[...asked, "western-pet-portrait"]]);

    fireEvent.change(text("Reminder"), { target: { value: "Mine" } });
    fireEvent.blur(text("Reminder"));
    expect(await screen.findByText(/nothing overwritten/)).toBeInTheDocument();
    await waitFor(() => expect(api.getListingMessages).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(text("Reminder")).toHaveValue("Nudge"));
  });

  it("keeps a shop default read-only and offers to write the text for this listing", async () => {
    const save = vi.spyOn(files, "saveMessageFile");
    const { last } = await openTab();
    edit(/Printing notice/);
    expect(text("Printing notice").readOnly).toBe(true);
    expect(screen.queryByRole("group", { name: "Insert a placeholder" })).toBeNull();
    expect(screen.getByRole("note")).toHaveTextContent(
      `Printing notice is the shop default, so it can't be edited here. Advanced users can edit ${ref("printing-notice")} in the workspace.`,
    );
    fireEvent.blur(text("Printing notice"));
    expect(save).not.toHaveBeenCalled();
    press("Edit for this listing only");
    const own = { text: "Hi {buyer_first_name}, the printing notice." };
    expect(last().messages?.["printing-notice"]).toEqual(own);
    expect(text("Printing notice").readOnly).toBe(false);
  });

  it("previews with each placeholder's name when the listing has no samples", async () => {
    const none = { ...structuredClone(DATA), samples: [] };
    vi.spyOn(api, "getListingMessages").mockResolvedValue(none);
    renderTab({});
    expect(await screen.findByText(/no samples yet/)).toBeInTheDocument();
    expect(screen.queryByRole("radiogroup", { name: "Sample order" })).toBeNull();
  });

  it("shows a refused preview's reason", async () => {
    const why = "unknown placeholder {pet_colour}";
    vi.spyOn(api, "previewMessage").mockRejectedValue(new Error(why));
    renderTab();
    expect(await screen.findByRole("alert")).toHaveTextContent(why);
  });

  it("lays the list and one message out as a phone's cards, the list's rows leading on", async () => {
    onPhone();
    renderTab();
    await screen.findByRole("list", { name: "Buyer messages" });
    expect(list()).toHaveClass("rounded-[22px]");
    const carets = [...list().querySelectorAll("li")].map((item) =>
      item.querySelector(".message-row__caret"),
    );
    expect(carets).toHaveLength(KINDS.length);
    expect(carets).not.toContain(null);
    fireEvent.click(rowOf(/^2 Proof/));
    const back = await screen.findByRole("button", { name: "All messages" });
    expect(back.parentElement).toHaveClass("rounded-[22px]");
    const samples = screen.getByRole("radiogroup", { name: "Sample order" });
    expect(samples).toHaveClass("phone:overflow-x-auto");
    fireEvent.click(back);
    expect(list()).toBeInTheDocument();
  });
});
