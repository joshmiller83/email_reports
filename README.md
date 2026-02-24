# email_reports

Modular Outlook email analysis pipeline with plugin-based reports.

## Current plugin

- `uptime_robot`: extracts UptimeRobot `Monitor is UP/DOWN` alerts, builds incidents, trend summaries, duplicate-wave candidates, and a downtime scatter chart.

## Setup (venv)

```bash
python3 -m venv .venv
source .venv/bin/activate
```

No third-party dependencies are required for the current plugin, so you can run directly with `python -m email_reports`.

## Run with CLI args

```bash
source .venv/bin/activate
python -m email_reports run uptime_robot \
  --db-path "~/Library/Group Containers/UBF8T346G9.Office/Outlook/Outlook 15 Profiles/Main Profile/Data/Outlook.sqlite" \
  --days 60 \
  --out-dir outputs/uptime_robot_last_60_days
```

## Run with config file

```bash
source .venv/bin/activate
python -m email_reports run --config config/uptime_robot.example.json
```

## Key outputs

- `raw_messages.jsonl`: flat file extraction (Python-friendly)
- `raw_messages.csv`: raw extraction in CSV
- `uptime_events.csv`: parsed UP/DOWN events with monitor/domain extraction
- `uptime_incidents.csv`: DOWN->UP incident windows and downtime
- `domain_summary.csv`: grouped downtime by domain
- `daily_trends.csv`: daily trend rollups
- `duplicate_wave_candidates.csv`: timestamp-linked cross-domain wave candidates
- `downtime_scatter.svg`: chart where point size scales with downtime
- `uptime_robot_report.md`: markdown report with highlights

## Notes

- The tool attempts to parse explicit downtime duration from email text when present. If it is absent, downtime is inferred using `DOWN` to next `UP` timestamps for the same domain.
- Duplicate candidates are detected in two ways:
  - repeated `DOWN` notices before an `UP` for the same domain
  - cross-domain waves where many notices share the same timestamp bucket

## Extending with new plugins

1. Create `email_reports/plugins/<name>.py` implementing `AnalysisPlugin`.
2. Register it in `email_reports/plugins/__init__.py`.
3. Add plugin-specific options in config/CLI as needed.
