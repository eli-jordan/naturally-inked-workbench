import { useMutation } from "@tanstack/react-query";
import { useEffect } from "react";
import { templatePath } from "../../../api/calibrator";
import { client, dataOf } from "../../../api/client";
import { queryClient, useData } from "../../../shell/query";

export const READINESS_POLL_MS = 3000;
const PREPARING = "This template is being prepared. Adjusting will be available soon.";
const UNAVAILABLE = "Preparation could not start. Check the Marigold setup in the calibrator.";
/** A status that can't be read never holds the switch back. */
const UNREADABLE = { ready: true, preparing: false };

export type PositionReadiness = ReturnType<typeof usePositionReadiness>;

export function usePositionReadiness(template: string | null) {
  const queryKey = ["template-coverage", template];
  const { data, refetch } = useData({
    queryKey,
    queryFn: async () => {
      const status = await dataOf(
        client.GET("/api/templates/{name}/coverage", {
          cache: "no-store",
          ...templatePath(template ?? ""),
        }),
      ).catch(() => UNREADABLE);
      const was = queryClient.getQueryData<{ ready: boolean; attempt: number }>(queryKey);
      const attempt = (was?.attempt ?? 0) + (was?.ready === false && status.ready ? 1 : 0);
      return { ...status, attempt };
    },
    enabled: template !== null,
    gcTime: 0,
    refetchInterval: ({ state }) => (state.data && !state.data.ready ? READINESS_POLL_MS : false),
  });
  const waiting = data !== undefined && !data.ready;
  const prepare = useMutation(
    {
      mutationFn: async (name: string) => {
        if (data?.preparing) return;
        const job = await dataOf(client.POST("/api/templates/{name}/coverage", templatePath(name)));
        if (job === null) throw new Error(UNAVAILABLE);
      },
      onSettled: () => queryClient.invalidateQueries({ queryKey }),
    },
    queryClient,
  );
  const { reset } = prepare;
  useEffect(() => reset, [template, reset]);
  const note = prepare.isError ? UNAVAILABLE : PREPARING;
  return {
    waiting,
    note: waiting && !prepare.isIdle ? note : null,
    attempt: data?.attempt ?? 0,
    refuse: () => template !== null && prepare.mutate(template),
    recheck: () => void refetch(),
  };
}
