import {
  Fragment,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ComponentProps,
} from "react";
import { templatesQuery } from "./api/queries";
import { KIND_LABELS } from "./components/calibratorUi";
import { EditableName } from "./components/EditableName";
import { useTemplateRename, type TemplateRename } from "./hooks/useTemplateRename";
import type { Preparation } from "./api/preparation";
import { InferenceSettings } from "./components/InferenceSettings";
import { KindPicker } from "./components/KindPicker";
import { LabelsBar } from "./components/LabelsBar";
import { PositionedListingsNote } from "./components/PositionedListingsNote";
import { preparationLabel, marigoldMapsReady } from "./components/preparationLabel";
import { STATUS_CHIP } from "./components/preparationPresentation";
import { RendererPanel } from "./components/RendererPanel";
import { TemplateRail } from "./components/TemplateRail";
import { TemplateSheet, TemplateSwitcher } from "./components/TemplateSwitcher";
import { ColourMatrixEditor } from "./editors/ColourMatrixEditor";
import { MARIGOLD_DEFAULTS, PHOTO_WARP_DEFAULTS } from "./editors/rendererDefaults";
import { MarigoldEditor } from "./editors/MarigoldEditor";
import { MultipleEditor } from "./editors/MultipleEditor";
import { SingleEditor } from "./editors/SingleEditor";
import { usePreparationQueue } from "./hooks/usePreparationQueue";
import { useTemplateReadiness } from "./hooks/useTemplateReadiness";
import { useTemplateSession, type TemplateSession } from "./hooks/useTemplateSession";
import { SaveState, type SaveStatus } from "./components/ui/SaveState";
import { Pill } from "./components/ui/Pill";
import { useIsPhone } from "./phone/usePhone";
import { queryClient, useData } from "./shell/query";
import { plural } from "./plural";
import type { Renderer, TemplateConfigState, TemplateSummary } from "./types";
import { EmptyState, LoadingLine } from "./components/ui/EmptyState";
import { usePageUsable } from "./telemetry/usable";

type CatalogStatus = "pending" | "error" | "success";

const NO_TEMPLATES: TemplateSummary[] = [];

function initialRendererFor(
  type: Renderer["type"],
  stored: Preparation["renderer_settings"][Renderer["type"]] | undefined,
): Renderer {
  if (stored) return { type, config: stored } as Renderer;
  return type === "marigold" ? MARIGOLD_DEFAULTS : PHOTO_WARP_DEFAULTS;
}

function crumbSummary(selected: TemplateSummary, config: TemplateConfigState | null): string {
  if (config?.kind === "multiple") return "Multiple · " + config.placements.length + " placements";
  if (selected.status !== "calibrated") return selected.status_reason ?? "not calibrated";
  const kind = selected.kind ? KIND_LABELS[selected.kind] : "Unknown";
  return `${kind} · ${plural(selected.colours.length, "colour")}`;
}

const META = "text-md text-ink-soft";

/** `app__header`: the Marigold screenshots find the header by it. */
const HEADER = "app__header flex flex-wrap border-b border-b-divider";

const preparationStatusOf = ({ preparing, preparation }: TemplateSession) =>
  preparing ? "Preparing" : preparationLabel(preparation);

function marigoldStatusClass({ preparing, preparation }: TemplateSession): string {
  if (!preparing && marigoldMapsReady(preparation?.maps)) return STATUS_CHIP.ready;
  return preparation?.latest_job?.phase === "failed" ? STATUS_CHIP.failed : STATUS_CHIP.working;
}

function StatusChip({
  selected: { status },
  session,
}: {
  selected: TemplateSummary;
  session: TemplateSession;
}) {
  if (!session.config) return null;
  if (session.config.renderer.type === "marigold")
    return <span className={marigoldStatusClass(session)}>{preparationStatusOf(session)}</span>;
  return (
    <Pill tone={status === "calibrated" ? "ok" : "accent"}>
      {status === "calibrated" ? "calibrated" : "needs calibration"}
    </Pill>
  );
}

