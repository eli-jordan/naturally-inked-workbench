import { useEffect, useState } from "react";
import { ordersQuery } from "../api/queries";
import { useData } from "../shell/query";
import {
  currentSubscription,
  isAppleMobile,
  onPushChanged,
  pushSupport,
  showBadge,
} from "./support";

/** An installed desktop app keeps running behind other windows for days, where nothing tells it
 * that an order was dealt with on another device. As often as the server looks for orders to
 * push about. */
const BACKGROUND_POLL_MS = 60_000;

async function hasPush(): Promise<boolean> {
  return pushSupport() === "available" && (await currentSubscription()) !== null;
}

function usePushIsOn(): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    let live = true;
    const read = async () => {
      const now = await hasPush();
      if (live) setOn(now);
    };
    void read();
    const stop = onPushChanged(() => void read());
    return () => {
      live = false;
      stop();
    };
  }, []);
  return on;
}

/** Keeps the Workbench icon's badge equal to the needs-you count while the app is open on a
 * subscribed device. Only the shell calls it (interactions, *The badge in the app*). */
export function useAppBadge(): void {
  const on = usePushIsOn();
  const { data, dataUpdatedAt } = useData({
    ...ordersQuery,
    refetchInterval: on && !isAppleMobile() && BACKGROUND_POLL_MS,
    refetchIntervalInBackground: true,
    refetchOnMount: false,
    meta: { refresh: "shell" },
  });
  const count = data?.needs_you;
  // On every answer, not only a changed count: a push sets the badge from the service worker, so
  // it can differ from a count that is the same as before.
  useEffect(() => {
    if (on && count !== undefined) showBadge(count);
  }, [on, count, dataUpdatedAt]);
}
