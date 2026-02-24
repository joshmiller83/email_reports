from __future__ import annotations

from email_reports.plugins.base import AnalysisPlugin
from email_reports.plugins.uptime_robot import UptimeRobotPlugin

_PLUGINS: dict[str, AnalysisPlugin] = {
    UptimeRobotPlugin.name: UptimeRobotPlugin(),
}


def get_plugin(name: str) -> AnalysisPlugin:
    try:
        return _PLUGINS[name]
    except KeyError as exc:
        known = ", ".join(sorted(_PLUGINS))
        raise ValueError(f"Unknown plugin '{name}'. Available: {known}") from exc


def available_plugins() -> list[str]:
    return sorted(_PLUGINS)
