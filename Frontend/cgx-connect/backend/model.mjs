// AI MODEL PLACEHOLDERS — these run in your scoring / optimisation jobs (or are called from them), not per page view.
// Each function documents its inputs/outputs; write the results to the tables in db/schema.sql and the UI picks them up on the next poll.
//
// Typical Databricks wiring:
//   const r = await fetch(`${process.env.DATABRICKS_HOST}/serving-endpoints/${process.env.MODEL_ENDPOINT}/invocations`,
//     { method: "POST", headers: { Authorization: `Bearer ${process.env.DATABRICKS_TOKEN}`, "content-type": "application/json" }, body: JSON.stringify({ dataframe_records: rows }) });

/** 1. Failure risk + remaining useful life. In: last N sensor rows for a turbine. Out: row for `predictions` (risk_score, rul_days/lo/hi, contributions, explanation…). */
export async function predictRisk(turbineId, sensorRows) { throw new Error("predictRisk: connect your model endpoint (env MODEL_ENDPOINT)"); }

/** 2. Maintenance-window optimiser. In: prediction, weather forecast, power prices, technician roster, hard constraints. Out: rows for `maintenance_windows` (never mark clearance "confirmed"). */
export async function optimiseWindows(prediction, context) { throw new Error("optimiseWindows: connect your optimiser"); }

/** 3. Technician ranking. In: turbine, candidate technicians. Out: ordered candidates [{tech, etaMin, distanceKm, score, qualified, reasons, excluded?}]. */
export async function rankTechnicians(turbineId, technicians) { throw new Error("rankTechnicians: connect your ranker"); }

/** 4. Assistant. Called by POST /assistant. Return { text, refs?, report? }. Ground answers in db data; keep technician answers short and practical. */
export async function chat({ role, message, turbineId }, user) {
  if (!process.env.LLM_ENDPOINT && !process.env.ANTHROPIC_API_KEY)
    return { text: "The assistant is not connected yet. Set LLM_ENDPOINT (or ANTHROPIC_API_KEY) and implement chat() in backend/model.mjs." };
  throw new Error("chat: implement the LLM call in backend/model.mjs");
}