/** A conflict shows its message beside the Reload button. */
function saveStatusOf({ save, load }: TemplateSession, catalog: CatalogStatus): SaveStatus {
  if (save.kind === "conflict") return { kind: "error", message: save.message };
  if (save.kind !== "idle") return save;
  if (load === "error") return { kind: "error", message: "failed to load template config" };
  if (catalog === "error") return { kind: "error", message: "failed to load templates" };
  return save;
}

/** The phone's header is the switcher between templates; elsewhere the rail is always there. */
function CalibratorHeader({
  phone,
  selected,
  names,
  onSelect,
  onOpenTemplates,
  session,
  catalog,
  rename,
}: {
  phone: boolean;
  selected: TemplateSummary | undefined;
  names: readonly string[];
  onSelect: (name: string) => void;
  onOpenTemplates: () => void;
  session: TemplateSession;
  catalog: CatalogStatus;
  rename: TemplateRename;
}) {
  const chip = selected && <StatusChip selected={selected} session={session} />;
  const summary = selected && crumbSummary(selected, session.config);
  const saveState = <SaveState status={saveStatusOf(session, catalog)} />;
  const renamed = rename.note && (
    <span className={META} role="status">
      {rename.note}
    </span>
  );
  const reload = session.save.kind === "conflict" && (
    <button onClick={session.reload}>Reload template</button>
  );
  if (phone && selected)
    return (
      <header className={`${HEADER} mb-3 flex-col items-stretch gap-1 pb-2 phone-landscape:m-0`}>
        <TemplateSwitcher
          names={names}
          selected={selected.name}
          onSelect={onSelect}
          onOpen={onOpenTemplates}
          statusChip={chip}
          contentsAndSaveState={
            <>
              <span className="m-0 min-h-0 text-sm text-ink-soft">{summary}</span>
              <span className="app__status m-0 min-h-0 text-sm">{saveState}</span>
            </>
          }
        />
        {renamed}
        {reload}
      </header>
    );
  return (
    <header className={`${HEADER} mb-4 items-baseline gap-3 pb-3`}>
      <h1 className="text-xl m-0">Mockup Templates</h1>
      {selected && (
        <>
          <span className="text-ink-faint">/</span>
          <EditableName
            value={selected.name}
            onCommit={(next) => void rename.commit(next)}
            error={rename.refusal}
            busy={rename.busy}
            label="Template name"
            as="span"
            titleClassName="app__crumb text-base font-semibold"
          />
          {chip}
          <span className={META}>{summary}</span>
          {renamed}
        </>
      )}
      <div className="ml-auto flex items-center gap-2 text-xs [@media(max-width:600px)]:ml-0">
        <p className="app__status">{saveState}</p>
        {reload}
      </div>
    </header>
  );
}

function unsavedLabelsFailure({ save, config, saved }: TemplateSession): string | null {
  if (save.kind !== "error" && save.kind !== "conflict") return null;
  const waiting = JSON.stringify(config?.labels) !== JSON.stringify(saved?.labels);
  return waiting ? save.message : null;
}

function NoTemplate({ catalog }: { catalog: CatalogStatus }) {
  if (catalog === "pending") return <LoadingLine>Loading templates…</LoadingLine>;
  if (catalog === "error")
    return <p role="alert">Could not load templates. Reload to try again.</p>;
  return <EmptyState>No templates yet: add a folder of photos under mockup-templates/.</EmptyState>;
}

