import { useState, useSyncExternalStore } from "react";
import type { QueryKey } from "@tanstack/react-query";
import type { Refusal } from "../api/refusal";
import type { SaveStatus } from "../components/ui/SaveState";
import { errorMessage } from "../errors";
import { queryClient, useData } from "../shell/query";
import { startWait } from "../telemetry/waits";

type Changes = Record<string, unknown>;
export type FileSave<T> = { kind: "saved"; file: T } | Refusal;

/** A document read with a revision and patched leaf by leaf. `values`: the file in the shape its
 * patches have. */
export interface DocumentSpec<T extends { revision: string }, C extends Changes> {
  key: QueryKey;
  load: () => Promise<T>;
  send: (revision: string, changes: C) => Promise<FileSave<T>>;
  values: (file: T) => C;
  readFailed: string;
  saveFailed: string;
}

/** One value the seller changed that the file doesn't hold yet. Every edit makes a new one, so
 * the answer to an older save can tell it is not its own. */
interface Edit {
  value: unknown;
  is: "draft" | "sending" | "unsent" | "refused";
  /** What the server said of this value or the one before it, by the path it named: on show
   * until a save is answered. */
  errors: Record<string, string>;
}

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const at = (values: unknown, path: string) =>
  path.split(".").reduce<unknown>((node, key) => (node as Changes | undefined)?.[key], values);
/** An error on a path answers the edit above or below it. */
const answers = (error: string, path: string) =>
  error === path || error.startsWith(`${path}.`) || path.startsWith(`${error}.`);

function patchOf(edits: Iterable<readonly [string, Edit]>): Changes {
  const patch: Changes = {};
  for (const [path, { value }] of edits) {
    const keys = path.split(".");
    const leaf = keys.pop() ?? path;
    let node = patch;
    for (const key of keys) {
      node[key] ??= {};
      node = node[key] as Changes;
    }
    node[leaf] = value;
  }
  return patch;
}

const failed = (edit: Edit, errors: Edit["errors"]): Edit => ({
  ...edit,
  is: Object.keys(errors).length ? "refused" : "unsent",
  errors: { ...edit.errors, ...errors },
});
/** The errors that answer this path, and those that answer no path sent. */
const errorsOf = (path: string, sent: [string, Edit][], errors: Edit["errors"]) =>
  Object.fromEntries(
    Object.entries(errors).filter(
      ([key]) => answers(key, path) || !sent.some(([other]) => answers(key, other)),
    ),
  );

/** The edits over one file, outside React so a late answer reads them as they are now. Saves go
 * one at a time, each naming the revision the last answer carried. */
export class DocumentEdits<T extends { revision: string }, C extends Changes> {
  private view = {
    edits: new Map<string, Edit>() as ReadonlyMap<string, Edit>,
    status: { kind: "idle" } as SaveStatus,
  };
  private listeners = new Set<() => void>();
  private file: T | null = null;
  private queued = new Map<string, Edit>();
  private last: Promise<unknown> = Promise.resolve();
  private waiting = 0;
  private wrote = false;
  private message = "";
  private conflict: string | null = null;
  private version = 0;

