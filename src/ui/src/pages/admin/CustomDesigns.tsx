import { useCallback, useEffect, useState } from "react";
import { client, dataOf } from "../../api/client";
import type { T3ProjectStatus } from "../../types";
import type { WorkspaceSettings } from "../../api/workspaceSettings";
import type { EditedDocument } from "../../hooks/useDocument";
import { useData } from "../../shell/query";
import { AgentTab, type T3State } from "./CustomDesignsAgent";
import { OrdersTab } from "./CustomDesignsOrders";
import { type Tone, ToneIcon } from "./customDesignsParts";
import { kittlUnderReserve, providerChoiceOf } from "./customDesignsPolicy";
import { errorMessage } from "../../errors";
import { ErrorText } from "../../components/ui/ErrorText";
import { Tabs } from "../../components/ui/Tabs";

// The Admin page's Custom designs section (technical design, *Shop-wide settings*): Orders
// holds the order policy, Design agent the T3 project, the image providers and each run's
// limits. Each field saves on leaving it, only what changed. Buyer messages live on each
// custom listing.

type Tab = "orders" | "agent";

/** The providers' balances, or `null` when they can't be read. */
const loadBalances = () =>
  dataOf(client.GET("/api/admin/settings/provider-balances")).catch(() => null);

function useT3Project() {
  const [state, setState] = useState<T3State>({ kind: "checking" });
  const shown = useCallback((work: Promise<T3ProjectStatus>) => {
    void work.then(
      (status) => setState({ kind: "shown", status, busy: false }),
      (error: unknown) =>
        setState({
          kind: "failed",
          message: errorMessage(error, "Could not check the T3 project"),
        }),
    );
  }, []);
  useEffect(() => shown(dataOf(client.GET("/api/admin/settings/t3-project"))), [shown]);
  const setUp = () => {
    setState((now) => (now.kind === "shown" ? { ...now, busy: true } : now));
    shown(dataOf(client.POST("/api/admin/settings/t3-project/set-up")));
  };
  return { state, setUp };
}

export function CustomDesignsSettings({
  doc,
  processing,
}: {
  doc: EditedDocument;
  processing: WorkspaceSettings["custom_processing"];
}) {
  const [tab, setTab] = useState<Tab>("orders");
  const t3 = useT3Project();
  const balances = useData({ queryKey: ["provider-balances"], queryFn: loadBalances }).data ?? null;
  const [now] = useState(() => Date.now());

  const agentTone = agentToneOf(t3.state, kittlUnderReserve(providerChoiceOf(doc), balances, now));

  const errors = Object.entries(doc.fieldErrors).filter(([key]) =>
    key.startsWith("custom_designs"),
  );
  return (
    <section className="max-w-[1240px] min-w-0" aria-labelledby="settings-custom-designs">
      <div className="mb-4">
        <h2
          className="m-0 mb-[4px] text-xl text-balance phone:text-lg"
          id="settings-custom-designs"
        >
          Custom designs
        </h2>
        <p className="m-0 max-w-[62ch] text-md text-ink-muted">
          How custom orders run. A change applies from the next proof. Buyer messages are set on
          each custom listing.
        </p>
      </div>
      <Tabs
        label="Custom designs"
        idPrefix="cds"
        value={tab}
        onChange={setTab}
        tabs={[
          { id: "orders", label: "Orders" },
          {
            id: "agent",
            label: (
              <>
                Design agent
                {agentTone && (
                  <span className="inline-flex" aria-label={tabToneText(agentTone)} role="img">
                    <ToneIcon tone={agentTone} size={15} />
                  </span>
                )}
              </>
            ),
          },
        ]}
      />
      <div
        role="tabpanel"
        id="cds-panel-orders"
        aria-labelledby="cds-tab-orders"
        hidden={tab !== "orders"}
      >
        <OrdersTab doc={doc} processing={processing} />
      </div>
      <div
        role="tabpanel"
        id="cds-panel-agent"
        aria-labelledby="cds-tab-agent"
        hidden={tab !== "agent"}
      >
        <AgentTab doc={doc} t3={t3.state} onSetUp={t3.setUp} balances={balances} now={now} />
      </div>
      {errors.map(([key, message]) => (
        <ErrorText key={key}>{message}</ErrorText>
      ))}
    </section>
  );
}

/** Red when design runs can't start, amber when Kittl is under the reserve. */
function agentToneOf(t3: T3State, kittlLow: boolean): Tone | null {
  if (t3.kind === "failed" || (t3.kind === "shown" && !t3.status.ready)) return "bad";
  return kittlLow ? "warn" : null;
}

function tabToneText(tone: Tone): string {
  return tone === "bad" ? "Design runs can't start" : "Kittl is under the credits you keep";
}
