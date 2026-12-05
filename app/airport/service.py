"""Workspace operations shared by the airport API and Pi tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from starlette.concurrency import run_in_threadpool

from app.airport.store import AirportBatchRecord, AirportStore
from app.simulation.airport import AirportModel
from app.simulation.airport_batch import AirportBatchSettings, compile_airport, run_batch


@dataclass(frozen=True)
class AirportWorkspace:
    store: AirportStore
    id: str

    async def apply_model(self, model: AirportModel, revision: str | None = None) -> AirportModel:
        compile_airport(model)
        async with self._lock:
            await run_in_threadpool(self.store.save_model, self.id, model, revision)
        return model

    async def configure(self, changes: dict[str, Any]) -> AirportBatchSettings:
        async with self._lock:
            settings = await run_in_threadpool(self.store.experiment_settings, self.id)
            updated = AirportBatchSettings.model_validate({**settings.model_dump(), **changes})
            await run_in_threadpool(self.store.save_experiment_settings, self.id, updated)
            return updated

    async def run_batch(self, settings: AirportBatchSettings | None = None) -> AirportBatchRecord:
        async with self._lock:
            model, _, _ = await run_in_threadpool(self.store.settings, self.id)
            if settings is None:
                settings = await run_in_threadpool(self.store.experiment_settings, self.id)
            batch, traces = await run_in_threadpool(run_batch, model, settings)
            return await run_in_threadpool(self.store.record_batch, self.id, model, batch, traces)

    async def delete_history(self, run_id: str) -> bool:
        async with self._lock:
            return await run_in_threadpool(self.store.delete_history, self.id, run_id)

    @property
    def _lock(self):
        return self.store.workspace_lock(self.id)
