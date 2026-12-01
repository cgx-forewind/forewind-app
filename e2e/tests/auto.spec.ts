/**
 * Autonomous ("Auto") workflows of the Demo panel, exercised in the real browser against the real engine.
 * Sensor data and alerts are the trained models' output on the historical replay; technician answers and calls are
 * the engine's SIMULATED ones (no telephony exists). Nothing here forces an alert or bypasses the safety checklist.
 */
import { expect, test, type Page } from "@playwright/test";

const API = (process.env.FOREWIND_URL ?? "http://127.0.0.1:8787") + "/api";
const H = (role: string, tech?: string) => ({ "x-demo-role": role, "content-type": "application/json", ...(tech ? { "x-demo-tech": tech } : {}) });
const SENIOR = H("senior");

type Json = any; // eslint-disable-line @typescript-eslint/no-explicit-any

async function get(page: Page, path: string, headers = SENIOR): Promise<Json> {
  const r = await page.request.get(API + path, { headers });
  expect(r.ok(), `GET ${path} → ${r.status()}`).toBeTruthy();
  return r.json();
}
async function post(page: Page, path: string, body: unknown = {}, headers = SENIOR) {
  return page.request.post(API + path, { headers, data: body });
}
const snap = (page: Page, headers = SENIOR) => get(page, "/engine/snapshot", headers);
const tasks = async (page: Page) => (await get(page, "/tasks?limit=200")).items as Json[];
const calls = (page: Page) => get(page, "/agent/calls") as Promise<Json[]>;
const plans = async (page: Page) => (await get(page, "/maintenance/plans?limit=200")).items as Json[];
const alerts = async (page: Page) => (await get(page, "/alerts?limit=200")).items as Json[];

async function scenarioAvailable(page: Page, id: string) {
  const sc = (await get(page, "/demo/scenarios")).scenarios.find((s: Json) => s.id === id);
  return sc?.available ? null : `scenario '${id}' not available: ${sc?.reason}`;
}

/** Records every engine command the page sends (not the snapshot polling) plus console/page errors. */
function watch(page: Page) {
  const reqs: { method: string; path: string; role: string; body: string; status: number }[] = [];
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("response", (r) => {
    const u = r.url();
    if (!u.includes("/api/") || r.request().method() !== "POST") return;
    reqs.push({ method: "POST", path: u.replace(/.*\/api/, ""), role: r.request().headers()["x-demo-role"] ?? "", body: r.request().postData() ?? "", status: r.status() });
  });
  return { reqs, errors, failed: () => reqs.filter((r) => r.status >= 400), sent: () => reqs.map((r) => `${r.path} ${r.body}`) };
}

async function openPanel(page: Page) {
  const panel = page.getByRole("region", { name: "Demo controls" });
  if (!(await panel.isVisible().catch(() => false))) await page.getByRole("button", { name: "Open demo controls" }).click();
  await expect(panel).toBeVisible();
  return panel;
}

/** Senior / executive / owning technician must describe the same incident; other technicians see nothing of it. */
async function expectRolesInSync(page: Page, where: string) {
  const s = await snap(page);
  const e = await snap(page, H("executive"));
  expect(e.scenario, where).toEqual(s.scenario);
  expect(e.assignment?.id ?? null, where).toBe(s.assignment?.id ?? null);
  expect(e.assignment?.status ?? null, where).toBe(s.assignment?.status ?? null);
  expect(e.call?.status ?? null, where).toBe(s.call?.status ?? null);
  expect(e.jobs.map((j: Json) => j.status), where).toEqual(s.jobs.map((j: Json) => j.status));
  const owner = s.assignment && s.assignment.status !== "declined" ? s.assignment.techId : null; // escalated / cancelled → nobody owns it
  const ringing = s.call?.status === "ringing" ? s.call.attempts[s.call.attempts.length - 1].techId : null;
  for (const t of await get(page, "/technicians")) {
    const v = await snap(page, H("technician", t.id));
    expect(v.technicians.map((x: Json) => x.id), where).toEqual([t.id]);
    expect(v.jobs, where).toEqual([]);
    if (t.id === owner) {
      expect(v.assignment?.id, `${where}: owner view`).toBe(s.assignment.id);
      expect(v.assignment?.status, `${where}: owner view`).toBe(s.assignment.status);
      expect(v.scenario, where).toEqual(s.scenario);
    } else {
      expect(v.assignment, `${where}: ${t.id} must not see ${owner}'s task`).toBeNull();
      if (t.id !== ringing) expect(v.call, `${where}: ${t.id} must not see the call`).toBeNull();
    }
    if (t.id === ringing) expect(v.call?.status, `${where}: callee sees the call`).toBe("ringing");
  }
  return s;
}

test.beforeEach(async ({ page }) => {
  expect((await post(page, "/demo/reset")).ok()).toBeTruthy();
});

