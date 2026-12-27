import { useState } from "react";
import type { EditedDocument } from "../../hooks/useDocument";
import type { ProviderPreference } from "../../api/workspaceSettings";
import { AiProviders } from "./AiProviders";
import { Panel } from "./Panel";
import { Range, SLIDER_STRONG, SLIDER_TICKS, SLIDER_VALUE } from "./Range";
import { Alert } from "../../components/ui/Alert";

const STEP_MIN = 1;
const STEP_MAX = 15;
const RUN_MIN = 5;
const RUN_MAX = 60;

/** ADR-0057: the whole run must cover every enabled provider's step. */
const runFloor = (enabled: number, step: number) => Math.max(RUN_MIN, enabled * step);

const LIMIT_VALUE = `${SLIDER_VALUE} flex items-baseline justify-between gap-2 font-semibold`;
const LIMIT_TICKS = `${SLIDER_TICKS} *:text-center *:whitespace-nowrap`;

const STEP = "step_limit_minutes";
const RUN = "run_limit_minutes";

const enabledCount = (providers: ProviderPreference[]) =>
  providers.filter((p) => p.enabled ?? true).length;

export function AiSettingsSections({ doc }: { doc: EditedDocument }) {
  const [notice, setNotice] = useState("");
  const providers = doc.value("providers") as ProviderPreference[];
  const enabled = enabledCount(providers);
  const step = Number(doc.value(STEP));
  const run = Number(doc.value(RUN));

  const saveProviders = (next: ProviderPreference[]) => {
    const floor = runFloor(enabledCount(next), Number(doc.saved(STEP)));
    const raised = floor > Number(doc.saved(RUN));
    if (raised)
      setNotice(
        `Run limit increased from ${doc.saved(RUN)} to ${floor} minutes because another provider is on.`,
      );
    doc.set({ providers: next, ...(raised && { [RUN]: floor }) });
  };

  const change = (next: number) => {
    const floor = runFloor(enabled, next);
    const saved = Number(doc.saved(RUN));
    setNotice(floor > saved ? raisedNotice(saved, floor, enabled, next) : "");
    doc.edit({ [STEP]: next, ...(floor > run && { [RUN]: floor }) });
  };

  return (
    <>
      <AiProviders initial={providers} locked={doc.locked} onSave={saveProviders} />
      <Errors errors={doc.fieldErrors} prefix="providers" />
      <TimeLimits
        step={step}
        run={run}
        enabled={enabled}
        notice={notice}
        onStep={change}
        onRun={(next) => doc.edit({ [RUN]: next })}
        onCommit={() => doc.commit(STEP, RUN)}
        errors={doc.fieldErrors}
      />
    </>
  );
}

function Errors({ errors, prefix }: { errors: Record<string, string>; prefix: string }) {
  return (
    <>
      {Object.entries(errors)
        .filter(([key]) => key.startsWith(prefix) || (prefix === "ai.providers" && key === "ai"))
        .map(([key, message]) => (
          <p role="alert" key={key}>
            {key}: {message}
          </p>
        ))}
    </>
  );
}

function TimeLimits({
  step,
  run,
  enabled,
  notice,
  onStep,
  onRun,
  onCommit,
  errors,
}: {
  step: number;
  run: number;
  enabled: number;
  notice: string;
  onStep: (step: number) => void;
  onRun: (run: number) => void;
  onCommit: () => void;
  errors: Record<string, string>;
}) {
  const floor = runFloor(enabled, step);
  return (
    <Panel
      id="settings-limits"
      title="AI time limits"
      lede="Applies to every AI run, including briefs, market queries and batch drafts. Changes start with the next run."
    >
      <div className="grid grid-cols-2 gap-6 [@media(max-width:767px)]:grid-cols-[1fr]">
        <div>
          <label className={LIMIT_VALUE} htmlFor="settings-step-limit">
            Per step <strong className={SLIDER_STRONG}>{step} min</strong>
          </label>
          <p className="hint mt-2 mb-3">
            One provider attempt and its repair share this time. A fallback provider gets a fresh
            allowance.
          </p>
          <Range
            id="settings-step-limit"
            min={STEP_MIN}
            max={STEP_MAX}
            step={1}
            value={step}
            aria-valuetext={`${step} minutes per step`}
            onChange={onStep}
            onCommit={onCommit}
          />
          <div className={LIMIT_TICKS} aria-hidden="true">
            <span>{STEP_MIN} min</span>
            <span>{STEP_MAX} min</span>
          </div>
        </div>
        <div>
          <label className={LIMIT_VALUE} htmlFor="settings-run-limit">
            Whole run <strong className={SLIDER_STRONG}>{run} min</strong>
          </label>
          <p className="hint mt-2 mb-3">
            The upper bound for all attempts and research together. Running jobs keep their current
            limit.
          </p>
          <Range
            id="settings-run-limit"
            min={floor}
            max={RUN_MAX}
            step={1}
            value={run}
            aria-valuetext={`${run} minutes for the whole run; minimum ${floor}`}
            onChange={onRun}
            onCommit={onCommit}
          />
          <div className={LIMIT_TICKS} aria-hidden="true">
            <span>{floor} min</span>
            <span>{RUN_MAX} min</span>
          </div>
        </div>
      </div>
      <p className="text-md">
        Minimum whole run: <strong>{floor} minutes</strong> with {enabled} enabled{" "}
        {enabled === 1 ? "provider" : "providers"} × {step} minutes per step
        {enabled * step < RUN_MIN ? ` (${RUN_MIN}-minute minimum)` : ""}.
      </p>
      <div role="status">
        {notice && (
          <Alert tone="warn" role="none" className="mb-4">
            <span>{notice} Both values save together.</span>
          </Alert>
        )}
      </div>
      <p className="hint mt-2 mb-3">
        Turning a provider off or lowering the step limit leaves your whole-run limit where you set
        it.
      </p>
      <Errors errors={errors} prefix="step_limit_minutes" />
      <Errors errors={errors} prefix="run_limit_minutes" />
    </Panel>
  );
}

function raisedNotice(saved: number, floor: number, enabled: number, step: number): string {
  const providers = enabled === 1 ? "provider" : "providers";
  return `Run limit increased from ${saved} to ${floor} minutes to allow ${enabled} ${providers} × ${step} minutes.`;
}
