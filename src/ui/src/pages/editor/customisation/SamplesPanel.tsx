import { ArrowSquareOutIcon } from "@phosphor-icons/react/dist/csr/ArrowSquareOut";
import { PencilSimpleIcon } from "@phosphor-icons/react/dist/csr/PencilSimple";
import { PlayIcon } from "@phosphor-icons/react/dist/csr/Play";
import { PlusIcon } from "@phosphor-icons/react/dist/csr/Plus";
import { StarIcon } from "@phosphor-icons/react/dist/csr/Star";
import { TrashIcon } from "@phosphor-icons/react/dist/csr/Trash";
import { WarningIcon } from "@phosphor-icons/react/dist/csr/Warning";
import { useEffect, useEffectEvent, useState } from "react";
import { errorMessage } from "../../../errors";
import { loadFailure, showAnswer, useData } from "../../../shell/query";
import { client, dataOf } from "../../../api/client";
import { type CustomListing, modelInfo } from "../../../api/customListings";
import { type MockupPreviewScale, mockupPreviewUrl } from "../../../api/mockupPreviews";
import {
  type Sample,
  type SampleDraft,
  type SampleProof,
  type SamplesPage,
  isWorking,
  listingPath,
  preferProof,
  preferredProof,
  proofUrl,
  sampleFileUrl,
  saveSample,
} from "../../../api/samples";
import { Lightbox, type LightboxItem } from "../../../components/Lightbox";
import { ZoomImage } from "../../../components/ZoomImage";
import { useProofColour } from "../../../mockups/useProofColour";
import { useIsPhone } from "../../../phone/usePhone";
import { ConfirmDialog } from "../../../components/ConfirmDialog";
import type { MediaEntry } from "../../../types";
import { imagesUsing } from "../gallerySamples";
import { proofDesign } from "../perOrder";
import { photoUrlOf } from "../phone/sampleFaces";
import { plural } from "../../../plural";
import { words } from "../../../words";
import { SampleForm } from "./SampleForm";
import "./samples.css";
import { LINK } from "./ui";
import { ErrorText } from "../../../components/ui/ErrorText";
import { Alert } from "../../../components/ui/Alert";

/** A proof's check failure, or the run's error. */
/** A proof that opens the lightbox. */
const PROOF =
  "grid aspect-square w-full cursor-zoom-in place-items-center overflow-hidden rounded-sm [border:0] p-0 [font:inherit] hover:[outline:2px_solid_var(--color-accent)] hover:[outline-offset:1px]";
/** Its design on checks, or its mockup. */
const LOOK = {
  design:
    "[background:repeating-conic-gradient(var(--color-neutral-200)_0_25%,var(--color-neutral-100)_0_50%)_0_0/12px_12px] [&_img]:max-h-[92%] [&_img]:max-w-[88%] [&_img]:object-contain [&_img]:[transition:opacity_160ms]",
  mockup: "[&_img]:h-full [&_img]:w-full [&_img]:object-cover",
};
/** The selected sample's proofs, one per row on an upright phone. */
const PROOFS =
  "grid grid-cols-[1fr_1fr] gap-3 phone:grid-cols-[minmax(0,1fr)] phone-landscape:grid-cols-[1fr_1fr]";
const THUMB =
  "flex w-[60px] min-w-0 flex-none cursor-pointer flex-col gap-[3px] [border:0] [background:none] p-0 text-left [font:inherit] text-inherit";
const FACE = "relative grid h-[60px] w-[60px] place-items-center overflow-hidden rounded-sm";
const THUMB_LABEL = "block w-full truncate text-xs leading-[1.25]";

/** What max $ takes: dollars, with at most two places of cents. */
const SPEND = /^\d+(\.\d{1,2})?$/;
const POLL_MS = 2000;

/** What the samples are shown for. */
interface Shown {
  listing: string;
  custom: CustomListing;
  colour: string | null;
  /** A run holds the samples as they are. */
  working: boolean;
}

