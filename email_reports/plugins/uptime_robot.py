from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from statistics import mean
from typing import Any

from email_reports.io_utils import write_csv, write_jsonl
from email_reports.models import MessageRecord
from email_reports.outlook_extractor import ExtractOptions
from email_reports.plugins.base import AnalysisPlugin

SUBJECT_RE = re.compile(r"^Monitor\s+is\s+(?P<status>UP|DOWN):\s*(?P<monitor>.+?)\s*$", re.IGNORECASE)
URL_RE = re.compile(r"https?://(?P<host>[A-Za-z0-9.-]+)")
DOMAIN_RE = re.compile(r"(?P<host>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
DURATION_PATTERNS = [
    re.compile(
        r"down\s+for\s+(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"duration\s*[:\-]\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?)",
        re.IGNORECASE,
    ),
]


@dataclass(slots=True)
class UptimeEvent:
    record_id: int
    timestamp: int
    timestamp_iso: str
    status: str
    monitor_name: str
    domain: str
    subject: str
    sender: str
    duration_minutes_from_text: float | None


@dataclass(slots=True)
class Incident:
    domain: str
    start_ts: int
    end_ts: int | None
    start_iso: str
    end_iso: str | None
    down_notice_count: int
    downtime_minutes: float | None
    downtime_source: str


