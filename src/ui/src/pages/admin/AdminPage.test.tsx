import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from "vitest";
import * as shopApi from "../../api/shop";
import type { SaveOutcome, ShopChanges, ShopLookups, ShopSettings } from "../../api/shop";
import type { BackupStatus } from "../../api/backup";
import { renderAdminPage } from "../../test/admin";
import { backupsOff, backupsOn, backupWarning, fakeBackup } from "../../test/backup";
import { type Deferred, deferred, must } from "../../test/helpers";
import { pushServer } from "../../test/push";
import { serveSettings } from "../../test/settings";
import { onPhone } from "../../test/touch";

const US = "Printify US standard";
const EU = "Printify EU standard";
const UK = "Printify UK standard";
const EXCHANGES = { accepts_returns: false, accepts_exchanges: true, within_days: 30 };
const RETURNS = { accepts_returns: true, accepts_exchanges: true, within_days: 14 };
const NEITHER = { accepts_returns: false, accepts_exchanges: false, within_days: null };
const POD = { who_made: "someone_else", when_made: "made_to_order", is_supply: false } as const;

const SHOP: ShopSettings = {
  revision: "r1",
  currency: "USD",
  supported_currencies: [
    { code: "USD", name: "US dollar" },
    { code: "EUR", name: "Euro" },
    { code: "NOK", name: "Norwegian krone" },
  ],
  listing_defaults: {
    ...POD,
    production_partner: "Printify",
    shipping_profile: US,
    return_policy: EXCHANGES,
    renewal: "manual",
  },
  preferred_print_provider: "Monster Digital",
};

const connection = {
  state: "connected",
  shop_name: "NaturallyInkedStudio",
  commands: [] as string[],
  problem: null as string | null,
  signed_in_user_id: null as number | null,
  sales_channel: null as string | null,
  shop_currency: null as string | null,
  sign_in_ends_at: null as string | null,
  sign_in_ending_in_days: null as number | null,
};
const ETSY = {
  ...connection,
  shop_id: 48210377,
  signed_in_user_id: 81120455,
  shop_currency: "USD",
};
const PRINTIFY = { ...connection, shop_id: 19884321, sales_channel: "etsy" };

function connected(etsy: object = {}, printify: object = {}) {
  const rows = { etsy: { ...ETSY, ...etsy }, printify: { ...PRINTIFY, ...printify } };
  vi.spyOn(shopApi, "getShopConnections").mockResolvedValue(rows as shopApi.ShopConnections);
}

function lookups(etsy: Partial<ShopLookups["etsy"]> = {}, printify = {}): ShopLookups {
  return {
    etsy: {
      available: true,
      problem: null,
      production_partners: ["Printify"],
      shipping_profiles: [US, EU],
      return_policies: [
        { terms: EXCHANGES, label: "exchanges within 30 days" },
        { terms: RETURNS, label: "returns and exchanges within 14 days" },
        { terms: NEITHER, label: "no returns or exchanges" },
      ],
      ...etsy,
    },
    printify: {
      available: true,
      problem: null,
      print_providers: ["Monster Digital", "SwiftPOD"],
      ...printify,
    },
  };
}

/** How a save is answered: a lost connection, a refused field, or once the test says. */
type Answer = "offline" | "stale" | { refused: string } | Deferred<null>;

/** shop.yaml behind the API: a save is applied unless `answers` says how the next one goes. */
function serveShop(defaults: Partial<ShopSettings["listing_defaults"]> = {}, ...answers: Answer[]) {
  const listing_defaults = { ...SHOP.listing_defaults, ...defaults };
  const server = { file: { ...SHOP, listing_defaults }, sent: [] as [string, ShopChanges][] };
  vi.spyOn(shopApi, "getShop").mockImplementation(async () => server.file);
  vi.spyOn(shopApi, "saveShop").mockImplementation(async (revision, changes) => {
    server.sent.push([revision, changes]);
    const answer = answers.shift();
    if (answer === "offline") throw new Error("offline");
    if (answer === "stale") return { kind: "stale", message: "changed" } as SaveOutcome;
    if (answer && "refused" in answer) {
      const fieldErrors = { [answer.refused]: "no such value" };
      return { kind: "refused", message: "bad", fieldErrors } as SaveOutcome;
    }
    await answer?.promise;
    const { currency = server.file.currency, ...rest } = changes;
    server.file = {
      ...server.file,
      currency: currency ?? "USD",
      revision: `r${Number(server.file.revision.slice(1)) + 1}`,
      listing_defaults: { ...server.file.listing_defaults, ...rest } as typeof listing_defaults,
    };
    return { kind: "saved", shop: server.file } as SaveOutcome;
  });
  return server;
}

