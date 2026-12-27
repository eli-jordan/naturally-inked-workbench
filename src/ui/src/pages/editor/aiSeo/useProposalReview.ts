import { useMutation, useMutationState } from "@tanstack/react-query";
import { useCallback, useMemo } from "react";
import { getListingProposal, resolveListingProposal } from "../../../api/seo";
import { useLatest } from "../../../hooks/useLatest";
import type { ListingSave } from "../../../hooks/listingAutosave";
import { keepWhile, queryClient, showAnswer, useData } from "../../../shell/query";
import type {
  AiRunEvent,
  AiRunSummary,
  ListingDetail,
  ListingProposal,
  ProposalResolution,
} from "../../../types";
import { canToggleTag } from "./aiSeoTags";

type Section = keyof ProposalResolution;
interface Choice {
  generation: string;
  section: Section;
  state: "accepted" | "dismissed";
}

const resolved = (record: ListingProposal | null, choice: Choice): ListingProposal | null =>
  record?.generated_at === choice.generation
    ? { ...record, resolution: { ...record.resolution, [choice.section]: choice.state } }
    : record;

export function useProposalReview(
  detail: ListingDetail,
  onUpdate: (patch: Record<string, unknown>) => void,
  onFlush: () => void,
  save?: ListingSave,
) {
  const { name } = detail;
  const editor = useLatest({ detail, onUpdate, onFlush });
  const all = useMemo(() => ["ai-proposal", name], [name]);
  const queryKey = useMemo(() => [...all, detail.modified_at], [all, detail.modified_at]);
  const saved = save === undefined || save.kind === "saved";
  const { data = null } = useData({
    queryKey,
    queryFn: () => getListingProposal(name),
    enabled: name !== "" && Object.keys(detail.design).length > 0 && saved,
    placeholderData: keepWhile<ListingProposal | null>(all),
  });
  const choices = useMutationState(
    {
      filters: { mutationKey: all, status: "pending" },
      select: ({ state }) => state.variables as Choice,
    },
    queryClient,
  );
  const record = choices.reduce(resolved, data);
  const refresh = useCallback(() => void queryClient.invalidateQueries({ queryKey: all }), [all]);
  const shown = useLatest({ name, generation: record?.generated_at });
  const { mutate } = useMutation(
    {
      mutationKey: all,
      scope: { id: all.join(" ") },
      mutationFn: async ({ generation, section, state }: Choice) => {
        const replaced = shown.current.name === name && shown.current.generation !== generation;
        if (!replaced)
          await resolveListingProposal(name, { generated_at: generation, [section]: state });
      },
      onSuccess: (_, choice) => {
        queryClient.setQueriesData<ListingProposal | null>(
          { queryKey: all },
          (record) => record && resolved(record, choice),
        );
      },
      onSettled: () => {
        if (queryClient.isMutating({ mutationKey: all }) === 1) refresh();
      },
    },
    queryClient,
  );
  const resolve = useCallback(
    (section: Section, state: Choice["state"]) => {
      if (record) mutate({ generation: record.generated_at, section, state });
    },
    [mutate, record],
  );
  const onProposal = useCallback(
    (event: Extract<AiRunEvent, { type: "proposal" }>, source: AiRunSummary) => {
      if (source.listing !== name || source.phase !== "running") return;
      const { proposal, resolution, snapshot, stale, generated_at, origin } = event;
      const next = { proposal, resolution, snapshot, stale, generated_at, origin };
      showAnswer<ListingProposal | null>(queryKey, next);
    },
    [name, queryKey],
  );
  const actions = useMemo(() => {
    const change = (etsy: Record<string, unknown>) => {
      editor.current.onUpdate({ etsy });
      editor.current.onFlush();
    };
    return {
      chooseTitle: (title: string) => {
        change({ title });
        resolve("title", "accepted");
      },
      chooseLead: (lead: string) => {
        change({ description: { ...editor.current.detail.etsy.description, lead } });
        resolve("lead", "accepted");
      },
      toggleTag: (tag: string) => {
        const { tags } = editor.current.detail.etsy;
        if (!canToggleTag(tags, tag)) return;
        change({ tags: tags.includes(tag) ? tags.filter((t) => t !== tag) : [...tags, tag] });
      },
      acceptBestTags: () => {
        if (!record) return;
        change({ tags: record.proposal.tags.slice(0, 13) });
        resolve("tags", "accepted");
      },
      rejectTitle: () => resolve("title", "dismissed"),
      rejectLead: () => resolve("lead", "dismissed"),
      closeTags: () => resolve("tags", "dismissed"),
    };
  }, [editor, record, resolve]);
  const proposal =
    record !== null && Object.values(record.resolution).some((state) => state === "pending")
      ? record
      : null;
  return {
    proposal,
    staleReason: proposal?.stale.is_stale ? proposal.stale.reasons.join(", ") : null,
    onProposal,
    refresh,
    actions,
  };
}
