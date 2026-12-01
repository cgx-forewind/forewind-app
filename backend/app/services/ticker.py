"""Seamless replay ticker: advances the replay by whole 10-minute SCADA rows at x60 / x600 / x6000.

x600 = one 10-minute row per real second (600 replay seconds per second). Every row goes through demo.advance, so
alerts and plans are processed exactly as with the manual buttons; at x6000 several rows are advanced per step.
Optional pause_on ("yellow"/"red"): stops at the first row where the focus turbine reaches that level.
"""
from __future__ import annotations

import logging
import threading
import time

from . import demo
from .replay import replay

log = logging.getLogger("forewind.ticker")
SPEEDS = (0, 60, 600, 6000)
STEP_H = 10 / 60  # one SCADA row
_lock = threading.Lock()
_state = {"speed": 0, "pause_on": None, "last_error": None, "stopped_reason": None}
_thread: threading.Thread | None = None


def status() -> dict:
    return {**_state, "speeds": list(SPEEDS), "cursor": str(replay.cursor) if replay.cursor is not None else None}


def set_speed(speed: int, pause_on: str | None = None) -> dict:
    global _thread
    if speed not in SPEEDS:
        raise ValueError(f"speed must be one of {SPEEDS}")
    with _lock:
        _state.update(speed=speed, pause_on=pause_on if pause_on in ("yellow", "red") else None, last_error=None, stopped_reason=None)
        if speed and (_thread is None or not _thread.is_alive()):
            _thread = threading.Thread(target=_run, name="replay-ticker", daemon=True)
            _thread.start()
    return status()


def _focus_level() -> int:
    t = replay.scenario["focus_turbine_id"] if replay.scenario else None
    row = replay.latest(t) if t else None
    return int(row["level"]) if row is not None else 0


def _run() -> None:
    owed = 0.0  # replay hours owed but not yet advanced
    last = time.monotonic()
    while True:
        time.sleep(0.1)
        speed, pause_on = _state["speed"], _state["pause_on"]
        now = time.monotonic()
        if not speed:
            return
        owed += (now - last) * speed / 3600.0
        last = now
        rows = int(owed / STEP_H)
        if rows < 1:
            continue
        owed -= rows * STEP_H
        try:
            if replay.cursor is not None and replay.end_ts is not None and replay.cursor >= replay.end_ts:
                _state.update(speed=0, stopped_reason="end of replay")
                return
            want = {"yellow": 1, "red": 2}.get(pause_on)
            if want is not None and _focus_level() < want:
                res = demo.advance(hours=rows * STEP_H, until=pause_on)
                if res.get("reached"):
                    _state.update(speed=0, stopped_reason=f"paused on first {pause_on} of {replay.scenario['focus_turbine_id']}")
                    return
            else:
                demo.advance(hours=rows * STEP_H)
        except Exception as ex:  # never kill the app; stop the ticker and report
            log.exception("ticker stopped")
            _state.update(speed=0, last_error=str(ex)[:200], stopped_reason="error")
            return
