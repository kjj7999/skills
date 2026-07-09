#!/usr/bin/env python3
"""Extract logcat lines related to one AppWidget widget using focused local filters."""

from __future__ import annotations

import argparse
import hashlib
import json
import mmap
from pathlib import Path
import re
import sys
from time import perf_counter

from extract_appwidget import load_or_extract_block, structured_block
from search_logcat import extract_time_prefix


DEFAULT_TOPIC_REGEX = r"(GWT|Widget|AppWidget|RemoteViews|update|provider|host)"
APPWIDGET_SERVICE_IMPL_TAG = b"AppWidgetServiceImpl"
PROVIDER_ON_RECEIVE_PATTERN = re.compile(
    rb"(?i)(AppWidgetReceiver|AppWidgetProvider|WidgetProvider).*\bonReceive\b|\bonReceive\b.*(AppWidgetReceiver|AppWidgetProvider|WidgetProvider)"
)
APPWIDGET_MANAGER_UPDATE_PATTERN = re.compile(
    rb"(?i)\bAppWidgetManager:\s*updateAppWidget\(\)"
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, help="Path to a .log/.txt/dumpState file.")
    parser.add_argument("--widget", required=True, help="Widget id to inspect.")
    parser.add_argument("--from", dest="from_time", help="Inclusive MM-DD HH:mm:ss.SSS lower bound.")
    parser.add_argument("--to", dest="to_time", help="Inclusive MM-DD HH:mm:ss.SSS upper bound.")
    parser.add_argument("--topic-regex", default=DEFAULT_TOPIC_REGEX, help="Regex applied after UID column match.")
    parser.add_argument(
        "--cache-dir",
        default=".log-cache",
        help="Directory for AppWidget and related-log output cache. Default: .log-cache.",
    )
    parser.add_argument("--output", help="Output .log path. Default: cache-dir based related log path.")
    parser.add_argument("--preview", type=int, default=20, help="Number of matched lines to include in JSON preview.")
    parser.add_argument("--timeline-limit", type=int, default=100, help="Maximum timeline events to include in JSON.")
    args = parser.parse_args()

    path = Path(args.file)
    cache_dir = Path(args.cache_dir)
    started = perf_counter()

    try:
        result = extract_widget_related_logcat(
            path=path,
            widget_id=args.widget,
            from_time=args.from_time,
            to_time=args.to_time,
            topic_regex=args.topic_regex,
            cache_dir=cache_dir,
            output=Path(args.output) if args.output else None,
            preview_limit=args.preview,
            timeline_limit=args.timeline_limit,
        )
    except re.error as exc:
        print(json.dumps({"error": f"Invalid regex: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2

    result["elapsedSeconds"] = round(perf_counter() - started, 3)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["found"] else 1


def extract_widget_related_logcat(
    path: Path,
    widget_id: str,
    from_time: str | None,
    to_time: str | None,
    topic_regex: str,
    cache_dir: Path,
    output: Path | None,
    preview_limit: int,
    timeline_limit: int,
) -> dict:
    block = load_or_extract_block(path, cache_dir)
    if block is None:
        return {"file": str(path), "found": False, "reason": "AppWidget dump not found"}

    appwidget = structured_block(path, block)
    widget = next((item for item in appwidget["widgets"] if str(item.get("id")) == str(widget_id)), None)
    if widget is None:
        return {"file": str(path), "found": False, "reason": f"Widget {widget_id} not found"}

    provider_uid = widget.get("fields", {}).get("provider_app")
    if not provider_uid:
        return {"file": str(path), "found": False, "reason": f"Widget {widget_id} has no provider_app uid"}
    host_uid = widget.get("fields", {}).get("host_app")
    if not host_uid:
        return {"file": str(path), "found": False, "reason": f"Widget {widget_id} has no host_app uid"}

    output_path = output or default_output_path(path, widget_id, cache_dir)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    uid_bytes = provider_uid.encode("ascii", errors="ignore")
    uid_needle = b" " + uid_bytes + b" "
    host_uid_bytes = host_uid.encode("ascii", errors="ignore")
    host_uid_needle = b" " + host_uid_bytes + b" "
    widget_bytes = str(widget_id).encode("ascii", errors="ignore")
    topic = re.compile(topic_regex.encode("utf-8"), re.IGNORECASE)

    reason_counts = {
        "provider_uid_topic": 0,
        "appwidget_service_impl": 0,
        "host_uid_widget_id": 0,
    }
    event_counts = {
        "provider_on_receive": 0,
        "appwidget_manager_update": 0,
    }
    selected_widget_event_counts = {
        "provider_on_receive": 0,
        "appwidget_manager_update": 0,
    }
    preview: list[dict] = []
    timeline: list[dict] = []
    timeline_total = 0
    provider_wide_timeline_total = 0
    matches: dict[int, dict] = {}
    uid_candidates = 0
    uid_matched = 0

    with path.open("rb") as source:
        with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
            scanned_lines = None
            for offset in iter_find(mapped, uid_needle):
                uid_candidates += 1
                line_start, raw = line_at(mapped, offset)
                if not in_time_range(raw, from_time, to_time):
                    continue
                if not has_uid_column(raw, uid_bytes):
                    continue
                uid_matched += 1
                if topic.search(raw):
                    add_match(matches, line_start, raw, "provider_uid_topic")

            for offset in iter_find(mapped, APPWIDGET_SERVICE_IMPL_TAG):
                line_start, raw = line_at(mapped, offset)
                if not in_time_range(raw, from_time, to_time):
                    continue
                add_match(matches, line_start, raw, "appwidget_service_impl")

            host_uid_candidates = 0
            host_uid_matched = 0
            for offset in iter_find(mapped, host_uid_needle):
                host_uid_candidates += 1
                line_start, raw = line_at(mapped, offset)
                if not in_time_range(raw, from_time, to_time):
                    continue
                if not has_uid_column(raw, host_uid_bytes):
                    continue
                host_uid_matched += 1
                if mentions_widget(raw, widget_bytes):
                    add_match(matches, line_start, raw, "host_uid_widget_id")

            ordered = sorted(matches.items())
            with output_path.open("wb") as sink:
                last_offset = 0
                line_number = 1
                for offset, entry in ordered:
                    line_number += mapped[last_offset:offset].count(b"\n")
                    last_offset = offset
                    raw = entry["raw"]
                    reasons = sorted(entry["reasons"])

                    for reason in reasons:
                        reason_counts[reason] += 1
                    event_types = classify_timeline_events(raw)
                    selected_widget_event = mentions_widget(raw, widget_bytes)
                    for event_type in event_types:
                        event_counts[event_type] += 1
                        include_in_timeline = event_type == "provider_on_receive" or selected_widget_event
                        if selected_widget_event:
                            selected_widget_event_counts[event_type] += 1
                        provider_wide_timeline_total += 1
                        if include_in_timeline:
                            timeline_total += 1
                        if include_in_timeline and len(timeline) < timeline_limit:
                            timeline.append(
                                {
                                    "lineNumber": line_number,
                                    "time": extract_time_prefix(raw),
                                    "type": event_type,
                                    "selectedWidget": selected_widget_event,
                                    "reasons": reasons,
                                    "raw": raw.decode("utf-8", errors="replace").rstrip("\r\n"),
                                }
                            )

                    sink.write(raw)
                    if not raw.endswith((b"\n", b"\r")):
                        sink.write(b"\n")

                    if len(preview) < preview_limit:
                        preview.append(
                            {
                                "lineNumber": line_number,
                                "time": extract_time_prefix(raw),
                                "reasons": reasons,
                                "raw": raw.decode("utf-8", errors="replace").rstrip("\r\n"),
                            }
                        )

    return {
        "file": str(path),
        "found": True,
        "widget": {
            "id": widget.get("id"),
            "hostPackage": widget.get("hostPackage"),
            "hostId": widget.get("fields", {}).get("host_id"),
            "hostUid": host_uid,
            "providerPackage": widget.get("providerPackage"),
            "providerComponent": widget.get("providerComponent"),
            "providerUid": provider_uid,
        },
        "filters": {
            "from": from_time,
            "to": to_time,
            "providerUidColumn": provider_uid,
            "providerTopicRegex": topic_regex,
            "appWidgetServiceImplTag": APPWIDGET_SERVICE_IMPL_TAG.decode("ascii"),
            "hostUidColumn": host_uid,
            "widgetId": str(widget_id),
        },
        "scannedLines": scanned_lines,
        "uidCandidateLines": uid_candidates,
        "uidMatchedLines": uid_matched,
        "hostUidCandidateLines": host_uid_candidates,
        "hostUidMatchedLines": host_uid_matched,
        "matchedLines": len(matches),
        "reasonCounts": reason_counts,
        "summary": {
            "providerOnReceiveCount": event_counts["provider_on_receive"],
            "appWidgetManagerUpdateCount": selected_widget_event_counts["appwidget_manager_update"],
            "providerWideAppWidgetManagerUpdateCount": event_counts["appwidget_manager_update"],
            "selectedWidgetProviderOnReceiveCount": selected_widget_event_counts["provider_on_receive"],
            "selectedWidgetUpdateCount": selected_widget_event_counts["appwidget_manager_update"],
            "timelineEvents": timeline_total,
            "providerWideTimelineEvents": provider_wide_timeline_total,
            "timelineReturned": len(timeline),
            "timelineTruncated": timeline_total > len(timeline),
        },
        "output": str(output_path),
        "preview": preview,
        "timeline": timeline,
    }


def iter_find(mapped: mmap.mmap, token: bytes):
    if not token:
        return
    offset = 0
    while True:
        found = mapped.find(token, offset)
        if found == -1:
            break
        yield found
        offset = found + len(token)


def line_at(mapped: mmap.mmap, offset: int) -> tuple[int, bytes]:
    start = mapped.rfind(b"\n", 0, offset) + 1
    end = mapped.find(b"\n", offset)
    if end == -1:
        end = len(mapped)
    return start, mapped[start:end].rstrip(b"\r")


def add_match(matches: dict[int, dict], line_start: int, raw: bytes, reason: str) -> None:
    entry = matches.setdefault(line_start, {"raw": raw, "reasons": set()})
    entry["reasons"].add(reason)


def classify_timeline_events(raw: bytes) -> tuple[str, ...]:
    events: list[str] = []
    if PROVIDER_ON_RECEIVE_PATTERN.search(raw):
        events.append("provider_on_receive")
    if APPWIDGET_MANAGER_UPDATE_PATTERN.search(raw):
        events.append("appwidget_manager_update")
    return tuple(events)


def in_time_range(raw: bytes, from_time: str | None, to_time: str | None) -> bool:
    time_prefix = extract_time_prefix(raw)
    if from_time and time_prefix and time_prefix < from_time:
        return False
    if to_time and time_prefix and time_prefix > to_time:
        return False
    return not ((from_time or to_time) and not time_prefix)


def has_uid_column(raw: bytes, uid_bytes: bytes) -> bool:
    if len(raw) < 20 or raw[18:19] != b" ":
        return False
    columns = raw[19:].split(None, 4)
    return len(columns) >= 4 and columns[0] == uid_bytes


def mentions_widget(raw: bytes, widget_id: bytes) -> bool:
    return any(token in raw for token in widget_tokens(widget_id))


def widget_tokens(widget_id: bytes) -> tuple[bytes, ...]:
    return (
        b"appWidget-" + widget_id,
        b"appWidgetId=" + widget_id,
        b"appWidgetId:" + widget_id,
        b"widgetId=" + widget_id,
        b"widgetId:" + widget_id,
        b"id=" + widget_id,
        b" " + widget_id + b" ",
        b"[" + widget_id + b"]",
    )


def default_output_path(path: Path, widget_id: str, cache_dir: Path) -> Path:
    digest = hashlib.sha1(str(path.resolve()).encode("utf-8", errors="replace")).hexdigest()[:12]
    return cache_dir / f"{path.stem}-{digest}.widget-{widget_id}.related.log"


if __name__ == "__main__":
    raise SystemExit(main())
