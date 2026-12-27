export interface DrawerBounds {
  minimum: number;
  collapsed: number;
  expanded: number;
}

export function fittedHeight(height: number, bounds: DrawerBounds): number {
  return Math.min(Math.max(height, bounds.minimum), bounds.expanded);
}

export function isExpandedHeight(height: number, bounds: DrawerBounds): boolean {
  return height > (bounds.collapsed + bounds.expanded) / 2;
}
