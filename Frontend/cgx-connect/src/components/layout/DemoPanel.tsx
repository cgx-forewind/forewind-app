import { useRef, useState } from "react";
import { PlayCircle, X, Play, RotateCcw, Flame, TriangleAlert, CalendarCheck, ThumbsUp, Truck, Phone, CheckCircle2, Landmark, Activity, WifiOff, Wand2, Square, ChevronRight, MousePointerClick } from "lucide-react";
import type { Role } from "@/types";
import { useStore, roleHome } from "@/store/useStore";
import { go } from "@/lib/router";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/misc";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { isLive } from "@/config";
import { api } from "@/services/api";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

type View = { role: Role; hash: string; name: string };
type AutoStep = { label: string; ms: number; view?: View; fn?: () => unknown | Promise<unknown>; done?: () => boolean };
type Pending = { label: string; view?: View; n: number; total: number; busy?: boolean; last?: boolean };
const MANUAL_KEY = "forewind.demo.clickThrough";

export function DemoPanel() {
  const [open, setOpen] = useState(false);
  const [auto, setAuto] = useState<null | "yellow" | "red">(null);
  // click-through: the Auto runs send the same commands, but wait for "Next step" and leave the role / page to the presenter
  const [manual, setManual] = useState(() => { try { return localStorage.getItem(MANUAL_KEY) === "1"; } catch { return false; } });
  const [pending, setPending] = useState<Pending | null>(null);
  const next = useRef<null | (() => void)>(null); // resolves the step the click-through run is waiting on
  const stop = useRef(false);
  const runId = useRef(0); // identifies the current auto-run so a stopped run can never resume or clear a newer one
  const s = useStore();
  const dm = s.dataMode;
  const adv = async (hours: number) => { try { await api.demoAdvance({ hours }); await s.refresh(); } catch (e) { s.toast({ tone: "critical", title: "Replay", body: (e as Error).message }); } };
  const phase = `${s.scenario.kind === "none" ? "Normal operation" : s.scenario.kind === "yellow" ? "Yellow scenario" : "Red scenario"}${s.scenario.turbineId ? ` · ${s.scenario.turbineId}` : ""} · ${s.scenario.phase}`;

  const show = (v: View) => { s.setRole(v.role); go(v.hash); };
  const halt = () => { stop.current = true; setAuto(null); setPending(null); const r = next.current; next.current = null; r?.(); };
  const proceed = () => { const r = next.current; if (!r) return; next.current = null; setPending((p) => p && { ...p, busy: true }); r(); };
  const toggleManual = (v: boolean) => { setManual(v); try { localStorage.setItem(MANUAL_KEY, v ? "1" : "0"); } catch { /* storage unavailable */ } };

  const run = async (kind: "yellow" | "red") => {
    stop.current = false;
    const id = ++runId.current;
    setAuto(kind);
    const st = useStore.getState();
    const now = useStore.getState; // fresh state: in click-through mode the presenter may have acted in the app meanwhile
    const live = () => !stop.current && runId.current === id;
    // approval is a senior command; when the presenter is looking at another role the demo control plays the senior (simulated)
    const approve = async () => {
      if (!isLive || now().role === "senior") return st.approvePlan();
      try { await api.demoAdvance({ simulate: "approve" }); await now().refresh(); return true; }
      catch (e) { st.toast({ tone: "critical", title: "Action failed", body: (e as Error).message }); return false; }
    };
    const V = {
      seniorHome: { role: "senior", hash: roleHome.senior, name: "Senior · Dashboard" },
      optimization: { role: "senior", hash: "#/senior/optimization", name: "Senior · Optimization" },
      engine: { role: "senior", hash: "#/senior/engine", name: "Senior · Engine" },
      techTask: { role: "technician", hash: "#/tech/task", name: "Technician · Task" },
      techHome: { role: "technician", hash: "#/tech/home", name: "Technician · Home" },
      financial: { role: "executive", hash: "#/exec/financial", name: "Executive · Financial" },
      execHome: { role: "executive", hash: roleHome.executive, name: "Executive · Dashboard" },
    } satisfies Record<string, View>;
    const completed = () => now().scenario.phase === "completed";
    const underway = () => completed() || ["travelling", "arrived", "cleared", "in_progress"].includes(now().assignment?.status ?? "");
    // view = where the automatic run switches to before the step; fn = the command; ms = automatic pause afterwards;
    // done = already done by hand in the app (click-through mode skips the command instead of sending it twice)
    const steps: AutoStep[] = kind === "yellow" ? [
      { label: isLive ? "Start healthy-operation replay" : "Start normal operation", view: V.seniorHome, fn: () => st.startNormal(), ms: 1500 },
      { label: isLive ? "Replay 24 h of the anomaly event" : "Simulate gradual degradation", fn: () => st.simulateDegradation(), ms: 5200 },
      { label: isLive ? "Advance until the model raises yellow" : "Trigger yellow alert", fn: () => st.triggerYellow(), ms: 2500 },
      { label: "Display optimized windows", fn: () => st.showWindows(), ms: 3200 },
      { label: "", view: V.optimization, ms: 3000 },
      { label: "Senior approves the plan", fn: approve, ms: 2500, done: () => now().approval === "approved" || !!now().assignment },
      { label: "Technician accepts and travels (simulated)", view: V.techTask, fn: () => st.simulateDispatch(), ms: 3200, done: underway },
      { label: "Arrival, safety clearance, completion (simulated)", view: V.engine, fn: () => st.completeMaintenance(), ms: 2800, done: completed },
      { label: "", view: V.financial, ms: 0 },
    ] : [
      { label: isLive ? "Start healthy-operation replay" : "Start normal operation", view: V.engine, fn: () => st.startNormal(), ms: 1200 },
      { label: isLive ? "Advance until the model raises red" : "Trigger red alert", fn: () => st.triggerRed(), ms: 2500 },
      { label: "Emergency call: 1st declines, 2nd accepts (simulated)", view: V.techHome, fn: () => st.simulateEmergencyCalls("decline_then_accept"), ms: 7500,
        done: () => !!now().assignment && now().call?.status !== "ringing" },
      { label: "", view: V.engine, ms: 3000 },
      { label: "Arrival, safety clearance, completion (simulated)", fn: () => st.completeMaintenance(), ms: 2500, done: completed },
      { label: "", view: V.execHome, ms: 0 },
    ];
    // every step is awaited (live mode: the backend call + snapshot refresh); a failed step ends the run instead of
    // firing the following steps against a state that was never reached
    if (!manual) {
      for (const x of steps) {
        if (!live()) break;
        if (x.view) show(x.view);
        if (x.fn && (await x.fn()) === false) break;
        await sleep(x.ms);
      }
    } else {
      // click-through: same commands in the same order, but each one waits for "Next step" and the view is never switched —
      // the presenter chooses the role / page; `view` is only offered as a suggestion
      // a step that the presenter performs by hand in the app (approve, answer the call, work the task) releases the
      // wait by itself: the run moves on to the following step without a click on "Next step"
      const wait = (p: Pending, done?: () => boolean) => new Promise<void>((res) => {
        let unsub = () => {};
        const finish = () => { unsub(); res(); };
        next.current = finish;
        setPending(p);
        if (!done) return;
        const check = () => {
          if (next.current !== finish || !done()) return;
          next.current = null;
          setPending((x) => x && { ...x, busy: true });
          finish();
        };
        unsub = useStore.subscribe(check);
        check();
      });
      const total = steps.filter((x) => x.fn).length;
      let n = 0;
      let view: View | undefined;
      let ok = true;
      for (const x of steps) {
        if (!live()) break;
        view = x.view ?? view;
        if (!x.fn) continue;
        n++;
        if (n === 1) setPending({ label: x.label, view, n, total, busy: true }); // the click on "Auto: …" is the first click
        else await wait({ label: x.label, view, n, total }, x.done);
        if (!live()) break;
        if (x.done) {
          if (isLive) await now().refresh(); // decide on the authoritative state, not on a snapshot from before the presenter's own action
          if (!live()) break;
          if (x.done()) continue;
        }
        if ((await x.fn()) === false) { ok = false; break; }
      }
      if (ok && live()) await wait({ label: "Scenario complete", view, n: total, total, last: true });
    }
    if (runId.current === id) { setAuto(null); setPending(null); }
  };

  const Step = ({ n, icon, label, onClick, tone = "default" }: { n: number; icon: React.ReactNode; label: string; onClick: () => void; tone?: "default" | "warn" | "crit" }) => (
    <button onClick={onClick} disabled={!!auto} className={cn("flex w-full items-center gap-2.5 rounded-lg border border-line bg-white px-2.5 py-2 text-left text-sm transition hover:border-primary hover:bg-primary-50 disabled:opacity-50", tone === "crit" && "hover:border-crit hover:bg-crit-soft", tone === "warn" && "hover:border-warn hover:bg-warn-soft")}>
      <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-slate-100 text-[10px] font-bold text-slate-600">{n}</span>
      <span className="text-muted">{icon}</span><span className="font-medium">{label}</span>
    </button>
  );

  const nextLabel = pending?.busy ? "Running…" : pending?.last ? "Finish" : "Next step";
  // a click-through run must stay operable over the full-screen technician call overlay (z-80)
  const z = auto && pending ? "z-[90]" : "z-40";
  if (!open)
    return (
      <div className={cn("no-print fixed bottom-[4.75rem] left-3 flex max-w-[92vw] items-center gap-2 sm:bottom-4 sm:left-4", z)}>
        <button onClick={() => setOpen(true)} aria-label="Open demo controls" className="flex h-10 shrink-0 items-center gap-2 rounded-full bg-navy px-4 text-xs font-semibold text-white shadow-pop transition hover:bg-slate-800">
          <PlayCircle className="h-4 w-4" /> Demo mode
        </button>
        {/* click-through run with the panel closed: keep the next step one click away without covering the page */}
        {auto && pending && (
          <button onClick={proceed} disabled={pending.busy} className="flex h-10 min-w-0 items-center gap-1.5 rounded-full bg-ai px-4 text-xs font-semibold text-white shadow-pop transition hover:bg-[#6d2fd6] disabled:opacity-60">
            <span className="truncate">{pending.busy ? `Running: ${pending.label}` : pending.last ? "Finish" : `Next: ${pending.label}`}</span>
            {!pending.busy && <ChevronRight className="h-4 w-4 shrink-0" />}
          </button>
        )}
      </div>
    );
  return (
    <section aria-label="Demo controls" className={cn("no-print fixed bottom-[4.75rem] left-3 flex max-h-[78vh] w-[min(92vw,21rem)] flex-col overflow-hidden rounded-xl border border-line bg-white shadow-pop animate-slideUp sm:bottom-4 sm:left-4", z)}>
      <div className="flex items-center justify-between bg-navy px-4 py-3 text-white">
        <div><p className="text-sm font-semibold">Interactive demo</p><p className="text-[11px] text-white/60">{isLive ? "Historical replay · real sensor data" : "Shared state across all roles"}</p></div>
        <button onClick={() => setOpen(false)} aria-label="Close demo controls" className="rounded-md p-1 hover:bg-white/10"><X className="h-4 w-4" /></button>
      </div>
      <div className="space-y-3 overflow-y-auto p-3">
        <div className="rounded-lg bg-slate-50 px-3 py-2 text-xs"><span className="text-muted">Now: </span><b>{phase}</b></div>
        {isLive && dm && (
          <div className="rounded-lg border border-line px-3 py-2 text-[11px] leading-snug text-muted">
            <p><b className="text-navy">CARE event {dm.eventId}</b> · {dm.careDescription ?? "normal operation"} · {dm.focusTurbineId} · {dm.partition} partition</p>
            <p>Source time {dm.sourceCursor?.slice(0, 16)} · {Math.round((dm.progress ?? 0) * 100)} % of window{dm.atEnd ? " (end reached)" : ""}</p>
            <div className="mt-1.5 grid grid-cols-3 gap-1.5">
              <Button size="sm" variant="outline" disabled={!!auto || dm.atEnd} onClick={() => void adv(6)}>+6 h</Button>
              <Button size="sm" variant="outline" disabled={!!auto || dm.atEnd} onClick={() => void adv(24)}>+1 day</Button>
              <Button size="sm" variant="outline" disabled={!!auto || dm.atEnd} onClick={() => void adv(72)}>+3 days</Button>
            </div>
          </div>
        )}
        <div className="grid grid-cols-2 gap-2">
          <Button size="sm" variant="ai" disabled={!!auto} onClick={() => void run("yellow")}><Wand2 className="h-3.5 w-3.5" /> Auto: yellow</Button>
          <Button size="sm" variant="ai" disabled={!!auto} onClick={() => void run("red")}><Wand2 className="h-3.5 w-3.5" /> Auto: red</Button>
        </div>
        <div className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2">
          <label htmlFor="click-through" className="text-sm leading-tight"><MousePointerClick className="mr-1.5 inline h-4 w-4 text-muted" />Click-through<span className="block text-[10px] text-muted">I press Next or do the step myself, and pick the view</span></label>
          <Switch id="click-through" checked={manual} disabled={!!auto} onCheckedChange={toggleManual} aria-label="Click through the Auto runs step by step" />
        </div>
        {auto && pending && (
          <div className="rounded-lg border border-ai/30 bg-ai-soft p-2.5" aria-live="polite">
            <p className="text-[10px] font-semibold uppercase tracking-wide text-ai-ink">{pending.last ? "Click-through" : `Click-through · step ${pending.n} of ${pending.total}`}</p>
            <p className="mt-0.5 text-sm font-medium">{pending.busy ? "Running: " : pending.last ? "" : "Next: "}{pending.label}</p>
            {pending.view && <p className="mt-1 text-[11px] text-muted">Best seen in <button className="font-semibold text-primary underline" onClick={() => show(pending.view!)}>{pending.view.name}</button></p>}
            <Button size="sm" variant="ai" className="mt-2 w-full" disabled={pending.busy} onClick={proceed}>{nextLabel}{!pending.busy && <ChevronRight className="h-3.5 w-3.5" />}</Button>
          </div>
        )}
        {auto && <Button size="sm" variant="outline" className="w-full" onClick={halt}><Square className="h-3 w-3" /> Stop auto-run</Button>}
        <p className="px-1 text-[10px] font-semibold uppercase tracking-wide text-muted">Normal workflow (yellow)</p>
        <div className="space-y-1.5">
          <Step n={1} icon={<Play className="h-3.5 w-3.5" />} label={isLive ? "Start healthy-operation replay" : "Start normal operation"} onClick={s.startNormal} />
          <Step n={2} icon={<Activity className="h-3.5 w-3.5" />} label={isLive ? "Replay 24 h of the anomaly event" : "Simulate gradual degradation"} onClick={s.simulateDegradation} />
          <Step n={3} icon={<TriangleAlert className="h-3.5 w-3.5 text-warn" />} label={isLive ? "Advance until model raises yellow" : "Trigger yellow alert"} tone="warn" onClick={() => void s.triggerYellow()} />
          <Step n={4} icon={<CalendarCheck className="h-3.5 w-3.5" />} label="Display optimized windows" onClick={() => void s.showWindows()} />
          <Step n={5} icon={<ThumbsUp className="h-3.5 w-3.5" />} label="Approve maintenance" onClick={() => void s.approvePlan()} />
          <Step n={6} icon={<Truck className="h-3.5 w-3.5" />} label="Simulate technician dispatch" onClick={s.simulateDispatch} />
        </div>
        <p className="px-1 text-[10px] font-semibold uppercase tracking-wide text-muted">Emergency workflow (red)</p>
        <div className="space-y-1.5">
          <Step n={7} icon={<Flame className="h-3.5 w-3.5 text-crit" />} label={isLive ? "Advance until model raises red" : "Trigger red alert"} tone="crit" onClick={() => void s.triggerRed()} />
          <div className="rounded-lg border border-line p-2">
            <p className="mb-1.5 flex items-center gap-2 text-sm font-medium"><span className="grid h-5 w-5 place-items-center rounded-full bg-slate-100 text-[10px] font-bold text-slate-600">8</span><Phone className="h-3.5 w-3.5 text-muted" />Simulate emergency calls</p>
            <div className="grid grid-cols-3 gap-1.5">
              <Button size="sm" variant="outline" disabled={!!auto} onClick={() => s.simulateEmergencyCalls("accept")}>Accept</Button>
              <Button size="sm" variant="outline" disabled={!!auto} onClick={() => s.simulateEmergencyCalls("decline_then_accept")}>Decline→2nd</Button>
              <Button size="sm" variant="outline" disabled={!!auto} onClick={() => s.simulateEmergencyCalls("no_response")}>No reply</Button>
            </div>
            <p className="mt-1.5 text-[10px] text-muted">Or answer the call yourself in the Technician view.</p>
          </div>
        </div>
        <p className="px-1 text-[10px] font-semibold uppercase tracking-wide text-muted">Wrap-up</p>
        <div className="space-y-1.5">
          <Step n={9} icon={<CheckCircle2 className="h-3.5 w-3.5" />} label="Complete maintenance" onClick={s.completeMaintenance} />
          <Step n={10} icon={<Landmark className="h-3.5 w-3.5" />} label="Show updated executive financials" onClick={() => { s.setRole("executive"); go("#/exec/financial"); }} />
          <Step n={11} icon={<RotateCcw className="h-3.5 w-3.5" />} label="Reset demonstration" onClick={() => { halt(); s.reset(); }} />
        </div>
        {!isLive && <div className="flex items-center justify-between rounded-lg border border-line px-3 py-2">
          <label htmlFor="off" className="flex items-center gap-2 text-sm"><WifiOff className="h-4 w-4 text-muted" />Simulate offline</label>
          <Switch id="off" checked={s.offline} onCheckedChange={s.setOffline} aria-label="Simulate offline mode" />
        </div>}
        {isLive ? <p className="text-[10px] leading-snug text-muted">Sensor values are real CARE records scored by the trained models; alerts fire only when the model output crosses the calibrated thresholds. Technician responses, calls, prices and costs are <Badge variant="outline">simulated</Badge>.</p>
          : <p className="text-[10px] leading-snug text-muted">All predictions, calls and financial figures are <Badge variant="outline">simulated</Badge> and not verified SKF data.</p>}
      </div>
    </section>
  );
}