test("inventory: the Demo panel exposes every automatic control and locks the manual ones during an auto-run", async ({ page }) => {
  await page.goto("/#/senior/dashboard");
  const panel = await openPanel(page);
  for (const name of ["Auto: yellow", "Auto: red", "+6 h", "+1 day", "+3 days", "Accept", "Decline→2nd", "No reply"])
    await expect(panel.getByRole("button", { name, exact: true })).toBeEnabled();
  const steps = [/Start healthy-operation replay/, /Replay 24 h of the anomaly event/, /Advance until model raises yellow/, /Display optimized windows/, /Approve maintenance/,
    /Simulate technician dispatch/, /Advance until model raises red/, /Complete maintenance/, /Show updated executive financials/, /Reset demonstration/];
  for (const name of steps) await expect(panel.getByRole("button", { name })).toBeEnabled();
  await expect(panel.getByRole("button", { name: "Stop auto-run" })).toHaveCount(0);
  await expect(panel).toContainText("Historical replay · real sensor data");
  await expect(panel).toContainText(/Technician responses, calls, prices and costs are\s*simulated/);

  await panel.getByRole("button", { name: "Auto: yellow", exact: true }).click();
  await expect(panel.getByRole("button", { name: "Stop auto-run" })).toBeVisible();
  for (const name of ["Auto: yellow", "Auto: red", "+6 h", "Accept", "No reply"]) await expect(panel.getByRole("button", { name, exact: true })).toBeDisabled();
  for (const name of steps) await expect(panel.getByRole("button", { name })).toBeDisabled();
  await panel.getByRole("button", { name: "Stop auto-run" }).click();
  await expect(panel.getByRole("button", { name: "Auto: yellow", exact: true })).toBeEnabled();
});

test("Stop auto-run halts the chain; restarting immediately never resumes the stopped run", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "red")), "red replay unavailable");
  const w = watch(page);
  await page.goto("/#/senior/dashboard");
  const panel = await openPanel(page);

  // (a) stop → nothing further is sent once the in-flight step has settled
  await panel.getByRole("button", { name: "Auto: yellow", exact: true }).click();
  await expect.poll(() => w.reqs.length, { timeout: 30_000 }).toBeGreaterThan(0); // healthy replay started (step 1 done)
  await panel.getByRole("button", { name: "Stop auto-run" }).click();
  await page.waitForTimeout(9_000);
  const settled = w.reqs.length;
  await page.waitForTimeout(9_000);
  expect(w.reqs.length, `requests after stop: ${w.sent().slice(settled).join(" | ")}`).toBe(settled);
  expect(w.sent().some((x) => x.includes("/plans/approve") || x.includes("simulate"))).toBe(false);
  expect(await tasks(page)).toEqual([]);

  // (b) stop during the first step, start the OTHER auto-run at once: only the new chain may act
  await post(page, "/demo/reset");
  w.reqs.length = 0;
  await panel.getByRole("button", { name: "Auto: yellow", exact: true }).click();
  await panel.getByRole("button", { name: "Stop auto-run" }).click();
  await panel.getByRole("button", { name: "Auto: red", exact: true }).click();
  await expect.poll(async () => (await snap(page)).scenario.phase, { timeout: 120_000, intervals: [1000] }).toBe("completed");
  await expect(panel.getByRole("button", { name: "Stop auto-run" })).toHaveCount(0, { timeout: 30_000 });
  const sent = w.sent();
  expect(sent.filter((x) => x.includes('"scenario_id":"yellow"') || x.includes('"hours":24') || x.includes("/plans/approve")), sent.join(" | ")).toEqual([]);
  expect(sent.filter((x) => x.includes('"scenario_id":"red"')).length).toBe(1);
  expect(sent.filter((x) => x.includes('"until":"red"')).length).toBe(1);
  const s = await snap(page);
  expect(s.scenario.kind).toBe("red");
  expect((await calls(page)).length).toBe(1);
  expect((await tasks(page)).length).toBe(1);
  expect(w.failed(), JSON.stringify(w.failed())).toEqual([]);
});

