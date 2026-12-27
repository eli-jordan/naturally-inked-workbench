import { onlineManager } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { refusal } from "../../test/api";
import { lookedAt, passes, picturesCome, review, reviewListing } from "../../test/review";
import { closesFreely, openReview, press } from "../../test/reviewPage";

beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }));
afterEach(() => void vi.useRealTimers());

const REVIEWED = "/api/batches/{batch_id}/rows/{row}/reviewed";

const title = (name: string) => screen.queryByRole("heading", { name: `The title of ${name}` });
const main = (name: string) => screen.getByRole("button", { name });
const counts = (approved: string) =>
  waitFor(() => expect(screen.getByRole("banner")).toHaveTextContent(`${approved} approved`));

const three = () => [reviewListing("moth"), reviewListing("rain"), reviewListing("lake")];
const approvedMoth = () => [reviewListing("moth", { reviewed: true }), reviewListing("rain")];
const approvedOn = ({ listings }: Awaited<ReturnType<typeof openReview>>) =>
  listings()
    .filter(({ reviewed }) => reviewed)
    .map(({ name }) => name);

/** The review of three listings whose server keeps every approval waiting, until the test refuses
 * it. */
async function openWaiting() {
  const batch = await openReview(three());
  const waiting: ((answer: Response) => void)[] = [];
  batch.server.on("PUT", REVIEWED, () => new Promise<Response>((answer) => waiting.push(answer)));
  async function refuse(why: string) {
    await waitFor(() => expect(waiting).not.toHaveLength(0));
    await act(async () => waiting.shift()?.(refusal(409, why)));
  }
  return { batch, waiting, refuse };
}

