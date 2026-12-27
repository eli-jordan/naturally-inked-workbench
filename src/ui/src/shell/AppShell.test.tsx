import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { serveOrders } from "../test/orders";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createMemoryRouter,
  createRoutesFromElements,
  Route,
  RouterProvider,
} from "react-router-dom";
import { fakeBackup } from "../test/backup";
import type { BackupStatus } from "../api/backup";
import { fakeListings } from "../test/listings";
import { refusal } from "../test/api";
import { backupsOn, backupWarning } from "../test/backup";
import { deferred, must } from "../test/helpers";
import { listenForPushOpens } from "../push/useOpenFromPush";
import { type FakePush, installPush } from "../test/push";
import { onPhone } from "../test/touch";
import { AppShell } from "./AppShell";
import { FAST_POLL_MS, SLOW_POLL_MS } from "./backupStatus";

function renderAt(path: string) {
  const routes = createRoutesFromElements(
    <Route element={<AppShell />}>
      <Route path="/" element={<p>dashboard content</p>} />
      <Route path="/listings" element={<p>listings content</p>} />
      <Route path="/listings/:name" element={<p>editor content</p>} />
      <Route path="/templates" element={<p>templates content</p>} />
      <Route path="/listing-templates" element={<p>listing templates content</p>} />
      <Route path="/listing-templates/new" element={<p>new listing template</p>} />
      <Route path="/batches/*" element={<p>batches content</p>} />
      <Route path="/admin" element={<p>admin content</p>} />
      <Route path="/orders/*" element={<p>orders content</p>} />
      <Route path="/pinterest/*" element={<p>pinterest content</p>} />
    </Route>,
  );
  return render(<RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />);
}

const HEALTHY = backupsOn();
const FAILING = backupsOn({ warnings: [backupWarning("failed")] });

