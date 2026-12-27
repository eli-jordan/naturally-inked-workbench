import { type RefCallback, useCallback, useMemo, useState } from "react";
import type { ReviewListing } from "../../api/batches";

/** What the sizes depend on: how many images of each kind a listing has, and how long its words are. */
export type Sized = Pick<ReviewListing, "title" | "lead"> & {
  images: readonly Pick<ReviewListing["images"][number], "kind">[];
};

export interface Size {
  width: number;
  height: number;
}

/** Every size of the laptop layout, in pixels. */
export interface Wall {
  head: number;
  foot: number;
  edge: number;
  picture: number;
  between: number;
  wall: number;
  photo: number;
  photosAcross: number;
  colour: number;
  coloursAcross: number;
  /** Font sizes. */
  title: number;
  lead: number;
}

/** Between tiles, both ways. */
export const GAP = 8;
/** Under a colour, for its name. */
export const NAME = 24;
const EDGE = 24;
const BETWEEN = 28;
/** The heading over the colours, and a pixel for what the browser rounds up. */
const HEADING = 45;
const PICTURE_LEAST = 400;
const PICTURE_MOST = 1000;
/** Smaller than this it would be no first image: the words under it scroll instead. */
const PICTURE_FLOOR = 300;
/** The wall's column has room for what stands in the foot, and with images for a question there. */
const FOOT_LEAST = 480;
const WALL_LEAST = 560;
/** Two under each photo. A colour is the first image on another shirt, so it is only glanced at. */
const COLOURS_PER_PHOTO = 2;
/** Around the words, down to the edge of the window. */
const ROUND = 58;
/** A print can't be told apart on a tile much smaller than this. */
const TILE_LEAST = 72;
/** Words longer than this are set a step smaller, so they don't take their room from every
 * listing's first image. */
const LONG = { title: 115, lead: 215 };
/** Beside the text, which it can't use. */
const ASIDE = { title: 44, lead: 34 };

/** A font size, the width of its average letter and the height of its line. */
type Type = readonly [size: number, letter: number, line: number];

interface Look {
  /** For windows up to this high. */
  upTo: number;
  head: number;
  foot: number;
  title: Type;
  lead: Type;
}

const TALLEST: Look = {
  upTo: Infinity,
  head: 68,
  foot: 78,
  title: [25, 11, 31],
  lead: [18, 7.75, 27],
};
const LOOKS: Look[] = [
  { upTo: 780, head: 62, foot: 68, title: [19, 8.4, 23.6], lead: [15, 6.4, 22.5] },
  { upTo: 840, head: 68, foot: 78, title: [20, 8.85, 25], lead: [15.5, 6.7, 23.5] },
  { upTo: 979, head: 68, foot: 78, title: [22, 9.7, 27.3], lead: [16.5, 7.1, 24.8] },
];

/** What a listing's font sizes are of the batch's. */
export const stepOf = ({ title, lead }: Pick<Sized, "title" | "lead">) =>
  title.length > LONG.title || lead.length > LONG.lead
    ? { title: 0.86, lead: 0.93 }
    : { title: 1, lead: 1 };

/** How high the words stand in a column. */
function wordsHeight(words: Sized, look: Look, column: number): number {
  const heightOf = (part: "title" | "lead") => {
    const [, letter, line] = look[part];
    const step = stepOf(words)[part];
    const room = (column - ASIDE[part]) * 0.94;
    return Math.ceil((words[part].length * letter * step) / room) * line * step;
  };
  return heightOf("title") + heightOf("lead");
}

/** A listing's only image is the first one, at the left: the wall has nothing to show. */
const count = ({ images }: Sized, ...kinds: string[]) =>
  images.length > 1 ? images.filter(({ kind }) => kinds.includes(kind)).length : 0;

const range = (from: number, to: number) =>
  Array.from({ length: to - from + 1 }, (_, i) => from + i);

const gaps = (rows: number) => GAP * Math.max(0, rows - 1);

/** The widths a wall may have, up to the widest that fits. */
const widths = (most: number) =>
  most <= WALL_LEAST
    ? [most]
    : range(WALL_LEAST / 4, Math.floor(most / 4)).map((quarter) => quarter * 4);

/** One set of sizes for the whole batch, from its fullest listing and its longest words, so
 * nothing moves from one listing to the next and everything shows without scrolling. Photos and
 * colours each fill the wall's width, with the colours small, the first image takes the width and
 * the height they leave, and what is over goes to the margins. */
