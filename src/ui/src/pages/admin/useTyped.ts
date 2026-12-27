import { useState } from "react";
import type { EditedDocument } from "../../hooks/useDocument";

/** What a field's text means: `undefined` when it can't be read, for `problem` to say why. */
export interface Reading {
  read: (text: string) => unknown;
  show?: (value: unknown) => string;
  problem: string;
  /** On leaving the field, the text becomes its value written out. */
  tidy?: boolean;
}

/** A setting typed as text. The document takes each text that reads; `valid` is false while
 * the one shown doesn't. */
export function useTyped(
  doc: EditedDocument,
  path: string,
  { read, show = String, tidy = false }: Reading,
) {
  const [text, setText] = useState<string | null>(null);
  const value = text === null ? doc.value(path) : read(text);
  return {
    path,
    text: text ?? show(value),
    value,
    valid: value !== undefined,
    onText: (next: string) => {
      setText(next);
      const typed = read(next);
      if (typed !== undefined) doc.edit({ [path]: typed });
    },
    onLeave: () => tidy && value !== undefined && setText(null),
  };
}
export type Typed = ReturnType<typeof useTyped>;
