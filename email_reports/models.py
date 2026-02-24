from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(slots=True)
class MessageRecord:
    record_id: int
    received_ts: int
    received_iso: str
    subject: str
    sender: str
    preview: str
    path_to_data_file: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
