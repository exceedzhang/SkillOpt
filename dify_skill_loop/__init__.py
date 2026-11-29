"""DifySkillLoop — bridge Dify production traffic into the SkillOpt sleep loop.

This package is deliberately standalone:

- It only *reads* from ClickHouse, the storage behind a self-hosted
  Langfuse v4 deployment (``default.events_core``), via the optional
  ``clickhouse-connect`` extra (``pip install skillopt[dify]``). The
  driver is imported lazily, so importing this package never requires
  ClickHouse to be installed or reachable.
- It turns Dify conversation spans into a reviewed
  ``skillopt_sleep.tasks.v1`` task file consumed by ``skillopt-sleep``
  (read-only reuse of ``skillopt_sleep`` types and helpers).
- It packages an adopted ``SKILL.md`` into a Dify-importable skill zip.

It never writes into ``skillopt/`` or ``skillopt_sleep/`` and never
publishes to Dify automatically (deploy is a human-confirmed import).
"""

from __future__ import annotations

from dify_skill_loop.config import (
    DifyIntegrationConfig,
    load_config,
)

__version__ = "0.1.0"

__all__ = ["DifyIntegrationConfig", "__version__", "load_config"]
