import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { isString, SCROLL_RESTORE_MS, useViewScroll, useViewState, viewScope } from "./editorView";

const TAB = "editor-view:listing:a:tab";
const SCROLL = "editor-view:listing:a:scroll";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("names a saved editor, and gives an unnamed draft nothing to come back to", () => {
  expect(viewScope("listing", "take-a-hike")).toBe("listing:take-a-hike");
  expect(viewScope("listing-template", "take-a-hike")).toBe("listing-template:take-a-hike");
  expect(viewScope("listing", "")).toBeNull();
});

describe("useViewState", () => {
  const mount = (scope: string | null) =>
    renderHook((current) => useViewState(current, "tab", "variants", isString), {
      initialProps: scope,
    });

  it.each([
    ["the value it was left on", '"images"', "images"],
    ["the fallback, over a value it does not accept", "42", "variants"],
    ["the fallback, over a value that is not JSON", "{not json", "variants"],
  ])("opens on %s", (_name, stored, opensOn) => {
    sessionStorage.setItem(TAB, stored);
    expect(mount("listing:a").result.current[0]).toBe(opensOn);
  });

  it("remembers a draft's view only once it has a name", () => {
    const { result, rerender } = mount(null);
    act(() => result.current[1]("images"));
    expect(sessionStorage).toHaveLength(0);

    rerender("listing:a");
    expect(sessionStorage.getItem(TAB)).toBe('"images"');
  });

  it("still works when storage refuses the write", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    const { result } = mount("listing:a");
    act(() => result.current[1]("images"));
    expect(result.current[0]).toBe("images");
  });
});

describe("useViewScroll", () => {
  const scrollTo = vi.fn();
  let pageHeight: number;

  /** The editor opened again where it was left at 600, with the page still too short for that. */
  function reopen() {
    sessionStorage.setItem(SCROLL, "600");
    return renderHook(() => useViewScroll("listing:a"));
  }
  function scrolledTo(top: number) {
    vi.stubGlobal("scrollY", top);
    window.dispatchEvent(new Event("scroll"));
  }
  const loadsWhole = () => (pageHeight = 600 + window.innerHeight);

  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("scrollTo", scrollTo.mockReset());
    vi.spyOn(Element.prototype, "scrollHeight", "get").mockImplementation(() => pageHeight);
    pageHeight = 0;
  });

  it("waits for the page to be tall enough, then returns to where it was", () => {
    reopen();
    scrolledTo(0);
    vi.advanceTimersByTime(SCROLL_RESTORE_MS - 100);
    expect(scrollTo).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(SCROLL)).toBe("600");

    loadsWhole();
    vi.advanceTimersByTime(100);
    expect(scrollTo).toHaveBeenCalledExactlyOnceWith(0, 600);
  });

  function timeIsUp() {
    vi.spyOn(performance, "now").mockReturnValue(SCROLL_RESTORE_MS);
    vi.advanceTimersToNextFrame();
  }

  it.each<[string, () => void]>([
    ["the page has had long enough to grow", timeIsUp],
    ["the seller scrolls it themselves", () => window.dispatchEvent(new Event("wheel"))],
  ])("gives up once %s, and remembers where they go", (_name, happens) => {
    reopen();
    happens();
    loadsWhole();
    vi.advanceTimersByTime(100);
    expect(scrollTo).not.toHaveBeenCalled();

    scrolledTo(420);
    expect(sessionStorage.getItem(SCROLL)).toBe("420");
  });

  it("leaves the page alone with nowhere to return to", () => {
    renderHook(() => useViewScroll("listing:a"));
    loadsWhole();
    vi.advanceTimersByTime(100);
    expect(scrollTo).not.toHaveBeenCalled();
  });

  it("remembers nothing for a draft", () => {
    renderHook(() => useViewScroll(null));
    scrolledTo(420);
    expect(sessionStorage).toHaveLength(0);
  });

  it("stops listening when the editor closes", () => {
    reopen().unmount();
    loadsWhole();
    vi.advanceTimersByTime(100);
    expect(scrollTo).not.toHaveBeenCalled();
    scrolledTo(10);
    expect(sessionStorage.getItem(SCROLL)).toBe("600");
  });
});
