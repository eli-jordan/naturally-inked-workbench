import { describe, expect, it } from "vitest";
import { matchRoutes } from "react-router-dom";
import { routes } from "../routes";
import { pageTitle } from "./pageTitle";

describe("the tab title", () => {
  it.each([
    ["/", "Dashboard · Workbench"],
    ["/listings", "Listings · Workbench"],
    ["/listings/new", "New listing · Workbench"],
    ["/listings/christmas-gnome", "christmas-gnome · Workbench"],
    ["/listings/christmas%20gnome", "christmas gnome · Workbench"],
    ["/listings/christmas-gnome/deploy", "Deploy christmas-gnome · Workbench"],
    ["/listings/deploy/run-1", "Deploying listings · Workbench"],
    ["/listing-templates", "Listing Templates · Workbench"],
    ["/listing-templates/new", "New listing template · Workbench"],
    ["/listing-templates/tees", "tees · Workbench"],
    ["/batches", "Batches · Workbench"],
    ["/batches/new", "New batch · Workbench"],
    ["/batches/staging/abc", "Staged designs · Workbench"],
    ["/batches/abc", "Batch · Workbench"],
    ["/templates", "Mockup Templates · Workbench"],
    ["/admin", "Admin · Workbench"],
    ["/orders", "Orders · Workbench"],
    ["/orders/4271093384", "Order #4271093384 · Workbench"],
    ["/somewhere-else", "Workbench"],
  ])("is right for %s", (pathname, title) => {
    const matches = (matchRoutes(routes, pathname) ?? []).map((m) => ({
      params: m.params,
      handle: m.route.handle,
    }));
    expect(pageTitle(matches)).toBe(title);
  });
});
