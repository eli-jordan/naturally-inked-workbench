import type { ProviderBalances } from "../../types";
import type { EditedDocument } from "../../hooks/useDocument";
import type { Reading } from "./useTyped";

// The Custom designs section's arithmetic: whole numbers, dollars, and Kittl's credits a
// day against the reserve as the custom-order-design skill counts them.

export const usd = (value: number) => `$${value.toFixed(2)}`;

const whole = (min: number): Reading => ({
  read: (text) => (/^\d+$/.test(text.trim()) && Number(text) >= min ? Number(text) : undefined),
  problem: `A whole number, ${min} or more.`,
});
export const WHOLE = whole(0);
export const COUNT = whole(1);

const AMOUNT = /^\d+(\.\d{1,2})?$/;
/** A price over 0 in dollars, or none. */
export const PRICE: Reading = {
  read: (text) => {
    const amount = text.trim();
    if (amount === "") return null;
    return AMOUNT.test(amount) && Number(amount) > 0 ? Number(amount) : undefined;
  },
  show: (value) => (value === null ? "" : Number(value).toFixed(2)),
  problem: "An amount more than 0, with at most two decimals.",
};
export const SPEND: Reading = {
  read: (text) => (AMOUNT.test(text.trim()) ? Number(text).toFixed(2) : undefined),
  show: (value) => Number(value).toFixed(2),
  problem: "An amount of 0 or more, with at most two decimals.",
  tidy: true,
};

export type ProviderOrder = "kittl,kie" | "kie,kittl" | "kittl" | "kie";

export const PROVIDER_ORDERS: readonly { value: ProviderOrder; label: string }[] = [
  { value: "kittl,kie", label: "Kittl, then Kie" },
  { value: "kie,kittl", label: "Kie, then Kittl" },
  { value: "kittl", label: "Kittl only" },
  { value: "kie", label: "Kie only" },
];

const DAY_MS = 24 * 60 * 60 * 1000;

/** Kittl's credits a day until they renew, as the skill counts them (a part day is a day);
 * null without a current balance. */
export function kittlPerDay(balances: ProviderBalances | null, now: number): number | null {
  const kittl = balances?.kittl;
  if (!kittl?.expires) return null;
  const left = Date.parse(kittl.expires) - now;
  if (left <= 0) return null;
  return kittl.remaining / Math.max(1, Math.ceil(left / DAY_MS));
}

/** The provider order and the Kittl reserve as they stand on the page, which the tab's
 * warning follows while they are edited. */
export type ProviderChoice = { order: ProviderOrder; reserve: number };

export function providerChoiceOf(doc: EditedDocument): ProviderChoice {
  const joined = ((doc.value(PROVIDERS) as string[] | undefined) ?? ["kittl", "kie"]).join(",");
  const order = PROVIDER_ORDERS.find((o) => o.value === joined)?.value ?? "kittl,kie";
  return { order, reserve: Number(doc.value(RESERVE) ?? 10) };
}
export const PROVIDERS = "custom_designs.providers";
export const RESERVE = "custom_designs.kittl_reserve_per_day";

/** Whether Kie goes first today because Kittl's credits a day are under the reserve. */
export function kittlUnderReserve(
  choice: ProviderChoice,
  balances: ProviderBalances | null,
  now: number,
): boolean {
  const perDay = kittlPerDay(balances, now);
  return (
    choice.order === "kittl,kie" && choice.reserve > 0 && perDay !== null && perDay < choice.reserve
  );
}
