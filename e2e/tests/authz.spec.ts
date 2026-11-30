import { expect, test, type Page } from "@playwright/test";

// Human authorization of the emergency call-out. Runs only against a server started with
// DISPATCH_REQUIRE_HUMAN_AUTHORIZATION=1 (or FOREWIND_OPERATIONS_MODE=real); skipped otherwise.
const API = (process.env.FOREWIND_URL ?? "http://127.0.0.1:8787") + "/api";
const senior = { "x-demo-role": "senior", "content-type": "application/json" };

async function api(page: Page, path: string, body?: unknown) {
  const r = await page.request.post(API + path, { headers: senior, data: body ?? {} });
  expect(r.ok(), `${path} → ${r.status()} ${await r.text()}`).toBeTruthy();
  return r.status() === 204 ? null : r.json();
}
const snapshot = async (page: Page) => (await page.request.get(API + "/engine/snapshot", { headers: senior })).json();

test.beforeEach(async ({ page }) => {
  const ready = await (await page.request.get(API + "/readiness")).json();
  test.skip(!ready.human_dispatch_authorization, "server does not require human dispatch authorization");
});

test("red alert: nobody is called until the senior authorizes in the UI", async ({ page }) => {
  await api(page, "/demo/start", { scenario_id: "red" });
  const adv = await api(page, "/demo/advance", { until: "red" });
  expect(adv.reached).toBe(true);
  let s = await snapshot(page);
  expect(s.call).toBeNull();
  expect(s.dispatchAuthorization.status).toBe("pending");
  await page.goto("/#/senior/engine");
  const banner = page.getByTestId("dispatch-authorization");
  await expect(banner).toContainText("Emergency dispatch awaits your authorization");
  await expect(banner).toContainText("Nobody has been called");
  // the executive sees no decision buttons
  s = await (await page.request.get(API + "/engine/snapshot", { headers: { "x-demo-role": "executive" } })).json();
  expect(s.dispatchAuthorization.canDecide).toBe(false);
  await banner.getByRole("button", { name: "Authorize emergency dispatch" }).click();
  await expect(banner).toHaveCount(0, { timeout: 20_000 });
  s = await snapshot(page);
  expect(s.dispatchAuthorization.status).toBe("authorized");
  expect(s.call.status).toBe("ringing");
  await expect(page.locator("body")).toContainText("Emergency dispatch authorized by senior");
});

test("red alert: declining calls nobody and leaves a plan for the senior", async ({ page }) => {
  await api(page, "/demo/start", { scenario_id: "red" });
  await api(page, "/demo/advance", { until: "red" });
  await page.goto("/#/senior/engine");
  await page.getByTestId("dispatch-authorization").getByRole("button", { name: /Decline/ }).click();
  await expect(page.getByTestId("dispatch-authorization")).toHaveCount(0, { timeout: 20_000 });
  const s = await snapshot(page);
  expect(s.call).toBeNull();
  expect(s.dispatchAuthorization.status).toBe("declined");
  expect(s.approval).toBe("pending");
});

test("Auto: red still completes — the demo control plays the senior's authorization", async ({ page }) => {
  await api(page, "/demo/reset");
  await page.goto("/#/senior/dashboard");
  await page.getByRole("button", { name: "Open demo controls" }).click();
  await page.getByRole("button", { name: "Auto: red" }).click();
  await expect.poll(async () => (await snapshot(page)).scenario.phase, { timeout: 110_000, intervals: [1500] }).toBe("completed");
  const s = await snapshot(page);
  expect(s.scenario.kind).toBe("red");
  expect(s.dispatchAuthorization.status).toBe("authorized");
  await api(page, "/demo/reset");
});
