#!/usr/bin/env python3
"""Extract and summarize AppWidget dump blocks from large Android dumpState files."""

from __future__ import annotations

import argparse
import hashlib
import json
import mmap
from pathlib import Path
import re
import sys


START_MARKER = b"DUMP OF SERVICE appwidget:"
END_MARKER = b"was the duration of dumpsys appwidget, ending at:"
SECTION_RE = re.compile(r"^(?P<name>[A-Za-z][A-Za-z0-9 ]+):\s*$")
ITEM_RE = re.compile(r"^\s+\[[^\]]+]\s+")
KEY_VALUE_RE = re.compile(r"^\s*[A-Za-z][A-Za-z0-9_.-]*=.*$")
COMPONENT_RE = re.compile(r"ComponentInfo\{(?P<package>[^/{}]+)/(?P<component>[^{}]+)}")
HOST_RE = re.compile(
    r"HostId\{user:(?P<user>[^,]+), app:(?P<app>[^,]+), hostId:(?P<host_id>[^,]+), pkg:(?P<package>[^}]+)}"
)
PROVIDER_RE = re.compile(r"ProviderId\{user:(?P<user>[^,]+), app:(?P<app>[^,]+),")
WIDGET_ID_RE = re.compile(r"\bid=(?P<widget_id>\d+)\b")
WIDGET_COUNT_RE = re.compile(r"\bwidgets\.size=(?P<widget_count>\d+)\b")
BOOLEAN_RE = re.compile(r"\b(?P<key>zombie|stoppedPkg|suspendedPkg|quiet|locked)=(?P<value>true|false)\b")
KNOWN_SECTIONS = {
    "providers": "Providers",
    "widgets": "Widgets",
    "hosts": "Hosts",
    "grants": "Grants",
    "host history": "Host history",
    "appwidget providers history": "AppWidget providers history",
    "appwidget alarm history": "AppWidget alarm history",
    "appwidget restore history": "AppWidget restore history",
    "appwidget last read provider info time": "AppWidget last read provider info time",
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, help="Path to a .log/.txt/dumpState file.")
    parser.add_argument("--summary", action="store_true", help="Print a JSON summary of AppWidget sections.")
    parser.add_argument("--json", action="store_true", help="Print structured AppWidget JSON with hosts, widgets, providers, grants, and histories.")
    parser.add_argument("--widgets-table", action="store_true", help="Print a Markdown table of widgets grouped by host.")
    parser.add_argument("--raw", action="store_true", help="Print or write the raw AppWidget dump block.")
    parser.add_argument("--output", help="Output path for --raw extraction.")
    parser.add_argument(
        "--cache-dir",
        default=".log-cache",
        help="Directory for cached AppWidget dump blocks. Default: .log-cache beside the current working directory.",
    )
    parser.add_argument("--no-cache", action="store_true", help="Disable cache read/write for this run.")
    args = parser.parse_args()

    path = Path(args.file)
    block = load_or_extract_block(path, None if args.no_cache else Path(args.cache_dir))
    if block is None:
        print(json.dumps({"file": str(path), "found": False}, ensure_ascii=False, indent=2))
        return 1

    if args.raw:
        if args.output:
            Path(args.output).write_text(block["raw"], encoding="utf-8")
            print(json.dumps({"file": str(path), "found": True, "output": args.output}, ensure_ascii=False, indent=2))
        else:
            print(block["raw"])
        return 0

    if args.widgets_table:
        print(widgets_markdown_table(structured_block(path, block)))
        return 0

    data = structured_block(path, block) if args.json or args.output else summarize_block(path, block)
    if args.output:
        Path(args.output).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"file": str(path), "found": True, "output": args.output}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def load_or_extract_block(path: Path, cache_dir: Path | None) -> dict | None:
    if cache_dir is None:
        return extract_block(path)

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_paths = build_cache_paths(path, cache_dir)
    cached = load_cached_block(path, cache_paths)
    if cached is not None:
        cached["cache"] = {
            "used": True,
            "rawPath": str(cache_paths["raw"]),
            "metaPath": str(cache_paths["meta"]),
        }
        return cached

    block = extract_block(path)
    if block is None:
        return None
    save_cached_block(path, block, cache_paths)
    block["cache"] = {
        "used": False,
        "rawPath": str(cache_paths["raw"]),
        "metaPath": str(cache_paths["meta"]),
    }
    return block