test("Auto: yellow runs alert → senior approval → dispatch → safety clearance → completion without a manual step", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "yellow")), "yellow replay unavailable");
  const w = watch(page);
  await page.goto("/#/senior/dashboard");
  const panel = await openPanel(page);
  await panel.getByRole("button", { name: "Auto: yellow", exact: true }).click();

  // the model raises the alert; the plan waits for the senior — nothing is dispatched yet
  await expect.poll(async () => (await snap(page)).scenario.phase, { timeout: 90_000, intervals: [300] }).toBe("proposed");
  const before = await snap(page);
  expect(before.approval).toBe("pending");
  expect(before.assignment).toBeNull();
  if (!w.sent().some((x) => x.includes("/plans/approve"))) expect(await tasks(page)).toEqual([]);

  await expect(page).toHaveURL(/#\/exec\/financial/, { timeout: 120_000 });
  await expect(panel.getByRole("button", { name: "Stop auto-run" })).toHaveCount(0, { timeout: 30_000 });
  await expect(panel.getByRole("button", { name: "Auto: yellow", exact: true })).toBeEnabled();

  // exact command sequence the auto-run sent, in order, each exactly once
  const sent = w.sent();
  const order = ['/demo/start {"scenario_id":"healthy"}', '/demo/start {"scenario_id":"yellow"}', '/demo/advance {"hours":24}', '/demo/advance {"until":"yellow"}', "/engine/plans/approve",
    '/demo/advance {"simulate":"tech_accept"}', '/demo/advance {"simulate":"tech_travel"}', '/demo/advance {"simulate":"tech_arrive"}', '/demo/advance {"simulate":"tech_clear"}',
    '/demo/advance {"simulate":"tech_start"}', '/demo/advance {"simulate":"tech_complete"}'];
  expect(sent.map((x) => order.find((o) => x.startsWith(o)) ?? x), sent.join(" | ")).toEqual(order);
  expect(w.failed(), JSON.stringify(w.failed())).toEqual([]);
  expect(w.reqs.find((r) => r.path === "/engine/plans/approve")?.role).toBe("senior");

  const s = await expectRolesInSync(page, "auto yellow finished");
  expect(s.scenario.kind).toBe("yellow");
  expect(s.scenario.phase).toBe("completed");
  expect(s.dataMode.focusTurbineId).toBe(s.scenario.turbineId);
  const ts = await tasks(page);
  expect(ts.length).toBe(1);
  const hist = ts[0].history.map((h: Json) => h.to);
  expect(hist.slice(0, 5)).toEqual(["proposed", "awaiting_approval", "approved", "assigned", "awaiting_response"]);
  const notes = ts[0].history.map((h: Json) => h.note);
  expect(notes.indexOf("safety clearance confirmed")).toBeGreaterThan(hist.indexOf("arrived"));
  expect(notes.indexOf("safety clearance confirmed")).toBeLessThan(hist.indexOf("in_progress"));
  expect(ts[0].history.find((h: Json) => h.to === "approved").actor).toBe("demo-senior@forewind.local");
  const focusAlerts = (await alerts(page)).filter((a: Json) => a.turbine_id === s.scenario.turbineId);
  expect(focusAlerts.map((a: Json) => [a.level, a.status])).toEqual([["yellow", "resolved"]]);
  expect((await plans(page)).filter((p: Json) => p.turbine_id === s.scenario.turbineId).map((p: Json) => p.status)).toEqual(["approved"]);
  expect(await calls(page)).toEqual([]);
  expect(s.jobs.map((j: Json) => [j.kind, j.status])).toEqual([["planned", "completed"]]);

  // every role's page shows the same finished job
  await expect(page.getByText(/Planned intervention/).first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("Realised").first()).toBeVisible();
  await page.goto("/#/senior/engine");
  await expect(page.getByText("Final maintenance report generated")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("Safety clearance confirmed on site")).toBeVisible();
  await page.goto("/#/tech/task");
  await expect(page.getByText("Maintenance completed").first()).toBeVisible({ timeout: 20_000 });
  expect(w.errors, w.errors.join("\n")).toEqual([]);
});

test("Auto: red runs emergency dispatch (decline → next candidate accepts) → clearance → completion", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "red")), "red replay unavailable");
  const w = watch(page);
  await page.goto("/#/senior/dashboard");
  const panel = await openPanel(page);
  await panel.getByRole("button", { name: "Auto: red", exact: true }).click();

  // the technician view shows the simulated call while the run is on that step
  const dialog = page.getByRole("dialog", { name: /Incoming emergency call \(simulated\)/ });
  await expect(dialog).toBeVisible({ timeout: 90_000 });
  await expect(dialog).toContainText("Simulated call — no real telephony");

  await expect(page).toHaveURL(/#\/exec\/dashboard/, { timeout: 120_000 });
  await expect(panel.getByRole("button", { name: "Stop auto-run" })).toHaveCount(0, { timeout: 30_000 });
  const sent = w.sent();
  const order = ['/demo/start {"scenario_id":"healthy"}', '/demo/start {"scenario_id":"red"}', '/demo/advance {"until":"red"}', '/demo/advance {"simulate":"call_decline"}',
    '/demo/advance {"simulate":"call_accept"}', '/demo/advance {"simulate":"tech_travel"}', '/demo/advance {"simulate":"tech_arrive"}', '/demo/advance {"simulate":"tech_clear"}',
    '/demo/advance {"simulate":"tech_start"}', '/demo/advance {"simulate":"tech_complete"}'];
  expect(sent.map((x) => order.find((o) => x.startsWith(o)) ?? x), sent.join(" | ")).toEqual(order);
  expect(w.failed(), JSON.stringify(w.failed())).toEqual([]);

  const s = await expectRolesInSync(page, "auto red finished");
  expect(s.scenario.kind).toBe("red");
  expect(s.scenario.phase).toBe("completed");
  const cs = await calls(page);
  expect(cs.length).toBe(1);
  expect(cs[0].simulated).toBe(true);
  expect(cs[0].attempts.map((a: Json) => a.outcome)).toEqual(["declined", "answered"]);
  expect(cs[0].attempts.map((a: Json) => a.techId)).toEqual(cs[0].queue.slice(0, 2));
  const ts = await tasks(page);
  expect(ts.length).toBe(1);
  expect(ts[0].kind).toBe("emergency");
  expect(ts[0].technician_id).toBe(cs[0].queue[1]);
  const hist = ts[0].history.map((h: Json) => h.to);
  const notes = ts[0].history.map((h: Json) => h.note);
  expect(notes.indexOf("safety clearance confirmed")).toBeGreaterThan(-1);
  expect(notes.indexOf("safety clearance confirmed")).toBeLessThan(hist.indexOf("in_progress"));
  expect(s.jobs.map((j: Json) => [j.kind, j.status])).toEqual([["emergency", "completed"]]);
  expect((await alerts(page)).filter((a: Json) => a.turbine_id === s.scenario.turbineId && a.level === "red").length).toBe(1);

  await page.goto("/#/senior/engine");
  await expect(page.getByText("Final maintenance report generated")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(/Assignment accepted by .* \(simulated emergency call\)/)).toBeVisible();
  expect(w.errors, w.errors.join("\n")).toEqual([]);
});

