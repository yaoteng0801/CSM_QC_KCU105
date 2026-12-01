from __future__ import annotations

from configparser import ConfigParser, Error as ConfigError
from datetime import datetime
from pathlib import Path
import re
from typing import Iterable, Sequence


def _sanitize_component(value: str) -> str:
    return str(value or "").strip().replace(" ", "_")


def _normalize_chamber_name(chamber_name: str) -> str:
    chamber_name = str(chamber_name or "").strip().lower()
    # Chamber names become path components. Ignore placeholders, whitespace,
    # and path punctuation instead of letting settings redirect output files.
    if not re.fullmatch(r"[a-z0-9]+(?:[_-][a-z0-9]+)*", chamber_name):
        return ""
    return chamber_name


def _build_timestamp(timestamp: str | None = None) -> str:
    if timestamp:
        return str(timestamp)
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _format_mezz_values(values: Sequence[int]) -> str:
    return "_".join(str(value) for value in values)


def _build_csm_slot_values(
    chambers: Sequence[str] | None,
    mezz_numbers: Sequence[int] | None = None,
    fallback_values: Sequence[str] | None = None,
) -> tuple[str, str]:
    raw_chambers = list(chambers or [])
    chamber_slots = [
        _normalize_chamber_name(raw_chambers[index]) if index < len(raw_chambers) else ""
        for index in range(2)
    ]

    selected_mezz = []
    for mezz in mezz_numbers or []:
        try:
            selected_mezz.append(int(mezz))
        except (TypeError, ValueError):
            continue

    csm0_mezz = [mezz for mezz in selected_mezz if 0 <= mezz < 20]
    csm1_mezz = [mezz for mezz in selected_mezz if 20 <= mezz < 40]

    raw_fallbacks = list(fallback_values or [])
    fallback_slots = [
        str(raw_fallbacks[index] or "").strip() if index < len(raw_fallbacks) else ""
        for index in range(2)
    ]

    csm0_value = chamber_slots[0] or fallback_slots[0] or _format_mezz_values(csm0_mezz)
    csm1_value = chamber_slots[1] or fallback_slots[1] or _format_mezz_values(csm1_mezz)
    return csm0_value, csm1_value


def read_chamber_names_from_capture_settings(settings_path: str | None = None) -> list[str]:
    path = Path(settings_path or Path(__file__).resolve().parent / "capture_settings.ini")
    if not path.exists():
        return []

    parser = ConfigParser()
    try:
        parser.read(path)
    except (OSError, ConfigError):
        return []
    if not parser.has_section("run"):
        return []

    test_chamber_1 = _normalize_chamber_name(str(parser.get("run", "test_chamber_1", fallback="") or "").strip())
    test_chamber_2 = _normalize_chamber_name(str(parser.get("run", "test_chamber_2", fallback="") or "").strip())

    if test_chamber_1 or test_chamber_2:
        return [test_chamber_1, test_chamber_2]

    return []


def chamber_filename_tag(chambers: Sequence[str] | None = None) -> str:
    """Return the valid chamber names in slot order, joined for filenames."""
    if chambers is None:
        chambers = read_chamber_names_from_capture_settings()
    return _join_parts(_normalize_chamber_name(name) for name in chambers)


def chamber_filename_prefix(chambers: Sequence[str] | None = None) -> str:
    tag = chamber_filename_tag(chambers)
    return f"{tag}_" if tag else ""


def chamber_output_directory(base_dir: Path, chambers: Sequence[str] | None = None) -> Path:
    """Group default monitor output under a chamber-named subfolder."""
    tag = chamber_filename_tag(chambers)
    return Path(base_dir) / tag if tag else Path(base_dir)