class UptimeRobotPlugin(AnalysisPlugin):
    name = "uptime_robot"

    def build_extract_options(self, plugin_options: dict[str, Any]) -> ExtractOptions:
        sender_contains = plugin_options.get("sender_contains") or ["uptimerobot.com"]
        subject_regex = plugin_options.get("subject_regex") or SUBJECT_RE.pattern
        return ExtractOptions(sender_contains=list(sender_contains), subject_regex=str(subject_regex))

    def analyze(
        self,
        messages: list[MessageRecord],
        output_dir: Path,
        plugin_options: dict[str, Any],
    ) -> dict[str, Any]:
        events = self._parse_events(messages)
        incidents = self._build_incidents(events)

        duplicate_window_minutes = int(plugin_options.get("duplicate_window_minutes", 2))
        wave_min_domains = int(plugin_options.get("wave_min_domains", 2))
        duplicate_waves = self._find_duplicate_waves(
            events,
            duplicate_window_minutes=duplicate_window_minutes,
            wave_min_domains=wave_min_domains,
        )

        output_dir.mkdir(parents=True, exist_ok=True)

        event_rows = [asdict(event) for event in events]
        incident_rows = [asdict(incident) for incident in incidents]
        domain_rows = self._domain_summary_rows(incidents)
        trend_rows = self._daily_trend_rows(incidents)

        write_jsonl(output_dir / "uptime_events.jsonl", event_rows)
        write_csv(output_dir / "uptime_events.csv", event_rows)
        write_csv(output_dir / "uptime_incidents.csv", incident_rows)
        write_csv(output_dir / "domain_summary.csv", domain_rows)
        write_csv(output_dir / "daily_trends.csv", trend_rows)
        write_csv(output_dir / "duplicate_wave_candidates.csv", duplicate_waves)

        chart_path = output_dir / "downtime_scatter.svg"
        self._write_scatter_svg(incidents, chart_path)

        report = self._build_report_markdown(
            events=events,
            incidents=incidents,
            duplicate_waves=duplicate_waves,
            domain_rows=domain_rows,
            trend_rows=trend_rows,
            duplicate_window_minutes=duplicate_window_minutes,
            wave_min_domains=wave_min_domains,
            chart_filename=chart_path.name,
        )
        report_path = output_dir / "uptime_robot_report.md"
        report_path.write_text(report, encoding="utf-8")

        return {
            "events": len(events),
            "incidents": len(incidents),
            "domains": len({event.domain for event in events}),
            "duplicate_wave_candidates": len(duplicate_waves),
            "report_path": str(report_path),
            "chart_path": str(chart_path),
        }

    def _parse_events(self, messages: list[MessageRecord]) -> list[UptimeEvent]:
        events: list[UptimeEvent] = []
        for message in messages:
            matched = SUBJECT_RE.search(message.subject.strip())
            if not matched:
                continue
            status = matched.group("status").upper()
            monitor_name = matched.group("monitor").strip()
            domain = self._extract_domain(monitor_name, message.preview)
            duration_minutes_from_text = self._extract_downtime_minutes(message.preview)
            events.append(
                UptimeEvent(
                    record_id=message.record_id,
                    timestamp=message.received_ts,
                    timestamp_iso=message.received_iso,
                    status=status,
                    monitor_name=monitor_name,
                    domain=domain,
                    subject=message.subject,
                    sender=message.sender,
                    duration_minutes_from_text=duration_minutes_from_text,
                )
            )

        events.sort(key=lambda item: item.timestamp)
        return events

    def _build_incidents(self, events: list[UptimeEvent]) -> list[Incident]:
        events_by_domain: dict[str, list[UptimeEvent]] = defaultdict(list)
        for event in events:
            events_by_domain[event.domain].append(event)

        incidents: list[Incident] = []
        for domain, domain_events in events_by_domain.items():
            active_start: UptimeEvent | None = None
            down_notice_count = 0

            for event in domain_events:
                if event.status == "DOWN":
                    if active_start is None:
                        active_start = event
                        down_notice_count = 1
                    else:
                        down_notice_count += 1
                    continue

                if event.status == "UP" and active_start is not None:
                    computed_minutes = (event.timestamp - active_start.timestamp) / 60.0
                    text_minutes = event.duration_minutes_from_text
                    duration = text_minutes if text_minutes is not None else max(computed_minutes, 0.0)
                    source = "body_text" if text_minutes is not None else "timestamp_pair"

                    incidents.append(
                        Incident(
                            domain=domain,
                            start_ts=active_start.timestamp,
                            end_ts=event.timestamp,
                            start_iso=active_start.timestamp_iso,
                            end_iso=event.timestamp_iso,
                            down_notice_count=down_notice_count,
                            downtime_minutes=round(duration, 2),
                            downtime_source=source,
                        )
                    )
                    active_start = None
                    down_notice_count = 0

            if active_start is not None:
                incidents.append(
                    Incident(
                        domain=domain,
                        start_ts=active_start.timestamp,
                        end_ts=None,
                        start_iso=active_start.timestamp_iso,
                        end_iso=None,
                        down_notice_count=down_notice_count,
                        downtime_minutes=None,
                        downtime_source="unresolved",
                    )
                )

        incidents.sort(key=lambda item: (item.start_ts, item.domain))
        return incidents

    def _find_duplicate_waves(
        self,
        events: list[UptimeEvent],
        *,
        duplicate_window_minutes: int,
        wave_min_domains: int,
    ) -> list[dict[str, Any]]:
        bucket_seconds = max(1, duplicate_window_minutes) * 60
        grouped: dict[tuple[int, str], list[UptimeEvent]] = defaultdict(list)

        for event in events:
            bucket_start = (event.timestamp // bucket_seconds) * bucket_seconds
            grouped[(bucket_start, event.status)].append(event)

        rows: list[dict[str, Any]] = []
        for (bucket_start, status), bucket_events in sorted(grouped.items()):
            domains = sorted({item.domain for item in bucket_events})
            if len(domains) < wave_min_domains:
                continue
            rows.append(
                {
                    "bucket_start_iso": datetime.fromtimestamp(bucket_start, tz=timezone.utc).isoformat(),
                    "status": status,
                    "event_count": len(bucket_events),
                    "domain_count": len(domains),
                    "domains": ";".join(domains),
                    "record_ids": ";".join(str(item.record_id) for item in bucket_events),
                }
            )
        return rows

    def _domain_summary_rows(self, incidents: list[Incident]) -> list[dict[str, Any]]:
        by_domain: dict[str, list[Incident]] = defaultdict(list)
        for incident in incidents:
            by_domain[incident.domain].append(incident)

        rows: list[dict[str, Any]] = []
        for domain, group in sorted(by_domain.items(), key=lambda pair: pair[0]):
            completed = [item for item in group if item.downtime_minutes is not None]
            unresolved = [item for item in group if item.downtime_minutes is None]
            total_minutes = round(sum(item.downtime_minutes or 0.0 for item in group), 2)
            avg_minutes = round(mean([item.downtime_minutes for item in completed]), 2) if completed else 0.0
            duplicate_notices = sum(max(item.down_notice_count - 1, 0) for item in completed)

            rows.append(
                {
                    "domain": domain,
                    "incident_count": len(group),
                    "resolved_incident_count": len(completed),
                    "unresolved_incident_count": len(unresolved),
                    "total_downtime_minutes": total_minutes,
                    "avg_downtime_minutes": avg_minutes,
                    "extra_down_notices": duplicate_notices,
                }
            )

        rows.sort(key=lambda row: (row["total_downtime_minutes"], row["incident_count"]), reverse=True)
        return rows

    def _daily_trend_rows(self, incidents: list[Incident]) -> list[dict[str, Any]]:
        by_day: dict[str, list[Incident]] = defaultdict(list)
        for incident in incidents:
            day = datetime.fromtimestamp(incident.start_ts, tz=timezone.utc).date().isoformat()
            by_day[day].append(incident)

        rows: list[dict[str, Any]] = []
        for day, group in sorted(by_day.items()):
            rows.append(
                {
                    "day_utc": day,
                    "incident_count": len(group),
                    "resolved_incident_count": sum(1 for item in group if item.downtime_minutes is not None),
                    "total_downtime_minutes": round(sum(item.downtime_minutes or 0.0 for item in group), 2),
                    "multi_notice_incident_count": sum(1 for item in group if item.down_notice_count > 1),
                }
            )
        return rows

    def _build_report_markdown(
        self,
        *,
        events: list[UptimeEvent],
        incidents: list[Incident],
        duplicate_waves: list[dict[str, Any]],
        domain_rows: list[dict[str, Any]],
        trend_rows: list[dict[str, Any]],
        duplicate_window_minutes: int,
        wave_min_domains: int,
        chart_filename: str,
    ) -> str:
        lines: list[str] = []
        lines.append("# Uptime Robot Report")
        lines.append("")
        lines.append(f"- Total parsed events: {len(events)}")
        lines.append(f"- Total incidents (DOWN->UP pairs + unresolved): {len(incidents)}")
        lines.append(f"- Unique monitored domains: {len({item.domain for item in events})}")
        lines.append(f"- Duplicate wave candidates: {len(duplicate_waves)}")
        lines.append(
            f"- Duplicate wave definition: >= {wave_min_domains} domains with same status inside {duplicate_window_minutes}-minute buckets"
        )
        lines.append("")
        lines.append(f"![Downtime scatter]({chart_filename})")
        lines.append("")
        lines.append("## Top Domains by Downtime")
        lines.append("")
        if not domain_rows:
            lines.append("No incidents found.")
        else:
            lines.append("| Domain | Incidents | Total downtime (min) | Avg downtime (min) | Extra DOWN notices |")
            lines.append("|---|---:|---:|---:|---:|")
            for row in domain_rows[:20]:
                lines.append(
                    f"| {row['domain']} | {row['incident_count']} | {row['total_downtime_minutes']} | {row['avg_downtime_minutes']} | {row['extra_down_notices']} |"
                )

        lines.append("")
        lines.append("## Trend Highlights")
        lines.append("")
        if trend_rows:
            worst_day = max(trend_rows, key=lambda row: row["total_downtime_minutes"])
            lines.append(
                f"- Highest total downtime day (UTC): {worst_day['day_utc']} ({worst_day['total_downtime_minutes']} minutes)"
            )
            multi_notice_days = [row for row in trend_rows if row["multi_notice_incident_count"] > 0]
            lines.append(f"- Days with multi-notice incidents: {len(multi_notice_days)}")
        else:
            lines.append("No daily trends available.")

        lines.append("")
        lines.append("## Duplicate Wave Candidates")
        lines.append("")
        if duplicate_waves:
            lines.append("| Bucket (UTC) | Status | Domains | Events |")
            lines.append("|---|---|---:|---:|")
            for row in duplicate_waves[:50]:
                lines.append(
                    f"| {row['bucket_start_iso']} | {row['status']} | {row['domain_count']} | {row['event_count']} |"
                )
            if len(duplicate_waves) > 50:
                lines.append("")
                lines.append(f"Only first 50 of {len(duplicate_waves)} rows are shown here.")
        else:
            lines.append("No duplicate wave candidates were detected with current thresholds.")

        lines.append("")
        lines.append("## Interpretation")
        lines.append("")
        lines.append(
            "- Repeated DOWN notices for the same domain before an UP notice are likely duplicate notifications for one outage window."
        )
        lines.append(
            "- Cross-domain waves in the same minute bucket may indicate shared upstream issues or duplicated alert fan-out from the monitoring provider."
        )
        lines.append(
            "- Downtime duration is parsed from message text when available; otherwise it is inferred from timestamp pairs (DOWN->UP)."
        )

        return "\n".join(lines) + "\n"

    def _write_scatter_svg(self, incidents: list[Incident], path: Path) -> None:
        resolved = [incident for incident in incidents if incident.end_ts is not None and incident.downtime_minutes is not None]
        width = 1400
        height = 760
        margin_left = 220
        margin_right = 40
        margin_top = 40
        margin_bottom = 60

        if not resolved:
            svg = (
                f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}'>"
                "<rect width='100%' height='100%' fill='#f7f7f7'/>"
                "<text x='40' y='80' font-family='Helvetica, Arial, sans-serif' font-size='24' fill='#333'>"
                "No resolved downtime incidents available for chart"
                "</text></svg>"
            )
            path.write_text(svg, encoding="utf-8")
            return

        domains = sorted({incident.domain for incident in resolved})
        domain_to_y: dict[str, float] = {}
        plot_height = height - margin_top - margin_bottom
        y_step = max(14.0, plot_height / max(1, len(domains) - 1))
        for index, domain in enumerate(domains):
            domain_to_y[domain] = margin_top + (index * y_step)

        min_ts = min(item.start_ts for item in resolved)
        max_ts = max(item.end_ts or item.start_ts for item in resolved)
        ts_span = max(1, max_ts - min_ts)
        plot_width = width - margin_left - margin_right

        def x_pos(ts: int) -> float:
            return margin_left + ((ts - min_ts) / ts_span) * plot_width

        circles: list[str] = []
        for item in resolved:
            cx = x_pos(item.start_ts)
            cy = domain_to_y[item.domain]
            radius = 3.0 + min(18.0, math.sqrt(max(item.downtime_minutes or 0.0, 0.1)))
            circles.append(
                f"<circle cx='{cx:.2f}' cy='{cy:.2f}' r='{radius:.2f}' fill='#d64c3b' fill-opacity='0.5' stroke='#9b2f22' stroke-width='1'/>"
            )

        y_labels = "\n".join(
            f"<text x='{margin_left - 10}' y='{domain_to_y[domain] + 4:.2f}' text-anchor='end' "
            f"font-family='Helvetica, Arial, sans-serif' font-size='11' fill='#333'>{escape(domain)}</text>"
            for domain in domains
        )

        x_axis_labels: list[str] = []
        tick_count = 6
        for index in range(tick_count + 1):
            tick_ts = min_ts + int((index / tick_count) * ts_span)
            tick_x = x_pos(tick_ts)
            label = datetime.fromtimestamp(tick_ts, tz=timezone.utc).strftime("%Y-%m-%d")
            x_axis_labels.append(
                f"<line x1='{tick_x:.2f}' y1='{height - margin_bottom}' x2='{tick_x:.2f}' y2='{height - margin_bottom + 5}' stroke='#333' stroke-width='1'/>"
            )
            x_axis_labels.append(
                f"<text x='{tick_x:.2f}' y='{height - margin_bottom + 22}' text-anchor='middle' "
                f"font-family='Helvetica, Arial, sans-serif' font-size='11' fill='#333'>{label}</text>"
            )

        svg = "\n".join(
            [
                f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}'>",
                "<rect width='100%' height='100%' fill='#fdfdfc'/>",
                f"<text x='{margin_left}' y='24' font-family='Helvetica, Arial, sans-serif' font-size='20' fill='#222'>",
                "Downtime Over Time (bubble size = downtime minutes)",
                "</text>",
                f"<line x1='{margin_left}' y1='{height - margin_bottom}' x2='{width - margin_right}' y2='{height - margin_bottom}' stroke='#333' stroke-width='1.5'/>",
                f"<line x1='{margin_left}' y1='{margin_top - 10}' x2='{margin_left}' y2='{height - margin_bottom}' stroke='#333' stroke-width='1.5'/>",
                y_labels,
                *x_axis_labels,
                *circles,
                "</svg>",
            ]
        )
        path.write_text(svg, encoding="utf-8")

    def _extract_domain(self, monitor_name: str, preview: str) -> str:
        monitor_name = monitor_name.strip().strip("/")
        url_match = URL_RE.search(monitor_name)
        if url_match:
            return url_match.group("host").lower()

        domain_match = DOMAIN_RE.search(monitor_name)
        if domain_match:
            return domain_match.group("host").lower()

        preview_match = URL_RE.search(preview)
        if preview_match:
            return preview_match.group("host").lower()

        normalized = re.sub(r"[^a-z0-9.-]+", "-", monitor_name.lower()).strip("-")
        return normalized or "unknown"

    def _extract_downtime_minutes(self, text: str) -> float | None:
        if not text:
            return None
        for pattern in DURATION_PATTERNS:
            match = pattern.search(text)
            if not match:
                continue
            value = float(match.group("value"))
            unit = match.group("unit").lower()
            if unit.startswith("sec"):
                return round(value / 60.0, 2)
            if unit.startswith("hour") or unit.startswith("hr"):
                return round(value * 60.0, 2)
            return round(value, 2)
        return None
