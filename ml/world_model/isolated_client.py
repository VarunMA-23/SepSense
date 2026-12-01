"""
Spawn and talk to the isolated World Model worker subprocess.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]


def use_isolated_world_model() -> bool:
    """True when WM must run out-of-process (XGBoost + GRU in one process hangs)."""
    if os.environ.get("SEPSENSE_WORLDMODEL_ISOLATED", "").lower() in (
        "0",
        "false",
        "no",
    ):
        return False
    if os.environ.get("SEPSENSE_WORLDMODEL_ISOLATED", "").lower() in (
        "1",
        "true",
        "yes",
    ):
        return True
    return sys.platform == "darwin"


class IsolatedWorldModelClient:
    def __init__(self, model_dir: Optional[str] = None):
        self._model_dir = model_dir
        self._proc: Optional[subprocess.Popen] = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self._proc is not None:
            return
        cmd = [
            sys.executable,
            "-m",
            "ml.world_model.isolated_worker",
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(_REPO),
            bufsize=1,
        )
        resp = await self._request({"op": "health", "model_dir": self._model_dir})
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error", "worker health check failed"))
        logger.info(
            "Isolated World Model worker ready (device=%s)", resp.get("device")
        )

    async def close(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    async def predict(self, request: Dict[str, Any]) -> Dict[str, Any]:
        resp = await self._request(
            {
                "op": "predict",
                "model_dir": self._model_dir,
                "request": request,
            }
        )
        if "error" in resp:
            raise RuntimeError(resp["error"])
        return resp["result"]

    async def simulate(self, request: Dict[str, Any]) -> Dict[str, Any]:
        resp = await self._request(
            {
                "op": "simulate",
                "model_dir": self._model_dir,
                "request": request,
            }
        )
        if "error" in resp:
            raise RuntimeError(resp["error"])
        return resp["result"]

    async def _request(self, payload: dict) -> dict:
        if not self._proc or self._proc.poll() is not None:
            raise RuntimeError("World Model worker is not running")
        assert self._proc.stdin and self._proc.stdout

        def _io() -> dict:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
            line = self._proc.stdout.readline()
            if not line:
                err = self._proc.stderr.read() if self._proc.stderr else ""
                raise RuntimeError(f"worker exited: {err[:500]}")
            return json.loads(line)

        async with self._lock:
            return await asyncio.to_thread(_io)