def with_chamber_names(filename: str, chambers: Sequence[str] | None = None) -> str:
    """Add valid chamber names to a file basename, preserving its directory."""
    if chambers is None:
        chambers = read_chamber_names_from_capture_settings()
    names = [_normalize_chamber_name(name) for name in chambers]
    names = [name for name in names if name]
    path = Path(filename)
    if not names:
        return str(path)
    stem = path.stem
    # The generated scan/live names already carry chamber names. Avoid adding
    # them again, while still completing a manually supplied partial name.
    missing = [
        name for name in names
        if not re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", stem.lower())
    ]
    if not missing:
        return str(path)
    return str(path.with_name(f"{stem}_{'_'.join(missing)}{path.suffix}"))


def _join_parts(parts: Iterable[str]) -> str:
    return "_".join(part for part in parts if part)


def compose_sca_scan_filename(chambers: Sequence[str] | None, mezz_numbers: Sequence[int] | None, timestamp: str | None = None) -> str:
    csm0_value, csm1_value = _build_csm_slot_values(chambers, mezz_numbers)
    return f"mezzScan_csm0_{csm0_value}_csm1_{csm1_value}_{_build_timestamp(timestamp)}.csv"


def compose_sca_live_filename(chambers: Sequence[str] | None, mezz_numbers: Sequence[int] | None, timestamp: str | None = None) -> str:
    csm0_value, csm1_value = _build_csm_slot_values(chambers, mezz_numbers)
    return f"mezzMonitor_csm0_{csm0_value}_csm1_{csm1_value}_{_build_timestamp(timestamp)}.csv"


def compose_csm_scan_filename(chambers: Sequence[str] | None, component_labels: Sequence[str] | None, timestamp: str | None = None) -> str:
    chamber_names = [
        _normalize_chamber_name(name)
        for name in chambers or []
        if str(name or "").strip()
    ]
    selected_labels = [_sanitize_component(label) for label in component_labels or []]

    if chamber_names:
        first_chamber = chamber_names[0]
        second_chamber = chamber_names[1] if len(chamber_names) > 1 else ""
        if second_chamber:
            return f"csmScan_{first_chamber}_{selected_labels[0] if selected_labels else ''}_{second_chamber}_{selected_labels[1] if len(selected_labels) > 1 else ''}_{_build_timestamp(timestamp)}.csv"
        second_part = f"_{selected_labels[1] if len(selected_labels) > 1 else ''}" if len(selected_labels) > 1 else ""
        return f"csmScan_{first_chamber}_{selected_labels[0] if selected_labels else ''}{second_part}_{_build_timestamp(timestamp)}.csv"

    first_part = selected_labels[0] if selected_labels else ""
    second_part = f"_{selected_labels[1] if len(selected_labels) > 1 else ''}" if len(selected_labels) > 1 else ""
    return f"csmScan_{first_part}{second_part}_{_build_timestamp(timestamp)}.csv"


def compose_csm_live_filename(chambers: Sequence[str] | None, component_labels: Sequence[str] | None, timestamp: str | None = None) -> str:
    chamber_names = [
        _normalize_chamber_name(name)
        for name in chambers or []
        if str(name or "").strip()
    ]
    selected_labels = [_sanitize_component(label) for label in component_labels or []]

    if chamber_names:
        first_chamber = chamber_names[0]
        second_chamber = chamber_names[1] if len(chamber_names) > 1 else ""
        if second_chamber:
            return f"csmMonitor_{first_chamber}_{selected_labels[0] if selected_labels else ''}_{second_chamber}_{selected_labels[1] if len(selected_labels) > 1 else ''}_{_build_timestamp(timestamp)}.csv"
        second_part = f"_{selected_labels[1] if len(selected_labels) > 1 else ''}" if len(selected_labels) > 1 else ""
        return f"csmMonitor_{first_chamber}_{selected_labels[0] if selected_labels else ''}{second_part}_{_build_timestamp(timestamp)}.csv"

    first_part = selected_labels[0] if selected_labels else ""
    second_part = f"_{selected_labels[1] if len(selected_labels) > 1 else ''}" if len(selected_labels) > 1 else ""
    return f"csmMonitor_{first_part}{second_part}_{_build_timestamp(timestamp)}.csv"
