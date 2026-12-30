#!/usr/bin/env python3
"""Create the isolated 75-message WebUI fixture for the R-07 message-cursor E2E.

Usage (from repo root):

    INTELLECT_WEBUI_STATE_DIR=/tmp/intellect-hrr-state-20261230 \
        .venv/bin/python tests/e2e-tests/results/hermes-ref-residuals/browser-e2e/fixture-setup.py

Only synthetic ``HRR message NN`` rows are written; the real ``~/.intellect``
home is never touched.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[5]
STATE = Path(
    os.environ.get("INTELLECT_WEBUI_STATE_DIR", "/tmp/intellect-hrr-state-20261230")
)
WORKSPACE = "/tmp/intellect-hrr-workspace"
SID = "hrr000000001"

os.environ["INTELLECT_WEBUI_STATE_DIR"] = str(STATE)
(STATE / "sessions").mkdir(parents=True, exist_ok=True)
Path(WORKSPACE).mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(REPO / "webui"))
from api.models import Session  # noqa: E402

base = 1790000000.0
messages = []
for i in range(75):
    ts = base + i * 60
    role = "user" if i % 2 == 0 else "assistant"
    messages.append({
        "role": role,
        "content": f"HRR message {i:02d}",
        "timestamp": ts,
    })

Session(
    session_id=SID,
    title="E2E Residual Messages",
    workspace=WORKSPACE,
    model="fixture-model",
    messages=messages,
    created_at=base,
    updated_at=base + 74 * 60,
    profile="default",
).save()
print(f"created synthetic session {SID} with {len(messages)} messages under {STATE / 'sessions'}")