function TemplateEditor({
  config,
  session,
  colours,
  knownColours,
  ...shared
}: Pick<
  ComponentProps<typeof MarigoldEditor>,
  "templateName" | "space" | "design" | "onDesignChange" | "rendererControls"
> & {
  config: TemplateConfigState;
  session: TemplateSession;
  colours: string[];
  knownColours: string[];
}) {
  const { preparation } = session;
  const common = { ...shared, onChange: session.update };
  if (config.renderer.type === "marigold") {
    const recovery = preparation?.maps.reason === "photo_changed";
    return (
      <MarigoldEditor
        {...common}
        config={{ ...config, renderer: config.renderer }}
        colours={colours}
        knownColours={knownColours}
        preparation={preparation}
        calibrationRevision={session.calibrationRevision}
        calibrationLabels={session.calibrationLabels}
        relabelledRevisions={session.relabelledRevisions}
        maskEdits={session.maskEdits}
        onMaskEdits={session.setMaskEdits}
        onPreviewPending={session.setPreviewPending}
        savedConfig={session.saved}
        onPrepare={() => void session.prepare(recovery ? "prepare_again" : "prepare", recovery)}
      />
    );
  }
  if (config.renderer.type !== "photo-warp") return null;
  if (config.kind === "colour-matrix") {
    return (
      <ColourMatrixEditor
        {...common}
        config={config}
        colours={colours}
        onApprove={() => void session.approve()}
      />
    );
  }
  if (config.kind === "multiple")
    return <MultipleEditor {...common} config={config} knownColours={knownColours} />;
  return <SingleEditor {...common} config={config} />;
}

