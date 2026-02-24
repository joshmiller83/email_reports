from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .models import MessageRecord


@dataclass(slots=True)
class ExtractOptions:
    sender_contains: list[str]
    subject_regex: str | None = None


class OutlookExtractor:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def fetch_messages(
        self,
        *,
        days: int,
        as_of: datetime,
        options: ExtractOptions,
        limit: int | None = None,
    ) -> list[MessageRecord]:
        cutoff_ts = int(as_of.timestamp()) - int(days * 86400)
        subject_re = re.compile(options.subject_regex, re.IGNORECASE) if options.subject_regex else None

        sender_filters = [item.strip().lower() for item in options.sender_contains if item.strip()]

        query = [
            "SELECT",
            "  Record_RecordID,",
            "  Message_TimeReceived,",
            "  COALESCE(Message_NormalizedSubject, ''),",
            "  COALESCE(Message_SenderAddressList, ''),",
            "  COALESCE(Message_Preview, ''),",
            "  COALESCE(PathToDataFile, '')",
            "FROM Mail",
            "WHERE Message_TimeReceived IS NOT NULL",
            "  AND Message_TimeReceived >= ?",
        ]
        params: list[object] = [cutoff_ts]

        if sender_filters:
            sender_clause = " OR ".join("lower(Message_SenderAddressList) LIKE ?" for _ in sender_filters)
            query.append(f"  AND ({sender_clause})")
            params.extend([f"%{needle}%" for needle in sender_filters])

        query.append("ORDER BY Message_TimeReceived ASC")

        if limit and limit > 0:
            query.append("LIMIT ?")
            params.append(limit)

        sql = "\n".join(query)

        rows: list[tuple[object, ...]] = []
        with sqlite3.connect(str(self.db_path)) as connection:
            rows = list(connection.execute(sql, params))

        records: list[MessageRecord] = []
        for row in rows:
            record_id, received_ts, subject, sender, preview, data_file = row
            ts_int = int(received_ts)
            if subject_re and not subject_re.search(str(subject)):
                continue

            received_iso = datetime.fromtimestamp(ts_int, tz=timezone.utc).isoformat()
            records.append(
                MessageRecord(
                    record_id=int(record_id),
                    received_ts=ts_int,
                    received_iso=received_iso,
                    subject=str(subject),
                    sender=str(sender),
                    preview=str(preview),
                    path_to_data_file=str(data_file),
                )
            )
        return records
