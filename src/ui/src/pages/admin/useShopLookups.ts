import { useCallback, useState } from "react";
import { getShopLookups, type ShopLookups } from "../../api/shop";
import { useData } from "../../shell/query";
import { policyKey, type Creatable } from "./shopFields";
import { errorMessage } from "../../errors";

export interface Found {
  value: string;
  label: string;
}

function choices(lookups: ShopLookups, field: Creatable): Found[] {
  switch (field) {
    case "production_partner":
      return lookups.etsy.production_partners.map((n) => ({ value: n, label: n }));
    case "shipping_profile":
      return lookups.etsy.shipping_profiles.map((n) => ({ value: n, label: n }));
    case "return_policy":
      return lookups.etsy.return_policies.map((p) => ({
        value: policyKey(p.terms),
        label: p.label,
      }));
    case "preferred_print_provider":
      return lookups.printify.print_providers.map((n) => ({ value: n, label: n }));
  }
}

const FIELDS: Creatable[] = [
  "production_partner",
  "preferred_print_provider",
  "shipping_profile",
  "return_policy",
];

export function useShopLookups() {
  const read = useData({
    queryKey: ["shop-lookups"],
    queryFn: getShopLookups,
    meta: { refresh: "page" },
    gcTime: 0,
  });
  const lookups = read.data ?? null;
  const failure = read.error && errorMessage(read.error, "could not look up the shop's lists");
  const [previous, setPrevious] = useState(lookups);
  const [found, setFound] = useState<Partial<Record<Creatable, Found>>>({});
  if (lookups !== previous) {
    setPrevious(lookups);
    if (previous && lookups) setFound({ ...found, ...discoveredChoices(previous, lookups) });
  }

  const dismiss = useCallback(
    (field: Creatable) =>
      setFound(
        (current) =>
          Object.fromEntries(Object.entries(current).filter(([key]) => key !== field)) as Partial<
            Record<Creatable, Found>
          >,
      ),
    [],
  );

  const etsyAvailable = failure === null && lookups?.etsy.available === true;
  const printifyAvailable = failure === null && lookups?.printify.available === true;
  return {
    lookups,
    pending: read.isFetching,
    etsyAvailable,
    printifyAvailable,
    failed: (lookups !== null && (!etsyAvailable || !printifyAvailable)) || failure !== null,
    problems: [failure, lookups?.etsy.problem, lookups?.printify.problem].filter((p): p is string =>
      Boolean(p),
    ),
    found,
    dismiss,
    /** Waits for the look-up already out, if there is one. */
    refresh: () => read.refetch({ cancelRefetch: false }),
    choices: (field: Creatable) => (lookups ? choices(lookups, field) : []),
  };
}

function discoveredChoices(
  before: ShopLookups,
  next: ShopLookups,
): Partial<Record<Creatable, Found>> {
  const discovered: Partial<Record<Creatable, Found>> = {};
  for (const field of FIELDS) {
    const service = field === "preferred_print_provider" ? "printify" : "etsy";
    if (!before[service].available) continue;
    const known = new Set(choices(before, field).map((c) => c.value));
    const fresh = choices(next, field).find((c) => !known.has(c.value));
    if (fresh) discovered[field] = fresh;
  }
  return discovered;
}
