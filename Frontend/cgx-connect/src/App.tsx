import { Suspense, lazy, useEffect } from "react";
import { useStore, roleHome } from "@/store/useStore";
import { go, parse, useHash } from "@/lib/router";
import { AppShell, AssistantDrawer, TechShell } from "@/components/layout/Shell";
import { DemoPanel } from "@/components/layout/DemoPanel";
import { ReplayBar } from "@/components/layout/ReplayBar";
import { Toasts, CardSkeleton } from "@/components/common/bits";
import { IncomingCallOverlay } from "@/components/common/call";
import { isLive, config } from "@/config";
import { ErrorState } from "@/components/common/bits";

const SeniorDashboard = lazy(() => import("@/pages/senior/Dashboard"));
const Turbines = lazy(() => import("@/pages/senior/Turbines"));
const TurbineDetail = lazy(() => import("@/pages/senior/TurbineDetail"));
const Predictive = lazy(() => import("@/pages/senior/Predictive"));
const Optimization = lazy(() => import("@/pages/senior/Optimization"));
const Technicians = lazy(() => import("@/pages/senior/Technicians"));
const Reports = lazy(() => import("@/pages/senior/Reports"));
const Engine = lazy(() => import("@/pages/senior/Engine"));
const AssistantPage = lazy(() => import("@/pages/Assistant"));
const ExecDashboard = lazy(() => import("@/pages/exec/Dashboard"));
const Financial = lazy(() => import("@/pages/exec/Financial"));
const Assets = lazy(() => import("@/pages/exec/Assets"));
const TechHome = lazy(() => import("@/pages/tech/Home"));
const TechTask = lazy(() => import("@/pages/tech/Task"));

const Fallback = () => (
  <div className="page"><div className="grid gap-4 md:grid-cols-2"><CardSkeleton /><CardSkeleton /></div></div>
);

function Routes() {
  const hash = useHash();
  const r = parse(hash);
  if (r.area === "senior") {
    switch (r.page) {
      case "turbines": return r.param ? <TurbineDetail id={r.param} /> : <Turbines />;
      case "predictive": return <Predictive />;
      case "optimization": return <Optimization />;
      case "technicians": return <Technicians />;
      case "reports": return <Reports />;
      case "engine": return <Engine />;
      case "assistant": return <AssistantPage role="senior" />;
      default: return <SeniorDashboard />;
    }
  }
  if (r.area === "exec") {
    switch (r.page) {
      case "financial": return <Financial />;
      case "assets": return <Assets />;
      case "assistant": return <AssistantPage role="executive" />;
      default: return <ExecDashboard />;
    }
  }
  switch (r.page) {
    case "task": return <TechTask />;
    case "assistant": return <AssistantPage role="technician" />;
    default: return <TechHome />;
  }
}

export default function App() {
  const hash = useHash();
  const role = useStore((s) => s.role);
  const setRole = useStore((s) => s.setRole);
  const area = parse(hash).area;

  // keep role and route in sync (deep links set the role; role switcher sets the route)
  useEffect(() => {
    if (!window.location.hash) go(roleHome.senior);
    const want = area === "exec" ? "executive" : area === "tech" ? "technician" : "senior";
    if (want !== role) setRole(want);
  }, [area]); // eslint-disable-line react-hooks/exhaustive-deps

  // live mode: poll the backend snapshot; route the signed-in user to their role's home
  const loaded = useStore((s) => s.loaded);
  const loadError = useStore((s) => s.loadError);
  const meRole = useStore((s) => s.meRole);
  const refresh = useStore((s) => s.refresh);
  const demoAuth = useStore((s) => s.demoAuth);
  useEffect(() => {
    if (!isLive) return;
    void refresh();
    const t = setInterval(() => void refresh(), config.pollMs);
    return () => clearInterval(t);
  }, [refresh]);
  useEffect(() => {
    // production auth: the backend decides the role. Demo auth: the role switcher / route decides (not authentication).
    if (isLive && !demoAuth && meRole && meRole !== role) { setRole(meRole); go(roleHome[meRole]); }
  }, [meRole, demoAuth]); // eslint-disable-line react-hooks/exhaustive-deps

  const Shell = area === "tech" ? TechShell : AppShell;
  if (isLive && !loaded) return <div className="page"><div className="grid gap-4 md:grid-cols-2"><CardSkeleton /><CardSkeleton /></div></div>;
  if (isLive && loadError && !useStore.getState().fleet.length && !useStore.getState().technicians.length)
    return <div className="page"><ErrorState error={new Error(loadError)} onRetry={() => void refresh()} /><p className="mt-3 text-xs text-muted">Backend: {config.apiBase}/snapshot</p></div>;
  return (
    <>
      <Shell>
        <Suspense fallback={<Fallback />}><Routes /></Suspense>
      </Shell>
      {(!isLive || demoAuth) && <DemoPanel />}
      {isLive && demoAuth && <ReplayBar />}
      <AssistantDrawer />
      <Toasts />
      {area === "tech" && <IncomingCallOverlay />}
    </>
  );
}
