import { useState } from "react";
import { Alert } from "../../../components/ui/Alert";
import type { ListingBuyerMessages, MessageKindInfo } from "../../../api/listingMessages";
import type { MessageFile } from "../../../api/messageFiles";
import { MessagePane, type Mode } from "./MessageEditor";
import { MessagePreview } from "./MessagePreview";
import { isEdited, isShopDefault, pickerItems, WHEN } from "./model";
import type { BuyerMessages } from "./useBuyerMessages";

/** A file other listings share, or the shop default, in Edit. */

const OWN_TEXT = {
  title: "Written for this listing",
  summary: "Starts from the current text. Other listings keep theirs.",
  meta: "Saved with this listing only",
};

/** One buyer message in the shared pane: its source a common-copy file or text written for
 * this listing, a shop default read-only here, and a file other listings share flagged. */
export function MessageDetail({
  listing,
  info,
  data,
  messages,
  onBack,
}: {
  listing: string;
  info: MessageKindInfo;
  data: ListingBuyerMessages;
  messages: BuyerMessages;
  onBack: (() => void) | undefined;
}) {
  const [mode, setMode] = useState<Mode>("preview");
  const [sample, setSample] = useState<string | null>(data.samples[0]?.id ?? null);
  const kind = info.kind;
  const source = messages.source(kind);
  const ref = source.kind === "file" ? source.ref : null;
  const file = ref === null ? undefined : messages.files[ref];
  const text = messages.textOf(kind);
  const locked = isShopDefault(file);

  const forThisListing = () => {
    messages.pick(kind, null);
    setMode("edit");
  };
  return (
    <MessagePane
      title={info.title}
      edited={isEdited(file, text)}
      subtitle={`Drafted when ${lowerFirst(WHEN[kind])}`}
      onBack={onBack}
      mode={mode}
      onMode={setMode}
      picker={{
        value: ref,
        items: pickerItems(Object.values(messages.files), kind, ref, info.default_ref),
        own: OWN_TEXT,
        onSelect: (picked) => {
          if (picked === null) forThisListing();
          else messages.pick(kind, picked);
        },
        onCreate: () => void messages.newFile(kind).then((made) => made && setMode("edit")),
      }}
      problem={
        ref !== null && !file
          ? `${ref} can't be read: pick another source, or write the text for this listing.`
          : null
      }
      notice={file && sourceNotice(file, locked, messages.usage(file), forThisListing)}
      message={{
        text,
        readOnly: locked,
        placeholders: data.placeholders,
        onEdit: (next) => messages.editText(kind, next),
        onCommit: (next) => messages.finishText(kind, next),
        path: file ? file.ref : null,
        reset: file
          ? null
          : { label: "Use the shop default", onReset: () => messages.useDefault(kind) },
        status: messages.save,
      }}
      preview={(label) => (
        <MessagePreview
          listing={listing}
          kind={kind}
          text={text}
          label={label}
          samples={data.samples}
          sample={sample}
          onSample={setSample}
        />
      )}
    />
  );
}

/** In Edit: a shop default can't be edited here, and a file other listings share changes
 * their messages too; either way the seller can write the text for this listing instead. */
function sourceNotice(
  file: MessageFile,
  locked: boolean,
  sharedWith: number,
  forThisListing: () => void,
) {
  const note = (words: string) => (
    <Alert tone="warn" role="note" className="phone:flex-wrap">
      <span className="flex-1">{words}</span>
      <button type="button" className="btn btn-secondary" onClick={forThisListing}>
        Edit for this listing only
      </button>
    </Alert>
  );
  if (locked)
    return note(
      `${file.title} is the shop default, so it can't be edited here. Advanced users can edit ${file.ref} in the workspace.`,
    );
  if (sharedWith > 1)
    return note(
      `${sharedWith} custom listings use ${file.title}. Editing it changes their messages too.`,
    );
  return null;
}

function lowerFirst(text: string): string {
  return text.charAt(0).toLowerCase() + text.slice(1);
}