describe("approving", () => {
  it("opens the next listing that waits by a click or Enter, round to one passed over", async () => {
    const done = reviewListing("done", { reviewed: true });
    const batch = await openReview([...three().slice(0, 2), done, reviewListing("lake")], "rain");
    fireEvent.click(main("Approve and next"));
    expect(title("lake")).toBeInTheDocument();
    await lookedAt();
    press("Enter");
    expect(title("moth")).toBeInTheDocument();
    await lookedAt();
    fireEvent.click(main("Approve and finish"));
    expect(screen.getByRole("heading", { name: "All 4 approved" })).toBeInTheDocument();
    await waitFor(() => expect(approvedOn(batch)).toHaveLength(4));
    // Each is sent even when the page goes before the browser had a connection for it.
    const sent = batch.server.taken.filter(({ method }) => method === "PUT");
    expect(sent.map(({ keepalive }) => keepalive)).toEqual([true, true, true]);
  });

  it("shows before the server has answered, and is put back when it refuses", async () => {
    const { batch, refuse } = await openWaiting();
    expect(closesFreely()).toBe(true);
    press("Enter");
    expect(title("rain")).toBeInTheDocument();
    await counts("1 of 3");
    expect(closesFreely()).toBe(false);
    expect(approvedOn(batch)).toEqual([]);

    await refuse("It was deleted.");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Moth wasn't approved. It was deleted.",
    );
    await counts("0 of 3");
    expect(closesFreely()).toBe(true);
    expect(title("rain")).toBeInTheDocument();

    fireEvent.click(main("Go back"));
    expect(title("moth")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Not approved. It was deleted.");
    press("j");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("doesn't wait for the listing before, and counts those refused together", async () => {
    const { waiting, refuse } = await openWaiting();
    press("Enter");
    await lookedAt();
    press("Enter");
    await waitFor(() => expect(waiting).toHaveLength(2));
    await counts("2 of 3");
    await refuse("No.");
    await refuse("No.");
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Moth wasn't approved. No. 1 more failed",
      ),
    );
  });

  it("can be pressed again after a lost connection, which clears the message", async () => {
    const { server } = await openReview(three());
    onlineManager.setOnline(false);
    onTestFinished(() => onlineManager.setOnline(true));
    server.on("PUT", REVIEWED, () => {
      throw new TypeError("offline");
    });
    press("Enter");
    fireEvent.click(await screen.findByRole("button", { name: "Go back" }));
    expect(screen.getByRole("alert")).toHaveTextContent("The server could not be reached.");
    server.on("PUT", REVIEWED, () => ({ rows: [{ id: "row-moth", reviewed: true }] }));
    await lookedAt();
    press("Enter");
    await counts("1 of 3");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("has no way back to a refused listing that has left the batch", async () => {
    const batch = await openReview(three());
    batch.server
      .on("PUT", REVIEWED, () => refusal(404, "It was deleted."))
      .on("GET", "/api/batches/{batch_id}/review", () => review(batch.listings().slice(1)));
    press("Enter");
    await counts("0 of 2");
    expect(screen.getByRole("alert")).toHaveTextContent("Moth wasn't approved.");
    expect(screen.queryByRole("button", { name: "Go back" })).toBeNull();
  });

  it("isn't put back by an older read that arrives after it, which is asked for again", async () => {
    const batch = await openReview(three());
    batch.change("row-lake", (listing) => ({ ...listing, reviewed: true }));
    const old = review(batch.listings());
    const reads: ((answer: unknown) => void)[] = [];
    batch.server.on("GET", "/api/batches/{batch_id}/review", () =>
      reads.length > 0 ? review(batch.listings()) : new Promise((done) => reads.push(done)),
    );
    fireEvent.focus(window);
    await waitFor(() => expect(reads).toHaveLength(1));
    press("Enter");
    await counts("2 of 3");
    reads[0]?.(old);
    await passes(50);
    await counts("2 of 3");
  });
});

describe("a listing nobody has looked at", () => {
  it("isn't approved by a second press right after the first, nor by a held Enter", async () => {
    const batch = await openReview(three());
    press("Enter");
    picturesCome();
    await passes(100);
    press("Enter");
    await passes(250);
    fireEvent.click(main("Approve and next"));
    for (let held = 0; held < 2000; held += 100) {
      await passes(100);
      press("Enter", { repeat: true });
    }
    // The browser would press the button that has the focus.
    const pressed = fireEvent.keyDown(main("Approve and next"), { key: "Enter", repeat: true });
    expect(pressed).toBe(false);
    expect(title("rain")).toBeInTheDocument();
    expect(approvedOn(batch)).toEqual(["moth"]);
  });

  it("isn't approved before its images are there, the first at its full size", async () => {
    const batch = await openReview(three());
    press("Enter");
    expect(main("Approve and next")).toBeInTheDocument();
    const wall = screen.getByRole("region", { name: "Images" });
    wall.querySelectorAll("img").forEach((tile) => fireEvent.load(tile));
    await passes(600);
    expect(main("Loading images")).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(main("Loading images"));
    expect(title("rain")).toBeInTheDocument();
    press("ArrowRight");
    press("Escape");
    await passes(600);
    press("Enter");
    expect(title("rain")).toBeInTheDocument();
    expect(main("Loading images")).toBeInTheDocument();
    picturesCome();
    expect(main("Approve and next")).not.toHaveAttribute("aria-disabled");
    await waitFor(() => expect(approvedOn(batch)).toEqual(["moth"]));
  });

  it.each([
    ["one image is still coming large", ["ArrowRight"]],
    ["they went back to its first image", ["ArrowRight", "Escape"]],
  ])("is no longer one, though %s", async (_though, keys) => {
    const batch = await openReview(three());
    [...keys, "Enter"].forEach((key) => press(key));
    expect(title("rain")).toBeInTheDocument();
    await waitFor(() => expect(approvedOn(batch)).toEqual(["moth"]));
  });
});

describe("a listing with an image that failed", () => {
  it("isn't approved until the image loads, unless every listing has it", async () => {
    await openReview(three());
    // Every listing of the batch has this one, so none waits for it.
    fireEvent.error(within(main("Size guide")).getByRole("presentation"));
    expect(main("Approve and next")).toBeInTheDocument();
    fireEvent.error(within(main("Look at Folded, Crimson")).getByRole("presentation"));
    expect(main("Next")).toBeInTheDocument();
    expect(screen.getByText("An image didn't load")).toBeInTheDocument();
    fireEvent.click(main("Retry Folded, Crimson"));
    picturesCome();
    expect(main("Approve and next")).toBeInTheDocument();
  });

  it("isn't approved while a mockup lacks its layers, which buyers would see", async () => {
    const versions = { "folded-ivory": { scene: "s1", layered: "l1" } };
    await openReview([
      reviewListing("moth", { picture_versions: versions }),
      reviewListing("rain"),
    ]);
    const large = screen.getByRole("group", { name: "The image" });
    fireEvent.error(within(large).getByRole("img"));
    picturesCome();
    expect(main("Next")).toBeInTheDocument();
  });
});

describe("Undo", () => {
  it("returns to the listing, and goes to the server after the approval it takes back", async () => {
    const { batch, waiting, refuse } = await openWaiting();
    press("Enter");
    expect(await screen.findByText("Moth approved")).toBeInTheDocument();
    fireEvent.click(main("Undo"));
    expect(title("moth")).toBeInTheDocument();
    expect(main("Approve and next")).toBeInTheDocument();
    await counts("0 of 3");
    expect(waiting).toHaveLength(1);
    // Refused, the approval has nothing left to say: the press after it wants the same.
    await refuse("No.");
    await waitFor(() => expect(waiting).toHaveLength(1));
    expect(screen.queryByRole("alert")).toBeNull();
    const sent = batch.server.sent("PUT", "/api/batches/spring/rows/row-moth/reviewed");
    expect(sent.map(({ body }) => body)).toEqual([{ reviewed: true }, { reviewed: false }]);
  });

  it("is there for eight seconds", async () => {
    await openReview(three());
    press("Enter");
    picturesCome();
    await passes(7_900);
    expect(screen.getByText("Moth approved")).toBeInTheDocument();
    await passes(200);
    expect(screen.queryByText("Moth approved")).toBeNull();
  });

  it("stays on an approved listing for as long as that is on screen", async () => {
    const batch = await openReview(approvedMoth());
    await passes(10_000);
    fireEvent.click(main("Undo"));
    await waitFor(() => expect(approvedOn(batch)).toEqual([]));
    expect(title("moth")).toBeInTheDocument();
    expect(main("Approve and next")).toBeInTheDocument();
  });
});
