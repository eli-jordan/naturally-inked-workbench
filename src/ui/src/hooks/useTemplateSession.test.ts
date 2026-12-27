import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { MaskEdit, MaskOperation } from "../api/preparation";
import { calibratorServer, MODIFIED_AT, preparationJob } from "../test/calibratorServer";
import { controlledClock } from "../test/clock";
import { deferred } from "../test/helpers";
import { MARIGOLD, PHOTO_WARP as PHOTO_WARP_RENDERER, SINGLE } from "../test/marigold";
import type { TemplateConfigState } from "../types";
import { AUTOSAVE_DEBOUNCE_MS } from "./writeLoop";
import { useTemplateRename } from "./useTemplateRename";
import { type TemplateSession, useTemplateSession } from "./useTemplateSession";

const PHOTO_WARP: TemplateConfigState = {
  ...SINGLE,
  renderer: PHOTO_WARP_RENDERER,
};

function edited(config: TemplateConfigState, x: number): TemplateConfigState {
  return config.kind === "single"
    ? { ...config, bounding_box: [{ x, y: 0 }, ...config.bounding_box.slice(1)] as never }
    : config;
}

const stroke = (x: number): MaskOperation => ({
  type: "stroke",
  mode: "mask",
  diameter_px: 12,
  points: [[x, x]],
});
const masks = (...operations: MaskOperation[]): MaskEdit[] => [{ placement_id: null, operations }];

let server: ReturnType<typeof calibratorServer>;

const onDisk = (config: TemplateConfigState, revision: string) =>
  server.disk.set("tee", { config, revision });

beforeEach(() => {
  server = calibratorServer();
  onDisk(PHOTO_WARP, "r1");
  server.disk.set("shirt", { config: PHOTO_WARP, revision: "s1" });
});

const boom = () => Response.json({ detail: "boom" }, { status: 500 });

/** The server answers its first PUT only once `land` is called. */
function firstPutWaits() {
  const landing = deferred<undefined>();
  server.onPut = async () => {
    if (server.puts.length === 1) await landing.promise;
    return undefined;
  };
  return { land: () => landing.resolve(undefined) };
}

const preparationReads = () => server.log().filter((line) => line.endsWith("/preparation")).length;

/** The session of `name`, and what the calibrator does to it. */
function open(name: string | null = "tee") {
  const onCatalogChanged = vi.fn();
  const hook = renderHook(({ name }) => useTemplateSession(name, { onCatalogChanged }), {
    initialProps: { name },
  });
  const now = () => hook.result.current;
  return {
    ...hook,
    now,
    onCatalogChanged,
    edit: (config: TemplateConfigState) => act(() => now().update(config)),
    draw: (edits: MaskEdit[]) => act(() => now().setMaskEdits(edits)),
    previewing: (pending: boolean) => act(() => now().setPreviewPending(pending)),
    run: (task: (session: TemplateSession) => Promise<unknown>) =>
      act(async () => {
        await task(now());
      }),
    until: (load: string) => waitFor(() => expect(now().load).toBe(load)),
    saves: (kind: string) => waitFor(() => expect(now().save.kind).toBe(kind)),
  };
}

async function opened() {
  const session = open();
  await session.until("ready");
  return session;
}

const flush = (session: TemplateSession) => session.flush();
const prepare = (session: TemplateSession) => session.prepare();