/** Click-through mode: waits until the panel offers `label` as the next step, then presses "Next step". */
async function nextStep(page: Page, label: RegExp) {
  const panel = page.getByRole("region", { name: "Demo controls" });
  await expect(panel.getByText(label)).toBeVisible({ timeout: 90_000 });
  await panel.getByRole("button", { name: "Next step" }).click();
}

test("click-through: Auto: yellow sends the same steps only on 'Next step' and never switches the view itself", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "yellow")), "yellow replay unavailable");
  const w = watch(page);
  await page.goto("/#/senior/predictive");
  const panel = await openPanel(page);
  await panel.getByRole("switch", { name: /Click through the Auto runs/ }).click();
  await panel.getByRole("button", { name: "Auto: yellow", exact: true }).click();

  // the first step runs with the click; then nothing happens until the presenter presses Next
  await expect(panel.getByText(/Next: Replay 24 h of the anomaly event/)).toBeVisible({ timeout: 60_000 });
  await expect(panel).toContainText("step 2 of 7");
  await page.waitForTimeout(7_000);
  expect(w.sent()).toEqual(['/demo/start {"scenario_id":"healthy"}']);
  await expect(page).toHaveURL(/#\/senior\/predictive/);
  for (const name of ["Auto: yellow", "+6 h", "Accept"]) await expect(panel.getByRole("button", { name, exact: true })).toBeDisabled();

  await nextStep(page, /Next: Replay 24 h/);
  await nextStep(page, /Next: Advance until the model raises yellow/);
  await nextStep(page, /Next: Display optimized windows/);
  await expect(panel.getByText(/Next: Senior approves the plan/)).toBeVisible({ timeout: 90_000 });
  expect((await snap(page)).approval).toBe("pending");
  expect(await tasks(page)).toEqual([]);
  await expect(panel.getByRole("button", { name: "Senior · Optimization" })).toBeVisible(); // suggestion only
  await expect(page).toHaveURL(/#\/senior\/predictive/);

  // the presenter switches to the technician themself; the approval is then played by the demo control (simulated senior)
  await page.evaluate(() => { window.location.hash = "#/tech/task"; });
  await expect(page.getByText("No task assigned")).toBeVisible({ timeout: 20_000 });
  await nextStep(page, /Next: Senior approves the plan/);
  await expect(page.getByRole("button", { name: "Accept" }).first()).toBeVisible({ timeout: 30_000 }); // the offer reaches the open technician page
  // the showcase start point gives the optimiser a real choice: several eligible windows, the cheapest far below the dearest
  const el = (await snap(page)).windows.filter((x: Json) => x.eligible).map((x: Json) => x.lostRevenue as number);
  expect(el.length).toBeGreaterThanOrEqual(5);
  expect(Math.min(...el) * 10).toBeLessThan(Math.max(...el));

  // with the panel closed the next step stays one click away
  await panel.getByRole("button", { name: "Close demo controls" }).click();
  await page.getByRole("button", { name: /Next: Technician accepts and travels/ }).click();
  await expect.poll(async () => (await snap(page)).assignment?.status, { timeout: 30_000 }).toBe("travelling");
  await openPanel(page);
  await nextStep(page, /Next: Arrival, safety clearance, completion/);
  await expect(panel.getByText("Scenario complete")).toBeVisible({ timeout: 60_000 });
  await panel.getByRole("button", { name: "Executive · Financial" }).click(); // the suggested view opens only on request
  await expect(page).toHaveURL(/#\/exec\/financial/);
  await panel.getByRole("button", { name: "Finish" }).click();
  await expect(panel.getByRole("button", { name: "Stop auto-run" })).toHaveCount(0);
  await expect(panel.getByRole("button", { name: "Auto: yellow", exact: true })).toBeEnabled();

  const sent = w.sent().filter((x) => !x.startsWith("/engine/notices")); // opening a page may mark notices read
  const order = ['/demo/start {"scenario_id":"healthy"}', '/demo/start {"scenario_id":"yellow"}', '/demo/advance {"hours":24}', '/demo/advance {"until":"yellow"}',
    '/demo/advance {"simulate":"approve"}', '/demo/advance {"simulate":"tech_accept"}', '/demo/advance {"simulate":"tech_travel"}', '/demo/advance {"simulate":"tech_arrive"}',
    '/demo/advance {"simulate":"tech_clear"}', '/demo/advance {"simulate":"tech_start"}', '/demo/advance {"simulate":"tech_complete"}'];
  expect(sent.map((x) => order.find((o) => x.startsWith(o)) ?? x), sent.join(" | ")).toEqual(order);
  expect(w.failed(), JSON.stringify(w.failed())).toEqual([]);
  const s = await expectRolesInSync(page, "click-through yellow finished");
  expect(s.scenario.phase).toBe("completed");
  expect((await tasks(page)).length).toBe(1);
  expect(w.errors, w.errors.join("\n")).toEqual([]);
});

test("click-through: steps done by hand in the app advance the run without 'Next step'", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "yellow")), "yellow replay unavailable");
  const w = watch(page);
  await page.goto("/#/senior/dashboard");
  const panel = await openPanel(page);
  await panel.getByRole("switch", { name: /Click through the Auto runs/ }).click();
  await panel.getByRole("button", { name: "Auto: yellow", exact: true }).click();
  await nextStep(page, /Next: Replay 24 h/);
  await nextStep(page, /Next: Advance until the model raises yellow/);
  await nextStep(page, /Next: Display optimized windows/);
  await expect(panel.getByText(/Next: Senior approves the plan/)).toBeVisible({ timeout: 90_000 });

  // the senior approves on the Optimization page → the panel moves to the dispatch step by itself
  expect((await post(page, "/engine/plans/approve", { windowId: (await snap(page)).selectedWindowId })).status()).toBe(204);
  await expect(panel.getByText(/Next: Technician accepts and travels/)).toBeVisible({ timeout: 30_000 });
  // the technician accepts and sets off in the Technician view → the panel moves to the completion step by itself
  await panel.getByRole("button", { name: "Technician · Task" }).click();
  await page.getByRole("button", { name: "Accept", exact: true }).and(page.locator(":enabled")).click(); // the task's button, not the panel's locked "Accept"
  await page.getByRole("button", { name: /Mark as travelling/ }).click();
  await expect(panel.getByText(/Next: Arrival, safety clearance, completion/)).toBeVisible({ timeout: 30_000 });
  await nextStep(page, /Next: Arrival, safety clearance, completion/);
  await expect(panel.getByText("Scenario complete")).toBeVisible({ timeout: 60_000 });
  const sent = w.sent().filter((x) => x.startsWith("/demo/advance") && x.includes("simulate"));
  expect(sent.map((x) => x.replace(/.*"simulate":"(\w+)".*/, "$1")), sent.join(" | ")).toEqual(["tech_arrive", "tech_clear", "tech_start", "tech_complete"]);
  expect(w.failed(), JSON.stringify(w.failed())).toEqual([]);
  expect((await tasks(page)).length).toBe(1);
});