/**
 * The Customisation tab's samples dock (interactions, *Samples*): **Generate**, **Agent
 * session** and **max $** beside the heading; the selected sample's inputs, then each proof
 * as its design beside its mockup; the strip that selects a sample; and Add sample / Edit
 * inputs, built from `custom`'s current questions. Designs and mockups open the app's
 * `Lightbox` over every sample's proofs.
 */
export function SamplesPanel({
  listing,
  custom,
  colours,
  media = [],
  onSamples,
  beforePrefer,
  onPreferred,
}: {
  listing: string;
  custom: CustomListing;
  colours: string[];
  /** The listing's gallery, whose mockups each print a sample's proof. */
  media?: readonly MediaEntry[];
  /** The samples as each load, save, removal or run's poll leaves them: the tab's proof
   * mockup previews the first proof. */
  onSamples?: (samples: readonly Sample[]) => void;
  /** Settles the listing's unsaved edits before a preference moves its gallery images. */
  beforePrefer?: () => Promise<unknown>;
  /** A sample's preferred proof changed: the server moved the gallery's images of it, and the
   * listing's checks changed with them. */
  onPreferred?: () => void;
}) {
  const queryKey = ["samples-page", listing];
  // The run's proofs land while it works, and nothing pushes them: look again meanwhile,
  // leaving any error on show.
  const read = useData<SamplesPage>({
    queryKey,
    queryFn: () => dataOf(client.GET("/api/listings/{name}/samples", listingPath(listing))),
    refetchInterval: (query) => (isWorking(query.state.data?.run ?? null) ? POLL_MS : false),
    // Another tab may have saved a sample or a preference meanwhile.
    meta: { refresh: "page" },
  });
  const page = read.data ?? null;
  const [actionError, setError] = useState("");
  const error = actionError || loadFailure(read);
  const [selected, setSelected] = useState<string | null>(null);
  const [draft, setDraft] = useState<SampleDraft | null>(null);
  const [maxSpend, setMaxSpend] = useState<string | null>(null);
  // The open slide by id: polling rebuilds the slides, and an index would drift to another.
  const [open, setOpen] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [actualSize, setActualSize] = useState(false);
  const [removing, setRemoving] = useState<Sample | null>(null);
  const working = isWorking(page?.run ?? null);
  const phone = useIsPhone();

  const act = async (call: () => Promise<SamplesPage>) => {
    setError("");
    try {
      showAnswer(queryKey, await call());
    } catch (e) {
      setError(errorMessage(e));
    }
  };
  const remove = (sample: string) =>
    act(() =>
      dataOf(
        client.DELETE("/api/listings/{name}/samples/{sample}", {
          params: { path: { name: listing, sample } },
        }),
      ),
    );

  // **Preferred**: the server moves the gallery's images of the sample to it, since only that
  // proof prints.
  const prefer = (sample: string, proof: string) =>
    act(async () => {
      await beforePrefer?.();
      const next = await preferProof(listing, sample, proof);
      onPreferred?.();
      return next;
    });

  const colour = useProofColour(custom.proof_mockup?.template, colours);
  const shown: Shown = { listing, custom, colour, working };

  const report = useEffectEvent((samples: readonly Sample[]) => onSamples?.(samples));
  const loadedSamples = page?.samples;
  useEffect(() => {
    if (loadedSamples !== undefined) report(loadedSamples);
  }, [loadedSamples]);

  function generate(cap: string) {
    if (starting) return;
    if (!SPEND.test(cap.trim())) {
      setError("max $ takes an amount in dollars and cents, such as 0.60.");
      return;
    }
    setStarting(true);
    // **Generate**: one design run over every sample, spending at most `cap` dollars.
    const body = { max_spend: cap.trim() };
    void act(() =>
      dataOf(client.POST("/api/listings/{name}/samples/runs", { ...listingPath(listing), body })),
    ).finally(() => setStarting(false));
  }

  const head = (busyBar: boolean) => (
    <div className="flex items-center gap-[10px] phone:flex-wrap [&_h2]:m-0 [&_h2]:text-lg">
      <h2>Samples</h2>
      {busyBar && page && (
        <RunBar
          page={page}
          proofs={(custom.proofs ?? []).length}
          maxSpend={maxSpend ?? page.max_spend}
          onMaxSpend={setMaxSpend}
          starting={starting}
          onGenerate={() => generate(maxSpend ?? page.max_spend)}
        />
      )}
    </div>
  );

  if (listing === "") {
    return (
      <>
        {head(false)}
        <p className="hint block">Save the listing first, then add samples to try its setup on.</p>
      </>
    );
  }

  const samples = page?.samples ?? [];
  const editing = samples.find((s) => s.id === draft?.id);
  const form = draft && (
    <SampleForm
      key={draft.id ?? "new"}
      questions={custom.questions}
      initial={draft}
      photoUrl={editing ? photoUrlOf(listing, editing, custom) : null}
      onCancel={() => setDraft(null)}
      onSave={async (saved) => {
        const next = await saveSample(listing, saved);
        showAnswer(queryKey, next);
        setSelected(saved.id ?? next.samples.at(-1)?.id ?? null);
        setDraft(null);
      }}
    />
  );
  if (form && !phone) {
    return (
      <>
        {head(false)}
        {form}
      </>
    );
  }

  const current = samples.find((s) => s.id === selected) ?? samples[0];
  // Sample by sample, so the arrows walk through all of them (interactions, *Samples*).
  const slides = samples.flatMap((s) => s.proofs.flatMap((proof) => slidesOf(shown, s, proof)));
  const openIndex = slides.findIndex((slide) => slide.id === open);

  return (
    <>
      {head(true)}
      {error && <ErrorText className="mt-[6px]">{error}</ErrorText>}
      {page?.run?.error && !working && (
        <Alert tone="warn" role="none">
          {page.run.error}
        </Alert>
      )}
      {current ? (
        <SampleDetail
          {...shown}
          sample={current}
          onEdit={() =>
            setDraft({
              id: current.id,
              label: current.label,
              answers: textAnswers(current, custom),
              photo: null,
            })
          }
          onRemove={() => {
            if (imagesUsing(media, current.id).length) setRemoving(current);
            else void remove(current.id);
          }}
          onOpen={setOpen}
          onPrefer={(proof) => void prefer(current.id, proof)}
        />
      ) : (
        page && (
          <p className="hint block">No samples yet. Add one to see what orders will look like.</p>
        )
      )}
      {page && (
        <SampleStrip
          {...shown}
          samples={samples}
          selected={current?.id ?? null}
          onSelect={setSelected}
          onAdd={() =>
            setDraft({
              id: null,
              label: `Sample ${samples.length + 1}`,
              answers: {},
              photo: null,
            })
          }
        />
      )}
      {form}
      {openIndex >= 0 && (
        <Lightbox
          items={slides}
          index={openIndex}
          actualSize={actualSize}
          onActualSizeChange={setActualSize}
          onIndexChange={(index) => setOpen(slides[index]?.id ?? null)}
          onClose={() => setOpen(null)}
        />
      )}
      {removing && (
        <RemoveUsedSampleDialog
          sample={removing}
          images={imagesUsing(media, removing.id)}
          onConfirm={() => {
            setRemoving(null);
            void remove(removing.id);
          }}
          onCancel={() => setRemoving(null)}
        />
      )}
    </>
  );
}

