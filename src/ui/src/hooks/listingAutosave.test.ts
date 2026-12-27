import { describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import { deferred } from "../test/helpers";
import { listingDetail as detail } from "../test/listings";
import { ManualClock, turns } from "../test/manualClock";
import type { Issue, ListingDetail } from "../types";
import {
  type AutosaveTransport,
  ListingAutosave,
  type Patch,
  type SaveOutcome,
} from "./listingAutosave";
import { AUTOSAVE_DEBOUNCE_MS, WRITTEN } from "./writeLoop";

const written = (over: Partial<ListingDetail> = {}): SaveOutcome => ({
  saved: true,
  detail: detail(over),
});
const refusal = (
  field_errors: Record<string, string> = {},
  issues: Issue[] | null = null,
): SaveOutcome => ({ saved: false, issues, field_errors });

const HIKE = "take-a-hike";
const ROOT = "media position 1 is the thumbnail and must be an image";
const ISSUE: Issue = {
  severity: "block",
  tab: "variants",
  where: "Variants › Colours",
  message: "Turn on at least one colour.",
};

/** The editor over an in-memory transport. Every call answers what a test
 * gives it, and a save with nothing scripted writes the listing unchanged. */
function editing(
  over: Partial<AutosaveTransport> = {},
  initial: ListingDetail = detail(),
  name: string | null = HIKE,
) {
  const clock = new ManualClock();
  const transport = {
    describe: vi.fn(over.describe ?? (async () => initial)),
    create: vi.fn(over.create ?? (async (next: string) => written({ name: next }))),
    save: vi.fn(over.save ?? (async () => written())),
    read: vi.fn(over.read ?? (async () => initial)),
    rename: vi.fn(over.rename ?? (async (_from: string, to: string) => detail({ name: to }))),
  };
  const autosave = new ListingAutosave(
    name,
    initial,
    {
      document: (d) => ({ colors: d.colors, brief: d.brief, etsy: d.etsy }),
      ...transport,
      describe: over.describe === null ? null : transport.describe,
    },
    clock,
  );
  const onNamed = vi.fn();
  autosave.connect(onNamed);
  const settle = async () => {
    clock.advance(AUTOSAVE_DEBOUNCE_MS);
    await turns();
  };
  return {
    autosave,
    transport,
    onNamed,
    view: () => autosave.snapshot(),
    settle,
    /** An edit, and the save it leads to. */
    edit: async (patch: Patch) => {
      autosave.update(patch);
      await settle();
    },
    /** A name typed, and what it starts. */
    call: async (next: string) => {
      autosave.commitName(next);
      await turns();
    },
  };
}

const EMPTY = { name: "", garment_profile: "", design: {}, colors: [], prices: {}, media: [] };
/** A draft with no name, so no file. */
const drafting = (over: Partial<AutosaveTransport> = {}) => editing(over, detail(EMPTY), null);

/** A listing whose first save answers once `answer` resolves. */
function savingSlowly() {
  const answer = deferred<SaveOutcome>();
  const save = vi
    .fn<AutosaveTransport["save"]>()
    .mockReturnValueOnce(answer.promise)
    .mockResolvedValue(written({ colors: ["white"], brief: "Mine." }));
  const answers = async (over: Partial<ListingDetail> = {}) => {
    answer.resolve(written(over));
    await turns();
  };
  return { ...editing({ save }), answers };
}

/** A save answered with each outcome in turn, the last one ever after. */
function answering(first: SaveOutcome | Error, then: Partial<ListingDetail> = {}) {
  const save = vi.fn<AutosaveTransport["save"]>().mockResolvedValue(written(then));
  if (first instanceof Error) save.mockRejectedValueOnce(first);
  else save.mockResolvedValueOnce(first);
  return editing({ save });
}

describe("what the editor shows", () => {
  it("starts with listing.yaml's actual modification time, or as unnamed", () => {
    const modified_at = "2026-09-16T08:30:00Z";
    const savedAt = Date.parse(modified_at);
    expect(editing({}, detail({ modified_at })).view().save).toEqual({ kind: "saved", savedAt });
    expect(drafting().view().save).toEqual({ kind: "unnamed" });
  });

  it("shows an edit at once, before the save goes, and tells subscribers", () => {
    const { autosave, view, transport } = editing();
    const listener = vi.fn();
    const unsubscribe = autosave.subscribe(listener);
    autosave.update({ colors: ["black", "white"] });
    unsubscribe();
    autosave.update({ brief: "x" });
    expect(listener).toHaveBeenCalledTimes(1);
    expect(view().detail).toMatchObject({ colors: ["black", "white"], brief: "x" });
    expect(transport.save).not.toHaveBeenCalled();
  });
});

describe("saving a listing on disk", () => {
  it("sends the delta, its etsy sub-fields merged, with the whole document and version", async () => {
    const { autosave, transport, settle } = editing({}, detail({ media_version: "v1" }));
    autosave.update({ colors: ["white"] });
    autosave.update({ etsy: { title: "New Title" } });
    autosave.update({ etsy: { section: "Apparel" } });
    await settle();
    const { brief } = detail();
    expect(transport.save).toHaveBeenCalledExactlyOnceWith(
      HIKE,
      { colors: ["white"], etsy: { title: "New Title", section: "Apparel" } },
      expect.objectContaining({ colors: ["white"], brief }),
      "v1",
    );
  });

  it("replaces what it shows with the server's response, each landed save a new state", async () => {
    const server = { saved: true as const, detail: detail({ colors: ["white"] }) };
    const { edit, view } = editing({ save: async () => server });
    await edit({ colors: ["white"] });
    expect(view().detail).toBe(server.detail);
    const first = view().save;
    expect(first.kind).toBe("saved");
    await edit({ colors: ["black"] });
    expect(view().save.kind).toBe("saved");
    expect(view().save).not.toBe(first);
  });

  it("keeps an edit made during a save over its response, saying saving, not saved", async () => {
    const { autosave, edit, view, answers } = savingSlowly();
    await edit({ brief: "A trail" });
    expect(view().save.kind).toBe("saving");
    autosave.update({ brief: "A trail shirt." });
    await answers({ brief: "A trail" });
    expect(view().detail.brief).toBe("A trail shirt.");
    expect(view().save.kind).toBe("saving");
  });

  it.each<[string, SaveOutcome | Error, object]>([
    ["wrote everything", written(), WRITTEN],
    ["failed", new Error("the disk is full"), { written: false, message: "the disk is full" }],
    ["was refused", refusal({ title: "too long" }), { written: false, message: "too long" }],
    [
      "was refused, naming nothing",
      refusal(),
      { written: false, message: "The server would not write this document" },
    ],
  ])("answers a flush whose save %s", async (_, outcome, settled) => {
    const { autosave } = answering(outcome);
    autosave.update({ colors: ["white"] });
    await expect(autosave.flush()).resolves.toEqual(settled);
  });
});

/* A PATCH whose merged document contradicts itself is answered 200 with
   `field_errors` and the listing unchanged. Treating that as saved dropped
   the edit from `pending` while it stayed on screen; the next edit then
   saved on its own, and its response put the unwritten values back to
   what the file still held -- colours and the swatch template snapping
   back with no sign anything had failed. */
describe("a document the server will not write", () => {
  const field_errors = { __root__: ROOT };
  it.each<[string, SaveOutcome | Error, object, object]>([
    ["why", refusal(field_errors), { kind: "unsaved", reason: ROOT }, { field_errors }],
    ["no reason when a field owns it", refusal({ title: "too long" }), { kind: "unsaved" }, {}],
    ["the refusal's issues", refusal({}, [ISSUE]), { kind: "unsaved" }, { issues: [ISSUE] }],
    ["that the save itself failed", new Error("500"), { kind: "save-failed" }, {}],
  ])("keeps the values on screen, saying %s", async (_, outcome, save, shown) => {
    const { edit, view } = answering(outcome);
    await edit({ colors: ["white"] });
    expect(view().save).toEqual(save);
    expect(view().detail).toMatchObject({ colors: ["white"], ...shown });
  });

  it("sends the refused edit again with the next one, and ends up saved", async () => {
    const both = { colors: ["white"], brief: "x" };
    const { edit, view, transport } = answering(refusal(field_errors), both);
    await edit({ colors: ["white"] });
    await edit({ brief: "x" });
    const [, patch, candidate] = transport.save.mock.lastCall ?? [];
    expect(patch).toEqual(both);
    expect(candidate).toMatchObject(both);
    expect(view()).toMatchObject({ detail: both, save: { kind: "saved" } });
  });
});

describe("adopting what the server wrote", () => {
  const BRIEF = "Drafted by the AI run.";

  it("shows the value without saving it again or touching the save state", async () => {
    const { autosave, view, transport, settle } = editing();
    const before = view().save;
    autosave.adopt({ brief: BRIEF });
    await settle();
    expect(view().detail.brief).toBe(BRIEF);
    expect(view().save).toBe(before);
    expect(transport.save).not.toHaveBeenCalled();
    // Nor does it ride along with an edit that is still pending.
    autosave.update({ colors: ["white"] });
    autosave.adopt({ brief: BRIEF });
    await settle();
    expect(transport.save.mock.calls[0]?.[1]).toEqual({ colors: ["white"] });
  });

  it("keeps the value when a save sent before it was written answers without it", async () => {
    // The PATCH reached the server before the AI run wrote the brief, so its
    // response describes a file with no brief -- older than what was adopted.
    const { autosave, edit, view, answers } = savingSlowly();
    await edit({ colors: ["white"] });
    autosave.adopt({ brief: BRIEF });
    await answers({ colors: ["white"] });
    const adopted = { colors: ["white"], brief: BRIEF };
    expect(view()).toMatchObject({ detail: adopted, save: { kind: "saved" } });
  });

  it("takes the server's word again once a save sent after it answers", async () => {
    const theirs = "Changed in another tab.";
    const { autosave, edit, view } = answering(written({ brief: BRIEF }), { brief: theirs });
    autosave.adopt({ brief: BRIEF });
    await edit({ colors: ["white"] });
    await edit({ colors: ["red"] });
    expect(view().detail.brief).toBe(theirs);
  });

  it("lets the seller's own edit of the field win over the adopted value", async () => {
    const { autosave, edit, view, transport, settle, answers } = savingSlowly();
    await edit({ colors: ["white"] });
    autosave.adopt({ brief: BRIEF });
    autosave.update({ brief: "Mine." });
    await answers({ colors: ["white"] });
    expect(view().detail.brief).toBe("Mine.");
    await settle();
    expect(view().detail.brief).toBe("Mine.");
    expect(transport.save.mock.lastCall?.[1]).toEqual({ brief: "Mine." });
  });
});

describe("reading the listing again", () => {
  const OLD = detail({ media: ["one.png", "two.png"], media_version: "v1" });

  it("shows what the read found, once the edits before it are saved", async () => {
    const saving = deferred<SaveOutcome>();
    const found = { media: ["three.png"], media_version: "v2" };
    const save = () => saving.promise;
    const { autosave, transport, view } = editing({ save, read: async () => detail(found) }, OLD);
    autosave.update({ media: ["two.png"] });
    const read = autosave.refresh();
    await turns();
    expect(transport.read).not.toHaveBeenCalled();
    saving.resolve(written({ media: ["two.png"] }));
    await read;
    expect(transport.read).toHaveBeenCalledOnce();
    expect(view().detail).toMatchObject(found);
  });

  it("keeps the saved gallery's picture versions while an edit to it waits", async () => {
    const versions = (scene: string) => ({ picture_versions: { one: { scene } } });
    const media = ["two.png"];
    const save = async () => written({ media, ...versions("2") });
    const { autosave, view, settle } = editing({ save }, { ...OLD, ...versions("1") });
    autosave.update({ media });
    expect(view().detail).toMatchObject(versions("1"));
    await settle();
    expect(view().detail).toMatchObject(versions("2"));
  });

  it("keeps a gallery edit made after the read began, shown and saved", async () => {
    const answer = deferred<ListingDetail>();
    const { autosave, view, transport, settle } = editing({ read: () => answer.promise }, OLD);
    const read = autosave.refresh();
    await turns();
    autosave.update({ media: ["two.png"] });
    answer.resolve(OLD);
    await read;
    expect(view().detail.media).toEqual(["two.png"]);
    await settle();
    expect(transport.save.mock.calls[0]?.[1]).toEqual({ media: ["two.png"] });
  });

  it("leaves the page as it is when the read fails", async () => {
    const { autosave, view } = editing({ read: () => Promise.reject(new Error("offline")) }, OLD);
    await autosave.refresh();
    expect(view()).toMatchObject({ detail: { media: OLD.media }, save: { kind: "saved" } });
  });
});

describe("a gallery that changed elsewhere", () => {
  const OLD = detail({ media: ["one.png", "two.png"], media_version: "v1" });
  const THEIRS = { media: ["one.png", "two.png", "added.png"], media_version: "v2" };

  /** A server whose gallery is `THEIRS`; it refuses a gallery made from any other version. */
  function conflicting() {
    const stored = { brief: "" };
    const read = async () => detail({ ...THEIRS, ...stored });
    const save: AutosaveTransport["save"] = async (_name, patch, _candidate, version) => {
      if ("media" in patch && version !== "v2") throw new ApiError(412, "stale");
      Object.assign(stored, patch);
      return written({ ...THEIRS, ...stored });
    };
    return editing({ read, save }, OLD);
  }

  it("keeps the edit on the page, saves the words typed with it and says why", async () => {
    const { autosave, view, transport, edit } = conflicting();
    const typed = { media: ["two.png", "one.png"], brief: "Typed" };
    await edit(typed);
    expect(view().galleryConflict).toMatch(/changed somewhere else/);
    expect(view().detail).toMatchObject(typed);
    expect(transport.save.mock.lastCall?.[1]).toEqual({ brief: "Typed" });
    expect(await autosave.flush()).toMatchObject({ written: false });
  });

  it("goes on saving words, and never the gallery, until the saved one is loaded", async () => {
    const { autosave, view, transport, edit } = conflicting();
    await edit({ media: ["two.png"] });
    autosave.update({ media: ["one.png"] });
    await edit({ brief: "Later" });
    expect(transport.save.mock.lastCall?.[1]).toEqual({ brief: "Later" });
    expect(view().detail.media).toEqual(["one.png"]);

    transport.read.mockRejectedValueOnce(new Error("offline"));
    await autosave.loadGallery();
    expect(view().galleryConflict).toMatch(/offline/);
    expect(view().detail.media).toEqual(["one.png"]);

    await autosave.loadGallery();
    const loaded = { media: THEIRS.media, brief: "Later" };
    expect(view()).toMatchObject({ galleryConflict: null, detail: loaded });
    await edit({ media: ["added.png"] });
    const [, patch, , version] = transport.save.mock.lastCall ?? [];
    expect([patch, version]).toEqual([{ media: ["added.png"] }, "v2"]);
    expect(view().galleryConflict).toBeNull();
  });

  it("refuses a gallery edit made while words were saving over a changed gallery", async () => {
    const { autosave, view, settle, edit } = conflicting();
    const saving = edit({ brief: "Typed" });
    autosave.update({ media: ["two.png"] });
    await saving;
    await settle();
    expect(view().galleryConflict).not.toBeNull();
  });
});

describe("before the listing exists", () => {
  it("describes the whole document, writing nothing, and takes only what that finds", async () => {
    const describing = async () => detail({ ...EMPTY, issues: [ISSUE] });
    const { edit, view, transport } = drafting({ describe: describing });
    await edit({ colors: ["black"] });
    // Not the delta: there is nothing on the server to merge one into.
    const { etsy, brief } = detail();
    expect(transport.describe).toHaveBeenCalledWith({ colors: ["black"], etsy, brief });
    expect(transport.create).not.toHaveBeenCalled();
    const shown = { colors: ["black"], issues: [ISSUE] };
    expect(view()).toMatchObject({ detail: shown, save: { kind: "unnamed" } });
  });

  it("says nothing when a description fails, and describes again on the next edit", async () => {
    const { edit, view, transport } = drafting();
    transport.describe.mockRejectedValueOnce(new Error("500"));
    await edit({ colors: ["black"] });
    expect(view().save).toEqual({ kind: "unnamed" });
    await edit({ brief: "x" });
    const both = { colors: ["black"], brief: "x" };
    expect(transport.describe.mock.lastCall?.[0]).toMatchObject(both);
  });

  it.each([
    ["", {}],
    [", or where a transport has no describing", { describe: null }],
  ])("answers a flush that the draft is not on disk, edits or none%s", async (_, over) => {
    const { autosave } = drafting(over);
    const settled = { written: false, message: "This listing has no name yet" };
    await expect(autosave.flush()).resolves.toEqual(settled);
    autosave.update({ colors: ["black"] });
    await expect(autosave.flush()).resolves.toEqual(settled);
  });

  it("naming it creates it, carrying everything edited beforehand", async () => {
    const { autosave, view, transport, onNamed, call } = drafting();
    autosave.update({ colors: ["black"] });
    await call("my-shirt");
    const candidate = expect.objectContaining({ colors: ["black"] });
    expect(transport.create).toHaveBeenCalledExactlyOnceWith("my-shirt", candidate);
    expect(onNamed).toHaveBeenCalledWith("my-shirt", detail({ name: "my-shirt" }));
    expect(view().save.kind).toBe("saved");
  });

  it("keeps an edit made while the create was in flight, sending it under the name", async () => {
    /* The window ADR-0003's drafted brief resolves in: a design pick names the
       draft and starts the create, and the brief arrives before the server
       answers. It went missing every time when the create cleared everything
       on success -- the listing appeared, the brief did not, and nothing said
       so. */
    const answer = deferred<SaveOutcome>();
    const { autosave, view, transport, settle } = drafting({ create: () => answer.promise });
    const drafted = { brief: "Drafted from the design." };
    autosave.commitName("my-shirt");
    autosave.update(drafted);
    answer.resolve(written({ name: "my-shirt" }));
    await turns();
    expect(view()).toMatchObject({ detail: drafted, save: { kind: "saving" } });
    await settle();
    expect(transport.save.mock.calls[0]?.slice(0, 2)).toEqual(["my-shirt", drafted]);
  });

  it("leaves a refused create unsaved, and the next edit retries it by name", async () => {
    const { edit, call, view, transport, onNamed } = drafting();
    transport.create.mockResolvedValueOnce(refusal());
    await call("my-shirt");
    expect(view().save.kind).toBe("unsaved");
    expect(onNamed).not.toHaveBeenCalled();
    // The edit that supplies what was missing is the retry: the user does not
    // have to type the name again.
    const plan = { pricing_plan: "pricing-plans/tee.yaml" };
    await edit(plan);
    expect(transport.create).toHaveBeenLastCalledWith("my-shirt", expect.objectContaining(plan));
    expect(onNamed).toHaveBeenCalledTimes(1);
  });

  it("reports a taken name without losing the draft", async () => {
    const { autosave, view, call } = drafting({ create: () => Promise.reject(new Error("409")) });
    autosave.update({ colors: ["black"] });
    await call(HIKE);
    expect(view().save).toEqual({ kind: "name-taken", name: HIKE });
    expect(view().detail.colors).toEqual(["black"]);
  });
});

describe("renaming", () => {
  /** A listing whose rename answers once `renamed` is called. */
  function renamingSlowly() {
    const answer = deferred<ListingDetail>();
    const renamed = async () => {
      answer.resolve(detail({ name: "hike-away" }));
      await turns();
    };
    return { ...editing({ rename: () => answer.promise }), renamed };
  }

  it("writes a pending edit under the old name before the directory moves", async () => {
    const { autosave, call, transport, onNamed, answers } = savingSlowly();
    autosave.update({ colors: ["white"] });
    await call("hike-away");
    expect(transport.save.mock.calls[0]?.[0]).toBe(HIKE);
    expect(transport.rename).not.toHaveBeenCalled();
    await answers();
    expect(transport.rename).toHaveBeenCalledExactlyOnceWith(HIKE, "hike-away");
    expect(onNamed).toHaveBeenCalledWith("hike-away", detail({ name: "hike-away" }));
  });

  it("sends an edit made during it under the new name, keeping it on screen", async () => {
    const { autosave, view, transport, settle, renamed } = renamingSlowly();
    autosave.commitName("hike-away");
    autosave.update({ colors: ["white"] });
    await renamed();
    expect(view().detail.colors).toEqual(["white"]);
    await settle();
    expect(transport.save.mock.calls[0]?.[0]).toBe("hike-away");
  });

  it("makes a flush wait for it, and ignores a second name until it is settled", async () => {
    const { autosave, transport, call, renamed } = renamingSlowly();
    const flushed = vi.fn();
    autosave.commitName("hike-away");
    void autosave.flush().then(flushed);
    await call("hike-further");
    expect(flushed).not.toHaveBeenCalled();
    await renamed();
    expect(flushed).toHaveBeenCalled();
    expect(transport.rename).toHaveBeenCalledTimes(1);
  });

  it("leaves the listing where it was when the server refuses the name", async () => {
    const { view, transport, onNamed, call, edit } = editing({
      rename: () => Promise.reject(new Error("409")),
    });
    await call("taken");
    expect(view().save).toEqual({ kind: "name-taken", name: "taken" });
    expect(onNamed).not.toHaveBeenCalled();
    await edit({ colors: ["white"] });
    expect(transport.save.mock.calls[0]?.[0]).toBe(HIKE);
  });

  it("does nothing for the name it already has", async () => {
    const { call, transport } = editing();
    await call(HIKE);
    expect(transport.rename).not.toHaveBeenCalled();
  });

  it.each<[string, SaveOutcome | Error, object]>([
    ["the server refuses", refusal({ __root__: ROOT }), { kind: "unsaved", reason: ROOT }],
    ["whose save fails", new Error("500"), { kind: "save-failed" }],
  ])("is stopped by an edit %s, which stays, and can be tried again", async (_, outcome, save) => {
    const { autosave, view, transport, onNamed, call } = answering(outcome);
    autosave.update({ colors: ["white"] });
    await call("hike-away");
    expect(transport.rename).not.toHaveBeenCalled();
    expect(onNamed).not.toHaveBeenCalled();
    expect(view()).toMatchObject({ save, detail: { colors: ["white"] } });
    await call("hike-away");
    expect(transport.save.mock.lastCall?.slice(0, 2)).toEqual([HIKE, { colors: ["white"] }]);
    expect(transport.rename).toHaveBeenCalledTimes(1);
  });
});
