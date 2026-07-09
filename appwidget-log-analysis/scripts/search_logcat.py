#!/usr/bin/env python3
"""Search large Android logcat text files without loading them into memory."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Iterable


TIME_PREFIX_LEN = 18
LOGCAT_RE = re.compile(
    r"^(?P<time>\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\s+"
    r"(?:(?P<uid>\d+)\s+)?(?P<pid>\d+)\s+(?P<tid>\d+)\s+"
    r"(?P<level>[VDIWEF])\s+(?P<tag>[^:]+)\s*:\s*(?P<message>.*)$"
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, help="Path to a .log/.txt/dumpState file.")
    parser.add_argument("--from", dest="from_time", help="Inclusive MM-DD HH:mm:ss.SSS lower bound.")
    parser.add_argument("--to", dest="to_time", help="Inclusive MM-DD HH:mm:ss.SSS upper bound.")
    parser.add_argument("--chip", action="append", default=[], help="Plain substring OR filter. Repeatable.")
    parser.add_argument("--regex", action="append", default=[], help="Regex OR filter. Repeatable.")
    parser.add_argument("--within-regex", help="Additional regex AND filter applied after chip/regex OR.")
    parser.add_argument("--limit", type=int, default=200, help="Maximum matching lines to return.")
    parser.add_argument("--raw", action="store_true", help="Print raw matching lines instead of JSON.")
    parser.add_argument("--time-range", action="store_true", help="Print detected first/last logcat timestamp and exit.")
    parser.add_argument(
        "--cache-dir",
        default=".log-cache",
        help="Directory for cached time-range metadata. Default: .log-cache beside the current working directory.",
    )
    parser.add_argument("--no-cache", action="store_true", help="Disable cache read/write for this run.")
    args = parser.parse_args()
    path = Path(args.file)

    if args.time_range:
        result = load_or_detect_time_range(path, None if args.no_cache else Path(args.cache_dir))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["found"] else 1

    try:
        result = search_logcat(
            path=path,
            from_time=args.from_time,
            to_time=args.to_time,
            chips=args.chip,
            regexes=args.regex,
            within_regex=args.within_regex,
            limit=args.limit,
        )
    except re.error as exc:
        print(json.dumps({"error": f"Invalid regex: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2

    if args.raw:
        for item in result["items"]:
            print(item["raw"])
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def load_or_detect_time_range(path: Path, cache_dir: Path | None) -> dict:
    if cache_dir is None:
        result = detect_time_range(path)
        result["cache"] = {"used": False}
        return result

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = build_time_range_cache_path(path, cache_dir)
    cached = load_cached_time_range(path, cache_path)
    if cached is not None:
        cached["cache"] = {"used": True, "path": str(cache_path)}
        return cached

    result = detect_time_range(path)
    result["cache"] = {"used": False, "path": str(cache_path)}
    if result["found"]:
        save_cached_time_range(path, result, cache_path)
    return result


def build_time_range_cache_path(path: Path, cache_dir: Path) -> Path:
    digest = hashlib.sha1(str(path.resolve()).encode("utf-8", errors="replace")).hexdigest()[:12]
    return cache_dir / f"{path.stem}-{digest}.logcat-time-range.json"


def load_cached_time_range(path: Path, cache_path: Path) -> dict | None:
    if not cache_path.exists():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    stat = path.stat()
    if data.get("sourceSize") != stat.st_size or data.get("sourceMtimeNs") != stat.st_mtime_ns:
        return None
    return data


def save_cached_time_range(path: Path, result: dict, cache_path: Path) -> None:
    stat = path.stat()
    data = {
        **result,
        "source": str(path.resolve()),
        "sourceSize": stat.st_size,
        "sourceMtimeNs": stat.st_mtime_ns,
    }
    cache_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def detect_time_range(path: Path) -> dict:
    first_time = None
    first_line = None
    last_time = None
    last_line = None
    scanned = 0

    with path.open("rb") as handle:
        for line_number, raw_bytes in enumerate(handle, start=1):
            scanned += 1
            time_prefix = extract_time_prefix(raw_bytes)
            if not time_prefix:
                continue
            if first_time is None:
                first_time = time_prefix
                first_line = line_number
            last_time = time_prefix
            last_line = line_number

    return {
        "file": str(path),
        "found": first_time is not None,
        "firstLogcatTime": first_time,
        "firstLineNumber": first_line,
        "lastLogcatTime": last_time,
        "lastLineNumber": last_line,
        "scannedLines": scanned,
    }


def search_logcat(
    path: Path,
    from_time: str | None,
    to_time: str | None,
    chips: Iterable[str],
    regexes: Iterable[str],
    within_regex: str | None,
    limit: int,
) -> dict:
    chip_values = [chip for chip in chips if chip]
    chip_bytes = [chip.encode("utf-8", errors="ignore") for chip in chip_values]
    compiled_regexes = [re.compile(pattern, re.IGNORECASE) for pattern in regexes if pattern]
    compiled_within = re.compile(within_regex, re.IGNORECASE) if within_regex else None
    has_or_filter = bool(chip_bytes or compiled_regexes)
    limit = max(1, limit)

    items: list[dict] = []
    scanned = 0
    matched = 0
    stopped_by_time = False

    with path.open("rb") as handle:
        for line_number, raw_bytes in enumerate(handle, start=1):
            scanned += 1
            time_prefix = extract_time_prefix(raw_bytes)

            if from_time and time_prefix and time_prefix < from_time:
                continue
            if to_time and time_prefix and time_prefix > to_time:
                stopped_by_time = True
                break
            if (from_time or to_time) and not time_prefix:
                continue

            raw_text: str | None = None
            chip_match = bool(chip_bytes and any(chip in raw_bytes for chip in chip_bytes))

            if has_or_filter and not chip_match:
                raw_text = decode_line(raw_bytes)
                chip_match = any(pattern.search(raw_text) for pattern in compiled_regexes)

            if has_or_filter and not chip_match:
                continue

            if compiled_within:
                if raw_text is None:
                    raw_text = decode_line(raw_bytes)
                if not compiled_within.search(raw_text):
                    continue

            matched += 1
            if len(items) >= limit:
                continue

            if raw_text is None:
                raw_text = decode_line(raw_bytes)
            items.append(serialize_line(line_number, raw_text))

    return {
        "file": str(path),
        "filters": {
            "from": from_time,
            "to": to_time,
            "chips": chip_values,
            "regexes": list(regexes),
            "withinRegex": within_regex,
        },
        "scannedLines": scanned,
        "matchedLines": matched,
        "returnedLines": len(items),
        "truncated": matched > len(items),
        "stoppedByTime": stopped_by_time,
        "items": items,
    }


def extract_time_prefix(raw_bytes: bytes) -> str | None:
    if len(raw_bytes) < TIME_PREFIX_LEN:
        return None
    prefix = raw_bytes[:TIME_PREFIX_LEN]
    if (
        prefix[2:3] == b"-"
        and prefix[5:6] == b" "
        and prefix[8:9] == b":"
        and prefix[11:12] == b":"
        and prefix[14:15] == b"."
    ):
        return prefix.decode("ascii", errors="ignore")
    return None


def decode_line(raw_bytes: bytes) -> str:
    return raw_bytes.decode("utf-8", errors="replace").rstrip("\r\n")


def serialize_line(line_number: int, raw_text: str) -> dict:
    match = LOGCAT_RE.match(raw_text)
    if not match:
        return {
            "lineNumber": line_number,
            "time": None,
            "level": None,
            "tag": None,
            "pid": None,
            "tid": None,
            "message": raw_text,
            "raw": raw_text,
        }
    return {
        "lineNumber": line_number,
        "time": match.group("time"),
        "level": match.group("level"),
        "tag": match.group("tag").strip(),
        "pid": match.group("pid"),
        "tid": match.group("tid"),
        "message": match.group("message"),
        "raw": raw_text,
    }


if __name__ == "__main__":
    raise SystemExit(main())