let getLookups: MockInstance<typeof shopApi.getShopLookups>;

beforeEach(() => {
  serveSettings();
  serveShop();
  connected();
  getLookups = vi.spyOn(shopApi, "getShopLookups").mockResolvedValue(lookups());
});

afterEach(() => vi.restoreAllMocks());

function Where() {
  return <output aria-label="Address">{useLocation().search}</output>;
}

function renderAdmin(search = "", backup: BackupStatus = backupsOff()) {
  fakeBackup().getBackupStatus.mockResolvedValue(backup);
  renderAdminPage(search, <Where />);
}

const press = (name: string | RegExp) => userEvent.click(screen.getByRole("button", { name }));
const go = (name: string | RegExp) => fireEvent.click(screen.getByRole("link", { name }));
const open = (name: string | RegExp) =>
  expect(screen.getByRole("link", { name })).toHaveAttribute("aria-current", "page");
const address = () => screen.getByRole("status", { name: "Address" }).textContent;

describe("the sections", () => {
  it("open from the address and by a press, which the address records", async () => {
    pushServer().getPush.mockResolvedValue({ public_key: "BKey", devices: [] });
    renderAdmin("?section=rendering");
    await screen.findByRole("region", { name: "Template positions" });
    open("Template rendering");

    go("Notifications");
    expect(await screen.findByRole("region", { name: "Notifications" })).toBeVisible();
    expect(address()).toBe("?section=notifications");

    go(/Shop shop.yaml/);
    open("Connected shops");
    expect(screen.queryByRole("region", { name: "Notifications" })).not.toBeInTheDocument();
    expect(address()).toBe("");
  });

  it("keep the edits made in one while another is open", async () => {
    renderAdmin("?section=rendering");
    const tilt = await screen.findByRole("slider", { name: "Tilt" });
    fireEvent.change(tilt, { target: { value: "20" } });
    go(/Shop shop.yaml/);
    expect(screen.queryAllByRole("slider")).toEqual([]);
    go(/Settings/);
    open("AI");
    go("Template rendering");
    expect(screen.getByRole("slider", { name: "Tilt" })).toHaveValue("20");
  });

  it("nest Backup's pages once it is set up, and warn beside it", async () => {
    renderAdmin("?section=backup", backupsOn({ warnings: [backupWarning("stale")] }));
    await screen.findByRole("link", { name: "Status and history" });
    open("Status and history");
    go("Setup");
    open("Setup");
    expect(address()).toBe("?section=backup&page=setup");
    go(/Backup/);
    open("Status and history");
    go(/Shop shop.yaml/);
    expect(screen.getByRole("img", { name: "Needs attention" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Backup/ })).not.toHaveTextContent("off");
  });

  it("say Backup is off before it is set up", async () => {
    renderAdmin("?section=backup");
    expect(await screen.findByRole("link", { name: /Backup/ })).toHaveTextContent("off");
    open(/Backup/);
    expect(screen.queryByRole("link", { name: "Setup" })).not.toBeInTheDocument();
  });
});

