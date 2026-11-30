# Dataset report

Everything below was read from the downloaded files (`python scripts/forewind.py download-data` + `prepare-data`).
Machine-readable provenance: `data/manifests/*.json` (source, version, licence, timestamp, checksums, inspection).

## Summary

| Dataset | Source / version | Licence | Download | Size | Used for |
|---|---|---|---|---|---|
| **CARE to Compare** | Zenodo concept DOI 10.5281/zenodo.10958774 → resolved to record 15846963 (2025-07-09) | CC BY-SA 4.0 | `CARE_To_Compare.zip` 5,503,439,673 B, md5 `2547b58c…` verified; 103 files extracted (24 GB) | 95 datasets, 5.24 M rows | training, calibration, test, replay |
| **Siemens 2 MW (Poland)** | Mendeley Data 10.17632/3sys4562ny.2 | CC BY 4.0 | zip 220,089 B, sha256 `2f236d1b…` verified | 4,320 rows × 13 cols | external case study only |
| **Greek wind farm** | Zenodo 10.5281/zenodo.14546480 (2024-12-23) | CC BY 4.0 | xlsx 180,707,378 B, md5 `a586c4d9…` verified | 20 sheets | inspected only (not modelled) |
| XJTU-SY, NREL gearbox | — | — | **not downloaded** (optional) | — | see `data/manifests/skipped.json` |

Not downloaded: XJTU-SY (laboratory accelerated-life vibration data on third-party file lockers; different domain,
may not be mapped to turbine days) and NREL gearbox (test-stand vibration snapshots, no time-to-failure). Neither is
needed for the SCADA-based engine.

## CARE to Compare (primary)

Layout: `Wind Farm {A,B,C}/datasets/<event_id>.csv`, `event_info.csv`, `feature_description.csv`; `;`-separated.
Each dataset = one turbine, ≈1 year of training rows + a prediction window containing one labelled event.
Columns: `time_stamp`, `asset_id`, `id`, `train_test` (`train` / `prediction`), `status_type_id`, then sensors
(`sensor_<n>_avg|min|max|std`, `wind_speed_<n>_*`, `power_<n>_*`, `reactive_power_<n>_*`). Sampling: 10 minutes.

| Farm | Datasets | Rows | Columns | Turbines (anonymised ids) | Anomaly / normal events | Status ids seen |
|---|---|---|---|---|---|---|
| A (onshore, Portugal, EDP open data) | 22 | 1,196,747 | 86 | 0, 10, 11, 13, 21 | 12 / 10 | 0, 3, 4 |
| B (offshore, Germany) | 15 | 859,065 | 257 | 0, 2, 5, 6, 7, 11, 12, 13, 14 | 6 / 9 | 0, 1, 4, 5 |
| C (offshore, Germany) | 58 | 3,187,136 | 957 | 22 turbines | 27 / 31 | not processed |

### Sensor semantics (from the official `feature_description.csv` — nothing guessed)

| Canonical name | Farm A column (official description) | Farm B column (official description) |
|---|---|---|
| wind | `wind_speed_3_avg` Windspeed [m/s] | `wind_speed_61_avg` Wind speed [m/s] |
| power | `power_30_avg` Grid power | `power_62_avg` Active power |
| rotor_rpm | `sensor_52_avg` Rotor rpm | `sensor_25_avg` Rotor speed |
| gen_rpm | `sensor_18_avg` Generator rpm | `sensor_19_avg` Generator converter rotational speed |
| ambient | `sensor_0_avg` Ambient temperature | `sensor_8_avg` Outside temperature |
| **bearing temperatures** | `sensor_13` generator bearing 2 (drive end), `sensor_14` generator bearing 1 (non-drive end), `sensor_11` gearbox bearing on high-speed shaft | `sensor_51/52` **rotor bearing** 1/2, `sensor_32/33` generator bearing 1/2, `sensor_34–37` gearbox bearing 1–4 (mean) |
| other monitored channels | gearbox oil (12), hydraulic group oil (41), stator windings (15–17), HV transformer (38–40) | gearbox oil tank (39), transformer cell (47), **drive train vibration axis Z** (54, mG) |

Farm A has **no vibration channel**; Farm B has one (drive-train vibration, 10-minute statistics — no raw waveform,
so RMS/kurtosis/spectral features cannot be computed).

### Documented events used

Bearing-related anomaly events (the only bearing failure labels in the collection):

| Farm | Event | Turbine | Description (verbatim) | Partition |
|---|---|---|---|---|
| A | 0 | 0 | Generator bearing failure | validation |
| A | 40 | 10 | Generator bearing failure | **test** |
| A | 51 (+72 "Gearbox failure", same episode) | 21 | Gearbox bearings damaged | validation |
| B | 53 | 6 | Rotor Bearing 2 - Damage | **test** |
| B | 27 | 7 | Turbine is stopped due to a main bearing damage | validation |
| B | 77 | 12 | Turbine is in standstill since 01.08 due to rotorbearing damage. | validation |