function RunBar({
  page,
  proofs,
  maxSpend,
  onMaxSpend,
  starting,
  onGenerate,
}: {
  page: SamplesPage;
  proofs: number;
  maxSpend: string;
  onMaxSpend: (value: string) => void;
  starting: boolean;
  onGenerate: () => void;
}) {
  const working = isWorking(page.run);
  const count = page.samples.length;
  return (
    <div className="flex min-w-0 flex-1 items-center gap-2 whitespace-nowrap phone:basis-full phone:flex-wrap [&_.btn]:whitespace-nowrap">
      <button
        type="button"
        className="btn btn-secondary btn-sm"
        disabled={working || starting || count === 0}
        onClick={onGenerate}
        title={`Make ${proofs} proofs for each of the ${count} samples`}
      >
        <PlayIcon weight="fill" aria-hidden="true" />
        {working ? "Generating…" : "Generate"}
      </button>
      {working && (
        <span className="inline-flex items-center gap-[6px] text-sm text-neutral-700" role="status">
          <span
            className="h-[8px] w-[8px] animate-[ls-pulse_1.4s_ease-in-out_infinite] rounded-[99px] bg-accent-400"
            aria-hidden="true"
          />
          {count} × {proofs} proofs
        </span>
      )}
      {page.thread?.link && (
        <a
          className={`${LINK} text-md no-underline`}
          href={page.thread.link}
          target="_blank"
          rel="noreferrer"
          title="Opens the listing's T3 thread, which every Generate goes into"
        >
          Agent session <ArrowSquareOutIcon aria-hidden="true" />
        </a>
      )}
      <label
        className="ml-auto inline-flex items-center gap-[6px] text-sm text-ink-muted"
        title="The run stops here, retries for failed checks included"
      >
        max $
        <input
          className="input w-[44px] p-[3px_6px] text-sm tabular-nums phone:w-[58px]"
          inputMode="decimal"
          value={maxSpend}
          onChange={(e) => onMaxSpend(e.target.value)}
          aria-label="Spending cap for this run"
        />
      </label>
    </div>
  );
}

