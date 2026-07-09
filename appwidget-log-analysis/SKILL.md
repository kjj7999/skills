---
name: appwidget-log-analysis
description: Analyze large local dumpState files, logcat text, and AppWidget dumps without loading entire files into the model context. Use this skill when the user asks to search, filter, summarize, inspect, or triage large .log/.txt files, especially hundreds-of-MB Android logs, AppWidgetService/AppWidgetManager/AppWidgetHost/AppWidgetProvider issues, regex searches, time-range searches, or extraction of AppWidget dump sections.
---

# AppWidget Log Analysis

## Core Rule

Never paste or load a large raw log file into the model context.

Use the bundled Python scripts first. They use only the Python standard library and are safe to run without project-specific dependencies.

Default limits:

- Return at most 200 matching logcat lines unless the user asks for more.
- Return compact JSON summaries by default.
- Save or reference large extracted output as a file instead of placing it in the final answer.
- Ask the user to narrow time range, chips, or regex when a result is too broad.

## Workflow

1. Identify the log file path and the user's goal.
2. Choose the smallest local script operation that can answer the question.
3. Run the script with explicit limits.
4. Inspect the JSON result.
5. Report only the relevant counts, suspicious lines, sections, and next narrowing suggestions.

## Logcat Search

Use `scripts/search_logcat.py` for regex, chip, and time-range searches.

Before asking the user to choose a time range, detect the available logcat range:

```bash
python scripts/search_logcat.py --file dumpState.log --time-range
```

This uses `.log-cache` by default. The cache is reused when the source file size and modification time still match.

Example:

```bash
python scripts/search_logcat.py --file dumpState.log --from "05-21 18:48:44.000" --to "05-21 18:56:00.000" --chip AppWidgetServiceImpl --chip AppWidgetHost --regex "bindRemoteViews|update.*widget" --limit 200
```

Filter semantics:

- Time range is applied first using fixed-width text comparison.
- Preset chips and dynamic regex patterns form one OR group.
- `--within-regex` is applied as an additional AND condition after the OR group.
- If no chip or regex is provided, the script searches all logcat lines in the time range.

Use `--raw` only when the user explicitly needs raw text output.

## AppWidget Dump Extraction

Use `scripts/extract_appwidget.py` when the user asks about AppWidget dump structure, providers, widgets, hosts, grants, histories, or raw AppWidget dump extraction.

This script caches the extracted AppWidget dump by default under `.log-cache`. The cache is reused when the source file size and modification time still match. Use `--no-cache` only when the user explicitly asks to bypass caching.

Example:

```bash
python scripts/extract_appwidget.py --file dumpState.log --summary
```

To choose a cache location:

```bash
python scripts/extract_appwidget.py --file dumpState.log --summary --cache-dir .log-cache
```

For raw extraction:

```bash
python scripts/extract_appwidget.py --file dumpState.log --raw --output appwidget_dump.log
```

For full structured JSON:

```bash
python scripts/extract_appwidget.py --file dumpState.log --json --output appwidget.json
```

The structured JSON includes `metrics`, `sections`, `hosts`, `widgets`, `providers`, `grants`, and `histories`. Prefer this output when the user wants to inspect entities repeatedly.

For a human-readable widget view:

```bash
python scripts/extract_appwidget.py --file dumpState.log --widgets-table
```

This prints Markdown tables grouped by Host. Host headings include `hostId`. Widget rows are not merged; rows are sorted so identical provider/component entries stay adjacent.

For related logcat lines of one widget:

```bash
python scripts/widget_related_logcat.py --file dumpState.log --widget 8
```

This first reads the cached AppWidget dump, finds the widget provider UID, host UID, and widget id, then scans logcat with focused filters. It includes: (1) provider UID column logs matching the topic regex, (2) all `AppWidgetServiceImpl` logs, and (3) host UID column logs mentioning the widget id. It writes matching raw lines to a `.log-cache/*.related.log` file and prints JSON metadata plus a small preview.

The JSON result also includes `summary` and `timeline` for quick triage:

- `providerOnReceiveCount`: provider-side `AppWidgetReceiver`/`AppWidgetProvider` `onReceive` events.
- `appWidgetManagerUpdateCount`: exact `AppWidgetManager: updateAppWidget()` calls for the selected widget id only. Do not count same-provider updates for other widget ids, `AppWidgetServiceImpl`, host view rendering, option updates, notify logs, or other update-like lines here.
- `providerWideAppWidgetManagerUpdateCount`: same-provider `AppWidgetManager: updateAppWidget()` calls including other widget ids. Treat this as secondary context, not the primary widget summary.
- `selectedWidgetProviderOnReceiveCount` and `selectedWidgetUpdateCount`: event counts whose raw line directly mentions the selected widget id.
- `timeline`: ordered snippets for provider `onReceive` and selected-widget `AppWidgetManager: updateAppWidget()` calls only. Same-provider updates for other widget ids are excluded from the default timeline.

Use `--timeline-limit` to control how many timeline events are returned in JSON. The raw union log file still contains all matched lines.

## Intent Mapping

- "overview", "first look", "analyze this log": run `search_logcat.py --time-range` and `extract_appwidget.py --summary`.
- "show widgets", "widget list": run `extract_appwidget.py --widgets-table`.
- "show widget <id>": use `extract_appwidget.py --json`, find the widget, and show its raw block first.
- "widget <id> related history/logs": run `widget_related_logcat.py --widget <id>`.
- "search logcat": run `search_logcat.py` with time, chip, regex, and limit filters.

The AppWidget dump starts at:

```text
DUMP OF SERVICE appwidget:
```

and ends at a line containing:

```text
was the duration of dumpsys appwidget, ending at:
```

## Reporting Guidance

When reporting results:

- Include the file name, filters used, matched count, returned count, and truncation status.
- Include line numbers for evidence.
- Quote only short relevant raw snippets.
- Prefer "these are the strongest matching lines" over exhaustive dumps.
- For AppWidget analysis, separate Hosts, Widgets, Providers, Grants, and Histories.
- For requests like "show widget 8", "show this provider", or "show this host", show the raw block first unless the user explicitly asks for a table, summary, or field explanation.
- Add parsed fields only after the raw block, and keep them secondary until the user gives a more specific detail instruction.

## Safety and Cost Control

- Do not send raw logs to external APIs unless the user explicitly asks and accepts that filtered log content may leave the machine.
- Do not use LLM token context as a search engine for large logs.
- Do not run broad regex searches without a limit.
- Do not infer exact total counts from truncated results; report `truncated: true` when applicable.
