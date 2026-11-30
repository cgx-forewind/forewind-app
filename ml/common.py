"""Shared configuration for the Forewind ML pipeline.

Sensor mappings below were taken from the OFFICIAL `feature_description.csv` shipped with each CARE wind farm
(see docs/DATASET_REPORT.md). Nothing here is guessed: a canonical name is only assigned when the official
description states the physical meaning. Wind Farm C is not mapped (no bearing events; see the report).
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("FOREWIND_DATA_DIR", ROOT / "data"))  # e.g. a Unity Catalog Volume on Databricks
RAW = DATA / "raw"
SILVER = DATA / "processed" / "silver"
GOLD = DATA / "processed" / "gold"
VALIDATION = DATA / "validation"
MANIFESTS = DATA / "manifests"
ARTIFACTS = Path(os.environ.get("FOREWIND_ARTIFACTS_DIR", ROOT / "ml" / "artifacts"))
SEED = 42
STEP_MIN = 10  # CARE / Siemens SCADA sampling interval (verified in inspection)

# status_type_id semantics (CARE paper, Table "status types"): 0 normal operation, 1 derated, 2 idling,
# 3 service, 4 downtime, 5 other. Only 0 and 2 are treated as normal behaviour, exactly as in the benchmark.
NORMAL_STATUS = (0, 2)

FARMS = {
    "A": {
        "dir": "Wind Farm A",
        "site": "CARE Wind Farm A",
        "inputs": {  # canonical -> official column
            "wind": "wind_speed_3_avg",      # Windspeed [m/s]
            "power": "power_30_avg",         # Grid power [kW]
            "rotor_rpm": "sensor_52_avg",    # Rotor rpm
            "gen_rpm": "sensor_18_avg",      # Generator rpm in latest period
            "ambient": "sensor_0_avg",       # Ambient temperature [°C]
        },
        "gust": "wind_speed_3_max",
        "channels": {  # monitored targets: canonical -> {cols, label, unit, component, bearing}
            "gen_bearing_de": {"cols": ["sensor_13_avg"], "label": "Generator bearing 2 (drive end) temperature", "unit": "°C", "component": "generator bearing", "bearing": True},
            "gen_bearing_nde": {"cols": ["sensor_14_avg"], "label": "Generator bearing 1 (non-drive end) temperature", "unit": "°C", "component": "generator bearing", "bearing": True},
            "gearbox_bearing_hss": {"cols": ["sensor_11_avg"], "label": "Gearbox high-speed-shaft bearing temperature", "unit": "°C", "component": "gearbox bearing", "bearing": True},
            "gearbox_oil": {"cols": ["sensor_12_avg"], "label": "Gearbox oil temperature", "unit": "°C", "component": "gearbox", "bearing": False},
            "hydraulic_oil": {"cols": ["sensor_41_avg"], "label": "Hydraulic group oil temperature", "unit": "°C", "component": "hydraulic group", "bearing": False},
            "gen_stator": {"cols": ["sensor_15_avg", "sensor_16_avg", "sensor_17_avg"], "label": "Generator stator winding temperature (mean of 3 phases)", "unit": "°C", "component": "generator", "bearing": False},
            "transformer": {"cols": ["sensor_38_avg", "sensor_39_avg", "sensor_40_avg"], "label": "HV transformer temperature (mean of 3 phases)", "unit": "°C", "component": "transformer", "bearing": False},
        },
        "vibration": None,  # no vibration channel in Wind Farm A
        # CARE paper Sec. 3.3: Farm A status ids were DERIVED FROM THE FAULT LOGBOOK (14 days before each fault = 4,
        # 3 days after = 3). They are label-derived, so they may clean the training data but must never gate or feed
        # inference. Evidence at inference = any row with valid sensors.
        "status_mask": False,
        "power_unit": "fraction of rated power (normalised by the dataset authors)",
    },
    "B": {
        "dir": "Wind Farm B",
        "site": "CARE Wind Farm B",
        "inputs": {
            "wind": "wind_speed_61_avg",     # Wind speed [m/s]
            "power": "power_62_avg",         # Active power [kW]
            "rotor_rpm": "sensor_25_avg",    # Rotor speed [rpm]
            "gen_rpm": "sensor_19_avg",      # Generator converter rotational speed [rpm]
            "ambient": "sensor_8_avg",       # Outside temperature [°C]
        },
        "gust": "wind_speed_61_max",
        "channels": {
            "rotor_bearing_1": {"cols": ["sensor_51_avg"], "label": "Rotor (main) bearing temperature 1", "unit": "°C", "component": "main bearing", "bearing": True},
            "rotor_bearing_2": {"cols": ["sensor_52_avg"], "label": "Rotor (main) bearing temperature 2", "unit": "°C", "component": "main bearing", "bearing": True},
            "gen_bearing_1": {"cols": ["sensor_32_avg"], "label": "Generator bearing temperature 1", "unit": "°C", "component": "generator bearing", "bearing": True},
            "gen_bearing_2": {"cols": ["sensor_33_avg"], "label": "Generator bearing temperature 2", "unit": "°C", "component": "generator bearing", "bearing": True},
            "gearbox_bearing": {"cols": ["sensor_34_avg", "sensor_35_avg", "sensor_36_avg", "sensor_37_avg"], "label": "Gearbox bearing temperature (mean of 4 sensors)", "unit": "°C", "component": "gearbox bearing", "bearing": True},
            "gearbox_oil": {"cols": ["sensor_39_avg"], "label": "Gearbox oil tank temperature", "unit": "°C", "component": "gearbox", "bearing": False},
            "transformer_cell": {"cols": ["sensor_47_avg"], "label": "Transformer cell temperature", "unit": "°C", "component": "transformer", "bearing": False},
            "drivetrain_vibration": {"cols": ["sensor_54_avg"], "label": "Drive train vibration axis Z", "unit": "mG", "component": "drive train", "bearing": False},
        },
        "vibration": "drivetrain_vibration",
        "status_mask": True,  # operator-logged operating modes, available in real time
        "power_unit": "see docs/DATASET_REPORT.md",
    },
    # Wind Farm C is NOT served by the application. It was never used in phase 1 (no modelling, no thresholds, no
    # evaluation), so in phase 2 it is the UNTOUCHED evaluation farm: the frozen procedure is run on it once.
    # The channel list below was fixed from the official feature_description.csv before any Farm C data was read.
    "C": {
        "dir": "Wind Farm C",
        "site": "CARE Wind Farm C",
        "serve": False,
        "inputs": {
            "wind": "wind_speed_236_avg",    # Wind speed 1+2 [m/s]
            "power": "power_6_avg",          # Active power HV grid [kW]
            "rotor_rpm": "sensor_144_avg",   # Rotor speed 1 [1/min]
            "gen_rpm": "sensor_8_avg",       # Generator angle speed [rad/s] (used as the generator-speed input)
            "ambient": "sensor_7_avg",       # Ambient temperature [°C]
        },
        "gust": "wind_speed_236_max",
        "channels": {
            "rotor_bearing": {"cols": ["sensor_196_avg", "sensor_197_avg", "sensor_198_avg"], "label": "Rotor bearing temperature (mean of 3 sensors)", "unit": "°C", "component": "main bearing", "bearing": True},
            "planetary_bearing": {"cols": [f"sensor_{i}_avg" for i in range(151, 167)], "label": "Gearbox planetary bearing temperature (mean of 16 sensors)", "unit": "°C", "component": "gearbox bearing", "bearing": True},
            "axial_bearing": {"cols": ["sensor_168_avg", "sensor_169_avg"], "label": "Axial bearing temperature (mean of 2 sensors)", "unit": "°C", "component": "gearbox bearing", "bearing": True},
            "gearbox_oil": {"cols": ["sensor_186_avg", "sensor_187_avg"], "label": "Gearbox oil temperature (mean of 2 sensors)", "unit": "°C", "component": "gearbox", "bearing": False},
            "gen_stator": {"cols": [f"sensor_{i}_avg" for i in range(199, 205)], "label": "Generator stator winding temperature (mean of 6 sensors)", "unit": "°C", "component": "generator", "bearing": False},
            "hydraulic_oil": {"cols": ["sensor_178_avg", "sensor_179_avg"], "label": "Hydraulic oil tank temperature (mean of 2 sensors)", "unit": "°C", "component": "hydraulic group", "bearing": False},
            "transformer_oil": {"cols": ["sensor_191_avg", "sensor_192_avg"], "label": "Main transformer oil temperature (mean of 2 sensors)", "unit": "°C", "component": "transformer", "bearing": False},
        },
        "vibration": None,
        "status_mask": True,
        "power_unit": "see docs/DATASET_REPORT.md",
    },
}

SERVED_FARMS = [f for f, c in FARMS.items() if c.get("serve", True)]


INPUTS = ["wind", "power", "rotor_rpm", "gen_rpm", "ambient"]

# Causal feature set of the normal-behaviour model (built in ml/features/build_features.py).
# 10-minute data: 6 rows = 1 h, 36 = 6 h, 144 = 1 day, 432 = 3 days.
WINDOWS = {"1h": 6, "6h": 36, "24h": 144, "72h": 432}
NBM_FEATURES = [
    "wind", "power", "rotor_rpm", "gen_rpm", "ambient",
    "power_lag1", "power_lag6", "rotor_rpm_lag1", "ambient_lag6",
    "power_mean_1h", "power_mean_6h", "power_mean_24h", "power_mean_72h",
    "wind_mean_1h", "wind_mean_6h",
    "rotor_rpm_mean_1h", "rotor_rpm_mean_6h", "rotor_rpm_mean_24h",
    "ambient_mean_6h", "ambient_mean_24h", "ambient_mean_72h",
    "power_std_1h", "power_std_6h", "power_min_6h", "power_max_6h",
    "power_dev", "rotor_rpm_dev", "operating_frac_24h",
]


def channel_names(farm: str) -> list[str]:
    return list(FARMS[farm]["channels"])


def turbine_id(farm: str, asset_id: int) -> str:
    """Display id used by the app, e.g. A-10 / B-06. The underlying CARE asset ids are anonymised integers."""
    return f"{farm}-{int(asset_id):02d}"