function Answer({
  listing,
  sample,
  question,
}: {
  listing: string;
  sample: Sample;
  question: CustomListing["questions"][number];
}) {
  const value = sample.answers[question.id];
  if (!value)
    return (
      <span className="hint block">{question.type === "photo" ? "No photo" : "Left blank"}</span>
    );
  if (question.type !== "photo") return <strong>{value}</strong>;
  const photo = (size: "file" | "thumbnail" | "editor") =>
    sampleFileUrl(listing, sample.id, value, sample.saved_at, size);
  return (
    <ZoomImage
      full={photo("file")}
      preview={photo("editor")}
      placeholder={photo("thumbnail")}
      label={`${sample.label}'s photo`}
    >
      <img src={photo("thumbnail")} alt="Sample photo" />
    </ZoomImage>
  );
}

function SampleDetail({
  sample,
  onEdit,
  onRemove,
  onOpen,
  onPrefer,
  ...shown
}: Shown & {
  sample: Sample;
  onEdit: () => void;
  onRemove: () => void;
  onOpen: (slide: string) => void;
  onPrefer: (proof: string) => void;
}) {
  const { listing, custom, working } = shown;
  const preferred = preferredProof(sample);
  return (
    <div className="flex flex-col gap-3">
      <dl className="m-0 flex flex-col gap-[6px] border-b border-b-divider pb-2 text-md [&_dd]:[margin:1px_0_0] [&_dd_img]:block [&_dd_img]:h-[48px] [&_dd_img]:w-[48px] [&_dd_img]:rounded-[4px] [&_dd_img]:object-cover [&_dt]:text-xs [&_dt]:text-ink-soft">
        {custom.questions.map((q) => (
          <div key={q.id}>
            <dt>{q.label}</dt>
            <dd>
              <Answer listing={listing} sample={sample} question={q} />
            </dd>
          </div>
        ))}
        <div className="flex gap-3 text-sm">
          <button
            type="button"
            className={`${LINK} text-[length:inherit]`}
            onClick={onEdit}
            disabled={working}
          >
            <PencilSimpleIcon aria-hidden="true" /> Edit inputs
          </button>
          <button
            type="button"
            className={`${LINK} text-[length:inherit] text-ink-soft`}
            onClick={onRemove}
            disabled={working}
          >
            <TrashIcon aria-hidden="true" /> Remove
          </button>
        </div>
      </dl>
      <div className={working ? `${PROOFS} [&_img]:opacity-30` : PROOFS}>
        {sample.proofs.length ? (
          sample.proofs.map((proof) => {
            const label = modelInfo(proof.model).label;
            const prints = proof === preferred;
            return (
              <figure key={proof.id} className="m-0 flex flex-col gap-[4px] text-sm text-ink-muted">
                <span className="grid grid-cols-[1fr_1fr] gap-[4px]">
                  {slidesOf(shown, sample, proof).map(({ id, of, tileUrl }) => (
                    <button
                      key={of}
                      type="button"
                      className={`${PROOF} ${LOOK[of]}`}
                      onClick={() => onOpen(id)}
                      aria-label={`Open ${label} ${of}`}
                    >
                      <img src={tileUrl} alt="" />
                    </button>
                  ))}
                </span>
                <figcaption className="flex flex-wrap items-center gap-x-2">
                  {label}
                  {sample.proofs.length > 1 && (
                    <button
                      type="button"
                      className={`${LINK} text-[length:inherit] ${prints ? "text-accent" : "text-ink-soft"}`}
                      aria-pressed={prints}
                      aria-label={prints ? `${label} is preferred` : `Prefer ${label}`}
                      title={
                        prints
                          ? "Mockups and the image editor print this proof"
                          : "Print this proof instead"
                      }
                      disabled={working}
                      onClick={() => !prints && onPrefer(proof.id)}
                    >
                      <StarIcon aria-hidden="true" weight={prints ? "fill" : "regular"} />
                      {prints ? "Preferred" : "Prefer"}
                    </button>
                  )}
                  {proof.warning && !working && (
                    <Alert tone="warn" role="none">
                      {proof.warning}
                    </Alert>
                  )}
                </figcaption>
              </figure>
            );
          })
        ) : (
          <p className="col-span-full m-0 rounded-sm bg-neutral-200 p-3 text-md">
            Not generated yet. Press Generate to see its proofs.
          </p>
        )}
      </div>
    </div>
  );
}

