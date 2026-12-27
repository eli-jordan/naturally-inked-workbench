import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useLocation } from "react-router-dom";
import * as batchesApi from "../api/batches";
import { fakeApi } from "../test/api";
import { stagingRefusal } from "../test/batches";
import { must } from "../test/helpers";
import type { ListingTemplateSummary } from "../types";
import { ListingTemplatesPage } from "./ListingTemplatesPage";
import { renderAt } from "../test/router";
import { onPhone, swipeCardOpen } from "../test/touch";

const TEE = "heavyweight-tee";
const HOODIE = "trail-hoodie";

const template = (
  name: string,
  over: Partial<ListingTemplateSummary> = {},
): ListingTemplateSummary => ({
  name,
  garment: "Comfort Colors 1717",
  colour_count: 5,
  pricing_plan_name: "standard-nok",
  media: [
    { template: "flat-lay-01", colour: "black" },
    "./assets/shots/back.png",
    "common-media/size-guide.png",
    { template: "flat-lay-01", colour: "ivory" },
  ],
  batch_count: 0,
  ...over,
});

/** The page once it lists `templates`, its server deleting whichever is asked. */
async function openPage(templates = [template(TEE), template(HOODIE)]) {
  const server = fakeApi()
    .on("GET", "/api/listing-templates", () => templates)
    .on("DELETE", "/api/listing-templates/{name}", () => new Response(null, { status: 204 }));
  const { router, container } = renderAt("/listing-templates", {
    "/listing-templates": <ListingTemplatesPage />,
    "/listing-templates/:name": <p>template editor</p>,
    "/listing-templates/new": <p>new template</p>,
    "/batches/staging/:id": <p>staging review</p>,
    "/batches/new": <RefusalProbe />,
  });
  await screen.findByText(`${templates.length} template${templates.length === 1 ? "" : "s"}`);
  return { server, container, address: () => router.state.location };
}

const card = (name = TEE) => must(screen.getByText(name).closest("article"));
const press = (name: string, scope: ReturnType<typeof within> = screen) =>
  fireEvent.click(scope.getByRole("button", { name }));
const link = (name: string, scope: ReturnType<typeof within> = screen) =>
  scope.getByRole("link", { name });

afterEach(() => vi.restoreAllMocks());