export function CalibratorPage() {
  const preparationJobs = usePreparationQueue();
  const rendererCache = useRef<Record<string, Partial<Record<Renderer["type"], Renderer>>>>({});
  const [chosen, setTemplateName] = useState<string | null>(null);
  const [design, setDesign] = useState("bundled-grid");
  const isPhone = useIsPhone();
  const [sheetOpen, setSheetOpen] = useState(false);
  const closeSheet = useCallback(() => setSheetOpen(false), []);

  const catalog = useData(templatesQuery);
  const templates = catalog.data ?? NO_TEMPLATES;
  // The first template until the seller picks one.
  const templateName = chosen ?? templates[0]?.name ?? null;
  const { refetch: refreshTemplates } = catalog;

  const session = useTemplateSession(templateName, { onCatalogChanged: refreshTemplates });
  const { config, preparation, save, update: setConfig, reloadPreparation } = session;
  usePageUsable(templateName === null ? catalog.isSuccess : session.load === "ready");
  const rename = useTemplateRename(templateName, session.flush, (newName) => {
    queryClient.setQueryData(templatesQuery.queryKey, (current = NO_TEMPLATES) =>
      current.map((t) => (t.name === templateName ? { ...t, name: newName } : t)),
    );
    setTemplateName(newName);
    void refreshTemplates();
  });

  const mapState = preparation?.maps.state;
  useEffect(() => {
    if (mapState) void refreshTemplates();
  }, [mapState, refreshTemplates]);

  const switchRenderer = (type: Renderer["type"]) => {
    if (!config || !templateName || type === config.renderer.type) return;
    const cache = rendererCache.current[templateName] ?? {};
    cache[config.renderer.type] = config.renderer;
    rendererCache.current[templateName] = cache;
    const renderer = cache[type] ?? initialRendererFor(type, preparation?.renderer_settings[type]);
    setConfig({ ...config, renderer });
  };
  const saveInference: ComponentProps<typeof InferenceSettings>["onSave"] = (inference) => {
    if (config?.renderer.type !== "marigold") return;
    const { type, config: settings } = config.renderer;
    setConfig({ ...config, renderer: { type, config: { ...settings, inference } } });
  };
  const queueKey = preparationJobs
    .filter((job) => job.template === templateName)
    .map((job) => job.id + job.phase)
    .join(",");
  const previousQueueKey = useRef(queueKey);
  useEffect(() => {
    if (previousQueueKey.current !== queueKey) reloadPreparation();
    previousQueueKey.current = queueKey;
  }, [queueKey, reloadPreparation]);
  const railFacts = useTemplateReadiness(templates, templateName, preparationJobs);
  const railTemplates = useMemo(
    () =>
      templates.map((t) => ({
        ...t,
        maps:
          preparation?.template === t.name
            ? preparation.maps
            : (railFacts[t.name] ?? t.maps ?? null),
      })),
    [templates, preparation, railFacts],
  );
  const selected = templates.find((t) => t.name === templateName);
  const knownColours = useMemo(
    () => [...new Set(templates.flatMap((t) => t.colours))].filter(Boolean).sort(),
    [templates],
  );
  const knownLabels = useMemo(() => templates.flatMap((t) => t.labels), [templates]);
  const isMarigold = config?.renderer.type === "marigold";
  const templateNames = useMemo(() => templates.map((t) => t.name), [templates]);
  const rail = (onSelect: (name: string) => void) => (
    <TemplateRail
      templates={railTemplates}
      selectedPreparationStatus={isMarigold ? preparationStatusOf(session) : null}
      selected={templateName}
      onSelect={onSelect}
      jobs={preparationJobs}
    />
  );

  return (
    <div
      className={`app mg-frame min-h-[100vh] max-[600px]:flex-col ${isMarigold ? "mg-app" : ""}`}
    >
      <CalibratorHeader
        phone={isPhone}
        selected={selected}
        names={templateNames}
        onSelect={setTemplateName}
        onOpenTemplates={() => setSheetOpen(true)}
        session={session}
        catalog={catalog.status}
        rename={rename}
      />

      <div className="app__workbench">
        {!isPhone && rail(setTemplateName)}
        {isPhone && sheetOpen && templateName && (
          <TemplateSheet selected={templateName} rename={rename} onClose={closeSheet}>
            {rail((name) => {
              setTemplateName(name);
              closeSheet();
            })}
          </TemplateSheet>
        )}

        <div className="app__workspace">
          {!templateName && <NoTemplate catalog={catalog.status} />}
          {templateName && session.load !== "ready" && (
            <p role={session.load === "error" ? "alert" : "status"}>
              {session.load === "error"
                ? (session.loadError ??
                  "Could not load template configuration. Reload to try again.")
                : "Loading template..."}
            </p>
          )}
          {templateName && session.load === "ready" && !config && (
            <KindPicker
              key={templateName}
              templateName={templateName}
              onAssigned={() => {
                session.reload();
                refreshTemplates();
              }}
            />
          )}
          {templateName && session.load === "ready" && config && (
            <Fragment key={templateName}>
              <PositionedListingsNote
                templateName={templateName}
                savedAt={save.kind === "saved" ? (save.savedAt ?? null) : null}
              />
              <LabelsBar
                saved={session.saved?.labels ?? []}
                draft={config.labels}
                catalogLabels={knownLabels}
                failure={unsavedLabelsFailure(session)}
                onChange={(labels) => setConfig({ ...config, labels })}
              />
              <TemplateEditor
                templateName={templateName}
                config={config}
                session={session}
                space={
                  selected?.width && selected.height ? [selected.width, selected.height] : null
                }
                colours={selected?.colours ?? []}
                knownColours={knownColours}
                design={design}
                onDesignChange={setDesign}
                rendererControls={
                  <RendererPanel
                    renderer={config.renderer}
                    onRendererChange={switchRenderer}
                    preparation={preparation}
                    onPrepare={(action, recovery) => void session.prepare(action, recovery)}
                    onCancel={() => void session.cancelPreparation()}
                    pending={session.preparing}
                    error={session.preparationError}
                    settings={(runtime) =>
                      config.renderer.type === "marigold" && (
                        <InferenceSettings
                          templateName={templateName}
                          value={config.renderer.config.inference}
                          runtime={runtime}
                          onSave={saveInference}
                        />
                      )
                    }
                  />
                }
              />
            </Fragment>
          )}
        </div>
      </div>
    </div>
  );
}
