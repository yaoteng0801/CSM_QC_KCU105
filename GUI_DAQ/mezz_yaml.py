"""Safe YAML serialization for MiniDAQ TDC/ASD register objects."""

import os

import yaml


def load_mezz_yaml(file_path):
    if not file_path:
        raise ValueError("No YAML configuration file was selected.")
    file_path = os.path.abspath(os.path.expanduser(str(file_path)))
    if not os.path.isfile(file_path):
        raise FileNotFoundError(f"YAML configuration does not exist: {file_path}")
    with open(file_path, "r", encoding="utf-8") as stream:
        data = yaml.safe_load(stream) or {}
    if not isinstance(data, dict):
        raise ValueError("Invalid YAML format: the top level must be a mapping.")
    return data


def _validated_register_updates(instance, section, section_name):
    if section is None:
        return []
    if not isinstance(section, dict):
        raise ValueError(f"Invalid {section_name}: expected a mapping.")

    updates = []
    for key, value in section.items():
        if not hasattr(instance, key):
            continue
        current = getattr(instance, key)
        if not isinstance(current, list) or not current or isinstance(current[0], list):
            continue
        expected = current[0]
        if isinstance(expected, str):
            if not isinstance(value, str):
                raise ValueError(
                    f"Invalid {section_name}.{key}: quote binary values in YAML."
                )
            if len(value) != len(expected) or set(value) - {"0", "1"}:
                raise ValueError(
                    f"Invalid {section_name}.{key}: expected {len(expected)} binary bits."
                )
        updates.append((current, value))
    return updates


def apply_mezz_yaml(CSM_list, data):
    """Validate first, then atomically apply all recognized register values."""
    if not isinstance(data, dict):
        raise ValueError("Invalid YAML format: the top level must be a mapping.")

    updates = []
    for which_csm, csm in enumerate(CSM_list):
        for mezz, tdc in enumerate(csm.TDC_list):
            mezz_key = f"mezz_{which_csm * len(csm.TDC_list) + mezz}"
            mezz_data = data.get(mezz_key)
            if mezz_data is None:
                continue
            if not isinstance(mezz_data, dict):
                raise ValueError(f"Invalid {mezz_key}: expected a mapping.")
            updates.extend(
                _validated_register_updates(tdc, mezz_data.get("TDC", {}), f"{mezz_key}.TDC")
            )
            for asd_index, asd in enumerate(tdc.ASD_list):
                section_name = f"{mezz_key}.ASD{asd_index}"
                updates.extend(
                    _validated_register_updates(
                        asd, mezz_data.get(f"ASD{asd_index}", {}), section_name
                    )
                )

    if not updates:
        raise ValueError("The YAML file contains no recognized mezzanine settings.")
    for target, value in updates:
        target[0] = value
    return len(updates)


def register_snapshot(CSM_list):
    snapshot = {}
    for which_csm, csm in enumerate(CSM_list):
        for mezz, tdc in enumerate(csm.TDC_list):
            tdc_values = {}
            for key, value in tdc.__dict__.items():
                if isinstance(value, list) and value and not isinstance(value[0], list):
                    if isinstance(value[0], str):
                        tdc_values[key] = value[0]

            asd_values = {}
            for asd_index, asd in enumerate(tdc.ASD_list):
                asd_values[f"ASD{asd_index}"] = {
                    key: value[0]
                    for key, value in asd.__dict__.items()
                    if isinstance(value, list)
                    and value
                    and not isinstance(value[0], list)
                    and isinstance(value[0], str)
                }
            mezz_key = f"mezz_{which_csm * len(csm.TDC_list) + mezz}"
            snapshot[mezz_key] = {"TDC": tdc_values, **asd_values}
    return snapshot


def save_mezz_yaml(file_path, CSM_list):
    file_path = os.path.abspath(os.path.expanduser(str(file_path)))
    parent = os.path.dirname(file_path) or "."
    os.makedirs(parent, exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as stream:
        yaml.safe_dump(register_snapshot(CSM_list), stream, sort_keys=False, indent=4)
    return file_path