beforeEach(() => {
  fakeListings().getWorkspace.mockResolvedValue({
    shop_name: null,
    storage_id: "workspace-1",
  });
  fakeBackup().getBackupStatus.mockResolvedValue(HEALTHY);
  serveOrders();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const links = () => screen.getAllByRole("link");
const activeItems = () =>
  links()
    .filter((link) => link.classList.contains("nav-item--active"))
    .map((link) => link.textContent);

describe("AppShell", () => {
  it("names the shop this workspace is for", async () => {
    /* One workspace is one shop, and the difference between the test shop and
       the real one is worth seeing before an edit, not after an apply. */
    const workspace = { shop_name: "TakeAHikeTees", storage_id: "workspace-1" };
    fakeListings().getWorkspace.mockResolvedValue(workspace);
    renderAt("/");
    expect(await screen.findByText("TakeAHikeTees")).toBeInTheDocument();
  });

  it.each([
    ["has no name yet", () => undefined],
    ["can't be read", () => fakeListings().getWorkspace.mockResolvedValue(refusal(422, "offline"))],
  ])("says nothing, and shows no error, when the shop's name %s", async (_, given) => {
    given();
    renderAt("/");
    expect(await screen.findByText("dashboard content")).toBeInTheDocument();
    await waitFor(() => expect(fakeListings().getWorkspace).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(/offline|shop/i)).not.toBeInTheDocument();
  });

  it("puts Pinterest after Orders, then Batches, the two template pages and Graphic components", () => {
    renderAt("/");
    expect(links().map((link) => link.textContent)).toEqual([
      "Dashboard",
      "Listings",
      "Orders",
      "Pinterest",
      "Batches",
      "Listing Templates",
      "Mockup Templates",
      "Graphic components",
      "Admin",
    ]);
    expect(screen.getByRole("link", { name: "Admin" })).toHaveAttribute("href", "/admin");
  });

  it("counts the orders that need the seller on Orders", async () => {
    serveOrders({ needs_you: 5 });
    renderAt("/");
    const orders = screen.getByRole("link", { name: /^Orders/ });
    await waitFor(() => expect(orders).toHaveTextContent("Orders5"));
    expect(screen.getByLabelText("5 orders need you")).toBeInTheDocument();
  });

  it.each([
    ["/", "Dashboard", "dashboard content"],
    ["/listings", "Listings", "listings content"],
    ["/listings/take-a-hike", "Listings", "editor content"],
    ["/orders/4271093384", "Orders", "orders content"],
    ["/listing-templates/new", "Listing Templates", "new listing template"],
    ["/batches", "Batches", "batches content"],
    ["/batches/new", "Batches", "batches content"],
    ["/batches/staging/x", "Batches", "batches content"],
    ["/batches/x", "Batches", "batches content"],
    ["/templates", "Mockup Templates", "templates content"],
    ["/admin", "Admin", "admin content"],
  ])("shows %s with only %s active (spec, Routes and navigation)", (path, item, content) => {
    renderAt(path);
    expect(activeItems()).toEqual([item]);
    expect(screen.getByText(content)).toBeInTheDocument();
  });
});

describe("AppShell backup warning", () => {
  const status = () => fakeBackup().getBackupStatus;
  const reads = () => status().mock.calls.length;
  const passes = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

  it("shows the warning above the page, with Open Backup, and a dot on Admin", async () => {
    status().mockResolvedValue(FAILING);
    renderAt("/listings");
    const banner = await screen.findByRole("alert");
    expect(banner).toHaveTextContent("Backups need attention.");
    expect(banner).toHaveTextContent("The last backup failed: disk full");
    const open = screen.getByRole("link", { name: "Open Backup" });
    expect(open).toHaveAttribute("href", "/admin?section=backup");
    expect(screen.getByRole("img", { name: "Backups need attention" })).toBeInTheDocument();
    expect(screen.getByText("listings content")).toBeInTheDocument();
  });

  it("keeps the dot but not the banner on Admin, which has its own warnings", async () => {
    status().mockResolvedValue(FAILING);
    renderAt("/admin");
    expect(await screen.findByRole("img", { name: "Backups need attention" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("clears the banner when the problem does", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    status().mockResolvedValue(FAILING);
    renderAt("/");
    await screen.findByRole("alert");
    status().mockResolvedValue(HEALTHY);
    await passes(SLOW_POLL_MS);
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("starts no poll while a read is still out, so no answer lands over a newer one", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const slow = deferred<BackupStatus>();
    status().mockReturnValueOnce(slow.promise);
    renderAt("/");
    await passes(SLOW_POLL_MS * 2);
    expect(reads()).toBe(1);
    await act(async () => slow.resolve(FAILING));
    expect(await screen.findByRole("alert")).toHaveTextContent("disk full");
  });

  const started_at = "2026-11-23T10:00:00Z";
  it.each<[string, Partial<BackupStatus>]>([
    ["backup", { running: { operation: "backup", started_at, step: "backing_up" } }],
    [
      "restore",
      {
        restore: {
          snapshot_id: "b".repeat(64),
          snapshot_time: "2026-11-23T08:00:00Z",
          target: "D:/restored",
          started_at,
          outcome: "running",
          fraction: 0.1,
        },
      },
    ],
  ])("polls faster while a %s runs, and stops while the tab is hidden", async (_, running) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    status().mockResolvedValue({ ...HEALTHY, ...running });
    renderAt("/");
    // The fast interval is armed only when its effect re-runs on the applied status, and that
    // re-run reads the status at once: a second read proves it, where the first does not.
    await waitFor(() => expect(reads()).toBeGreaterThanOrEqual(1));
    await passes(FAST_POLL_MS);
    expect(reads()).toBeGreaterThanOrEqual(2);
    const before = reads();
    await passes(FAST_POLL_MS * 2);
    expect(reads()).toBeGreaterThanOrEqual(before + 2);

    visibility.mockReturnValue("hidden");
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    const hidden = reads();
    await passes(SLOW_POLL_MS * 2);
    expect(reads()).toBe(hidden);
  });
});

describe("a page that takes the whole window", () => {
  // The sidebar goes by a rule in index.css, which jsdom doesn't load.
  it("takes the sidebar's and the gutters' room, and the search's keys", () => {
    const { container } = renderAt("/batches/spring/review/row-1");
    expect(screen.getByText("batches content")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Search/ })).toBeNull();
    expect(container.querySelector(".shell")).toHaveClass("shell--whole");
  });

  it("is only the review, not the batch it is of", () => {
    const { container } = renderAt("/batches/spring");
    expect(screen.getByRole("button", { name: /Search/ })).toBeInTheDocument();
    expect(container.querySelector(".shell")).not.toHaveClass("shell--whole");
  });
});

describe("push in the shell", () => {
  let push: FakePush | null = null;
  let stopListening: () => void = () => undefined;
  afterEach(() => {
    stopListening();
    push?.uninstall();
    push = null;
  });

  it("goes where a tapped notification opens, posted by the service worker", async () => {
    push = installPush({ permission: "granted", subscribed: true });
    stopListening = listenForPushOpens();
    renderAt("/");
    await screen.findByText("dashboard content");
    act(() => push?.message({ open: "/orders/4270000101" }));
    expect(await screen.findByText("orders content")).toBeInTheDocument();
  });

  it("goes there when the tap's message lands before the shell has mounted", async () => {
    // A tap that launches or wakes the app: the worker posts as soon as the page loads, before
    // React has rendered the shell.
    push = installPush({ permission: "granted", subscribed: true });
    stopListening = listenForPushOpens();
    push.message({ open: "/orders/4270000101" });
    renderAt("/");
    expect(await screen.findByText("orders content")).toBeInTheDocument();
  });

  it("keeps the badge equal to the needs-you count", async () => {
    push = installPush({ permission: "granted", subscribed: true });
    serveOrders({ needs_you: 4 });
    renderAt("/");
    await waitFor(() => expect(push?.setAppBadge).toHaveBeenCalledWith(4));
  });
});

describe("the phone's tab bar", () => {
  beforeEach(() => onPhone());
  afterEach(() => vi.unstubAllGlobals());

  it("keeps the rarer pages under More, with the backup warning", async () => {
    fakeBackup().getBackupStatus.mockResolvedValue(FAILING);
    renderAt("/");
    const more = await screen.findByRole("button", { name: /More/ });
    expect(await within(more).findByLabelText("Backups need attention")).toBeVisible();
    fireEvent.click(more);
    const menu = within(screen.getByRole("menu"));
    for (const [name, href] of [
      [/Pinterest/, "/pinterest"],
      [/Mockups/, "/templates"],
      [/Listing templates/, "/listing-templates"],
      [/Graphic components/, "/graphic-components"],
    ] as const)
      expect(menu.getByRole("menuitem", { name })).toHaveAttribute("href", href);
    fireEvent.click(menu.getByRole("menuitem", { name: /Admin/ }));
    expect(await screen.findByText("admin content")).toBeInTheDocument();
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it.each([
    ["stays on", "a section's own page", "/listings", false],
    ["stays on", "Pinterest's tabs", "/pinterest/year", false],
    ["goes on", "a page below a section, which has only Back", "/listings/night-hike", true],
    ["goes on", "a pin's page", "/pinterest/pin/p1", true],
  ])("%s %s", (_does, _on, path, detail) => {
    const { container } = renderAt(path);
    expect(must(container.querySelector(".shell")).matches(".shell--detail")).toBe(detail);
  });
});
