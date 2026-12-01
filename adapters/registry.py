"""Plugin discovery and registration."""

from __future__ import annotations

from typing import Callable, Dict, Type

from adapters.base import BaseDataSourceAdapter
from adapters.plugins.mimic_replay import MimicReplayAdapter
from adapters.plugins.synthetic_generator import SyntheticGeneratorAdapter

AdapterFactory = Callable[[], BaseDataSourceAdapter]

_REGISTRY: Dict[str, AdapterFactory] = {
    MimicReplayAdapter.plugin_id: MimicReplayAdapter,
    SyntheticGeneratorAdapter.plugin_id: SyntheticGeneratorAdapter,
}


def register_adapter(plugin_id: str, factory: AdapterFactory) -> None:
    _REGISTRY[plugin_id] = factory


def list_plugin_ids() -> list[str]:
    return sorted(_REGISTRY.keys())


def create_adapter(plugin_id: str) -> BaseDataSourceAdapter:
    factory = _REGISTRY.get(plugin_id)
    if not factory:
        raise KeyError(f"Unknown plugin: {plugin_id}")
    return factory()