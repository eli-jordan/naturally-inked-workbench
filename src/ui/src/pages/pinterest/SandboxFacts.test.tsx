import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { must } from "../../test/helpers";
import { pinWeek, reviewPin, serveWeek } from "../../test/pinterest";
import { renderAt } from "../../test/router";
import { PinterestPage } from "./PinterestPage";

/** A pin's copy in Pinterest's sandbox and its AI label, in Pin details (Pinterest API
 * interactions, *Sandbox tests: where they show*). */

async function details(over: Partial<ReturnType<typeof reviewPin>>) {
  serveWeek(pinWeek([reviewPin({ id: "p1", ...over })]));
  renderAt("/pinterest", { "/pinterest": <PinterestPage /> });
  fireEvent.click(await screen.findByRole("button", { name: /^Monday Dec 28: / }));
  const panel = within(screen.getByRole("complementary"));
  fireEvent.click(panel.getByRole("tab", { name: "Details" }));
  return panel;
}

const valueOf = (term: HTMLElement) => must(term.nextElementSibling);

afterEach(() => vi.unstubAllGlobals());

describe("Sandbox test", () => {
  // On the reader's clock.
  const at = new Date(2026, 11, 30, 20, 14).toISOString();

  it.each([
    [{ status: "made", at, error: null }, "Made Dec 30, 8:14 pm"],
    [{ status: "made", at, error: null, late_minutes: 14 }, "Made Dec 30, 8:14 pm, 14 min late"],
    [{ status: "made", at, error: null, late_minutes: 194 }, "Made Dec 30, 8:14 pm, 3 h late"],
    [{ status: "made", at, error: null, late_minutes: 4320 }, "Made Dec 30, 8:14 pm, 3 days late"],
    [
      { status: "failed", at, error: "board name too long" },
      "Failed Dec 30, 8:14 pm: board name too long",
    ],
    [
      { status: "uncertain", at, error: "Several pins could be the copy" },
      "Uncertain Dec 30, 8:14 pm: Several pins could be the copy",
    ],
    [
      { status: "waiting", at, error: "The sandbox needed a sign-in" },
      "Not made yet: The sandbox needed a sign-in",
    ],
    [
      { status: "skipped", at, error: "Videos can't go in the sandbox" },
      "Skipped: videos can't go in the sandbox",
    ],
  ] as const)("says how the latest copy went: %o", async (sandbox, text) => {
    const panel = await details({ sandbox });

    expect(valueOf(panel.getByText("Sandbox test"))).toHaveTextContent(text);
    // Only the account that made it can open it.
    expect(
      within(must(panel.getByText("Sandbox test").parentElement)).queryByRole("link"),
    ).toBeNull();
  });

  it("isn't there without one", async () => {
    const panel = await details({ sandbox: null });

    expect(panel.getByText("Posts")).toBeInTheDocument();
    expect(panel.queryByText("Sandbox test")).not.toBeInTheDocument();
  });
});

describe("AI label", () => {
  it.each([
    [["AI_MODIFIED"], "AI-modified"],
    [["AI_MODIFIED", "SYNTHETIC_PERFORMER"], "AI-modified, synthetic performer"],
  ] as const)("names what Pinterest is told: %o", async (labels, text) => {
    const panel = await details({ ai_labels: [...labels] });

    expect(valueOf(panel.getByText("AI label"))).toHaveTextContent(new RegExp(`^${text}$`));
  });
});