function SampleStrip({
  listing,
  custom,
  working,
  samples,
  selected,
  onSelect,
  onAdd,
}: Shown & {
  samples: Sample[];
  selected: string | null;
  onSelect: (id: string) => void;
  onAdd: () => void;
}) {
  return (
    <div
      className="flex gap-[8px] overflow-x-auto border-t border-t-divider px-[2px] pt-2 pb-[4px]"
      role="listbox"
      aria-label="Samples"
    >
      {samples.map((s) => {
        const first = preferredProof(s);
        const photo = photoUrlOf(listing, s, custom);
        const warned = s.proofs.some((p) => p.warning);
        return (
          <button
            key={s.id}
            type="button"
            role="option"
            aria-selected={s.id === selected}
            className={THUMB}
            onClick={() => onSelect(s.id)}
            title={s.label}
          >
            <span
              className={[
                FACE,
                "border-2 [background:repeating-conic-gradient(var(--color-neutral-200)_0_25%,var(--color-neutral-100)_0_50%)_0_0/10px_10px]",
                s.id === selected ? "border-accent" : "border-transparent",
                first && "[&_img]:max-h-[90%] [&_img]:max-w-[86%] [&_img]:object-contain",
                first && working && "[&_img]:opacity-30",
              ]
                .filter(Boolean)
                .join(" ")}
            >
              {first ? (
                <img src={proofUrl(listing, s, first, "thumbnail")} alt="" />
              ) : (
                <>
                  {photo && (
                    <img
                      className="h-full max-h-none w-full max-w-none object-cover opacity-55"
                      src={photo}
                      alt=""
                    />
                  )}
                  <span className="absolute right-[3px] bottom-[3px] left-[3px] rounded-[3px] bg-[color-mix(in_srgb,var(--color-bg)_88%,transparent)] py-[1px] text-center text-2xs font-bold">
                    Not run
                  </span>
                </>
              )}
              {warned && !working && (
                <span
                  className="absolute top-[2px] right-[2px] text-md text-warning [filter:drop-shadow(0_0_1px_var(--color-bg))]"
                  aria-label="A proof failed a check"
                  role="img"
                >
                  <WarningIcon weight="fill" />
                </span>
              )}
            </span>
            <span
              className={`${THUMB_LABEL} ${s.id === selected ? "font-semibold text-text" : "text-ink-muted"}`}
            >
              {s.label}
            </span>
          </button>
        );
      })}
      <button type="button" className={`group ${THUMB}`} onClick={onAdd} disabled={working}>
        <span
          className={`${FACE} border-[1.5px] border-dashed border-ink-30 [background:none] text-lg text-ink-soft group-hover:border-accent group-hover:text-accent-700`}
          aria-hidden="true"
        >
          <PlusIcon weight="bold" />
        </span>
        <span className={`${THUMB_LABEL} text-ink-muted`}>Add sample</span>
      </button>
    </div>
  );
}

