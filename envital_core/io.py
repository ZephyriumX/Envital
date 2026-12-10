"""Loading real or simulated wearable files (CSV / JSONL / Parquet) into the pipeline's raw schema.

Minimum columns: ``timestamp``, ``user_id``.  Recognised signals: hr, hrv (RMSSD ms), spo2, steps,
sleep (0/1), lat, lon, ambient_temp, humidity, pm25, pm10, aqi.  Common aliases are mapped
(see ``preprocess.RAW_ALIASES``); pass ``mapping={"my_col": "hr"}`` for anything else.
This is the entry point for plugging in a real dataset or device export instead of the simulator.
"""
from __future__ import annotations

from typing import Dict, Optional

import pandas as pd

from .preprocess import normalise_raw


def read_events(path: str, mapping: Optional[Dict[str, str]] = None, default_user: Optional[str] = None) -> pd.DataFrame:
    if path.endswith((".jsonl", ".ndjson")):
        df = pd.read_json(path, lines=True)
    elif path.endswith(".parquet"):
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)
    if mapping:
        df = df.rename(columns=mapping)
    if "user_id" not in {c.lower() for c in df.columns} and default_user:
        df["user_id"] = default_user
    return normalise_raw(df)
