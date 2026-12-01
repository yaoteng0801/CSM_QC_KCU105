"""Keep the operator name at the requested position in capture_settings.ini."""

from pathlib import Path
from PyQt5 import QtCore


def read_leading_user(settings_path, default="a"):
    settings = QtCore.QSettings(str(settings_path), QtCore.QSettings.IniFormat)
    return str(settings.value("last/leading_user", default, type=str) or "").strip()


def sync_capture_settings(settings):
    settings.sync()
    path = Path(settings.fileName())
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return

    section_start = next(
        (index for index, line in enumerate(lines) if line.strip() == "[last]"), None
    )
    if section_start is None:
        return
    section_end = next(
        (index for index in range(section_start + 1, len(lines))
         if lines[index].lstrip().startswith("[")), len(lines)
    )
    leading_index = next(
        (index for index in range(section_start + 1, section_end)
         if lines[index].split("=", 1)[0].strip() == "leading_user"), None
    )
    if leading_index is None:
        return
    bit_index = next(
        (index for index in range(section_start + 1, section_end)
         if lines[index].split("=", 1)[0].strip() == "bit_file_name"),
        section_start + 1,
    )
    if leading_index + 1 == bit_index:
        return
    leading_line = lines.pop(leading_index)
    if leading_index < bit_index:
        bit_index -= 1
    lines.insert(bit_index, leading_line)
    path.write_text("".join(lines), encoding="utf-8")