test("click-through: Auto: red — the presenter answers the call in the technician view; the run skips that step and Stop ends a waiting run", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "red")), "red replay unavailable");
  const w = watch(page);
  await page.goto("/#/senior/engine");
  const panel = await openPanel(page);
  await panel.getByRole("switch", { name: /Click through the Auto runs/ }).click();

  // Stop while the run waits for a click: nothing more is sent and the controls unlock
  await panel.getByRole("button", { name: "Auto: red", exact: true }).click();
  await expect(panel.getByText(/Next: Advance until the model raises red/)).toBeVisible({ timeout: 60_000 });
  await panel.getByRole("button", { name: "Stop auto-run" }).click();
  await expect(panel.getByRole("button", { name: "Next step" })).toHaveCount(0);
  await expect(panel.getByRole("button", { name: "Auto: red", exact: true })).toBeEnabled();
  await page.waitForTimeout(3_000);
  expect(w.sent()).toEqual(['/demo/start {"scenario_id":"healthy"}']);

  w.reqs.length = 0;
  await panel.getByRole("button", { name: "Auto: red", exact: true }).click();
  await nextStep(page, /Next: Advance until the model raises red/);
  await expect(panel.getByText(/Next: Emergency call: 1st declines, 2nd accepts/)).toBeVisible({ timeout: 90_000 });
  await expect(page).toHaveURL(/#\/senior\/engine/);
  await panel.getByRole("button", { name: "Technician · Home" }).click();
  await page.getByRole("button", { name: "Answer call" }).click(); // by hand, as the technician
  await expect.poll(async () => (await snap(page)).call?.status, { timeout: 30_000 }).toBe("connected");
  // answered by hand → the run moves on by itself: no click on "Next step", no second call command
  await nextStep(page, /Next: Arrival, safety clearance, completion/);
  await expect(panel.getByText("Scenario complete")).toBeVisible({ timeout: 60_000 });
  await panel.getByRole("button", { name: "Finish" }).click();

  const sent = w.sent().filter((x) => !x.startsWith("/engine/notices"));
  const order = ['/demo/start {"scenario_id":"healthy"}', '/demo/start {"scenario_id":"red"}', '/demo/advance {"until":"red"}', "/engine/calls/respond",
    '/demo/advance {"simulate":"tech_travel"}', '/demo/advance {"simulate":"tech_arrive"}', '/demo/advance {"simulate":"tech_clear"}',
    '/demo/advance {"simulate":"tech_start"}', '/demo/advance {"simulate":"tech_complete"}'];
  expect(sent.map((x) => order.find((o) => x.startsWith(o)) ?? x), sent.join(" | ")).toEqual(order);
  expect(w.failed(), JSON.stringify(w.failed())).toEqual([]);
  const cs = await calls(page);
  expect(cs.length).toBe(1);
  expect(cs[0].attempts.map((a: Json) => a.outcome)).toEqual(["answered"]);
  expect((await snap(page)).scenario.phase).toBe("completed");
});

