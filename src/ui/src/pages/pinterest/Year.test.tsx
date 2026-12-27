import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { refusal } from "../../test/api";
import { must } from "../../test/helpers";
import { occasion, row, SECTIONS, serveYear, yearRows } from "../../test/pinterestYear";
import { renderAt } from "../../test/router";
import { onPhone } from "../../test/touch";
import { PinterestPage } from "./PinterestPage";

const OCCASION = "/api/pinterest/occasions/{occasion_id}";
type Rows = ReturnType<typeof yearRows>;
type Scope = ReturnType<typeof within>;

/** This Year over `rows`, its server saving every write. */
function renderYear(rows: Rows = yearRows()) {
  const now = { revision: "r1", occasions: rows, sections: SECTIONS };
  const server = serveYear(rows)
    .on("GET", "/api/pinterest/occasions", () => now)
    .on("PUT", OCCASION, () => now)
    .on("DELETE", OCCASION, ({ params }) => {
      now.occasions = rows.filter((r) => r.occasion.id !== params.occasion_id);
      return now;
    });
  renderAt("/pinterest/year", { "/pinterest/year": <PinterestPage /> });
  const put = async () => {
    await waitFor(() => expect(server.taken.some((t) => t.method === "PUT")).toBe(true));
    return must(server.taken.find((t) => t.method === "PUT"));
  };
  return { server, put };
}

const press = async (name: string | RegExp, scope: Scope = screen) =>
  fireEvent.click(await scope.findByRole("button", { name }));
const dialog = async (name: string | RegExp) => within(await screen.findByRole("dialog", { name }));
const set = (form: Scope, role: string, name: string, value: string) =>
  fireEvent.change(form.getByRole(role, { name }), { target: { value } });
const names = async (list: string) =>
  within(await screen.findByRole("list", { name: list }))
    .getAllByRole("listitem")
    .map((li) => li.querySelector("b")?.textContent);

const YEAR = "This year's occasions";
const rowOf = async (name: string) => {
  const button = await within(await screen.findByRole("list", { name: YEAR })).findByRole(
    "button",
    { name: new RegExp(`^${name}`) },
  );
  return must(button.closest("li"));
};
async function openForm(name: string) {
  await press(new RegExp(`^${name}`));
  return dialog(`Edit ${name}`);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2026, 11, 21, 10));
});
afterEach(() => vi.useRealTimers());

