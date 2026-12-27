import type { InputHTMLAttributes } from "react";
import "./range.css";

export const SLIDER = "max-w-[520px] phone:max-w-none";
export const SLIDER_VALUE = "mb-2 block text-md";
export const SLIDER_STRONG = "text-lg";
export const SLIDER_TICKS = "flex justify-between px-[3px] pt-[4px] text-sm text-ink-soft";

/** A range input whose track fills to its value (range.css draws the track and thumb).
 * `onCommit`: the seller let go of it. */
export function Range({
  onChange,
  onCommit,
  ...input
}: {
  min: number;
  max: number;
  value: number;
  onChange: (value: number) => void;
  onCommit?: () => void;
} & Omit<InputHTMLAttributes<HTMLInputElement>, "type" | "style" | "onChange">) {
  const { min, max, value } = input;
  const fill = min === max ? 100 : ((value - min) / (max - min)) * 100;
  return (
    <input
      {...input}
      type="range"
      className="range m-0 h-[24px] w-full cursor-pointer appearance-none [background:transparent] focus-visible:rounded-[4px] focus-visible:[outline:2px_solid_var(--color-accent)] focus-visible:outline-offset-4 phone:h-[36px]"
      onChange={(event) => onChange(Number(event.target.value))}
      onPointerUp={onCommit}
      onKeyUp={onCommit}
      onBlur={onCommit}
      style={{ ["--sp-fill" as string]: `${fill}%` }}
    />
  );
}