export function wallSizes(listings: readonly Sized[], { width, height }: Size): Wall {
  const look = LOOKS.find((each) => height <= each.upTo) ?? TALLEST;
  const room = { width: width - 2 * EDGE - BETWEEN, height: height - look.head - look.foot };
  const photos = Math.max(0, ...listings.map((each) => count(each, "photo", "video")));
  const colours = Math.max(0, ...listings.map((each) => count(each, "colour")));

  /** The widths of a first image with the words under it still in the window. */
  const inWindow = range(PICTURE_FLOOR / 2, PICTURE_MOST / 2)
    .map((half) => half * 2)
    .filter((wide) => {
      const words = Math.max(0, ...listings.map((each) => wordsHeight(each, look, wide)));
      return wide + words + ROUND <= height - look.head;
    });
  const pictureIn = (space: number) =>
    Math.min(
      2 * Math.floor(space / 2),
      Math.max(PICTURE_FLOOR, ...inWindow.filter((wide) => wide <= space)),
    );

  const waysOf = (photosAcross: number) => {
    const coloursAcross = photos > 0 ? photosAcross * COLOURS_PER_PHOTO : photosAcross;
    const sizeIn = (wall: number, across: number) => (wall - gaps(across)) / across;
    const photoRows = Math.ceil(photos / photosAcross);
    const colourRows = Math.ceil(colours / coloursAcross);
    const fixed = HEADING + NAME * colourRows + gaps(photoRows) + gaps(colourRows);
    const inTiles =
      (photoRows * gaps(photosAcross)) / photosAcross +
      (colourRows * gaps(coloursAcross)) / coloursAcross;
    const high =
      (room.height - fixed + inTiles) / (photoRows / photosAcross + colourRows / coloursAcross);
    /** The widest wall whose rows still fit the height. */
    const most = Math.max(0, Math.floor(Math.min(high, room.width - PICTURE_LEAST)));
    return widths(photos + colours === 0 ? FOOT_LEAST : most).map((wall) => {
      const photo = sizeIn(wall, photosAcross);
      const colour = sizeIn(wall, coloursAcross);
      const picture = pictureIn(room.width - wall);
      const over = room.width - wall - picture;
      const holes =
        photos > 0 ? photoRows - photos / photosAcross : colourRows - colours / coloursAcross;
      const small = colours > 0 ? Math.max(0, 1 - colour / TILE_LEAST) : 0;
      // A tenth more counts the same on a small image as on a large one, so neither the first image
      // nor the photos take the whole width. Empty margins, empty places at a row's end and colours
      // too small to tell apart cost.
      const score =
        0.42 * Math.log(picture) +
        0.58 * Math.log(photos > 0 ? photo : colour) -
        0.4 * (over / room.width) -
        0.05 * holes -
        small;
      const tiles = { photosAcross, coloursAcross, wall, photo, colour, picture };
      return { tiles, over, score };
    });
  };
  const best = range(3, 8)
    .flatMap(waysOf)
    .reduce((a, b) => (b.score > a.score ? b : a));
  const wider = Math.min(16, Math.floor(best.over / 4));
  return {
    ...best.tiles,
    head: look.head,
    foot: look.foot,
    edge: EDGE + Math.floor((best.over - wider) / 2),
    between: BETWEEN + wider,
    title: look.title[0],
    lead: look.lead[0],
  };
}

/** Between approved listings on the last screen. */
export const READY_GAP = 16;
/** Under each, for its name. */
const READY_NAME = 46;

/** How many approved listings stand in a row: as few as have all of them show, and at least three. */
export function readyAcross(count: number, { width, height }: Size): number {
  const highIn = (across: number) =>
    Math.ceil(count / across) * ((width - (across - 1) * READY_GAP) / across + READY_NAME);
  return range(3, 8).find((across) => highIn(across) <= height) ?? 9;
}

/** The lowest the review lays itself out for. In a lower window the page scrolls. */
const HEIGHT_LEAST = 640;

const windowSize = (): Size => ({
  width: window.innerWidth,
  height: Math.max(HEIGHT_LEAST, window.innerHeight),
});

/** The batch's sizes in the element `ref` is given to, and again when that changes size. While
 * `still`, they are those for the listings as they were, so nothing moves under words being
 * written. */
export function useWall<T extends Sized>(
  now: readonly T[],
  still: boolean,
): {
  ref: RefCallback<HTMLElement>;
  sizes: Wall;
  /** The element's own. */
  room: Size;
  /** The listings the sizes are for. */
  listings: readonly T[];
} {
  const [held, setHeld] = useState(now);
  if (!still && held !== now) setHeld(now);
  const listings = still ? held : now;
  // The review fills the window unless a warning stands over it, so the first guess is right.
  const [room, setRoom] = useState(windowSize);
  const ref = useCallback((element: HTMLElement | null) => {
    if (element === null) return;
    const measure = () => {
      const { clientWidth: width, clientHeight: height } = element;
      // jsdom lays nothing out.
      if (width === 0 || height === 0) return;
      setRoom((was) => (was.width === width && was.height === height ? was : { width, height }));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(measure);
    watch.observe(element);
    return () => watch.disconnect();
  }, []);
  const sizes = useMemo(() => wallSizes(listings, room), [listings, room]);
  return { ref, sizes, room, listings };
}