describe("Connected shops", () => {
  it.each([
    [
      "both shops",
      {},
      {},
      ["#48210377", "Signed in as Etsy user #81120455", "Read-only"],
      ["#19884321", "Connected to Etsy", "Read-only"],
    ],
    [
      "the command each missing one needs",
      {
        state: "not_connected",
        commands: ["naturally-inked-workbench auth etsy", "naturally-inked-workbench setup"],
      },
      { state: "not_connected", commands: ["naturally-inked-workbench auth printify"] },
      ["Not connected", "naturally-inked-workbench auth etsy", "naturally-inked-workbench setup"],
      ["Not connected", "naturally-inked-workbench auth printify"],
    ],
    [
      "one whose lookup failed, still by name",
      { state: "lookup_failed", problem: "Could not reach Etsy: 503" },
      {},
      ["NaturallyInkedStudio", "Could not reach Etsy: 503"],
      ["Connected to Etsy"],
    ],
  ])("shows %s", async (_, etsy, printify, etsyText, printifyText) => {
    connected(etsy, printify);
    renderAdmin();
    const row = await screen.findByTestId("connection-etsy");
    for (const text of etsyText) expect(row).toHaveTextContent(text);
    for (const text of printifyText)
      expect(screen.getByTestId("connection-printify")).toHaveTextContent(text);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it.each([
    [11, "in 11 days"],
    [1, "in 1 day"],
    [0, "today"],
  ])("warns %i days before the Etsy sign-in ends, on a phone's chip too", async (days, words) => {
    onPhone();
    // Noon, so the date shown is the same in every time zone.
    const ends = new Date(2026, 11, 20, 12).toISOString();
    connected({ sign_in_ends_at: ends, sign_in_ending_in_days: days });
    renderAdmin();
    expect(await screen.findByRole("alert")).toHaveTextContent(`ends on December 20, ${words}.`);
    go("AI");
    const chip = screen.getByRole("link", { name: /Connected shops/ });
    expect(within(chip).getByRole("img", { name: "Needs attention" })).toBeInTheDocument();
    vi.unstubAllGlobals();
  });

  it("puts no mark on a phone's chip while the sign-in lasts", async () => {
    onPhone();
    renderAdmin();
    await screen.findByTestId("connection-etsy");
    expect(screen.queryByRole("img", { name: "Needs attention" })).not.toBeInTheDocument();
    vi.unstubAllGlobals();
  });
});

describe("Currency", () => {
  async function acknowledged() {
    renderAdmin();
    await userEvent.click(await screen.findByRole("button", { name: "Change currency…" }));
    const dialog = screen.getByRole("dialog", { name: /converts nothing/ });
    expect(within(dialog).getByRole("button", { name: "Change to EUR" })).toBeDisabled();
    await userEvent.click(within(dialog).getByLabelText(/prices won't be converted/));
    return dialog;
  }

  it("changes to the one picked, once acknowledged", async () => {
    const server = serveShop();
    const dialog = await acknowledged();
    await userEvent.selectOptions(within(dialog).getByLabelText("New currency"), "NOK");
    expect(dialog).toHaveTextContent("Your Etsy shop sells in USD");
    expect(dialog).toHaveTextContent("keep the currency written beside them");
    await press("Change to NOK");
    expect(await screen.findByText(/Currency: NOK/)).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(server.sent).toEqual([["r1", { currency: "NOK" }]]);
  });

  it.each(["Keep USD", "Close"])("%s after a failure forgets it", async (cancel) => {
    const server = serveShop({}, "offline");
    const dialog = await acknowledged();
    await press("Change to EUR");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("offline");
    await press(cancel);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry save" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change currency…" })).toHaveFocus();
    expect(server.sent).toHaveLength(1);
  });
});

async function openDefaults() {
  renderAdmin("?section=defaults");
  await waitFor(() => expect(screen.getByLabelText("Shipping profile")).toBeInTheDocument());
}
const field = (label: string) => screen.getByLabelText<HTMLSelectElement>(label);
const pick = (label: string, value: string) =>
  fireEvent.change(field(label), { target: { value } });
const leave = (label: string) => act(async () => void fireEvent.blur(field(label)));
async function choose(label: string, value: string) {
  pick(label, value);
  await leave(label);
}
/** Every save the steps set off has gone out and been answered. */
const idle = () => act(() => new Promise((done) => setTimeout(done)));
const retry = () => press("Retry save");
/** Coming back to the window, where the lists now hold `etsy`. */
async function comeBack(etsy: Partial<ShopLookups["etsy"]> = {}) {
  getLookups.mockResolvedValueOnce(lookups(etsy));
  await act(async () => window.dispatchEvent(new Event("focus")));
}
const useUk = async () => {
  await comeBack({ shipping_profiles: [US, EU, UK] });
  await press("Use it");
};

describe("How your items are made", () => {
  it("is Print on demand while the three saved values are its own", async () => {
    const server = serveShop();
    await openDefaults();
    expect(screen.getByRole("radio", { name: /Print on demand/ })).toBeChecked();
    expect(screen.getByLabelText("What Print on demand sets")).toHaveTextContent(
      /Another company or person.*Made to order.*A finished product/,
    );
    await userEvent.click(screen.getByRole("radio", { name: "Custom" }));
    expect(field("Who made it")).toHaveValue("someone_else");
    expect(server.sent).toEqual([]);
  });

  it("writes all three when it is chosen over others", async () => {
    const server = serveShop({ who_made: "i_did", is_supply: true });
    await openDefaults();
    expect(screen.getByRole("radio", { name: "Custom" })).toBeChecked();
    expect(field("Who made it")).toHaveValue("i_did");
    await userEvent.click(screen.getByRole("radio", { name: /Print on demand/ }));
    expect(server.sent).toEqual([["r1", POD]]);
  });
});

describe("a listing default", () => {
  const held = () => deferred<null>();
  const settle = (answer: Answer) => act(async () => (answer as Deferred<null>).resolve(null));
  const REFUSED = { refused: "renewal" };
  const AUTO = { renewal: "auto" };

  /* That a field edits, commits and retries through `useDocument`, whose own tests hold the
     rules for choices, answers and retries that cross. */
  it.each<
    [string, Answer[], (...answers: Answer[]) => Promise<unknown>, [string, unknown][], string?]
  >([
    [
      "is saved once, on leaving it",
      [],
      async () => {
        await leave("Renewal");
        await choose("Renewal", "auto");
        await leave("Renewal");
      },
      [["r1", AUTO]],
    ],
    [
      "chosen back to the saved value after a refusal is forgotten",
      [REFUSED],
      async () => {
        await choose("Renewal", "auto");
        expect(screen.getByText("no such value")).toBeInTheDocument();
        expect(field("Renewal")).toHaveValue("auto");
        await choose("Renewal", "manual");
        expect(screen.queryByText("no such value")).not.toBeInTheDocument();
      },
      [["r1", AUTO]],
      "manual",
    ],
    [
      "left again while its save is out stays to retry when that fails",
      [held()],
      async (first) => {
        await choose("Renewal", "auto");
        await leave("Renewal");
        await act(async () => (first as Deferred<null>).reject(new Error("offline")));
        expect(field("Renewal")).toHaveValue("auto");
        await retry();
      },
      [
        ["r1", AUTO],
        ["r1", AUTO],
      ],
    ],
    [
      "chosen while an older save is out follows it",
      [held()],
      async (first) => {
        await choose("Renewal", "auto");
        pick("Renewal", "manual");
        await settle(must(first));
        expect(field("Renewal")).toHaveValue("manual");
        await leave("Renewal");
      },
      [
        ["r1", AUTO],
        ["r2", { renewal: "manual" }],
      ],
      "manual",
    ],
  ])("%s", async (_, answers, steps, sent, shown = "auto") => {
    const server = serveShop({}, ...answers);
    await openDefaults();
    await steps(...answers);
    await idle();
    expect(server.sent).toEqual(sent);
    expect(server.file.listing_defaults.renewal).toBe(shown);
    expect(field("Renewal")).toHaveValue(shown);
    expect(screen.queryByRole("button", { name: "Retry save" })).not.toBeInTheDocument();
  });

  it("failed under Custom is forgotten by choosing Print on demand again", async () => {
    const server = serveShop({}, "offline");
    await openDefaults();
    await userEvent.click(screen.getByRole("radio", { name: "Custom" }));
    await choose("Who made it", "i_did");
    await userEvent.click(screen.getByRole("radio", { name: /Print on demand/ }));
    expect(screen.queryByRole("button", { name: "Retry save" })).not.toBeInTheDocument();
    expect(server.sent).toHaveLength(1);
  });

  it("waits for a reload after shop.yaml changed on disk", async () => {
    const server = serveShop({}, "stale");
    await openDefaults();
    await choose("Renewal", "auto");
    expect(field("Renewal")).toBeDisabled();
    const listing_defaults = { ...SHOP.listing_defaults, renewal: "auto" as const };
    server.file = { ...SHOP, revision: "r9", listing_defaults };
    await press("Reload shop.yaml");
    await waitFor(() => expect(field("Renewal")).toBeEnabled());
    expect(field("Renewal")).toHaveValue("auto");
  });
});

describe("the lists Etsy and Printify return", () => {
  it("offer what was made on Etsy meanwhile, over a choice that failed", async () => {
    const server = serveShop({}, "offline");
    await openDefaults();
    await choose("Shipping profile", EU);
    await comeBack({ shipping_profiles: [EU, UK] });
    expect(screen.getByText(/Printify US standard is not in the list/)).toBeInTheDocument();
    expect(field("Shipping profile")).toHaveValue(EU);
    expect(server.sent).toHaveLength(1);
    await press("Use it");
    expect(field("Shipping profile")).toHaveValue(UK);
    expect(server.file.listing_defaults.shipping_profile).toBe(UK);
    expect(screen.queryByText(/New from Etsy/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry save" })).not.toBeInTheDocument();
  });

  it("leave a choice made while Use it is saved, and save it next", async () => {
    const first = deferred<null>();
    const server = serveShop({}, first);
    await openDefaults();
    await useUk();
    await choose("Shipping profile", EU);
    await act(async () => first.resolve(null));
    expect(field("Shipping profile")).toHaveValue(EU);
    expect(server.sent[1]).toEqual(["r2", { shipping_profile: EU }]);
  });

  it("keep a saved choice they no longer hold, saying so", async () => {
    serveShop({ shipping_profile: "Retired" });
    await openDefaults();
    expect(await screen.findByText(/Retired is not in the list Etsy returned/)).toBeInTheDocument();
    expect(field("Shipping profile")).toHaveValue("Retired");
  });

  it.each([
    [RETURNS, "returns and exchanges within 14 days"],
    [NEITHER, "no returns or exchanges"],
  ])("keep a chosen return policy they drop, in its own words: %j", async (terms, words) => {
    const server = serveShop({}, "offline");
    await openDefaults();
    await userEvent.selectOptions(field("Return policy"), words);
    await leave("Return policy");
    await comeBack({ return_policies: [] });
    expect(field("Return policy")).toHaveDisplayValue(words);
    await leave("Return policy");
    expect(server.sent[1]).toEqual(["r1", { return_policy: terms }]);
  });

  it("leave a refused choice on show when they can't be read any more", async () => {
    serveShop({}, { refused: "shipping_profile" });
    await openDefaults();
    await choose("Shipping profile", EU);
    await comeBack({ available: false });
    expect(field("Shipping profile")).toBeDisabled();
    expect(field("Shipping profile")).toHaveValue(EU);
  });

  it("that can't be read lock their fields alone, say why, and are read again", async () => {
    const reason = "PRINTIFY_API_TOKEN is not set";
    getLookups.mockResolvedValueOnce(
      lookups({ available: false }, { available: false, problem: reason }),
    );
    await openDefaults();
    expect(await screen.findByText(/Could not reach Etsy or Printify/)).toBeInTheDocument();
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Your defaults have not changed.");
    expect(within(alert).getByText(reason).closest("details")).not.toHaveAttribute("open");
    expect(field("Shipping profile")).toBeDisabled();
    expect(field("Renewal")).toBeEnabled();
    await press("Retry lookups");
    await waitFor(() => expect(field("Shipping profile")).toBeEnabled());
    expect(
      [...field("Preferred print provider").options].map((option) => option.textContent),
    ).toEqual(["Monster Digital", "SwiftPOD"]);
  });

  it("link to where Etsy makes each, in a new tab", async () => {
    await openDefaults();
    const links = screen.getAllByRole("link", { name: /Create on Etsy/ });
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "https://www.etsy.com/your/shops/me/production-partners",
      "https://www.etsy.com/your/shops/me/tools/shipping-profiles",
      "https://www.etsy.com/your/shops/me/shop-policies",
    ]);
    for (const link of links) expect(link).toHaveAttribute("target", "_blank");
  });
});

it("opens one info card at a time, closed by Escape", async () => {
  await openDefaults();
  await press("About Renewal");
  await press("About Shipping profile");
  expect(screen.queryByText(/expire after four months/)).not.toBeInTheDocument();
  expect(screen.getByText(/Shipping prices and processing time/)).toBeInTheDocument();
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByText(/Shipping prices and processing time/)).not.toBeInTheDocument();
});