test("manual steps: a yellow alert is not dispatched before approval; double clicks create no duplicates", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "yellow")), "yellow replay unavailable");
  const w = watch(page);
  await page.goto("/#/senior/dashboard");
  const panel = await openPanel(page);
  await panel.getByRole("button", { name: /Advance until model raises yellow/ }).click();
  await expect(page.getByText("Yellow alert raised by the model")).toBeVisible({ timeout: 60_000 });
  let s = await expectRolesInSync(page, "yellow proposed");
  const focus = s.scenario.turbineId;
  expect(s.scenario.phase).toBe("proposed");
  expect(await tasks(page)).toEqual([]);

  // step 3 again (double processing of the same alert) and step 4 while a plan is pending: nothing is duplicated
  await panel.getByRole("button", { name: /Advance until model raises yellow/ }).click();
  await expect.poll(() => w.sent().filter((x) => x.includes('"until":"yellow"')).length, { timeout: 30_000 }).toBe(2);
  await panel.getByRole("button", { name: /Display optimized windows/ }).click();
  await page.waitForTimeout(1500);
  expect((await alerts(page)).filter((a: Json) => a.turbine_id === focus).length).toBe(1);
  expect((await plans(page)).filter((p: Json) => p.turbine_id === focus).length).toBe(1);

  // dispatch / completion before approval: refused, and the technician has nothing
  await panel.getByRole("button", { name: /Simulate technician dispatch/ }).click();
  await expect(page.getByText("No active task to act on.")).toBeVisible({ timeout: 20_000 });
  await panel.getByRole("button", { name: /Complete maintenance/ }).click();
  await expect(page.getByText("No maintenance in progress")).toBeVisible({ timeout: 20_000 });
  expect(await tasks(page)).toEqual([]);
  await page.goto("/#/tech/task");
  await expect(page.getByText("No task assigned")).toBeVisible({ timeout: 20_000 });
  s = await snap(page);
  for (const h of [H("executive"), H("technician"), H("technician", "T-01")])
    expect((await post(page, "/engine/plans/approve", { windowId: s.selectedWindowId }, h)).status()).toBe(403);
  expect(await tasks(page)).toEqual([]);

  // approve twice in a row (double click) → one task, one job
  await page.goto("/#/senior/optimization");
  await expect(page.getByText("Approval required").first()).toBeVisible({ timeout: 20_000 });
  await openPanel(page);
  await panel.getByRole("button", { name: /Approve maintenance/ }).dblclick();
  await expect.poll(async () => (await tasks(page)).length, { timeout: 30_000 }).toBe(1);
  await expect.poll(() => w.sent().filter((x) => x.includes("/plans/approve")).length, { timeout: 30_000 }).toBeGreaterThanOrEqual(1);
  await page.waitForTimeout(2000);
  s = await expectRolesInSync(page, "yellow approved");
  expect((await tasks(page)).length).toBe(1);
  expect(s.jobs.length).toBe(1);
  expect(s.assignment.status).toBe("offered");

  // step 6 twice, then step 9: one task all the way, clearance recorded before the start
  await panel.getByRole("button", { name: /Simulate technician dispatch/ }).click();
  await expect.poll(async () => (await snap(page)).assignment.status, { timeout: 30_000 }).toBe("travelling");
  await expectRolesInSync(page, "yellow travelling");
  await panel.getByRole("button", { name: /Simulate technician dispatch/ }).click();
  await page.waitForTimeout(1500);
  expect((await snap(page)).assignment.status).toBe("travelling");
  await panel.getByRole("button", { name: /Complete maintenance/ }).click();
  await expect.poll(async () => (await snap(page)).scenario.phase, { timeout: 30_000 }).toBe("completed");
  s = await expectRolesInSync(page, "yellow completed");
  const ts = await tasks(page);
  expect(ts.length).toBe(1);
  expect(ts[0].history.filter((h: Json) => h.to === "accepted").length).toBe(1);
  expect(ts[0].history.map((h: Json) => h.note)).toContain("safety clearance confirmed");
  expect(s.jobs.map((j: Json) => j.status)).toEqual(["completed"]);
});

test("step 8 'No reply': three unanswered simulated calls, then escalation — further clicks dial nobody", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "red")), "red replay unavailable");
  const w = watch(page);
  await page.goto("/#/senior/engine");
  const panel = await openPanel(page);
  await panel.getByRole("button", { name: /Advance until model raises red/ }).click();
  await expect(page.getByText("Red alert raised by the model")).toBeVisible({ timeout: 60_000 });
  let s = await expectRolesInSync(page, "red ringing");
  expect(s.call.status).toBe("ringing");
  expect(s.windows).toEqual([]);
  const queue: string[] = (await calls(page))[0].queue;
  expect(queue.length).toBeGreaterThanOrEqual(1);
  expect(queue.length).toBeLessThanOrEqual(3);

  await panel.getByRole("button", { name: "No reply", exact: true }).click();
  await expect.poll(async () => (await snap(page)).call.status, { timeout: 30_000 }).toBe("escalated");
  await expect(page.getByText(/Escalated — automated dispatch stopped, manual control required/)).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("Escalated — dispatch stopped")).toBeVisible();
  s = await expectRolesInSync(page, "red escalated");
  expect(s.scenario.phase).toBe("escalated");
  expect(s.call.attempts.map((a: Json) => a.outcome)).toEqual(queue.map(() => "no_answer"));
  expect(s.call.attempts.map((a: Json) => a.techId)).toEqual(queue);
  expect(s.jobs).toEqual([]);
  expect((await tasks(page))[0].state).toBe("escalated");

  // pressing the call buttons again must not place a 4th call or start a second dispatch
  const n = w.reqs.length;
  await panel.getByRole("button", { name: "No reply", exact: true }).click();
  await panel.getByRole("button", { name: "Accept", exact: true }).click();
  await panel.getByRole("button", { name: "Decline→2nd", exact: true }).click();
  await expect.poll(() => w.reqs.length, { timeout: 30_000 }).toBeGreaterThanOrEqual(n + 3);
  await page.waitForTimeout(2000);
  expect(w.reqs.slice(n).every((r) => r.status === 409), JSON.stringify(w.reqs.slice(n))).toBe(true);
  const cs = await calls(page);
  expect(cs.length).toBe(1);
  expect(cs[0].attempts.length).toBe(queue.length);
  expect(cs[0].status).toBe("escalated");
  expect((await tasks(page)).length).toBe(1);
  await page.goto("/#/tech/home");
  await expect(page.getByText("Availability").first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("dialog", { name: /Incoming emergency call/ })).toHaveCount(0);
});

