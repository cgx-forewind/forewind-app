import { expect, test, type Page } from "@playwright/test";

// Live language model in the browser. Runs only against a server that has a real serving endpoint configured
// (readiness.llm_configured); skipped otherwise. A deterministic fallback answer FAILS these tests.
const API = (process.env.FOREWIND_URL ?? "http://127.0.0.1:8787") + "/api";
const senior = { "x-demo-role": "senior", "content-type": "application/json" };
const SHOTS = process.env.FOREWIND_EVIDENCE_DIR;

async function api(page: Page, path: string, body?: unknown) {
  const r = await page.request.post(API + path, { headers: senior, data: body ?? {} });
  expect(r.ok(), `${path} → ${r.status()} ${await r.text()}`).toBeTruthy();
  return r.status() === 204 ? null : r.json();
}

test.beforeEach(async ({ page }) => {
  const ready = await (await page.request.get(API + "/readiness")).json();
  test.skip(!ready.llm_configured, "no serving endpoint configured on this server");
});

for (const [role, route, question] of [
  ["senior", "senior", "Why was this turbine flagged? Give the measured and the expected temperature."],
  ["executive", "exec", "What is the financial impact? Explain it for a non-technical executive."],
  ["technician", "tech", "What do I have to do next, and which safety steps apply before I start work?"],
] as const) {
  test(`live assistant, ${role}: the answer comes from the language model through engine tools`, async ({ page }) => {
    test.setTimeout(180_000);
    await api(page, "/demo/start", { scenario_id: "yellow" });
    await api(page, "/demo/advance", { until: "yellow" });
    await page.goto(`/#/${route}/assistant`);
    await page.getByLabel("Message the assistant").fill(question);
    const t0 = Date.now();
    await page.getByRole("button", { name: "Send" }).click();
    const src = page.getByTestId("chat-source").last();
    await expect(src).toContainText("Language model", { timeout: 120_000 });
    await expect(src).toContainText("tools:");
    await expect(page.getByText("Deterministic engine output (no LLM)")).toHaveCount(0);
    await expect(page.getByText("returned an empty answer")).toHaveCount(0);
    await expect(page.getByText("**")).toHaveCount(0); // plain text: the chat does not render Markdown
    console.log(`${role}: answered in ${((Date.now() - t0) / 1000).toFixed(1)} s · ${await src.innerText()}`);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/live_assistant_${role}.png` });
    await api(page, "/demo/reset");
  });
}
