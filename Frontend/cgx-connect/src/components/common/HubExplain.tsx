import { useEffect, useRef, useState } from "react";
import { Bot } from "lucide-react";
import { Button } from "@/components/ui/button";
import { http } from "@/services/http";

/** Optional Mira Connect bridge (backend flag FOREWIND_HUB=1). Renders nothing when the hub is off.
 *  The click pins turbine + replay tick; the engine's own explanation stays visible, the agent answer is extra and labelled. */
type Kind = "alert" | "plan" | "question";
type Pinned = { turbine: string; run_id: string; source_timestamp: string };
type Status = { status: string; result?: { text?: string; source?: string; timeout?: boolean } | null };

export function HubExplain({ turbine, kind }: { turbine: string; kind: Kind }) {
  const [enabled, setEnabled] = useState(false);
  const [state, setState] = useState<"idle" | "waiting" | "done" | "error">("idle");
  const [pinned, setPinned] = useState<Pinned | null>(null);
  const [answer, setAnswer] = useState<{ text: string; source: string } | null>(null);
  const [err, setErr] = useState("");
  const [q, setQ] = useState("");
  const timer = useRef<number | null>(null);

  useEffect(() => {
    http<{ enabled: boolean }>("/hub/status", { root: true }).then((r) => setEnabled(!!r.enabled)).catch(() => setEnabled(false));
    return () => { if (timer.current) window.clearTimeout(timer.current); };
  }, []);
  useEffect(() => { setState("idle"); setAnswer(null); setPinned(null); }, [turbine, kind]);

  if (!enabled || !turbine) return null;

  const ask = async () => {
    setState("waiting"); setAnswer(null); setErr("");
    try {
      const r = await http<{ request_id: string; pinned: Pinned }>("/hub/explain", { root: true, method: "POST", json: { turbine, kind, ...(kind === "question" ? { question: q.trim() } : {}) } });
      setPinned(r.pinned);
      const started = Date.now();
      const poll = async () => {
        try {
          const s = await http<Status>(`/hub/explain/${r.request_id}`, { root: true });
          if (s.status === "done" && s.result?.text) { setAnswer({ text: s.result.text, source: s.result.source ?? "agent" }); setState("done"); return; }
          if (s.status === "failed") throw new Error("the agent could not answer");
        } catch (e) { setErr(e instanceof Error ? e.message : "hub error"); setState("error"); return; }
        if (Date.now() - started > 150_000) { setErr("no agent answer in time; the engine explanation above stands"); setState("error"); return; }
        timer.current = window.setTimeout(poll, 3000);
      };
      timer.current = window.setTimeout(poll, 2000);
    } catch (e) { setErr(e instanceof Error ? e.message : "hub unavailable"); setState("error"); }
  };

  return (
    <div className={kind === "question" ? "" : "rounded-xl border border-slate-200 bg-white p-4"} data-testid={`hub-explain-${kind}`}>
      <div className="flex flex-wrap items-center gap-2">
        {kind === "question" && <input aria-label="Question for a hub agent" value={q} onChange={(e) => setQ(e.target.value)} maxLength={1000}
          placeholder={`Follow-up about ${turbine} for a hub agent…`} className="min-w-0 flex-1 rounded-md border border-slate-200 px-2 py-1 text-sm" />}
        <Button size="sm" variant="outline" disabled={state === "waiting" || (kind === "question" && !q.trim())} onClick={() => void ask()}>
          <Bot className="h-4 w-4" /> {kind === "plan" ? "Ask an agent to explain this plan" : kind === "question" ? "Ask an agent" : "Ask an agent to explain this alert"}
        </Button>
        {kind !== "question" && <span className="text-xs text-slate-500">Mira Connect · read-only · the engine result above stays the reference</span>}
      </div>
      {pinned && <p className="mt-2 text-xs text-slate-500">Pinned: {pinned.turbine} at replay time {pinned.source_timestamp} (run {pinned.run_id}). The replay keeps moving; the answer explains this tick.</p>}
      {state === "waiting" && <p className="mt-2 text-sm text-slate-600">Waiting for an agent…</p>}
      {state === "error" && <p className="mt-2 text-sm text-crit-ink">Agent unavailable: {err}</p>}
      {answer && (
        <div className="mt-2 rounded-lg bg-slate-50 p-3 text-sm leading-relaxed text-slate-700">
          <p className="mb-1 text-xs font-semibold text-slate-500">Agent answer ({answer.source}), not engine output</p>
          <p className="whitespace-pre-wrap">{answer.text}</p>
        </div>
      )}
    </div>
  );
}
