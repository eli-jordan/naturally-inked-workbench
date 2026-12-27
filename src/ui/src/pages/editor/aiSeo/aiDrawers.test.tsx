import { render, screen } from "@testing-library/react";
import type { ComponentProps } from "react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { SeoRationaleEntry } from "../../../types";
import { AiChoiceDrawer } from "./AiChoiceDrawer";
import { AiTagsDrawer } from "./AiTagsDrawer";

const entry = (reason: string, used_in: SeoRationaleEntry["used_in"]): SeoRationaleEntry => ({
  phrase: "a phrase",
  intent: "core_product",
  reason,
  used_in,
});
const shared = {
  staleReason: null,
  rationale: [entry("in the title", ["title"]), entry("in the tags", ["tags"])],
  warnings: [],
  observedText: "",
};
const press = (name: RegExp) => userEvent.click(screen.getByRole("button", { name }));

describe("AiTagsDrawer", () => {
  const tags = Array.from({ length: 20 }, (_, i) => `tag-${i}`);
  function open(over: Partial<ComponentProps<typeof AiTagsDrawer>> = {}) {
    const on = { onToggle: vi.fn(), onAcceptBest: vi.fn(), onClose: vi.fn() };
    render(<AiTagsDrawer tags={tags} selected={[]} {...shared} {...on} {...over} />);
    return on;
  }

  it("splits the best 13 from the rest, and says which are picked and why", () => {
    open({ selected: ["tag-0", "tag-1"] });
    expect(screen.getByRole("region", { name: "tag AI suggestions" })).toBeInTheDocument();
    expect(screen.getByText("Best 13")).toBeInTheDocument();
    expect(screen.getByText("More options")).toBeInTheDocument();
    expect(screen.getByText("2 of 13 tags selected")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /tag-0$/, pressed: true })).toBeEnabled();
    expect(screen.getByRole("button", { name: /tag-2$/, pressed: false })).toBeEnabled();
    expect(screen.getByText(/in the tags/)).toBeInTheDocument();
    expect(screen.queryByText(/in the title/)).not.toBeInTheDocument();
  });

  it("offers only the picked tags once 13 are", () => {
    open({ selected: tags.slice(0, 13) });
    expect(screen.getByRole("button", { name: /tag-0$/ })).toBeEnabled();
    const more = screen.getByRole("button", { name: /tag-13$/ });
    expect(more).toBeDisabled();
    expect(more).toHaveAttribute("aria-disabled", "true");
  });

  it("stays usable when out of date, with the reason as its heading", async () => {
    const on = open({ staleReason: "colours changed since" });
    expect(screen.getByText("Out of date: colours changed since. Still usable")).toBeVisible();
    expect(screen.getByRole("region", { name: "tag AI suggestions" })).toHaveClass(
      "seo-suggestion--stale",
    );
    await press(/tag-0$/);
    await press(/accept best 13/i);
    await press(/close/i);
    expect(on.onToggle).toHaveBeenCalledWith("tag-0");
    expect(on.onAcceptBest).toHaveBeenCalled();
    expect(on.onClose).toHaveBeenCalled();
  });
});

describe("AiChoiceDrawer", () => {
  function open(over: Partial<ComponentProps<typeof AiChoiceDrawer>> = {}) {
    const on = { onChoose: vi.fn(), onReject: vi.fn() };
    render(<AiChoiceDrawer field="title" options={["One", "Two"]} {...shared} {...on} {...over} />);
    return on;
  }

  it("offers a field's options, usable though out of date, or none of them", async () => {
    const on = open({ staleReason: "brief edited since" });
    expect(screen.getByText("Out of date: brief edited since. Still usable")).toBeVisible();
    expect(screen.getByRole("region", { name: "title AI suggestions" })).toHaveClass(
      "seo-suggestion--stale",
    );
    await press(/Two/);
    expect(on.onChoose).toHaveBeenCalledWith("Two");
    await press(/reject all/i);
    expect(on.onReject).toHaveBeenCalled();
  });

  it("says why, from this field's reasons, the warnings and the text read off the design", () => {
    open({
      warnings: [{ kind: "trademark", message: "avoid brand name X" }],
      observedText: "TAKE A HIKE",
    });
    expect(screen.getByText(/in the title/)).toBeInTheDocument();
    expect(screen.queryByText(/in the tags/)).not.toBeInTheDocument();
    expect(screen.getByText(/avoid brand name X/)).toBeInTheDocument();
    expect(screen.getByText("TAKE A HIKE")).toBeInTheDocument();
  });

  it("has no reasons to open when there are none", () => {
    open({ rationale: [] });
    expect(screen.queryByText(/why these suggestions/i)).not.toBeInTheDocument();
  });
});
