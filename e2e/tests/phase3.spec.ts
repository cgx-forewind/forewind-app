import { expect, test, type Page } from "@playwright/test";

// Phase 3 UI additions: the advisory card of the general detector, the source label under assistant answers,
// and reset. The authorization banner needs DISPATCH_REQUIRE_HUMAN_AUTHORIZATION=1 on the server and is covered by
// backend/tests/test_phase3.py; here it must simply be absent in the default (simulated) configuration.
const API = (process.env.FOREWIND_URL ?? "http://127.0.0.1:8787") + "/api";
const senior = { "x-demo-role": "senior", "content-type": "application/json" };

async function api(page: Page, path: string, body?: unknown) {
  const r = await page.request.post(API + path, { headers: senior, data: body ?? {} });
  expect(r.ok(), `${path} → ${r.status()} ${await r.text()}`).toBeTruthy();
  return r.status() === 204 ? null : r.json();
}

function watch(page: Page) {
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(String(e)));
  return errors;
}

test("general-detector advisories are shown as advisory only and never become an incident", async ({ page }) => {
  const errors = watch(page);
  await api(page, "/demo/start", { scenario_id: "healthy" });
  await api(page, "/demo/advance", { hours: 500 });
  const adv = await (await page.request.get(API + "/advisories", { headers: senior })).json();
  expect(adv.total).toBeGreaterThan(0);
  await page.goto("/#/senior/predictive");
  const card = page.getByTestId("general-advisories");
  await expect(card).toContainText("General anomaly advisories");
  await expect(card).toContainText("Advisory only");
  await expect(card).toContainText("never creates a plan, an assignment or a call");
  await expect(card.locator("tbody tr")).toHaveCount(adv.total);
  await expect(card).toContainText(adv.items[0].turbine_id);
  // acknowledging is the only action an advisory offers
  await card.getByRole("button", { name: "Acknowledge" }).first().click();
  await expect(card).toContainText("Acknowledged");
  // no incident, no call, no assignment was created by the advisories
  const snap = await (await page.request.get(API + "/engine/snapshot", { headers: senior })).json();
  expect(snap.call).toBeNull();
  expect(snap.assignment).toBeNull();
  expect(snap.dispatchAuthorization).toBeNull();
  await page.goto("/#/senior/engine");
  await expect(page.getByTestId("dispatch-authorization")).toHaveCount(0);
  expect(errors, errors.join("\n")).toEqual([]);
});

test("assistant answers carry their source; reset returns to the healthy replay", async ({ page }) => {
  const errors = watch(page);
  await api(page, "/demo/start", { scenario_id: "yellow" });
  await api(page, "/demo/advance", { until: "yellow" });
  const ready = await (await page.request.get(API + "/readiness")).json();
  await page.goto("/#/senior/assistant");
  await page.getByLabel("Message the assistant").fill("Why was this turbine flagged?");
  await page.getByRole("button", { name: "Send" }).click();
  const src = page.getByTestId("chat-source").last();
  await expect(src).toContainText(ready.llm_configured ? "Language model" : "Deterministic engine output (no LLM)", { timeout: 90_000 });
  await expect(src).toContainText("tools:");
  await api(page, "/demo/reset");
  const snap = await (await page.request.get(API + "/engine/snapshot", { headers: senior })).json();
  expect(snap.dataMode.scenarioId).toBe("healthy");
  expect(snap.scenario.phase).toBe("idle");
  expect(snap.advisories).toEqual([]);
  expect(errors, errors.join("\n")).toEqual([]);
});
