import { PreparationNotice } from "./PreparationNotice";
import type { ReactNode } from "react";
import type { PhotoSpace, PhotoWarpTemplate } from "../types";
import { useMemo } from "react";
import type { PreviewJob } from "../components/PreviewPanel";
import { QuadEditor } from "../components/QuadEditor";
import { usePreview } from "../hooks/usePreview";
import type { BoundingBox, MultipleTemplate, Placement } from "../types";
import { previewJobs } from "./marigoldEditorModel";
import { usePlacements } from "./usePlacements";
import { Alert } from "../components/ui/Alert";
import { EditorShell } from "./EditorShell";

interface Props {
  rendererControls?: ReactNode;
  templateName: string;
  config: PhotoWarpTemplate<MultipleTemplate>;
  space: PhotoSpace | null;
  onChange: (config: MultipleTemplate) => void;
  design: string;
  onDesignChange: (design: string) => void;
  knownColours: string[];
}

function widthOf(box: BoundingBox): number {
  const across = box.map((p) => p.x);
  return Math.max(...across) - Math.min(...across);
}

/** Mirrors the server's `TemplateSummary.status_reason`, so canvas and rail agree. */
function uncolouredWarning(placements: Placement[]): string | null {
  const count = placements.filter((p) => !p.colour.trim()).length;
  if (count === 0) return null;
  const [noun, verb] = count === 1 ? ["box", "has"] : ["boxes", "have"];
  return `${count} ${noun} ${verb} no colour — can't mark calibrated yet`;
}

function PhotoWarpMultipleEditor(props: Props) {
  const { templateName, config, onChange, design, knownColours } = props;
  const { index, select, onChangeBox, editing } = usePlacements({
    placements: config.placements,
    onChange: (placements) => onChange({ ...config, placements }),
    knownColours,
    offset: (box) => ({ x: widthOf(box), y: 0 }),
  });

  const previewUrl = usePreview(
    templateName,
    useMemo(
      () => ({
        placements: config.placements,
        renderer: config.renderer,
      }),
      [config.placements, config.renderer],
    ),
    design,
  );

  const jobs: PreviewJob[] = useMemo(
    () => previewJobs(config, [], templateName),
    [config, templateName],
  );

  const warning = uncolouredWarning(config.placements);

  return (
    <EditorShell
      {...props}
      rendererControls={props.rendererControls || null}
      previewUrl={previewUrl}
      jobs={jobs}
      outlineLabel="Show all design boxes"
      canvas={({ imageUrl, space: box_space, showOutlines }) =>
        config.placements.length === 0 ? (
          <div className="quad-editor__empty m-3 flex min-h-[280px] flex-col items-center justify-center gap-2 rounded-lg border-[1.5px] border-dashed border-neutral-400 text-ink-soft">
            <p>No bounding boxes on this photo</p>
            <button type="button" className="btn btn-primary" onClick={editing.onAddBox}>
              + Add box
            </button>
            <p className="m-0 text-xs">first box lands ready to drag</p>
          </div>
        ) : (
          <QuadEditor
            imageUrl={imageUrl}
            space={box_space}
            boxes={config.placements.map((p) => p.bounding_box)}
            selectedIndex={index}
            onSelect={select}
            onChangeBox={onChangeBox}
            outlines={showOutlines ? "all" : "selected"}
            {...editing}
            labelPlaceholder="assign colour…"
          />
        )
      }
      footer={
        warning ? (
          <Alert tone="warn" role="none">
            {warning}
          </Alert>
        ) : null
      }
    />
  );
}

export function MultipleEditor(props: Omit<Props, "config"> & { config: MultipleTemplate }) {
  const renderer = props.config.renderer;
  if (renderer.type !== "photo-warp") {
    return <PreparationNotice />;
  }
  return <PhotoWarpMultipleEditor {...props} config={{ ...props.config, renderer }} />;
}
