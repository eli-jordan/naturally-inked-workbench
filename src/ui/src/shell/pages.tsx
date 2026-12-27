import { GearIcon } from "@phosphor-icons/react/dist/csr/Gear";
import { PackageIcon } from "@phosphor-icons/react/dist/csr/Package";
import { PinterestLogoIcon } from "@phosphor-icons/react/dist/csr/PinterestLogo";
import { ReceiptIcon } from "@phosphor-icons/react/dist/csr/Receipt";
import { ShapesIcon } from "@phosphor-icons/react/dist/csr/Shapes";
import { StackIcon } from "@phosphor-icons/react/dist/csr/Stack";
import { DashboardIcon, ListingsIcon, MockupsIcon } from "./icons";

/** The app's pages by address, in the sidebar's order. */
export const PAGES = {
  "/": { label: "Dashboard", icon: <DashboardIcon /> },
  "/listings": { label: "Listings", icon: <ListingsIcon /> },
  "/orders": { label: "Orders", icon: <ReceiptIcon /> },
  "/pinterest": { label: "Pinterest", icon: <PinterestLogoIcon /> },
  "/batches": { label: "Batches", icon: <PackageIcon /> },
  "/listing-templates": { label: "Listing Templates", icon: <StackIcon /> },
  "/templates": { label: "Mockup Templates", icon: <MockupsIcon /> },
  "/graphic-components": { label: "Graphic components", icon: <ShapesIcon /> },
  "/admin": { label: "Admin", icon: <GearIcon size={18} /> },
};

type Address = keyof typeof PAGES;

/** The pages a phone keeps behind the tab bar's More, in its order and words. */
export const MORE: { to: Address; label: string; hint: string }[] = [
  { to: "/pinterest", label: "Pinterest", hint: "Weekly pins to review" },
  { to: "/templates", label: "Mockups", hint: "Mockup templates" },
  { to: "/listing-templates", label: "Listing templates", hint: "Shared listing setups" },
  {
    to: "/graphic-components",
    label: "Graphic components",
    hint: "Badges and stickers for images",
  },
  { to: "/admin", label: "Admin", hint: "Shop, AI, backups" },
];
