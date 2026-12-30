// Fixture pins and stats for the Pinterest API mockup: a week of seven pins, and 30 days of
// outbound clicks by type with the last three days still counting.
import cafe from "../../assets/batch-review/after-rain--cafe-ivory.webp";
import folded from "../../assets/batch-review/after-rain--folded-sage.webp";
import sitting from "../../assets/batch-review/after-rain--sitting-ivory.webp";
import studio from "../../assets/batch-review/after-rain--studio-yam.webp";
import umbrella from "../../assets/batch-review/after-rain--umbrella-navy.webp";
import lake from "../../assets/batch-review/lake-days--cafe-bay.webp";
import tattoos from "../../assets/batch-review/after-rain--tattoos-bay.webp";

export type Status = "pending" | "approved" | "scheduled" | "posted";
export type Type = "app" | "scene" | "video";

export interface FixturePin {
  day: string;
  date: string;
  title: string;
  why: string;
  type: Type;
  status: Status;
  image: string;
  board: string;
  newBoard?: boolean;
}

export const PINS: FixturePin[] = [
  { day: "Mon", date: "Dec 28", title: "After the Rain Botanical Shirt, Moody Floral Tee", why: "Seasonal · New Years Eve", type: "app", status: "approved", image: cafe, board: "Botanical Shirts" },
  { day: "Tue", date: "Dec 29", title: "Lake Days Retro Camping T-Shirt for Summer Trips", why: "Best seller", type: "scene", status: "approved", image: lake, board: "Camping Shirts" },
  { day: "Wed", date: "Dec 30", title: "Rainy Day Umbrella Graphic Tee, Cozy Weather Shirt", why: "New", type: "app", status: "pending", image: umbrella, board: "Cozy Shirts" },
  { day: "Thu", date: "Dec 31", title: "Wildflower Line Art Shirt, Minimal Botanical Tee", why: "Seasonal · New Years Eve", type: "video", status: "approved", image: folded, board: "Botanical Shirts" },
  { day: "Fri", date: "Jan 1", title: "Tattoo Flash Flowers Tee, Vintage Ink Style Shirt", why: "Best seller", type: "scene", status: "pending", image: tattoos, board: "Tattoo Style Shirts", newBoard: true },
  { day: "Sat", date: "Jan 2", title: "Studio Sketch Floral Shirt, Artist Gift Tee", why: "New", type: "app", status: "pending", image: studio, board: "Artist Gifts" },
  { day: "Sun", date: "Jan 3", title: "Sitting Pretty Botanical T-Shirt, Plant Lover Gift", why: "Seasonal · New Years Eve", type: "app", status: "pending", image: sitting, board: "Plant Lover Gifts" },
];

export const SELECTED = PINS[0]!;

/** Outbound clicks per day, app-made / AI scene / video, Dec 1 – Dec 30. */
export const DAYS: { label: string; app: number; scene: number; video: number; pending?: boolean }[] =
  [
    [2, 1, 0], [1, 0, 0], [3, 1, 1], [2, 2, 0], [4, 1, 0], [1, 1, 1], [2, 0, 0], [3, 2, 1],
    [5, 1, 0], [2, 1, 1], [4, 3, 0], [3, 1, 0], [2, 2, 1], [6, 2, 1], [3, 1, 0], [4, 2, 1],
    [5, 3, 2], [3, 1, 0], [2, 2, 1], [4, 1, 1], [6, 3, 1], [5, 2, 0], [3, 2, 1], [7, 3, 2],
    [4, 2, 1], [5, 1, 1], [6, 3, 1], [3, 1, 0], [2, 1, 0], [1, 0, 0],
  ].map(([app, scene, video], i) => ({
    label: `Dec ${i + 1}`,
    app: app!,
    scene: scene!,
    video: video!,
    pending: i >= 27,
  }));

export const TOP = [PINS[1]!, PINS[0]!, PINS[3]!, PINS[4]!];
export const TOP_CLICKS = [38, 27, 19, 12];