interface Slide extends LightboxItem {
  of: "design" | "mockup";
  /** The picture beside the sample's answers. */
  tileUrl: string;
}

/** A proof's design, then the listing's proof mockup with it in the first colour, once one is
 * chosen. */
function slidesOf({ listing, custom, colour }: Shown, sample: Sample, proof: SampleProof): Slide[] {
  const id = `${sample.id}-${proof.id}`;
  const label = `${sample.label} · ${modelInfo(proof.model).label}`;
  const design: Slide = {
    of: "design",
    id: `${id}-design`,
    label: `${label} · design`,
    tileUrl: proofUrl(listing, sample, proof, "editor"),
    url: proofUrl(listing, sample, proof, "editor"),
    fullUrl: proofUrl(listing, sample, proof, "file"),
    placeholderUrl: proofUrl(listing, sample, proof, "thumbnail"),
    transparent: true,
  };
  const choice = custom.proof_mockup;
  if (!choice) return [design];
  const on = colour ? ` on ${words(colour)}` : "";
  const printed = proofDesign(listing, { sample, proof });
  const mockup = (scale: MockupPreviewScale) =>
    mockupPreviewUrl(printed, choice.template, colour, choice.position ?? null, {
      scale,
      version: proof.made_at,
    });
  return [
    design,
    {
      of: "mockup",
      id: `${id}-mockup`,
      label: `${label} · mockup${on}`,
      tileUrl: mockup("tile"),
      url: mockup("editor"),
      fullUrl: mockup("full"),
      placeholderUrl: mockup("tile"),
    },
  ];
}

function textAnswers(s: Sample, custom: CustomListing): Record<string, string> {
  const photos = new Set(custom.questions.filter((q) => q.type === "photo").map((q) => q.id));
  return Object.fromEntries(Object.entries(s.answers).filter(([id]) => !photos.has(id)));
}

/** Removing a sample a gallery image prints leaves that image without one: the deploy then
 * waits until another sample is chosen for it on the Listing Images tab. */
function RemoveUsedSampleDialog({
  sample,
  images,
  onConfirm,
  onCancel,
}: {
  sample: Sample;
  images: string[];
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const [prints, them] = images.length === 1 ? ["prints", "it"] : ["print", "them"];
  return (
    <ConfirmDialog
      title={`Remove ${sample.label}?`}
      confirmLabel="Remove sample"
      danger
      onConfirm={onConfirm}
      onCancel={onCancel}
    >
      <p>
        {`${plural(images.length, "listing image")} ${prints} its proof: ${images.join(", ")}. Choose another sample for ${them} on the Listing Images tab before you deploy.`}
      </p>
    </ConfirmDialog>
  );
}
