import { MagnifyingGlassIcon } from "@phosphor-icons/react/dist/csr/MagnifyingGlass";
import type { ComponentProps } from "react";

/** The one search box: a field that fills its row, with a magnifying glass inside its left edge. */
export function SearchBox(props: Omit<ComponentProps<"input">, "className">) {
  return (
    <div className="search-box">
      <MagnifyingGlassIcon weight="bold" aria-hidden="true" />
      <input {...props} className="input" />
    </div>
  );
}
