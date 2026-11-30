import { expect, test, type Page } from "@playwright/test";

const API = (process.env.FOREWIND_URL ?? "http://127.0.0.1:8787") + "/api";
const senior = { "x-demo-role": "senior", "content-type": "application/json" };

async function api(page: Page, path: string, body?: unknown) {
  const r = await page.request.post(API + path, { headers: senior, data: body ?? {} });
  expect(r.ok(), `${path} → ${r.status()} ${await r.text()}`).toBeTruthy();
  return r.status() === 204 ? null : r.json();
}

/** Collects console errors / failed requests so every test can assert a clean browser console. */
function watch(page: Page) {
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(String(e)));
  return errors;
}

const PAGES: [string, RegExp][] = [
  ["#/senior/dashboard", /Operations Centre/], ["#/senior/turbines", /Turbine management/], ["#/senior/predictive", /Predictive maintenance/],
  ["#/senior/optimization", /Maintenance optimisation/], ["#/senior/technicians", /Technician management/], ["#/senior/reports", /Reports/],
  ["#/senior/engine", /Unified intelligence engine/], ["#/senior/assistant", /Assistant/], ["#/exec/dashboard", /Executive dashboard/],
  ["#/exec/financial", /Financial intelligence/], ["#/exec/assets", /Asset overview/], ["#/exec/assistant", /Assistant/],
  ["#/tech/home", /Availability/], ["#/tech/task", /No task assigned|Task details/], ["#/tech/assistant", /Assistant/],
];

test("every page loads with backend data and a clean console", async ({ page }) => {
  const errors = watch(page);
  await api(page, "/demo/reset");
  for (const [hash, text] of PAGES) {
    await page.goto("/" + hash);
    await expect(page.locator("body")).toContainText(text, { timeout: 20_000 });
    await expect(page.locator("body")).not.toContainText(/undefined|NaN|\[object Object\]/);
  }
  expect(errors, errors.join("\n")).toEqual([]);
});

test("dashboard, turbine detail and charts show real replay data", async ({ page }) => {
  const errors = watch(page);
  await api(page, "/demo/reset");
  await page.goto("/#/senior/dashboard");
  await expect(page.getByText("Historical replay").first()).toBeVisible();
  const snap = await (await page.request.get(API + "/engine/snapshot", { headers: senior })).json();
  const t = snap.fleet[0];
  await expect(page.getByText("Total turbines").locator("..").locator("..")).toContainText(String(snap.fleet.length));
  await page.goto(`/#/senior/turbines/${t.id}`);
  await expect(page.getByRole("heading", { name: new RegExp(t.id) })).toBeVisible();
  await expect(page.getByText("Risk index").first()).toBeVisible();
  await expect(page.getByText("Unavailable").first()).toBeVisible(); // RUL / failure probability are honestly unavailable
  await expect(page.locator(".recharts-line-curve, .recharts-area-curve").first()).toBeVisible({ timeout: 20_000 });
  expect(await page.locator(".recharts-surface").count()).toBeGreaterThanOrEqual(6);
  expect(errors, errors.join("\n")).toEqual([]);
});

test("yellow alert → approve in UI → technician accepts and completes → executive view updates", async ({ page }) => {
  const errors = watch(page);
  const sc = (await (await page.request.get(API + "/demo/scenarios", { headers: senior })).json()).scenarios.find((s: { id: string }) => s.id === "yellow");
  test.skip(!sc.available, "no detected yellow event in the replay catalog: " + sc.reason);
  await api(page, "/demo/start", { scenario_id: "yellow" });
  const adv = await api(page, "/demo/advance", { until: "yellow" });
  expect(adv.reached).toBe(true);

  await page.goto("/#/senior/optimization");
  await expect(page.getByText("Approval required").first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("Ranked alternative windows")).toBeVisible();
  await page.getByRole("button", { name: /Approve selected window/ }).click();
  await expect(page.getByText("Plan approved.").first()).toBeVisible({ timeout: 20_000 });

  // technician (demo role switcher sends the role header; the backend scopes the data)
  await page.goto("/#/tech/task");
  await expect(page.getByText("Waiting for your response")).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Accept" }).click();
  await page.getByRole("button", { name: /Mark as travelling/ }).click();
  await page.getByRole("button", { name: /Mark as arrived/ }).click();
  const clear = page.getByRole("button", { name: /Confirm safety clearance/ });
  await expect(clear).toBeDisabled(); // locked until every checklist item is ticked
  for (const box of await page.getByRole("checkbox").all()) await box.check();
  await clear.click();
  await page.getByRole("button", { name: /Start maintenance/ }).click();
  await page.getByRole("button", { name: /Complete maintenance/ }).click();
  await page.getByLabel("Completion notes").fill("E2E test: work carried out per procedure.");
  await page.getByLabel("Inspection findings").fill("E2E test finding.");
  await page.getByRole("button", { name: /Submit & finish/ }).click();
  await expect(page.getByText("Completion submitted")).toBeVisible({ timeout: 20_000 });

  await page.goto("/#/senior/engine");
  await expect(page.getByText("Final maintenance report generated")).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/exec/financial");
  await expect(page.getByText(/Planned intervention/).first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("Realised").first()).toBeVisible();
  expect(errors, errors.join("\n")).toEqual([]);
});

test("reports page generates a backend report and the assistant answers without faking an LLM", async ({ page }) => {
  const errors = watch(page);
  await api(page, "/demo/reset");
  await page.goto("/#/senior/reports");
  await page.getByRole("tab", { name: /Generate/ }).click();
  await page.getByRole("button", { name: /Generate report/ }).click();
  await expect(page.locator("pre")).toContainText("HISTORICAL REPLAY", { timeout: 20_000 });
  await page.goto("/#/senior/assistant");
  await page.getByLabel("Message the assistant").fill("What is the current fleet risk?");
  await page.getByRole("button", { name: "Send" }).click();
  const status = await (await page.request.get(API + "/models/status")).json();
  if (!status.llm.configured) await expect(page.getByText(/LLM not configured/)).toBeVisible({ timeout: 30_000 });
  expect(errors, errors.join("\n")).toEqual([]);
});

test("red alert → simulated emergency call in the technician view", async ({ page }) => {
  const sc = (await (await page.request.get(API + "/demo/scenarios", { headers: senior })).json()).scenarios.find((s: { id: string }) => s.id === "red");
  test.skip(!sc.available, "no event reaches the calibrated red level: " + sc.reason);
  await api(page, "/demo/start", { scenario_id: "red" });
  expect((await api(page, "/demo/advance", { until: "red" })).reached).toBe(true);
  await page.goto("/#/senior/engine");
  await expect(page.getByText(/Live incident report/)).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/tech/home");
  await expect(page.getByRole("dialog", { name: /Incoming emergency call/ })).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Answer call" }).click();
  await expect(page.getByText("Connected").first()).toBeVisible({ timeout: 20_000 });
});
