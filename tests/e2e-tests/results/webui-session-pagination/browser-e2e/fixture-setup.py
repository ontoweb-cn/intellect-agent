#!/usr/bin/env python3
"""Create the isolated 55-session WebUI fixture used by the browser E2E run.

Usage (from repo root):

    INTELLECT_WEBUI_STATE_DIR=/tmp/intellect-webui-e2e-state-20261230 \
        .venv/bin/python tests/e2e-tests/results/webui-session-pagination/browser-e2e/fixture-setup.py

Only synthetic ``E2E Session NN`` rows are written; the real ``~/.intellect``
home is never touched.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[5]
STATE = Path(
    os.environ.get("INTELLECT_WEBUI_STATE_DIR", "/tmp/intellect-webui-e2e-state-20261230")
)
WORKSPACE = "/tmp/intellect-webui-e2e-workspace"

os.environ["INTELLECT_WEBUI_STATE_DIR"] = str(STATE)
(STATE / "sessions").mkdir(parents=True, exist_ok=True)
Path(WORKSPACE).mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(REPO / "webui"))
from api.models import Session  # noqa: E402

base = 1790000000.0
for i in range(55):
    ts = base - i * 60
    Session(
        session_id=f"e2e0000000{i:02d}",
        title=f"E2E Session {i:02d}",
        workspace=WORKSPACE,
        model="fixture-model",
        messages=[
            {"role": "user", "content": f"E2E pagination fixture message {i}", "timestamp": ts},
            {"role": "assistant", "content": f"E2E fixture reply {i}", "timestamp": ts + 1},
        ],
        created_at=ts,
        updated_at=ts + 1,
        profile="default",
    ).save()

print(f"created 55 synthetic sessions under {STATE / 'sessions'}")