  constructor(private readonly spec: DocumentSpec<T, C>) {}

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };
  snapshot = () => this.view;

  load = async () => {
    this.file = await this.spec.load();
    this.conflict = null;
    this.wrote = false;
    this.queued = new Map();
    this.show(new Map());
    return { file: this.file, version: ++this.version };
  };
  reload = () =>
    this.after(() => queryClient.refetchQueries({ queryKey: this.spec.key, exact: true }));

  /** What the file holds, once what is on its way to it lands. */
  saved = (path: string) => {
    const queued = this.queued.get(path);
    return queued ? queued.value : this.file && at(this.spec.values(this.file), path);
  };

  edit = (changes: Changes) =>
    this.put(
      Object.entries(changes).map(([path, value]) => [
        path,
        { value, is: "draft", errors: this.errorsAt(path) },
      ]),
    );

  /** Saves these edits together, those the file doesn't hold. A value it refused waits for a new
   * edit or Retry. */
  commit = (...paths: string[]) => {
    const edits = paths.flatMap((path) => {
      const edit = this.view.edits.get(path);
      return edit && (edit.is === "draft" || edit.is === "unsent") ? [[path, edit] as const] : [];
    });
    if (edits.some(([path, { value }]) => !same(value, this.saved(path)))) this.sendEdits(edits);
    else if (edits.length) {
      const left = new Map(this.view.edits);
      for (const [path] of edits) {
        const queued = this.queued.get(path);
        if (queued) left.set(path, queued);
        else left.delete(path);
      }
      this.show(left);
    }
  };
  set = (changes: Changes) => {
    this.edit(changes);
    this.commit(...Object.keys(changes));
  };
  retry = () =>
    this.sendEdits(
      [...this.view.edits].filter(([, { is }]) => is === "unsent" || is === "refused"),
    );

  /** For a dialog that reports and retries its own failure: no edit is kept. */
  submit = (changes: C) => this.queue(() => this.send(changes));
  /** Runs after every queued save, naming the revision they left. */
  writeOutside = <R>(write: (revision: string) => Promise<R>) =>
    this.after(() => write(this.file?.revision ?? ""));

  private after<R>(next: () => Promise<R>): Promise<R> {
    return this.last.then(next);
  }

  private sendEdits(edits: (readonly [string, Edit])[]) {
    if (!edits.length || this.conflict !== null) return;
    const sent = edits.map(
      ([path, { value, errors }]) => [path, { value, is: "sending", errors }] as [string, Edit],
    );
    for (const [path, edit] of sent) this.queued.set(path, edit);
    this.put(sent);
    void this.queue(() => this.send(patchOf(sent) as C)).then(
      (outcome) => {
        if (outcome?.kind === "refused")
          this.settle(sent, outcome.fieldErrors.__root__ ?? "Not saved", outcome.fieldErrors);
        else if (outcome?.kind === "saved") this.settle(sent, null);
      },
      (error: unknown) => this.settle(sent, errorMessage(error, this.spec.saveFailed)),
    );
  }

  /** Takes the edits a save answered off the page, or keeps them with why they failed, but for
   * any made again since. A conflict settles nothing: its edits stay on show until the reload. */
  private settle(
    sent: [string, Edit][],
    failure: string | null,
    errors: Record<string, string> = {},
  ) {
    const edits = new Map(this.view.edits);
    for (const [path, edit] of sent) {
      if (this.queued.get(path) === edit) this.queued.delete(path);
      if (edits.get(path) !== edit) continue;
      if (failure === null) edits.delete(path);
      else {
        edits.set(path, failed(edit, errorsOf(path, sent, errors)));
        this.message = failure;
        this.wrote = false;
      }
    }
    this.show(edits);
  }

  private queue<R>(job: () => Promise<R>): Promise<R> {
    this.waiting += 1;
    this.show();
    const done = this.after(job).finally(() => {
      this.waiting -= 1;
      this.show();
    });
    this.last = done.catch(() => undefined);
    return done;
  }

  private async send(changes: C): Promise<FileSave<T> | null> {
    if (this.conflict !== null || !this.file) return null;
    const wait = startWait("save");
    try {
      const outcome = await this.spec.send(this.file.revision, changes);
      if (outcome.kind === "stale") this.conflict = outcome.message;
      if (outcome.kind !== "saved") return outcome;
      const { file } = outcome;
      this.file = file;
      this.wrote = true;
      queryClient.setQueryData<{ file: T }>(this.spec.key, (read) => read && { ...read, file });
      wait.done();
      return outcome;
    } finally {
      wait.unfinished();
    }
  }

  private errorsAt(path: string): Edit["errors"] {
    return this.view.edits.get(path)?.errors ?? {};
  }

  private put(edits: [string, Edit][]) {
    this.show(new Map([...this.view.edits, ...edits]));
  }

  private status(edits: ReadonlyMap<string, Edit>): SaveStatus {
    if (this.conflict !== null) return { kind: "conflict", message: this.conflict };
    if (this.waiting > 0) return { kind: "saving" };
    if ([...edits.values()].some(({ is }) => is === "unsent" || is === "refused"))
      return { kind: "error", message: this.message };
    return { kind: this.wrote ? "saved" : "idle" };
  }

  private show(edits = this.view.edits) {
    this.view = { edits, status: this.status(edits) };
    for (const listener of this.listeners) listener();
  }
}

/** A document on the page: the file with the seller's edits over it. */
export function useDocument<T extends { revision: string }, C extends Changes>(
  spec: DocumentSpec<T, C>,
) {
  const [edits] = useState(() => new DocumentEdits(spec));
  const view = useSyncExternalStore(edits.subscribe, edits.snapshot);
  // Dropped when the page goes, so a later visit reads the file afresh.
  const read = useData({ queryKey: spec.key, queryFn: edits.load, gcTime: 0 });
  const { edit, set, commit, retry, reload, submit, writeOutside, saved } = edits;
  return {
    ...{ edit, set, commit, retry, reload, submit, writeOutside, saved },
    file: read.data?.file ?? null,
    loadedVersion: read.data?.version ?? 0,
    loadError: read.error ? errorMessage(read.error, spec.readFailed) : null,
    status: view.status,
    locked: view.status.kind === "conflict",
    /** The value on the page. */
    value: (path: string) => {
      const made = view.edits.get(path);
      return made ? made.value : saved(path);
    },
    fieldErrors: Object.assign({}, ...[...view.edits.values()].map((e) => e.errors)) as Record<
      string,
      string
    >,
  };
}
export type EditedDocument = ReturnType<typeof useDocument>;
