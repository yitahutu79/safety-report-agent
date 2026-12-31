"""Lossless transport for an already authorized full Word project, local reader only."""

import json
import re


def compact(payload):
    """Factor out identical adjacent source metadata, preserving order and E labels."""
    rows = payload.get("evidence")
    if not isinstance(rows, list) or not 2 <= len(rows) <= 48:
        return payload
    groups = []
    previous = None
    for index, row in enumerate(rows, 1):
        if (
            not isinstance(row, dict)
            or set(row) - {"id", "source", "locator", "text", "validity_status"}
            or row.get("id") != f"E{index}"
            or not isinstance(row.get("text"), str)
            or not isinstance(row.get("source"), str)
            or not row["source"].lower().endswith(".docx")
            or not isinstance(row.get("locator"), str)
            or not re.fullmatch(r"body\[\d+\]", row["locator"])
        ):
            return payload
        shared = {k: row[k] for k in ("source", "validity_status") if k in row}
        if shared != previous:
            groups.append({**shared, "blocks": []})
            previous = shared
        groups[-1]["blocks"].append([row["id"], row["locator"], row["text"]])

    def size(data):
        return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")))

    if size(groups) + 100 >= size(rows):
        return payload
    return {**payload, "evidence": groups}