describe("ListingTemplatesPage", () => {
  it("shows a card per template with what it holds and links to (UI doc §2)", async () => {
    const plain = { colour_count: 1, pricing_plan_name: null, batch_count: 2 };
    const { server } = await openPage([template(TEE), template("trail hoodie", plain)]);
    const first = within(card());
    expect(first.getByText("Comfort Colors 1717 · 5 colours · standard-nok")).toBeInTheDocument();
    expect(first.getByText("4 gallery images · No batches yet")).toBeInTheDocument();
    const start = "/batches/new?template=heavyweight-tee";
    expect(link("Start batch", first)).toHaveAttribute("href", start);
    expect(link("Edit", first)).toHaveAttribute("href", "/listing-templates/heavyweight-tee");
    // Clone opens the same *name it* state Save as does (UI doc §1).
    const clone = "/listing-templates/new?from_template=heavyweight-tee";
    expect(link("Clone heavyweight-tee", first)).toHaveAttribute("href", clone);

    const second = within(card("trail hoodie"));
    const holds = "Comfort Colors 1717 · 1 colour · Prices set per size";
    expect(second.getByText(holds)).toBeInTheDocument();
    const used = "4 gallery images · Used by 2 batches";
    expect(second.getByText(/4 gallery images/)).toHaveTextContent(used);
    const batches = "/batches?template=trail%20hoodie";
    expect(link("Used by 2 batches", second)).toHaveAttribute("href", batches);

    // The Batches page holds New batch and the recent batches.
    expect(screen.queryByRole("link", { name: /New batch/ })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Recent batches" })).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(server.taken.map((request) => request.path)).not.toContain("/api/batches");
  });

  it("fans the first three gallery entries as a stack of prints, counting what is in it", async () => {
    const { container } = await openPage([
      template(TEE),
      template("with-video", { media: ["common-media/size-guide.mp4", "./a.png"] }),
      template("single-shot", { media: ["./a.png"] }),
      template("bare", { media: [] }),
    ]);
    const images = [...container.querySelectorAll(".bc-card__gallery img")];
    expect(images.slice(0, 3).map((img) => img.getAttribute("src"))).toEqual([
      "/api/files/templates/flat-lay-01/black?thumbnail=1",
      "/api/files/listing-templates/heavyweight-tee/assets%2Fshots%2Fback.png?thumbnail=1",
      "/api/files/common-media/shop/size-guide.png?thumbnail=1",
    ]);
    const prints = (name: string) => card(name).querySelectorAll(".bc-deck__print");
    expect(prints(TEE)).toHaveLength(3);
    expect(within(card()).getByText("4 items")).toBeInTheDocument();
    expect(within(card()).queryByLabelText("Video")).toBeNull();
    expect(within(card("with-video")).getByLabelText("Video")).toBeInTheDocument();
    // Drawn from the clip itself: a video has no thumbnail to ask for.
    const clip = card("with-video").querySelector(".bc-deck__print video");
    expect(clip?.getAttribute("src")).toMatch(/size-guide.mp4/);
    // One picture is one print: nothing fanned, nothing to count.
    expect(prints("single-shot")).toHaveLength(1);
    expect(within(card("single-shot")).queryByText(/items?$/)).toBeNull();
    expect(within(card("bare")).getByText("No gallery images")).toBeInTheDocument();
  });

  it("deletes a template only once confirmed, keeping the card when that fails", async () => {
    const { server } = await openPage();
    const deletes = () => server.taken.filter((request) => request.method === "DELETE");
    const ask = (answer: string) => {
      press("Delete heavyweight-tee");
      const dialog = within(screen.getByRole("dialog"));
      expect(dialog.getByText(/Delete heavyweight-tee\?/)).toBeInTheDocument();
      press(answer, dialog);
    };
    ask("Cancel");
    expect(deletes()).toEqual([]);
    let status = 500;
    server.on("DELETE", "/api/listing-templates/{name}", () => new Response(null, { status }));
    ask("Delete");
    expect(await screen.findByText("Could not delete heavyweight-tee")).toBeInTheDocument();
    expect(card()).toBeInTheDocument();
    status = 204;
    ask("Delete");
    await waitFor(() => expect(screen.queryByText(TEE)).not.toBeInTheDocument());
    const path = "/api/listing-templates/heavyweight-tee";
    expect(deletes().map((request) => request.path)).toEqual([path, path]);
    expect(card(HOODIE)).toBeInTheDocument();
    expect(screen.getByText("1 template")).toBeInTheDocument();
  });

  it("explains how a template is made, however many there are", async () => {
    await openPage([]);
    const how = /open a finished listing and choose Create listing template/;
    expect(screen.getByText(how)).toBeInTheDocument();
  });

  it("says so when the templates cannot be loaded", async () => {
    fakeApi().on("GET", "/api/listing-templates", () => new Response(null, { status: 500 }));
    renderAt("/listing-templates", { "/listing-templates": <ListingTemplatesPage /> });
    expect(await screen.findByText("Could not load listing templates")).toBeInTheDocument();
  });
});

describe("a listing-template card as a drop target (UI doc §2)", () => {
  const pngs = (count: number) =>
    Array.from(
      { length: count },
      (_, i) => new File(["png"], `design-${i}.png`, { type: "image/png" }),
    );
  const carrying = (files: File[]) => ({
    dataTransfer: {
      files,
      items: files.map((f) => ({ kind: "file", type: f.type })),
      types: ["Files"],
    },
  });
  const overlay = (name = TEE) => within(card(name)).queryByText(/Drop to stage/)?.textContent;

  it("says what a drop will do while files are over the card or anything inside it", async () => {
    await openPage();
    const drag = carrying(pngs(14));
    const inside = screen.getByText(TEE);
    fireEvent.dragEnter(card(), drag);
    expect(overlay()).toBe("Drop to stage 14 PNGs");
    expect(within(card()).getByText(/with heavyweight-tee/)).toBeInTheDocument();
    expect(overlay(HOODIE)).toBeUndefined();
    fireEvent.dragEnter(inside, drag);
    fireEvent.dragLeave(card(), drag);
    expect(overlay()).toBe("Drop to stage 14 PNGs");
    fireEvent.dragLeave(inside, drag);
    expect(overlay()).toBeUndefined();
  });

  it("names a ZIP being dragged as a ZIP (batch plan PR 7)", async () => {
    await openPage();
    const zip = new File(["PK"], "kittl-export.zip", { type: "application/zip" });
    fireEvent.dragEnter(card(), carrying([zip]));
    expect(overlay()).toBe("Drop to stage a ZIP");
  });

  it("posts a drop straight to staging with that template, skipping New batch", async () => {
    const stage = vi
      .spyOn(batchesApi, "stageDesigns")
      .mockResolvedValue({ id: "s1" } as batchesApi.StagingDetail);
    await openPage();
    const files = pngs(2);
    fireEvent.drop(card(HOODIE), carrying(files));
    expect(await screen.findByText("staging review")).toBeInTheDocument();
    expect(stage).toHaveBeenCalledWith(HOODIE, files);
  });

  it("lands a refused drop on New batch with the template chosen and the refusal shown", async () => {
    const refusal = "26 designs is more than one batch takes.";
    const { server } = await openPage();
    server.on("POST", "/api/staging", () =>
      stagingRefusal(refusal, "Split them into two batches of at most 25."),
    );
    fireEvent.drop(card(), carrying(pngs(26)));
    expect(await screen.findByText("template=heavyweight-tee")).toBeInTheDocument();
    expect(screen.getByText(`refused: ${refusal}`)).toBeInTheDocument();
  });
});

describe("ListingTemplatesPage on a phone (phone editor plan PR 8, spec R12)", () => {
  beforeEach(() => onPhone());
  afterEach(() => vi.unstubAllGlobals());

  const openPhone = () => openPage([template(TEE, { batch_count: 26 }), template(HOODIE)]);
  const item = (name: string) =>
    must(
      within(screen.getByRole("list", { name: "Listing templates" }))
        .getAllByRole("listitem")
        .find((found) => within(found).queryByText(name) !== null),
    );
  /** The sheet behind the tee's ⋯. */
  function more() {
    press("More actions", within(item(TEE)));
    return screen.getByRole("dialog", { name: TEE });
  }

  it("shows one card per template with what it holds and Start batch, open on a tap", async () => {
    const { address } = await openPhone();
    const first = within(item(TEE));
    expect(first.getByText("Comfort Colors 1717 · 5 colours · standard-nok")).toBeInTheDocument();
    const batches = "/batches?template=heavyweight-tee";
    expect(link("Used by 26 batches", first)).toHaveAttribute("href", batches);
    const start = "/batches/new?template=heavyweight-tee";
    expect(link("Start batch", first)).toHaveAttribute("href", start);
    expect(item(HOODIE)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Edit" })).toBeNull();
    expect(screen.getByText(/open a finished listing, tap ⋯ and choose/)).toBeInTheDocument();
    fireEvent.click(link("Open heavyweight-tee", first));
    await waitFor(() => expect(address().pathname).toBe("/listing-templates/heavyweight-tee"));
  });

  it("clones from the card's ⋯", async () => {
    const { address } = await openPhone();
    press("Clone", within(more()));
    await waitFor(() => expect(address().pathname).toBe("/listing-templates/new"));
    expect(address().search).toBe("?from_template=heavyweight-tee");
  });

  it("opens the card's ⋯ menu just under that ⋯, as every ⋯ menu looks", async () => {
    vi.stubGlobal("innerWidth", 390);
    vi.stubGlobal("innerHeight", 844);
    await openPhone();
    const dots = within(item(TEE)).getByRole("button", { name: "More actions" });
    vi.spyOn(dots, "getBoundingClientRect").mockReturnValue(new DOMRect(326, 400, 44, 44));
    const menu = more().querySelector(".head-more-sheet");
    expect(menu).toHaveStyle({ marginTop: "450px", marginRight: "20px" });
  });

  it("deletes from ⋯ once confirmed, and the card goes", async () => {
    await openPhone();
    press("Delete", within(more()));
    press("Delete", within(screen.getByRole("dialog", { name: /Delete heavyweight-tee\?/ })));
    await waitFor(() => expect(screen.queryByText(TEE)).toBeNull());
    expect(item(HOODIE)).toBeInTheDocument();
  });

  it("swipes a card to Clone and Delete", async () => {
    await openPhone();
    swipeCardOpen(item(HOODIE));
    const actions = within(item(HOODIE));
    expect(actions.getByRole("button", { name: "Clone" })).toBeInTheDocument();
    press("Delete", actions);
    expect(screen.getByRole("dialog", { name: /Delete trail-hoodie\?/ })).toBeInTheDocument();
  });
});

function RefusalProbe() {
  const location = useLocation();
  const refused = (location.state as { refused?: { message: string } } | null)?.refused;
  return (
    <>
      <p>{location.search.slice(1)}</p>
      <p>refused: {refused?.message}</p>
    </>
  );
}