describe("This Year", () => {
  it("lists the occasions soonest first across the year end, the active ones marked", async () => {
    renderYear();
    const order = ["Christmas", "New Year's Eve", "Valentine's Day", "Mother's Day"];
    expect(await names(YEAR)).toEqual(order);
    expect(screen.getByRole("tab", { name: "This Year" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("Active now: Christmas, New Year's Eve.")).toBeInTheDocument();
    const christmas = await rowOf("Christmas");
    expect(christmas).toHaveClass("is-active");
    expect(within(christmas).getByText("Active")).toBeInTheDocument();
    expect(await rowOf("Valentine's Day")).not.toHaveClass("is-active");
  });

  it.each([
    ["Mother's Day", "2nd Sunday in May · May 9, 2027 · 45 days' lead", "1 listing match"],
    ["Christmas", "Dec 25 · 60 days' lead", "35 listings match"],
  ])("shows %s's date, lead and match count", async (name, when, matches) => {
    renderYear();
    const shown = within(await rowOf(name));
    expect(shown.getByText(when)).toBeInTheDocument();
    expect(shown.getByRole("button", { name: matches })).toBeInTheDocument();
  });

  it("adds an occasion with a fixed date under an id from its name", async () => {
    const { put } = renderYear();
    await press("Add occasion");
    const form = await dialog("Add occasion");
    set(form, "textbox", "Name", "Pi Day");
    set(form, "combobox", "Month", "3");
    set(form, "spinbutton", "Day", "14");
    set(form, "combobox", "Start pinning", "14");
    await press("Christmas", form);
    set(form, "textbox", "Add a keyword", "pie");
    fireEvent.keyDown(form.getByRole("textbox", { name: "Add a keyword" }), { key: "Enter" });
    await press("Add", form);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const { path, headers, body } = await put();
    expect(path).toBe("/api/pinterest/occasions/pi-day");
    expect(headers.get("if-match")).toBe("r1");
    expect(body).toEqual({
      name: "Pi Day",
      rule: { kind: "fixed", month: 3, day: 14 },
      lead_days: 14,
      sections: ["Christmas"],
      keywords: ["pie"],
      always: [],
      never: [],
    });
  });

  it.each<[string, string, [field: string, value: string][], object]>([
    [
      "a yearly rule",
      "nth_weekday",
      [
        ["Which", "-1"],
        ["Weekday", "mon"],
        ["Month", "5"],
      ],
      { n: -1, weekday: "mon", month: 5, offset_days: 0 },
    ],
    ["Easter", "easter", [], {}],
    ["a whole month", "month", [["Month", "2"]], { month: 2 }],
  ])("saves %s as the occasion's date", async (_label, kind, fields, rule) => {
    const { put } = renderYear();
    const form = await openForm("Mother's Day");
    set(form, "combobox", "Date type", kind);
    for (const [field, value] of fields) set(form, "combobox", field, value);
    await press("Save", form);
    const { path, body } = await put();
    expect(path).toBe("/api/pinterest/occasions/mothers-day");
    expect((body as { rule: unknown }).rule).toEqual({ kind, ...rule });
  });

  it("fills the sections and keywords Suggest answers with", async () => {
    const { server } = renderYear();
    server.on("POST", "/api/pinterest/occasions/suggest", () => ({
      sections: ["Artistic"],
      keywords: ["santa", "xmas"],
    }));
    const form = await openForm("Christmas");
    await press("Suggest sections and keywords", form);
    const keywords = within(form.getByRole("group", { name: "Keywords" }));
    expect(await keywords.findByText("santa")).toBeInTheDocument();
    expect(keywords.getByText("xmas")).toBeInTheDocument();
    const sections = within(form.getByRole("group", { name: "Shop sections" }));
    const pressed = (name: string) =>
      sections.getByRole("button", { name }).getAttribute("aria-pressed");
    expect([pressed("Artistic"), pressed("Christmas")]).toEqual(["true", "false"]);
    const [asked] = server.sent("POST", "/api/pinterest/occasions/suggest");
    expect(asked?.body).toEqual({ name: "Christmas" });
  });

  it("deletes an occasion from its form", async () => {
    const { server } = renderYear();
    await press("Delete", await openForm("Christmas"));
    await waitFor(async () => expect(await names(YEAR)).not.toContain("Christmas"));
    const [removed] = server.sent("DELETE", "/api/pinterest/occasions/christmas");
    expect(removed?.headers.get("if-match")).toBe("r1");
  });

  it("keeps the form open with the refusal as an alert", async () => {
    const { server } = renderYear();
    const field_errors = { "rule.day": "February has no day 30" };
    const detail = "pinterest.yaml was not saved";
    server.on("PUT", OCCASION, () => Response.json({ detail, field_errors }, { status: 422 }));
    const form = await openForm("Christmas");
    await press("Save", form);
    const said = "rule.day: February has no day 30";
    expect(await form.findByRole("alert")).toHaveTextContent(said);
  });
});

describe("This Year's matched listings", () => {
  const listings = {
    matches: [
      { name: "santa-tee", title: "Santa Tee", reason: "Keyword santa", thumbnail_url: "/t/santa" },
      { name: "elf-tee", title: "Elf Tee", reason: "Always", thumbnail_url: "/t/elf" },
    ],
    never: [{ name: "grinch-tee", title: "Grinch Tee", thumbnail_url: "/t/grinch" }],
  };
  const christmas = occasion({
    id: "christmas",
    name: "Christmas",
    lead_days: 60,
    always: ["elf-tee"],
    never: ["grinch-tee"],
  });

  /** Christmas's matches, over `renderYear`. */
  async function openMatched() {
    const dates = { start: "2026-10-26", day: "2026-12-25" };
    const view = renderYear([row(christmas, dates, { active: true, matches: 2 })]);
    view.server.on("GET", "/api/pinterest/occasions/{occasion_id}/listings", () => listings);
    await press("2 listings match");
    const matched = await dialog(/^Christmas: /);
    await matched.findByText("Santa Tee");
    const item = (title: string) => within(must(matched.getByText(title).closest("li")));
    return { ...view, matched, item };
  }

  it("lists the matches with thumbnails and the Never-ed last, struck through", async () => {
    const { matched, item } = await openMatched();
    const items = matched.getAllByRole("listitem");
    expect(items.map((li) => li.textContent)).toEqual([
      expect.stringContaining("Santa Tee"),
      expect.stringContaining("Elf Tee"),
      expect.stringContaining("Grinch Tee"),
    ]);
    expect(items[0]?.querySelector("img")).toHaveAttribute("src", "/t/santa");
    const santa = matched.getByText("Santa Tee");
    expect(santa).toHaveAttribute("title", "Santa Tee");
    expect(santa).toHaveClass("line-clamp-2");
    expect(items[2]).toHaveClass("is-never");
    expect(matched.getByText("Grinch Tee").tagName).toBe("S");
    const always = item("Elf Tee").getByRole("button", { name: "Always" });
    expect(always).toHaveAttribute("aria-pressed", "true");
  });

  it.each([
    ["Always", "a match", "Santa Tee", ["elf-tee", "santa-tee"], ["grinch-tee"]],
    ["Never", "a match", "Santa Tee", ["elf-tee"], ["grinch-tee", "santa-tee"]],
    ["Never", "an Always-ed match", "Elf Tee", [], ["grinch-tee", "elf-tee"]],
    ["Never", "a Never-ed listing, again", "Grinch Tee", ["elf-tee"], []],
  ])("saves %s on %s at once", async (button, _on, title, always, never) => {
    const { item, put } = await openMatched();
    await press(button, item(title));
    expect((await put()).body).toMatchObject({ always, never });
  });

  it("shows a refused toggle as an alert", async () => {
    const { server, matched, item } = await openMatched();
    const why = "pinterest.yaml changed since it was read";
    server.on("PUT", OCCASION, () => refusal(412, why));
    await press("Never", item("Santa Tee"));
    expect(await matched.findByRole("alert")).toHaveTextContent("pinterest.yaml changed");
  });
});

describe("This Year on a phone", () => {
  beforeEach(() => onPhone());
  afterEach(() => vi.unstubAllGlobals());

  it("lists the active occasions, then the rest, one line each with no timeline", async () => {
    renderYear();
    expect(await names("Active now: occasions")).toEqual(["Christmas", "New Year's Eve"]);
    expect(await names("Coming up: occasions")).toEqual(["Valentine's Day", "Mother's Day"]);
    const mothers = screen.getByRole("button", { name: /^Mother's Day/ });
    expect(mothers).toHaveTextContent("May 9 · 1 listing");
    expect(screen.queryByRole("list", { name: YEAR })).not.toBeInTheDocument();
  });

  it("opens an occasion's form from its line, with its listings a tap away", async () => {
    const none = { matches: [], never: [] };
    renderYear().server.on("GET", "/api/pinterest/occasions/{occasion_id}/listings", () => none);
    await press("35 listings match", await openForm("Christmas"));
    expect(await screen.findByRole("dialog", { name: /^Christmas: / })).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Edit Christmas" })).not.toBeInTheDocument();
  });
});