describe("useTemplateSession", () => {
  it("reads the selected template's document, its revision and its saved time", async () => {
    const { now, until } = open();
    expect(now()).toMatchObject({ load: "loading", config: null });
    await until("ready");
    expect(now()).toMatchObject({
      config: PHOTO_WARP,
      saved: PHOTO_WARP,
      dirty: false,
      calibrationRevision: "r1",
      save: { kind: "saved", savedAt: Date.parse(MODIFIED_AT) },
    });
  });

  it("is ready with no config for a folder with no template.yaml, and none with none selected", async () => {
    const { now, until } = open("brand-new");
    await until("ready");
    expect(now()).toMatchObject({ config: null, save: { kind: "idle" } });
    expect(open(null).now()).toMatchObject({ load: "none", dirty: false });
  });

  it("reports a document that cannot be read as an error", async () => {
    server.on("GET", "/api/templates/{name}/config", () => {
      throw new TypeError("network");
    });
    await open().until("error");
    expect(server.puts).toHaveLength(0);
  });

  it("is dirty after an edit and clean again once it is undone, without saving", async () => {
    const clock = controlledClock();
    const { now, edit } = await opened();
    edit(edited(PHOTO_WARP, 7));
    expect(now().dirty).toBe(true);
    // Same document, keys in another order: not an edit.
    const { renderer, bounding_box, kind } = PHOTO_WARP as typeof SINGLE;
    edit({ renderer, bounding_box, colour: null, kind, labels: [] });
    expect(now().dirty).toBe(false);
    await clock.advance(AUTOSAVE_DEBOUNCE_MS);
    expect(server.puts).toHaveLength(0);
  });

  it("saves a run of edits as one PUT over the read revision once they settle", async () => {
    const clock = controlledClock();
    const { now, edit, saves, onCatalogChanged } = await opened();
    for (const x of [1, 2]) {
      edit(edited(PHOTO_WARP, x));
      await clock.advance(AUTOSAVE_DEBOUNCE_MS - 50);
    }
    expect(server.puts).toHaveLength(0);
    await clock.advance(50);
    await saves("saved");
    const config = edited(PHOTO_WARP, 2);
    const body = { request_id: expect.any(String), config, mask_edits: [] };
    expect(server.puts).toEqual([{ name: "tee", ifMatch: '"r1"', body }]);
    expect(now()).toMatchObject({ dirty: false, saved: config, calibrationRevision: "tee-w1" });
    expect(onCatalogChanged).toHaveBeenCalledWith();
  });

  it("sends the save after one in flight over the revision that one returned", async () => {
    const { now, edit, saves } = await opened();
    const { land } = firstPutWaits();
    edit(edited(PHOTO_WARP, 1));
    act(() => void now().flush());
    await saves("saving");
    edit(edited(PHOTO_WARP, 2));
    const second = act(() => now().flush());
    land();
    await second;
    expect(server.puts.map((put) => put.ifMatch)).toEqual(['"r1"', '"tee-w1"']);
    expect(server.disk.get("tee")?.config).toEqual(edited(PHOTO_WARP, 2));
    expect(now().save.kind).toBe("saved");
  });

  it("writes an unchanged document when approved, again after a failure, where a flush sends nothing", async () => {
    const { now, run } = await opened();
    await run(flush);
    expect(server.puts).toHaveLength(0);
    server.onPut = boom;
    await run(async (session) =>
      expect(await session.approve()).toEqual({ written: false, message: "boom" }),
    );
    server.onPut = null;
    await run(flush);
    const put = { ifMatch: '"r1"', body: { config: PHOTO_WARP } };
    expect(server.puts).toMatchObject([put, put]);
    expect(now().save.kind).toBe("saved");
    await run((session) => session.approve());
    expect(server.puts).toHaveLength(3);
  });

  it("reads again on a reload only after a save in flight has landed", async () => {
    const { now, edit, until } = await opened();
    const { land } = firstPutWaits();
    edit(edited(PHOTO_WARP, 6));
    act(() => void now().flush());
    await waitFor(() => expect(server.puts).toHaveLength(1));
    const sent = server.taken.length;
    act(() => now().reload());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve));
    });
    expect(server.taken.slice(sent)).toEqual([]);
    land();
    await until("ready");
    expect(now().config).toEqual(edited(PHOTO_WARP, 6));
  });

  it("flushes a pending edit on a template switch, before reading the next template", async () => {
    const { now, edit, until, rerender, onCatalogChanged } = await opened();
    edit(edited(PHOTO_WARP, 3));
    rerender({ name: "shirt" });
    // Never the previous template's draft under the new name.
    expect(now()).toMatchObject({ load: "loading", config: null });
    await until("ready");
    expect(server.disk.get("tee")?.config).toEqual(edited(PHOTO_WARP, 3));
    expect(server.puts[0]?.ifMatch).toBe('"r1"');
    expect(server.log().indexOf("PUT /api/templates/tee/config")).toBeLessThan(
      server.log().lastIndexOf("GET /api/templates/shirt/config"),
    );
    expect(now()).toMatchObject({ calibrationRevision: "s1", dirty: false });
    expect(onCatalogChanged).toHaveBeenCalledWith();
  });

  it("never renders the previous template's document under the new name", async () => {
    const shirt = edited(PHOTO_WARP, 5);
    server.disk.set("shirt", { config: shirt, revision: "s1" });
    const underShirt: (TemplateConfigState | null)[] = [];
    const { result, rerender } = renderHook(
      ({ name }) => {
        const session = useTemplateSession(name);
        if (name === "shirt") underShirt.push(session.config);
        return session;
      },
      { initialProps: { name: "tee" } },
    );
    await waitFor(() => expect(result.current.load).toBe("ready"));
    rerender({ name: "shirt" });
    await waitFor(() => expect(result.current.load).toBe("ready"));
    expect(underShirt[0]).toBeNull();
    for (const config of underShirt) expect([null, shirt]).toContainEqual(config);
  });

  it.each(["a switch, even while a preview would hold it", "unmount"])(
    "flushes a pending edit on %s",
    async (leaving) => {
      onDisk(SINGLE, "r1");
      const { edit, previewing, rerender, unmount } = await opened();
      previewing(leaving !== "unmount");
      edit(edited(SINGLE, 8));
      if (leaving === "unmount") unmount();
      else rerender({ name: "shirt" });
      await waitFor(() => expect(server.disk.get("tee")?.config).toEqual(edited(SINGLE, 8)));
    },
  );

  it("reports a save over a revision the disk has moved past as a conflict, until reloaded", async () => {
    const clock = controlledClock();
    const { now, edit, saves, until } = await opened();
    onDisk(edited(PHOTO_WARP, 9), "external");
    edit(edited(PHOTO_WARP, 5));
    await clock.advance(AUTOSAVE_DEBOUNCE_MS);
    await saves("conflict");
    expect(now().save).toEqual({ kind: "conflict", message: "stale" });
    // The edit stays on screen; nothing on disk changed.
    expect(now().config).toEqual(edited(PHOTO_WARP, 5));
    expect(server.disk.get("tee")?.revision).toBe("external");

    act(() => now().reload());
    expect(now().load).toBe("loading");
    await until("ready");
    expect(now()).toMatchObject({
      config: edited(PHOTO_WARP, 9),
      calibrationRevision: "external",
      save: { kind: "saved" },
      dirty: false,
    });
  });

  it("reports a 409 as the same conflict", async () => {
    const { now, edit, run } = await opened();
    server.onPut = () => Response.json({ detail: "superseded" }, { status: 409 });
    edit(edited(PHOTO_WARP, 5));
    await run(flush);
    expect(now().save).toEqual({ kind: "conflict", message: "superseded" });
  });

  it("reports any other refusal as a failure the next save retries", async () => {
    const { now, edit, run } = await opened();
    server.onPut = boom;
    edit(edited(PHOTO_WARP, 6));
    await run(flush);
    expect(now()).toMatchObject({ save: { kind: "error", message: "boom" }, dirty: true });
    server.onPut = null;
    await run(flush);
    expect(now().save.kind).toBe("saved");
    expect(server.puts.map((put) => put.ifMatch)).toEqual(['"r1"', '"r1"']);
  });

  describe("mask edits", () => {
    const sent = () => server.puts.map((put) => put.body.mask_edits);

    it("are sent once, and consumed only when their save commits", async () => {
      const { now, draw, run } = await opened();
      const { land } = firstPutWaits();
      const one = stroke(1);
      const two = stroke(2);
      draw(masks(one));
      expect(now().dirty).toBe(true);
      let inFlight!: Promise<unknown>;
      act(() => {
        inFlight = now().flush();
      });
      await waitFor(() => expect(server.puts).toHaveLength(1));
      // The editor appends to the list it last rendered, which still holds
      // the stroke now in flight.
      draw(masks(one, two));
      expect(now().maskEdits).toEqual(masks(one, two));
      land();
      await act(() => inFlight);
      await waitFor(() => expect(now().maskEdits).toEqual(masks(two)));
      await run(flush);
      expect(sent()).toEqual([masks(one), masks(two)]);
      expect(now()).toMatchObject({ maskEdits: [], dirty: false });
      // A committed stroke handed back again is not news.
      draw(masks(one, two));
      expect(now().dirty).toBe(false);
    });

    it("stay pending when their save fails, and go with the retry", async () => {
      const { now, draw, run } = await opened();
      server.onPut = boom;
      const edits = masks(stroke(1));
      draw(edits);
      await run(flush);
      expect(now().maskEdits).toEqual(edits);
      server.onPut = null;
      await run(flush);
      expect(sent()).toEqual([edits, edits]);
      expect(now().maskEdits).toEqual([]);
    });

    it("are dropped by a reload", async () => {
      const { now, draw, until } = await opened();
      draw(masks(stroke(1)));
      act(() => now().reload());
      await until("ready");
      expect(now().maskEdits).toEqual([]);
      expect(server.puts).toHaveLength(0);
    });
  });

  describe("a pending preview", () => {
    it("holds a Marigold draft's autosave and sends it the moment the frame lands", async () => {
      onDisk(SINGLE, "r1");
      const clock = controlledClock();
      const { edit, previewing } = await opened();
      previewing(true);
      edit(edited(SINGLE, 8));
      await clock.advance(AUTOSAVE_DEBOUNCE_MS * 3);
      expect(server.puts).toHaveLength(0);
      previewing(false);
      await waitFor(() => expect(server.puts).toHaveLength(1));
      expect(server.puts[0]?.body.config).toEqual(edited(SINGLE, 8));
    });

    it("also pauses preparation reads, which resume with a fresh one", async () => {
      onDisk(SINGLE, "r1");
      const { now, previewing } = await opened();
      await waitFor(() => expect(now().preparation).not.toBeNull());
      const before = preparationReads();
      previewing(true);
      await act(async () => window.dispatchEvent(new Event("focus")));
      expect(preparationReads()).toBe(before);
      previewing(false);
      await waitFor(() => expect(preparationReads()).toBeGreaterThan(before));
    });

    it("does not hold a Photo warp draft", async () => {
      const clock = controlledClock();
      const { edit, previewing } = await opened();
      previewing(true);
      edit(edited(PHOTO_WARP, 8));
      await clock.advance(AUTOSAVE_DEBOUNCE_MS);
      await waitFor(() => expect(server.puts).toHaveLength(1));
    });
  });

  describe("a label edit", () => {
    beforeEach(() => void onDisk(SINGLE, "r1"));

    /** The session, whose labels are changed and left to save themselves. */
    async function labelling() {
      const clock = controlledClock();
      const session = await opened();
      const type = (...labels: string[]) => session.edit({ ...SINGLE, labels });
      const saved = () => session.now().saved?.labels;
      return {
        ...session,
        type,
        saved,
        idle: () => clock.advance(AUTOSAVE_DEBOUNCE_MS),
        label: async (...labels: string[]) => {
          type(...labels);
          await clock.advance(AUTOSAVE_DEBOUNCE_MS);
          await waitFor(() => expect(saved()).toEqual(labels));
        },
      };
    }

    it("reaches saved only when the save lands, and quick edits land together", async () => {
      const { type, label, saved, onCatalogChanged } = await labelling();
      type("cosy");
      expect(saved()).toEqual([]);
      await label("cosy", "warm");
      expect(server.puts).toHaveLength(1);
      expect(onCatalogChanged).toHaveBeenCalledWith();
    });

    it("leaves what a preview names alone, and reads no preparation, until anything else changes", async () => {
      const { now, label, edit, idle } = await labelling();
      await waitFor(() => expect(now().preparation).not.toBeNull());
      const before = preparationReads();
      await label("cosy");
      await label("cosy", "warm");
      expect(now()).toMatchObject({
        calibrationRevision: "r1",
        calibrationLabels: [],
        relabelledRevisions: ["tee-w1", "tee-w2"],
      });
      expect(preparationReads()).toBe(before);

      edit(edited({ ...SINGLE, labels: ["cosy", "warm"] }, 9));
      await idle();
      await waitFor(() => expect(now().calibrationRevision).toBe("tee-w3"));
      expect(now()).toMatchObject({
        calibrationLabels: ["cosy", "warm"],
        relabelledRevisions: [],
      });
    });

    it("reports saving from the edit on, however long a preview holds it", async () => {
      const { now, type, saved, previewing, saves, idle } = await labelling();
      previewing(true);
      type("cosy");
      expect(now().save.kind).toBe("saving");
      await idle();
      await idle();
      expect(server.puts).toHaveLength(0);
      expect(now().save.kind).toBe("saving");
      previewing(false);
      await saves("saved");
      expect(saved()).toEqual(["cosy"]);
    });

    it("leaves saved as it was when the save fails, and the next save carries it", async () => {
      const { now, type, label, saved, saves, idle } = await labelling();
      server.onPut = boom;
      type("cosy");
      await idle();
      await saves("error");
      expect(saved()).toEqual([]);
      expect(now().config?.labels).toEqual(["cosy"]);
      server.onPut = null;
      type("cosy", "warm");
      expect(now().save.kind).toBe("error");
      await label("cosy", "warm");
    });

    it("keeps a conflict on show, since only a reload can clear it", async () => {
      const { now, type, saves, idle } = await labelling();
      onDisk(SINGLE, "elsewhere");
      type("cosy");
      await idle();
      await saves("conflict");
      type("cosy", "warm");
      expect(now().save.kind).toBe("conflict");
    });
  });

  describe("prepare", () => {
    it("saves the draft first, then queues the revision the server holds", async () => {
      const { now, edit, run, onCatalogChanged } = await opened();
      edit({ ...PHOTO_WARP, renderer: MARIGOLD });
      await run(prepare);
      expect(server.puts).toHaveLength(1);
      expect(server.log().indexOf("PUT /api/templates/tee/config")).toBeLessThan(
        server.log().indexOf("POST /api/preparation/jobs"),
      );
      const job = { template: "tee", action: "prepare", config_revision: "r1" };
      expect(server.jobs).toEqual([expect.objectContaining(job)]);
      expect(now()).toMatchObject({ preparing: false, preparationError: "" });
      expect(onCatalogChanged).toHaveBeenLastCalledWith();
    });

    it("refuses to queue when the save is refused", async () => {
      const { now, edit, run } = await opened();
      onDisk(PHOTO_WARP, "external");
      edit(edited(PHOTO_WARP, 1));
      await run(prepare);
      expect(server.jobs).toEqual([]);
      expect(now()).toMatchObject({ preparationError: "stale", save: { kind: "conflict" } });
    });

    it("drops the mask edits of placements whose photo changed when resetting their masks", async () => {
      const mask = { mask_available: false, mask_reason: "photo mismatch", undo_count: 0 };
      const placements = [{ placement_id: null, ...mask }];
      server.preparation = { ...server.preparation, placements };
      const { now, draw, run } = await opened();
      await waitFor(() => expect(now().preparation?.placements).toEqual(placements));
      draw(masks(stroke(1)));
      await run((session) => session.prepare("prepare_again", true));
      expect(now().maskEdits).toEqual([]);
      expect(server.puts).toHaveLength(0);
      const job = { action: "prepare_again", reset_masks_for_photo: true };
      expect(server.jobs).toEqual([expect.objectContaining(job)]);
    });

    it("names the previous job when retrying", async () => {
      const latest_job = preparationJob({ id: "failed", phase: "failed" });
      server.preparation = { ...server.preparation, latest_job };
      const { run } = await opened();
      await run((session) => session.prepare("retry"));
      expect(server.jobs).toEqual([expect.objectContaining({ previous_job: "failed" })]);
    });

    it("cancels the active job", async () => {
      const active_job = preparationJob({ phase: "running" });
      server.preparation = { ...server.preparation, active_job };
      const { now, run } = await opened();
      await waitFor(() => expect(now().preparation?.active_job).not.toBeNull());
      await run((session) => session.cancelPreparation());
      expect(server.log()).toContain("DELETE /api/preparation/jobs/job-1");
      expect(now().preparationError).toBe("");
    });
  });

  describe("the prepared-revision baseline", () => {
    /** A job completed the way the coordinator does it: by writing template.yaml
     * again, which moves its revision. Then an edit, saved. */
    async function completed(job: { id?: string }, config: TemplateConfigState, own = true) {
      const session = await opened();
      if (own) await session.run(prepare);
      onDisk(config, "prepared");
      const config_revision = "prepared";
      server.preparation = {
        ...server.preparation,
        config_revision,
        latest_job: preparationJob({ ...job, phase: "completed", config_revision }),
      };
      act(() => session.now().reloadPreparation());
      await waitFor(() => expect(session.now().preparation).toMatchObject({ config_revision }));
      const revision = session.now().calibrationRevision;
      session.edit(edited(PHOTO_WARP, 2));
      await session.run(flush);
      return [revision, server.puts.at(-1)?.ifMatch, session.now().save.kind];
    }

    it("moves to this session's own completed preparation and is what the next save names", async () => {
      expect(await completed({}, PHOTO_WARP)).toEqual(["prepared", '"prepared"', "saved"]);
    });

    it("is not adopted when the disk no longer holds what this session saved", async () => {
      const [, ...saving] = await completed({}, edited(PHOTO_WARP, 9));
      expect(saving).toEqual(['"r1"', "conflict"]);
    });

    it("ignores a completion this session did not queue", async () => {
      const other = await completed({ id: "other-tab" }, PHOTO_WARP, false);
      expect(other).toEqual(["r1", '"r1"', "conflict"]);
    });
  });
});

describe("useTemplateRename", () => {
  it("refuses the rename and keeps the draft while the save fails, and renames once it lands", async () => {
    const onRenamed = vi.fn();
    const { result } = renderHook(() => {
      const session = useTemplateSession("tee");
      return { session, rename: useTemplateRename("tee", session.flush, onRenamed) };
    });
    await waitFor(() => expect(result.current.session.load).toBe("ready"));
    server.onPut = boom;
    act(() => result.current.session.update(edited(PHOTO_WARP, 6)));
    await act(() => result.current.rename.commit("renamed-tee"));
    expect(server.log()).not.toContain("POST /api/templates/tee/rename");
    expect(onRenamed).not.toHaveBeenCalled();
    expect(result.current.rename.refusal).toEqual({ name: "renamed-tee", message: "boom" });
    expect(result.current.session.config).toEqual(edited(PHOTO_WARP, 6));

    server.onPut = null;
    await act(() => result.current.rename.commit("renamed-tee"));
    expect(server.disk.get("tee")?.config).toEqual(edited(PHOTO_WARP, 6));
    expect(onRenamed).toHaveBeenCalledWith("renamed-tee");
  });
});
