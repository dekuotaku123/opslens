"""Development-only, bounded, self-expiring fault injection.

Faults are disabled unless FAULT_INJECTION_ENABLED=true, ENVIRONMENT=development
and FAULT_ADMIN_TOKEN is set. Every fault has a hard TTL and validated, capped
parameters, and is reverted automatically when the TTL expires even if the
controlling backend disappears. Control actions are logged to stdout only so the
scenario ground truth never reaches the telemetry the agent can query.
"""

from __future__ import annotations

import asyncio
import gc
import hmac
import mmap
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, ValidationError

from .config import ServiceSettings
from .logs import EventLogger

MEMORY_HARD_CAP_MB = 1024
_CHUNK_MB = 16


@dataclass
class FaultDefinition:
    name: str
    description: str
    params_model: type[BaseModel]
    on_activate: Callable[[BaseModel], None] | None = None
    on_deactivate: Callable[[], None] | None = None


@dataclass
class ActiveFault:
    name: str
    params: BaseModel
    started_at: float
    expires_at: float
    meta: dict[str, Any] = field(default_factory=dict)


class ActivateRequest(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    duration_seconds: int = Field(default=300, ge=5, le=3600)


class FaultManager:
    def __init__(self, settings: ServiceSettings, log: EventLogger) -> None:
        self.settings = settings
        self.log = log
        self.definitions: dict[str, FaultDefinition] = {}
        self.active: dict[str, ActiveFault] = {}
        self._task: asyncio.Task[None] | None = None

    def register(self, definition: FaultDefinition) -> None:
        self.definitions[definition.name] = definition

    def get(self, name: str) -> BaseModel | None:
        fault = self.active.get(name)
        if fault is None:
            return None
        if fault.expires_at <= time.time():
            self.deactivate(name, reason="expired")
            return None
        return fault.params

    def activate(self, name: str, raw_params: dict[str, Any], duration_seconds: int) -> ActiveFault:
        definition = self.definitions.get(name)
        if definition is None:
            raise KeyError(name)
        params = definition.params_model.model_validate(raw_params)
        duration = min(duration_seconds, self.settings.fault_max_duration_seconds)
        if name in self.active:
            self.deactivate(name, reason="replaced")
        now = time.time()
        fault = ActiveFault(name=name, params=params, started_at=now, expires_at=now + duration)
        if definition.on_activate:
            definition.on_activate(params)
        self.active[name] = fault
        self.log.local("fault_control", f"fault {name} activated", fault=name, duration_seconds=duration)
        return fault

    def deactivate(self, name: str, reason: str = "requested") -> bool:
        fault = self.active.pop(name, None)
        if fault is None:
            return False
        definition = self.definitions[name]
        if definition.on_deactivate:
            definition.on_deactivate()
        self.log.local("fault_control", f"fault {name} deactivated", fault=name, reason=reason)
        return True

    def reset(self) -> list[str]:
        names = list(self.active)
        for name in names:
            self.deactivate(name, reason="reset")
        return names

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        return {
            "enabled": self.settings.faults_allowed,
            "available": {n: d.description for n, d in self.definitions.items()},
            "active": {
                f.name: {
                    "params": f.params.model_dump(),
                    "remaining_seconds": max(0, round(f.expires_at - now)),
                }
                for f in self.active.values()
            },
        }

    async def _expiry_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            now = time.time()
            for name in [n for n, f in self.active.items() if f.expires_at <= now]:
                self.deactivate(name, reason="expired")

    def start(self) -> None:
        self._task = asyncio.create_task(self._expiry_loop())

    async def stop(self) -> None:
        self.reset()
        if self._task:
            self._task.cancel()


def build_admin_router(manager: FaultManager, settings: ServiceSettings) -> APIRouter:
    router = APIRouter(prefix="/admin", tags=["admin (development only)"])
    expected = settings.fault_admin_token.get_secret_value()

    def require_token(x_opslens_admin_token: str = Header(default="")) -> None:
        if not hmac.compare_digest(x_opslens_admin_token.encode(), expected.encode()):
            raise HTTPException(status_code=401, detail="invalid admin token")

    deps = [Depends(require_token)]

    @router.get("/faults", dependencies=deps)
    async def list_faults() -> dict[str, Any]:
        return manager.snapshot()

    @router.post("/faults/reset", dependencies=deps)
    async def reset_faults() -> dict[str, Any]:
        return {"reset": manager.reset(), **manager.snapshot()}

    @router.post("/faults/{name}", dependencies=deps)
    async def activate_fault(name: str, body: ActivateRequest) -> dict[str, Any]:
        try:
            manager.activate(name, body.params, body.duration_seconds)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"unknown fault '{name}'") from None
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors(include_url=False, include_context=False)) from None
        return manager.snapshot()

    @router.delete("/faults/{name}", dependencies=deps)
    async def deactivate_fault(name: str) -> dict[str, Any]:
        if name not in manager.definitions:
            raise HTTPException(status_code=404, detail=f"unknown fault '{name}'")
        manager.deactivate(name)
        return manager.snapshot()

    return router


class MemoryPressureParams(BaseModel):
    target_mb: int = Field(default=256, ge=16, le=MEMORY_HARD_CAP_MB)
    churn: bool = True


class MemoryPressure:
    """Bounded memory-pressure simulator (labelled SIMULATED in all docs/UI).

    Allocates page-touched 16 MB chunks up to min(target, configured cap, hard cap)
    and optionally rewrites pages in a background thread (GIL + cache pressure).
    Released completely on deactivate.
    """

    def __init__(self, cap_mb: int) -> None:
        self.cap_mb = min(cap_mb, MEMORY_HARD_CAP_MB)
        self._chunks: list[mmap.mmap] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def allocated_mb(self) -> int:
        return len(self._chunks) * _CHUNK_MB

    def activate(self, params: BaseModel) -> None:
        assert isinstance(params, MemoryPressureParams)
        self.release()
        target = min(params.target_mb, self.cap_mb)
        size = _CHUNK_MB * 1024 * 1024
        with self._lock:
            for _ in range(max(1, target // _CHUNK_MB)):
                # Anonymous mmap: pages are returned to the OS on close(), so RSS really drops.
                chunk = mmap.mmap(-1, size)
                for offset in range(0, size, 4096):  # touch every page so it becomes resident
                    chunk[offset] = 1
                self._chunks.append(chunk)
        if params.churn:
            self._stop.clear()
            self._thread = threading.Thread(target=self._churn, name="memory-churn", daemon=True)
            self._thread.start()

    def _churn(self) -> None:
        idx = 0
        while not self._stop.is_set():
            with self._lock:
                if not self._chunks:
                    return
                chunk = self._chunks[idx % len(self._chunks)]
                for i in range(0, len(chunk), 4096):  # pure-Python loop holds the GIL
                    chunk[i] = (chunk[i] + 1) & 0xFF
            idx += 1
            time.sleep(0.002)

    def release(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        with self._lock:
            for chunk in self._chunks:
                chunk.close()
            self._chunks.clear()
        gc.collect()
