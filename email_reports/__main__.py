from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from email_reports.io_utils import write_csv, write_jsonl
from email_reports.outlook_extractor import ExtractOptions, OutlookExtractor
from email_reports.plugins import available_plugins, get_plugin

DEFAULT_OUTLOOK_DB = (
    "~/Library/Group Containers/UBF8T346G9.Office/Outlook/Outlook 15 Profiles/"
    "Main Profile/Data/Outlook.sqlite"
)


def _parse_as_of(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)

    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _load_config(config_path: str | None) -> dict[str, Any]:
    if not config_path:
        return {}
    with Path(config_path).expanduser().open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _resolve(cli_value: Any, cfg: dict[str, Any], key: str, default: Any) -> Any:
    return cli_value if cli_value is not None else cfg.get(key, default)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Outlook email analysis with pluggable report modules")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run extraction and a report plugin")
    run_parser.add_argument("plugin", nargs="?", choices=available_plugins(), help="Plugin name")
    run_parser.add_argument("--config", help="Path to JSON config file")
    run_parser.add_argument("--db-path", help="Path to Outlook.sqlite")
    run_parser.add_argument("--out-dir", help="Output directory")
    run_parser.add_argument("--days", type=int, help="Lookback window in days")
    run_parser.add_argument("--as-of", help="As-of date/time in ISO format (UTC if timezone missing)")
    run_parser.add_argument("--limit", type=int, help="Optional SQL limit")
    run_parser.add_argument("--sender-contains", action="append", help="Override sender filter substring")
    run_parser.add_argument("--subject-regex", help="Override subject regex")
    run_parser.add_argument("--extract-only", action="store_true", help="Only extract raw messages, no plugin analysis")
    run_parser.add_argument(
        "--duplicate-window-minutes",
        type=int,
        help="Uptime plugin option: bucket width for duplicate-wave detection",
    )
    run_parser.add_argument(
        "--wave-min-domains",
        type=int,
        help="Uptime plugin option: minimum domains in a duplicate-wave bucket",
    )

    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.command != "run":
        raise ValueError(f"Unsupported command: {args.command}")

    cfg = _load_config(args.config)

    plugin_name = _resolve(args.plugin, cfg, "plugin", None)
    if not plugin_name:
        raise SystemExit("No plugin selected. Pass plugin argument or set 'plugin' in config.")

    plugin = get_plugin(plugin_name)

    db_path = Path(_resolve(args.db_path, cfg, "db_path", DEFAULT_OUTLOOK_DB)).expanduser()
    days = int(_resolve(args.days, cfg, "days", 60))
    as_of = _parse_as_of(_resolve(args.as_of, cfg, "as_of", None))
    limit = _resolve(args.limit, cfg, "limit", None)

    out_dir_default = f"outputs/{plugin_name}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    out_dir = Path(_resolve(args.out_dir, cfg, "out_dir", out_dir_default)).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    plugin_options = dict(cfg.get("plugin_options", {}))
    if args.duplicate_window_minutes is not None:
        plugin_options["duplicate_window_minutes"] = args.duplicate_window_minutes
    if args.wave_min_domains is not None:
        plugin_options["wave_min_domains"] = args.wave_min_domains

    options = plugin.build_extract_options(plugin_options)
    if args.sender_contains:
        options = ExtractOptions(sender_contains=args.sender_contains, subject_regex=options.subject_regex)
    if args.subject_regex:
        options = ExtractOptions(sender_contains=options.sender_contains, subject_regex=args.subject_regex)

    extractor = OutlookExtractor(db_path)
    messages = extractor.fetch_messages(days=days, as_of=as_of, options=options, limit=limit)

    raw_rows = [record.to_dict() for record in messages]
    write_jsonl(out_dir / "raw_messages.jsonl", raw_rows)
    write_csv(out_dir / "raw_messages.csv", raw_rows)

    metadata = {
        "plugin": plugin_name,
        "db_path": str(db_path),
        "days": days,
        "as_of_utc": as_of.isoformat(),
        "raw_message_count": len(messages),
    }

    analysis_result: dict[str, Any] = {}
    if not args.extract_only:
        analysis_result = plugin.analyze(messages=messages, output_dir=out_dir, plugin_options=plugin_options)

    (out_dir / "run_metadata.json").write_text(
        json.dumps({"run": metadata, "analysis": analysis_result}, indent=2), encoding="utf-8"
    )

    print(f"Output directory: {out_dir}")
    print(f"Raw messages extracted: {len(messages)}")
    if analysis_result:
        print(f"Analysis summary: {json.dumps(analysis_result, indent=2)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