test("step 8 'Accept' and 'Decline→2nd': one call, one task; start stays locked until the on-site checklist", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "red")), "red replay unavailable");
  await page.goto("/#/senior/engine");
  const panel = await openPanel(page);

  await panel.getByRole("button", { name: /Advance until model raises red/ }).click();
  await expect.poll(async () => (await snap(page)).call?.status, { timeout: 60_000 }).toBe("ringing");
  await panel.getByRole("button", { name: "Accept", exact: true }).dblclick(); // double click → still one acceptance
  await expect.poll(async () => (await snap(page)).call.status, { timeout: 30_000 }).toBe("connected");
  await page.waitForTimeout(1500);
  let s = await expectRolesInSync(page, "red accepted");
  expect(s.call.attempts.map((a: Json) => a.outcome)).toEqual(["answered"]);
  expect(s.assignment.status).toBe("accepted");
  expect(s.jobs.length).toBe(1);
  expect((await calls(page)).length).toBe(1);
  expect((await tasks(page)).length).toBe(1);

  // technician UI: no way to start before arrival + full checklist
  await page.goto("/#/tech/task");
  await page.getByRole("button", { name: "Open task" }).click().catch(() => undefined); // dismiss the connected-call overlay if shown
  await expect(page.getByRole("button", { name: /Mark as travelling/ })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("button", { name: /Start maintenance/ })).toHaveCount(0);
  const a = s.assignment;
  const me = H("technician", a.techId);
  expect((await post(page, `/engine/assignments/${a.id}/advance`, { status: "in_progress", clearance: [true, true, true, true] }, me)).status()).toBe(409);
  expect((await post(page, `/engine/assignments/${a.id}/advance`, { status: "cleared", clearance: [true, true, true, true] }, me)).status()).toBe(409);
  await page.getByRole("button", { name: /Mark as travelling/ }).click();
  await page.getByRole("button", { name: /Mark as arrived/ }).click();
  const clear = page.getByRole("button", { name: /Confirm safety clearance/ });
  await expect(clear).toBeDisabled({ timeout: 20_000 });
  const boxes = await page.getByRole("checkbox").all();
  expect(boxes.length).toBe((await snap(page)).safetyChecklist.length);
  for (const b of boxes) await expect(b).not.toBeChecked();
  for (const b of boxes.slice(0, -1)) await b.check();
  await expect(clear).toBeDisabled(); // one item missing → still locked
  expect((await post(page, `/engine/assignments/${a.id}/advance`, { status: "in_progress" }, me)).status()).toBe(409);
  expect((await post(page, `/engine/assignments/${a.id}/advance`, { status: "cleared", clearance: [true, true, true, true] }, SENIOR)).status()).toBe(403);
  await boxes[boxes.length - 1].check();
  await clear.click();
  await page.getByRole("button", { name: /Start maintenance/ }).click();
  await expect(page.getByRole("button", { name: /Complete maintenance/ })).toBeVisible({ timeout: 20_000 });
  await expect.poll(async () => (await snap(page)).assignment.status, { timeout: 20_000 }).toBe("in_progress");
  s = await expectRolesInSync(page, "red in progress");
  expect(s.assignment.status).toBe("in_progress");

  // Decline→2nd on a fresh red alert
  await post(page, "/demo/reset");
  await page.goto("/#/senior/engine");
  await openPanel(page);
  await panel.getByRole("button", { name: /Advance until model raises red/ }).click();
  await expect.poll(async () => (await snap(page)).call?.status, { timeout: 60_000 }).toBe("ringing");
  const queue: string[] = (await calls(page))[0].queue;
  test.skip(queue.length < 2, "only one eligible on-call technician");
  await panel.getByRole("button", { name: "Decline→2nd", exact: true }).click();
  await expect.poll(async () => (await snap(page)).call.status, { timeout: 30_000 }).toBe("connected");
  s = await expectRolesInSync(page, "red declined then accepted");
  expect(s.call.attempts).toEqual([{ techId: queue[0], outcome: "declined" }, { techId: queue[1], outcome: "answered" }]);
  expect(s.assignment.techId).toBe(queue[1]);
  expect((await snap(page, H("technician", queue[0]))).assignment).toBeNull();
});

