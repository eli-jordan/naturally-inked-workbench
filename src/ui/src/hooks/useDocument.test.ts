import { act, renderHook, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { describe, expect, it, vi } from "vitest";
import { type FileSave, useDocument } from "./useDocument";

/* A document's edits through the hook's own interface, over a file each answered save changes. */

type Values = { size?: string; shop?: { name?: string; open?: boolean }; note?: string | null };
type Doc = { revision: string; values: Values };
type Answer = "store" | Error | Exclude<FileSave<Doc>, { kind: "saved" }>;

const refused = (fieldErrors: Record<string, string>): Answer => ({
  kind: "refused",
  message: "bad",
  fieldErrors,
});
const STALE: Answer = { kind: "stale", message: "changed on disk" };

async function mount() {
  let file: Doc = {
    revision: "r1",
    values: { size: "S", shop: { name: "Inked", open: true }, note: "hello" },
  };
  const calls: { sent: [string, Values]; answer: (with_: Answer) => Promise<void> }[] = [];
  const load = vi.fn(async () => file);
  const spec = {
    key: ["document-test"],
    load,
    values: (doc: Doc) => doc.values,
    send: (revision: string, changes: Values) =>
      new Promise<FileSave<Doc>>((resolve, reject) => {
        const answer = (it: Answer) =>
          act(async () => {
            if (it instanceof Error) return reject(it);
            if (it !== "store") return resolve(it);
            const shop = { ...file.values.shop, ...changes.shop };
            const next = `r${Number(file.revision.slice(1)) + 1}`;
            file = { revision: next, values: { ...file.values, ...changes, shop } };
            resolve({ kind: "saved", file });
          });
        calls.push({ sent: [revision, changes], answer });
      }),
    readFailed: "could not read",
    saveFailed: "could not save",
  };
  const { result } = renderHook(() => useDocument(spec), { wrapper: StrictMode });
  await waitFor(() => expect(result.current.loadedVersion).toBe(1));
  return {
    doc: () => result.current,
    load,
    file: () => file,
    run: (change: (doc: typeof result.current) => unknown) =>
      act(async () => void change(result.current)),
    answer: async (it: Answer) => calls.at(-1)?.answer(it),
    sent: () => calls.map((call) => call.sent),
  };
}

describe("an edit", () => {
  it("shows at once and is sent, only it, when committed", async () => {
    const { doc, run, answer, sent } = await mount();
    await run((d) => d.edit({ "shop.name": "New" }));
    expect(doc().value("shop.name")).toBe("New");
    expect(doc().saved("shop.name")).toBe("Inked");
    expect(sent()).toEqual([]);

    await run((d) => d.commit("shop.name"));
    expect(doc().status).toEqual({ kind: "saving" });
    await answer("store");
    expect(sent()).toEqual([["r1", { shop: { name: "New" } }]]);
    expect(doc().status).toEqual({ kind: "saved" });
  });

  it("chosen back to the saved value sends nothing", async () => {
    const { run, sent, doc } = await mount();
    await run((d) => d.set({ size: "S", note: "hello" }));
    expect(sent()).toEqual([]);
    expect(doc().status).toEqual({ kind: "idle" });
  });

  it("can clear a value", async () => {
    const { run, answer, doc } = await mount();
    await run((d) => d.set({ note: null }));
    expect(doc().saved("note")).toBeNull();
    await answer("store");
    expect(doc().value("note")).toBeNull();
  });
});

describe("one save at a time", () => {
  it("sends a newer choice after the older answers, over its revision", async () => {
    const { run, answer, sent, doc } = await mount();
    await run((d) => d.set({ size: "M" }));
    await run((d) => d.set({ size: "S" }));
    expect(sent()).toHaveLength(1);
    await answer("store");
    expect(doc().status).toEqual({ kind: "saving" });
    expect(doc().value("size")).toBe("S");
    expect(sent()[1]).toEqual(["r2", { size: "S" }]);
    await answer("store");
    expect(doc().value("size")).toBe("S");
  });

  it("measures a third choice against the newest one still queued", async () => {
    const { run, answer, file } = await mount();
    await run((d) => d.set({ size: "M" }));
    await run((d) => d.set({ size: "L" }));
    await answer("store");
    await run((d) => d.set({ size: "M" }));
    await answer("store");
    await answer("store");
    expect(file().values.size).toBe("M");
  });

  it("keeps an uncommitted newer choice through the older's answer", async () => {
    const { run, answer, doc } = await mount();
    await run((d) => d.set({ size: "M" }));
    await run((d) => d.edit({ size: "L" }));
    await answer("store");
    expect([doc().value("size"), doc().saved("size")]).toEqual(["L", "M"]);
  });

  it("sends nothing more for the value on its way", async () => {
    const { run, answer, sent, doc } = await mount();
    await run((d) => d.set({ size: "M" }));
    await run((d) => d.edit({ size: "S" }));
    await run((d) => d.set({ size: "M" }));
    await answer(new Error("offline"));
    expect(sent()).toHaveLength(1);
    expect(doc().status).toEqual({ kind: "error", message: "offline" });
  });
});

describe("a failed edit", () => {
  it("stays through a sibling's success until Retry, which sends exactly what failed", async () => {
    const { run, answer, sent, doc, file } = await mount();
    await run((d) => d.set({ size: "M" }));
    await answer(new Error("offline"));
    await run((d) => d.set({ "shop.open": false }));
    await answer("store");
    expect(doc().status).toEqual({ kind: "error", message: "offline" });
    await run((d) => d.set({ "shop.name": "New" }));
    await answer(new Error("offline"));
    await run((d) => d.retry());
    expect(sent()[3]).toEqual(["r2", { size: "M", shop: { name: "New" } }]);
    await answer("store");
    expect(file().values).toMatchObject({ size: "M", shop: { name: "New", open: false } });
    expect(doc().status).toEqual({ kind: "saved" });
  });

  it("is sent again on leaving its field, unless the server refused the value", async () => {
    const { run, answer, sent, doc } = await mount();
    await run((d) => d.set({ size: "M", "shop.name": "New" }));
    await answer(refused({ "shop.name": "too short" }));
    expect(doc().status).toEqual({ kind: "error", message: "Not saved" });
    expect(doc().fieldErrors).toEqual({ "shop.name": "too short" });
    await run((d) => d.commit("shop.name"));
    expect(sent()).toHaveLength(1);
    await run((d) => d.commit("size"));
    expect(sent()[1]).toEqual(["r1", { size: "M" }]);
    await answer("store");
    // The same value chosen again is a new edit.
    await run((d) => d.set({ "shop.name": "New" }));
    expect(sent()[2]).toEqual(["r2", { shop: { name: "New" } }]);
    expect(doc().fieldErrors).toEqual({ "shop.name": "too short" });
    await answer("store");
    expect(doc().fieldErrors).toEqual({});
  });

  it("is abandoned by choosing the saved value again", async () => {
    const { run, answer, doc } = await mount();
    await run((d) => d.set({ size: "M" }));
    await answer(refused({ size: "no" }));
    await run((d) => d.set({ size: "S" }));
    expect([doc().status.kind, doc().fieldErrors]).toEqual(["idle", {}]);
  });

  it("says nothing once a newer save replaced it", async () => {
    const { run, answer, doc } = await mount();
    await run((d) => d.set({ size: "M" }));
    await run((d) => d.set({ size: "L" }));
    await answer(refused({ size: "no" }));
    expect(doc().fieldErrors).toEqual({});
    await answer("store");
    expect([doc().value("size"), doc().status.kind]).toEqual(["L", "saved"]);
  });

  it("shows a refusal of the whole document as the status", async () => {
    const { run, answer, doc } = await mount();
    await run((d) => d.set({ size: "M" }));
    await answer(refused({ __root__: "two settings disagree" }));
    expect(doc().status).toEqual({ kind: "error", message: "two settings disagree" });
  });
});

it.each(["idle", "saved"])("a dialog's failed save is kept nowhere: %s", async (before) => {
  const { run, answer, doc, sent } = await mount();
  if (before === "saved") {
    await run((d) => d.set({ note: "hi" }));
    await answer("store");
  }
  const saves = sent().length;
  let outcome: Promise<unknown> = Promise.resolve();
  await run((d) => {
    outcome = d.submit({ size: "M" });
    outcome.catch(() => undefined);
  });
  await answer(new Error("offline"));
  await expect(outcome).rejects.toThrow("offline");
  await run((d) => d.retry());
  expect([doc().status.kind, doc().value("size")]).toEqual([before, "S"]);
  expect(sent()).toHaveLength(saves + 1);
});

it("a conflict stops every save until a reload, which drops the edits", async () => {
  const { run, answer, doc, sent } = await mount();
  await run((d) => d.set({ size: "M" }));
  await run((d) => d.set({ size: "L" }));
  await answer(STALE);
  expect([doc().locked, doc().status.kind, sent().length]).toEqual([true, "conflict", 1]);
  expect(doc().value("size")).toBe("L");
  await run((d) => d.reload());
  expect([doc().locked, doc().value("size"), doc().loadedVersion]).toEqual([false, "S", 2]);
});

it("reloads, and writes from outside, after the saves queued before them", async () => {
  const { run, answer, doc, load } = await mount();
  const write = vi.fn((revision: string) => Promise.resolve(revision));
  await run((d) => d.set({ size: "M" }));
  await run((d) => {
    void d.writeOutside(write);
    void d.reload();
  });
  expect([write.mock.calls.length, load.mock.calls.length]).toEqual([0, 1]);
  await answer("store");
  await waitFor(() => expect(doc().loadedVersion).toBe(2));
  expect(write).toHaveBeenCalledWith("r2");
});

it("says why the file could not be read, until a reload reads it", async () => {
  const { run, doc, load } = await mount();
  load.mockRejectedValueOnce(new Error("bad key"));
  await run((d) => d.reload());
  expect(doc().loadError).toBe("bad key");
  await run((d) => d.reload());
  expect(doc().loadError).toBeNull();
});