Other Farm A anomalies: hydraulic group (6), gearbox failure (2), transformer failure (1). Other Farm B anomalies:
high temperature in transformer cell (3). Farm C: pitch, communication, converter, hydraulic issues — **no bearing
event**, 957 mostly undocumented columns → not modelled.

### Findings that shaped the pipeline

1. **Timestamps are anonymised per dataset.** Two datasets of the same turbine contain identical sensor rows under
   different clocks (Farm A events 40 and 71 are shifted by exactly 1 day; the paper states datasets were shifted by
   a random number of years). A naive timestamp split would put prediction-window rows of one dataset into the
   training part of another. Silver therefore aligns datasets by hashing the raw sensor tuple
   (1,109,454 overlapping rows in A, 597,990 in B; **0 inconsistent rows after alignment**).
2. **Power is normalised** by rated power (A: p99.5 = 0.976, B: 1.029). kW/MWh need an assumed rating
   (`FOREWIND_RATED_KW`, default A = 2,000 kW, B = 5,000 kW — labelled as an assumption in the UI and API).
3. **Farm A status ids are label-derived.** The paper states they were built from the fault logbook (14 days before
   each fault = 4, 3 days after = 3). In the four Farm A anomaly prediction windows inspected (events 0, 22, 40,
   73), 46–100 % of rows carry a non-normal status (3 or 4) even while the turbine is producing power. The status column is therefore used only to clean *training* data in Farm A and
   never as an inference-time mask or feature. Farm B statuses are operator-logged and are used as a mask.
4. **The 10-minute maximum wind channel is unreliable** as a gust measure (e.g. 20–44 m/s "maximum" at 5 m/s mean in
   Farm A). It is not used as a hard constraint by default (`MAINT_USE_GUST_CHANNEL=0`).
5. Temperatures are real °C at 1 °C resolution in Farm A (ambient 4–41 °C); wind in m/s; rpm in rpm.

### Silver / Gold results

| | Farm A | Farm B |
|---|---|---|
| Silver rows (one per turbine × aligned timestamp) | 425,023 | 560,070 |
| Aligned time range (anonymised clock) | 2021-12-31 → 2023-11-20 | 2022-01-01 → 2024-02-06 |
| Rows inside any prediction window (never fitted) | 48,675 | 69,103 |
| Fit-eligible rows (training parts minus all prediction windows) | 376,348 | 490,967 |
| …of which normal status with a valid target (fit rows) | 338,419 | 443,258 |
| Gaps > 10 min (left as gaps, no interpolation) | 173 | 73 |
| Invalid readings masked to NaN | 1,358 | 2,419 |
| Gold features | 28 causal features | 28 causal features |

## Siemens 2 MW (secondary, external)

Single file `scada_offshore_wind_turbine_poland.csv`: 4,320 rows, 10-minute data, 2012-11-01 00:00 → 2012-11-30
23:50, no missing values. Columns: `UNIX-TS` (actually `dd/mm/yyyy HH:MM` strings), Active Power, Reactive power,
Wind speed, Rotor speed, Generator speed, Voltage, Current, Generator temperature 1/2, **Gearbox temperature**
(described as gearbox bearing temperature), Active/Reactive power delivered. Documented gearbox-bearing failure:
**2012-11-09 13:00** (sample 1232; the data shows power dropping to 0 at exactly that row). No ambient temperature,
no status column, one turbine, one failure → usable only as a case study.

## Greek wind farm (additional — inspected only)

`SCADA__monitoring_dataset_2020.xlsx`: 20 sheets — `WT01…WT10_data.csv` (timestamp, generator/rotor rpm, generator
bearing temperatures, stator phases, gear oil and 5 gear-bearing temperatures, hydraulic oil, nacelle temperature,
wind speed, …) and `WT01…WT10_logs.csv` (code, description, detected, duration, event type, severity).
It is a normal-operation dataset with clear bearing-temperature names and would suit cross-site validation of the
normal-behaviour method, but it was **not modelled** in this iteration (time). No claim in this repository depends on it.

## Wind Farm C (phase 2: untouched evaluation farm)

Farm C (58 datasets, 22 turbines, 957 columns, 1,807,406 aligned rows) is not served by the application. In phase 2
it is the untouched evaluation farm: seven channels were mapped from the official `feature_description.csv` before
any data was read (rotor bearing = mean of sensors 196–198; planetary bearings 151–166; axial bearings 168–169;
gearbox oil 186–187; stator windings 199–204; hydraulic oil tank 178–179; main transformer oil 191–192; inputs: wind
speed 236, active power HV grid `power_6`, rotor speed 144, generator angle speed 8, ambient 7). It documents no
bearing failure. Results: [PHASE2_REPORT.md](PHASE2_REPORT.md) section 5.

## Known limitations

- Only 6 independent bearing-failure episodes (A+B) plus the single Siemens failure exist → no failure-probability
  classifier and no RUL model can be validated.
- CARE event start times in Farm A are estimates by the dataset authors; `event_end` is the end of the labelled
  anomaly, not a verified failure timestamp.
- Turbines, sites and clocks are anonymised; cross-turbine simultaneity is only approximate.
- No raw vibration anywhere in the SCADA sets.
