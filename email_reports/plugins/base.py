from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from email_reports.models import MessageRecord
from email_reports.outlook_extractor import ExtractOptions


class AnalysisPlugin(ABC):
    name: str

    @abstractmethod
    def build_extract_options(self, plugin_options: dict[str, Any]) -> ExtractOptions:
        raise NotImplementedError

    @abstractmethod
    def analyze(
        self,
        messages: list[MessageRecord],
        output_dir: Path,
        plugin_options: dict[str, Any],
    ) -> dict[str, Any]:
        raise NotImplementedError