def build_cache_paths(path: Path, cache_dir: Path) -> dict[str, Path]:
    resolved = str(path.resolve())
    digest = hashlib.sha1(resolved.encode("utf-8", errors="replace")).hexdigest()[:12]
    stem = f"{path.stem}-{digest}.appwidget"
    return {
        "raw": cache_dir / f"{stem}.log",
        "meta": cache_dir / f"{stem}.meta.json",
    }


def load_cached_block(path: Path, cache_paths: dict[str, Path]) -> dict | None:
    raw_path = cache_paths["raw"]
    meta_path = cache_paths["meta"]
    if not raw_path.exists() or not meta_path.exists():
        return None

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    stat = path.stat()
    if meta.get("sourceSize") != stat.st_size or meta.get("sourceMtimeNs") != stat.st_mtime_ns:
        return None

    return {
        "startLine": meta["startLine"],
        "endLine": meta["endLine"],
        "raw": raw_path.read_text(encoding="utf-8", errors="replace"),
    }


def save_cached_block(path: Path, block: dict, cache_paths: dict[str, Path]) -> None:
    stat = path.stat()
    cache_paths["raw"].write_text(block["raw"], encoding="utf-8")
    cache_paths["meta"].write_text(
        json.dumps(
            {
                "source": str(path.resolve()),
                "sourceSize": stat.st_size,
                "sourceMtimeNs": stat.st_mtime_ns,
                "startLine": block["startLine"],
                "endLine": block["endLine"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def extract_block(path: Path) -> dict | None:
    with path.open("rb") as handle:
        if path.stat().st_size == 0:
            return None
        with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
            start = mapped.find(START_MARKER)
            if start == -1:
                return None
            end = mapped.find(END_MARKER, start)
            if end == -1:
                return None
            end_line = mapped.find(b"\n", end)
            if end_line == -1:
                end_line = len(mapped)

            raw = mapped[start:end_line].decode("utf-8", errors="replace")
            start_line = mapped[:start].count(b"\n") + 1
            end_line_number = start_line + raw.count("\n")
            return {
                "startLine": start_line,
                "endLine": end_line_number,
                "raw": raw,
            }


def summarize_block(path: Path, block: dict) -> dict:
    sections = parse_sections(block)
    section_counts = {
        name: {"itemCount": len(section["items"]), "lineCount": len(section["lines"])}
        for name, section in sections.items()
    }

    histories = sum(
        value["itemCount"]
        for name, value in section_counts.items()
        if "history" in name.lower() or name == "AppWidget last read provider info time"
    )
    metrics = {
        "hosts": section_counts.get("Hosts", {}).get("itemCount", 0),
        "widgets": section_counts.get("Widgets", {}).get("itemCount", 0),
        "providers": section_counts.get("Providers", {}).get("itemCount", 0),
        "grants": section_counts.get("Grants", {}).get("itemCount", 0),
        "histories": histories,
    }

    return {
        "file": str(path),
        "found": True,
        "startLine": block["startLine"],
        "endLine": block["endLine"],
        "lineCount": block["endLine"] - block["startLine"] + 1,
        "cache": block.get("cache", {"used": False}),
        "metrics": metrics,
        "sections": section_counts,
    }


def structured_block(path: Path, block: dict) -> dict:
    summary = summarize_block(path, block)
    sections = parse_sections(block)
    hosts = [to_host(item) for item in sections.get("Hosts", {}).get("items", [])]
    widgets = [to_widget(item) for item in sections.get("Widgets", {}).get("items", [])]
    providers = [to_provider(item) for item in sections.get("Providers", {}).get("items", [])]
    grants = [to_generic(item) for item in sections.get("Grants", {}).get("items", [])]
    histories = [
        to_history(item, section_name)
        for section_name, section in sections.items()
        if "history" in section_name.lower() or section_name == "AppWidget last read provider info time"
        for item in section["items"]
    ]

    return {
        **summary,
        "hosts": hosts,
        "widgets": widgets,
        "providers": providers,
        "grants": grants,
        "histories": histories,
    }


def widgets_markdown_table(data: dict) -> str:
    hosts_by_key = {host["id"]: host for host in data["hosts"]}
    widgets_by_host: dict[str, list[dict]] = {}

    for widget in data["widgets"]:
        host_key_value = widget.get("hostKey") or "unknown"
        widgets_by_host.setdefault(host_key_value, []).append(widget)

    ordered_host_keys = sorted(
        widgets_by_host,
        key=lambda key: min(widget_sort_id(widget) for widget in widgets_by_host[key]),
    )

    chunks = [f"Total widgets: {len(data['widgets'])}"]
    for host_key_value in ordered_host_keys:
        host = hosts_by_key.get(host_key_value, {})
        host_package = host.get("package") or widgets_by_host[host_key_value][0].get("hostPackage") or "unknown"
        host_id = host.get("hostId")
        if not host_id and "|" in host_key_value:
            host_id = host_key_value.split("|")[2]
        host_id = host_id or "-"
        chunks.append("")
        chunks.append(f"## {host_package} (hostId: {host_id})")
        chunks.append("")
        chunks.append("| ID | Provider | Component |")
        chunks.append("|---:|---|---|")

        for widget in sort_widgets_for_display(widgets_by_host[host_key_value]):
            chunks.append(
                "| {id} | `{provider}` | `{component}` |".format(
                    id=widget.get("id") or "",
                    provider=widget.get("providerPackage") or "unknown",
                    component=short_component(widget.get("providerComponent") or ""),
                )
            )

    return "\n".join(chunks)


def sort_widgets_for_display(widgets: list[dict]) -> list[dict]:
    group_min_id: dict[tuple[str, str], int] = {}
    for widget in widgets:
        key = provider_group_key(widget)
        group_min_id[key] = min(group_min_id.get(key, widget_sort_id(widget)), widget_sort_id(widget))

    return sorted(
        widgets,
        key=lambda widget: (
            group_min_id[provider_group_key(widget)],
            provider_group_key(widget),
            widget_sort_id(widget),
        ),
    )


def provider_group_key(widget: dict) -> tuple[str, str]:
    return (
        widget.get("providerPackage") or "",
        widget.get("providerComponent") or "",
    )


def widget_sort_id(widget: dict) -> int:
    try:
        return int(widget.get("id") or 0)
    except ValueError:
        return 0


def short_component(component: str) -> str:
    return component.rsplit(".", 1)[-1] if component else ""


def parse_sections(block: dict) -> dict[str, dict]:
    sections: dict[str, dict] = {}
    current: str | None = None
    current_lines: list[tuple[int, str]] = []
    current_start = block["startLine"]

    for offset, raw_line in enumerate(block["raw"].splitlines()):
        line_number = block["startLine"] + offset
        section = detect_section(raw_line)
        if section:
            if current is not None:
                sections[current] = build_section(current, current_start, current_lines)
            current = section
            current_start = line_number
            current_lines = []
            continue
        if current is not None:
            current_lines.append((line_number, raw_line))

    if current is not None:
        sections[current] = build_section(current, current_start, current_lines)

    return sections


def build_section(name: str, start_line: int, indexed_lines: list[tuple[int, str]]) -> dict:
    return {
        "startLine": start_line,
        "endLine": indexed_lines[-1][0] if indexed_lines else start_line,
        "lines": [line for _, line in indexed_lines],
        "items": parse_items(name, indexed_lines),
    }


def parse_items(section_name: str, indexed_lines: list[tuple[int, str]]) -> list[dict]:
    items: list[dict] = []
    current_index: str | None = None
    current_start = 0
    current_lines: list[str] = []

    for line_number, line in indexed_lines:
        if not line.strip():
            continue

        item_match = re.match(r"^\s+\[(?P<index>[^\]]+)]\s*(?P<body>.*)$", line)
        key_value_match = KEY_VALUE_RE.match(line)
        starts_item = bool(item_match) or (
            section_name == "AppWidget last read provider info time" and bool(key_value_match)
        )

        if starts_item:
            if current_lines:
                items.append(build_item(section_name, current_start, current_index, current_lines))
            current_index = item_match.group("index") if item_match else line.strip().split("=", 1)[0]
            current_start = line_number
            current_lines = [line]
        elif current_lines:
            current_lines.append(line)

    if current_lines:
        items.append(build_item(section_name, current_start, current_index, current_lines))

    return items


def build_item(section: str, line_number: int, index: str | None, raw_lines: list[str]) -> dict:
    raw = "\n".join(raw_lines)
    fields = extract_fields(raw)
    return {
        "section": section,
        "lineNumber": line_number,
        "index": index,
        "summary": summarize_item(section, fields, raw_lines),
        "fields": fields,
        "raw": raw,
    }


def extract_fields(raw: str) -> dict[str, str]:
    fields: dict[str, str] = {}

    component = COMPONENT_RE.search(raw)
    if component:
        fields["package"] = component.group("package")
        fields["component"] = component.group("component")

    host = HOST_RE.search(raw)
    if host:
        fields["host_user"] = host.group("user")
        fields["host_app"] = host.group("app")
        fields["host_id"] = host.group("host_id")
        fields["host_package"] = host.group("package")

    provider = PROVIDER_RE.search(raw)
    if provider:
        fields["provider_user"] = provider.group("user")
        fields["provider_app"] = provider.group("app")

    widget_id = WIDGET_ID_RE.search(raw)
    if widget_id:
        fields["widget_id"] = widget_id.group("widget_id")

    widget_count = WIDGET_COUNT_RE.search(raw)
    if widget_count:
        fields["widget_count"] = widget_count.group("widget_count")

    for boolean in BOOLEAN_RE.finditer(raw):
        fields[boolean.group("key")] = boolean.group("value")

    key_value = KEY_VALUE_RE.match(raw.strip())
    if key_value:
        key, value = raw.strip().split("=", 1)
        fields[key] = value.strip()

    return fields


def summarize_item(section: str, fields: dict[str, str], raw_lines: list[str]) -> str:
    if section == "Providers" and fields.get("package"):
        return f"{fields['package']}/{fields.get('component', '')}"
    if section == "Widgets":
        return (
            f"id={fields.get('widget_id', '?')} "
            f"provider={fields.get('package', 'unknown provider')} "
            f"host={fields.get('host_package', 'unknown host')}"
        )
    if section == "Hosts":
        return f"{fields.get('host_package', 'unknown host')} widgets={fields.get('widget_count', '?')}"
    return raw_lines[0].strip()[:160]


def to_host(item: dict) -> dict:
    fields = item["fields"]
    return {
        "id": host_key(fields) or f"host-{item['index']}",
        "index": item["index"],
        "package": fields.get("host_package"),
        "hostId": fields.get("host_id"),
        "user": fields.get("host_user"),
        "app": fields.get("host_app"),
        "widgetCount": fields.get("widget_count"),
        "summary": item["summary"],
        "fields": fields,
        "raw": item["raw"],
    }


def to_widget(item: dict) -> dict:
    fields = item["fields"]
    return {
        "id": fields.get("widget_id") or item["index"],
        "index": item["index"],
        "hostKey": host_key(fields),
        "providerKey": provider_key(fields),
        "hostPackage": fields.get("host_package"),
        "providerPackage": fields.get("package"),
        "providerComponent": fields.get("component"),
        "summary": item["summary"],
        "fields": fields,
        "raw": item["raw"],
    }


def to_provider(item: dict) -> dict:
    fields = item["fields"]
    return {
        "id": provider_key(fields) or f"provider-{item['index']}",
        "index": item["index"],
        "package": fields.get("package"),
        "component": fields.get("component"),
        "user": fields.get("provider_user"),
        "app": fields.get("provider_app"),
        "summary": item["summary"],
        "fields": fields,
        "raw": item["raw"],
    }


def to_history(item: dict, history_type: str) -> dict:
    return {
        "id": f"{history_type}-{item['lineNumber']}-{item['index']}",
        "type": history_type,
        **to_generic(item),
    }


def to_generic(item: dict) -> dict:
    return {
        "index": item["index"],
        "lineNumber": item["lineNumber"],
        "summary": item["summary"],
        "fields": item["fields"],
        "raw": item["raw"],
    }


def host_key(fields: dict[str, str]) -> str | None:
    values = [fields.get("host_user"), fields.get("host_app"), fields.get("host_id"), fields.get("host_package")]
    return "|".join(value or "" for value in values) if any(values) else None


def provider_key(fields: dict[str, str]) -> str | None:
    values = [fields.get("provider_user"), fields.get("provider_app"), fields.get("package"), fields.get("component")]
    return "|".join(value or "" for value in values) if any(values) else None


def detect_section(line: str) -> str | None:
    match = SECTION_RE.match(line.strip())
    if not match:
        return None
    return KNOWN_SECTIONS.get(match.group("name").lower())


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        raise SystemExit(1)
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