test("technician call overlay: an unanswered call times out once and rings exactly the next candidate", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "red")), "red replay unavailable");
  await post(page, "/demo/start", { scenario_id: "red" });
  expect((await (await post(page, "/demo/advance", { until: "red" })).json()).reached).toBe(true);
  const queue: string[] = (await calls(page))[0].queue;
  test.skip(queue.length < 3, "needs three eligible on-call technicians");
  const names: Record<string, string> = Object.fromEntries((await get(page, "/technicians")).map((t: Json) => [t.id, t.name]));

  await page.goto("/#/tech/home");
  const dialog = page.getByRole("dialog", { name: /Incoming emergency call \(simulated\)/ });
  await expect(dialog).toBeVisible({ timeout: 20_000 });
  await expect(dialog).toContainText(`Calling ${names[queue[0]]}`);
  await expect(dialog).toContainText(/Auto-escalates to next candidate in \d+s/);
  // no click: the 25 s countdown ends → ONE "no answer" → candidate 2 rings (and is not skipped)
  await expect.poll(async () => (await snap(page)).call.attempts.length, { timeout: 45_000, intervals: [500] }).toBe(2);
  await page.waitForTimeout(6_000); // several more countdown ticks / polls: still candidate 2, still ringing
  let s = await snap(page);
  expect(s.call.attempts).toEqual([{ techId: queue[0], outcome: "no_answer" }, { techId: queue[1], outcome: "ringing" }]);
  await expect(dialog).toContainText(`Calling ${names[queue[1]]}`);
  await expectRolesInSync(page, "overlay: second candidate ringing");

  await page.getByRole("button", { name: "Decline call" }).click();
  await expect.poll(async () => (await snap(page)).call.attempts.length, { timeout: 20_000 }).toBe(3);
  await expect(dialog).toContainText(`Calling ${names[queue[2]]}`, { timeout: 20_000 });
  await page.getByRole("button", { name: "Answer call" }).click();
  await expect(page.getByText("Connected").first()).toBeVisible({ timeout: 20_000 });
  s = await expectRolesInSync(page, "overlay: third candidate accepted");
  expect(s.call.attempts.map((a: Json) => a.outcome)).toEqual(["no_answer", "declined", "answered"]);
  expect(s.assignment.techId).toBe(queue[2]);
  expect((await calls(page)).length).toBe(1);
});

test("safety checklist starts unticked for every new task (no carry-over from the previous job)", async ({ page }) => {
  test.setTimeout(240_000);
  test.skip(!!(await scenarioAvailable(page, "yellow")) || !!(await scenarioAvailable(page, "red")), "needs the yellow and red replays");
  // job 1 (planned): the technician ticks the whole checklist in the UI and finishes
  await post(page, "/demo/start", { scenario_id: "yellow" });
  await post(page, "/demo/advance", { until: "yellow" });
  const win = (await snap(page)).selectedWindowId;
  test.skip(!win, "no eligible window");
  expect((await post(page, "/engine/plans/approve", { windowId: win })).status()).toBe(204);
  await page.goto("/#/tech/task");
  await page.getByRole("button", { name: "Accept" }).click();
  await page.getByRole("button", { name: /Mark as travelling/ }).click();
  await page.getByRole("button", { name: /Mark as arrived/ }).click();
  await expect(page.getByRole("button", { name: /Confirm safety clearance/ })).toBeDisabled({ timeout: 20_000 });
  for (const b of await page.getByRole("checkbox").all()) await b.check();
  await page.getByRole("button", { name: /Confirm safety clearance/ }).click();
  await page.getByRole("button", { name: /Start maintenance/ }).click();
  await page.getByRole("button", { name: /Complete maintenance/ }).click();
  await page.getByLabel("Completion notes").fill("E2E: job one done.");
  await page.getByLabel("Inspection findings").fill("E2E finding.");
  await page.getByRole("button", { name: /Submit & finish/ }).click();
  await expect(page.getByText("Completion submitted")).toBeVisible({ timeout: 20_000 });

  // job 2 (emergency) in the same browser session, started from the Demo panel without a reset
  const panel = await openPanel(page);
  await panel.getByRole("button", { name: /Advance until model raises red/ }).click();
  await expect.poll(async () => (await snap(page)).call?.status, { timeout: 60_000 }).toBe("ringing");
  await page.getByRole("button", { name: "Answer call" }).click();
  await page.getByRole("button", { name: "Open task" }).click();
  await page.goto("/#/tech/task");
  await page.getByRole("button", { name: "Open task" }).click({ timeout: 3000 }).catch(() => undefined);
  await page.getByRole("button", { name: /Mark as travelling/ }).click();
  await page.getByRole("button", { name: /Mark as arrived/ }).click();
  const clear = page.getByRole("button", { name: /Confirm safety clearance/ });
  await expect(clear).toBeVisible({ timeout: 20_000 });
  const boxes = await page.getByRole("checkbox").all();
  expect(boxes.length).toBeGreaterThan(0);
  for (const b of boxes) await expect(b).not.toBeChecked();
  await expect(clear).toBeDisabled();
  expect((await tasks(page)).find((t: Json) => t.active).clearance.some(Boolean)).toBe(false);
});
