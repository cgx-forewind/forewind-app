import { useEffect, useRef, useState } from "react";
import { Pause, FastForward } from "lucide-react";
import { http } from "@/services/http";
import { useStore } from "@/store/useStore";
import { cn } from "@/lib/utils";

/** Seamless replay ticker: x60 (one 10-min row per 10 s), x600 (one per second), x6000 (ten per second).
 *  One replay clock; optional pause on the focus turbine's first yellow, so the presenter can explain that exact tick. */
type Tick = { speed: number; pause_on: string | null; cursor: string | null; stopped_reason: string | null; last_error: string | null };

export function ReplayBar() {
  const refresh = useStore((s) => s.refresh);
  const [t, setT] = useState<Tick | null>(null);
  const [pauseYellow, setPauseYellow] = useState(true);
  const timer = useRef<number | null>(null);

  const poll = async () => {
    try {
      const r = await http<Tick>("/demo/ticker", { root: true });
      setT(r);
      if (r.speed) void refresh();
    } catch { /* backend without ticker: hide */ setT(null); }
  };
  const bar = useRef<HTMLDivElement>(null);
  useEffect(() => {  // reserve the bar's REAL height (also when it wraps on a phone) so it never covers page buttons
    const m = document.getElementById("main"); const prev = m?.style.paddingBottom ?? "";
    const fit = () => { if (m) m.style.paddingBottom = `${(bar.current?.offsetHeight ?? 48) + (window.innerWidth < 640 ? 112 : 24)}px`; };
    fit();
    const ro = typeof ResizeObserver !== "undefined" && bar.current ? new ResizeObserver(fit) : null;
    if (ro && bar.current) ro.observe(bar.current);
    return () => { ro?.disconnect(); if (m) m.style.paddingBottom = prev; };
  }, [t !== null]);
  useEffect(() => {
    void poll();
    timer.current = window.setInterval(() => void poll(), 1000);
    return () => { if (timer.current) window.clearInterval(timer.current); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!t) return null;
  const set = async (speed: number) => {
    try { setT(await http<Tick>("/demo/ticker", { root: true, method: "POST", json: { speed, pause_on: pauseYellow ? "yellow" : null } })); void refresh(); }
    catch (e) { setT({ ...t, last_error: e instanceof Error ? e.message : "ticker error" }); }
  };
  const btn = (speed: number, label: React.ReactNode) => (
    <button key={speed} onClick={() => void set(speed)} aria-pressed={t.speed === speed}
      className={cn("rounded-md px-2 py-1 text-xs font-semibold tabular-nums", t.speed === speed ? "bg-primary text-white" : "bg-white text-navy hover:bg-slate-100")}>{label}</button>
  );
  return (
    <div ref={bar} className="no-print fixed bottom-[5.5rem] right-3 z-30 sm:bottom-3 flex max-w-[calc(100vw-12rem)] flex-wrap items-center gap-1.5 rounded-xl border border-line bg-white/95 px-3 py-2 shadow-lg" data-testid="replay-bar">
      <span className="hidden text-xs text-muted md:inline">Replay time</span>
      <span className="font-mono text-sm tabular-nums text-navy">{t.cursor ?? "—"}</span>
      {btn(0, <Pause className="h-3.5 w-3.5" />)}
      {btn(60, "×60")}
      {btn(600, "×600")}
      {btn(6000, <span className="inline-flex items-center gap-0.5"><FastForward className="h-3 w-3" />×6000</span>)}
      <label className="flex items-center gap-1 text-xs text-muted"><input type="checkbox" checked={pauseYellow} onChange={(e) => setPauseYellow(e.target.checked)} /> stop at yellow</label>
      {t.stopped_reason && !t.speed && <span className="text-xs text-warn-ink">{t.stopped_reason}</span>}
      {t.last_error && <span className="text-xs text-crit-ink">{t.last_error}</span>}
      <span className="hidden text-[10px] text-muted xl:inline">historical SCADA replay</span>
    </div>
  );
}
