"""
Governorate geography + aggregation for the dashboard map. Pure Python/pandas: no Streamlit, no Django, so it can be
unit-tested and reused.

Coordinates are APPROXIMATE centres of the main city of each governorate (good enough for a country-level map,
not for navigation).
"""
from typing import Dict, Iterable, Mapping, Tuple

import pandas as pd

# (latitude, longitude) - keys are the values of the Django `Governorate` TextChoices.
GOVERNORATE_COORDS: Dict[str, Tuple[float, float]] = {
    "Tunis": (36.80, 10.18), "Ariana": (36.86, 10.19), "Ben_Arous": (36.75, 10.23), "Manouba": (36.81, 10.10),
    "Nabeul": (36.45, 10.73), "Zaghouan": (36.40, 10.14), "Bizerte": (37.27, 9.87), "Beja": (36.73, 9.18),
    "Jendouba": (36.50, 8.78), "Kef": (36.17, 8.71), "Siliana": (36.08, 9.37), "Sousse": (35.83, 10.64),
    "Monastir": (35.78, 10.83), "Mahdia": (35.50, 11.06), "Sfax": (34.74, 10.76), "Kairouan": (35.68, 10.10),
    "Kasserine": (35.17, 8.83), "Sidi_Bouzid": (35.04, 9.48), "Gabes": (33.88, 10.10), "Medenine": (33.35, 10.50),
    "Tataouine": (32.93, 10.45), "Gafsa": (34.43, 8.78), "Tozeur": (33.92, 8.13), "Kebili": (33.70, 8.97),
}

SEVERITY_RANK = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "CRITICAL": 3}
SEVERITY_COLOR = {"NONE": "#2e7d32", "LOW": "#f9a825", "MEDIUM": "#ef6c00", "CRITICAL": "#c62828"}


def worst_severity(severities: Iterable[str]) -> str:
    """Highest severity of an iterable ("NONE" when empty)."""
    return max(severities, key=lambda s: SEVERITY_RANK.get(s, 0), default="NONE")


def governorate_frame(facilities: Iterable[Mapping], anomalies: Iterable[Mapping],
                      node_governorate: Mapping[str, str]) -> pd.DataFrame:
    """
    One row per governorate that has at least one facility: number of facilities, anomalies, critical anomalies
    and the worst severity, plus map coordinates and a colour.

    facilities: REST /facilities/ rows (need `governorate`);
    anomalies:  REST /anomalies/ rows (need `node` = node id and `severity`);
    node_governorate: maps a node id to its governorate (built from /nodes/ + /facilities/).
    """
    rows: Dict[str, dict] = {}
    for f in facilities:
        gov = f["governorate"]
        row = rows.setdefault(gov, {"governorate": gov, "facilities": 0, "anomalies": 0, "critical": 0,
                                    "severities": []})
        row["facilities"] += 1
    for a in anomalies:
        gov = node_governorate.get(a.get("node"))
        if gov is None or gov not in rows:
            continue
        rows[gov]["anomalies"] += 1
        rows[gov]["severities"].append(a.get("severity", "LOW"))
        if a.get("severity") == "CRITICAL":
            rows[gov]["critical"] += 1
    out = []
    for gov, row in rows.items():
        lat, lon = GOVERNORATE_COORDS.get(gov, (None, None))
        worst = worst_severity(row.pop("severities"))
        out.append({**row, "worst_severity": worst, "color": SEVERITY_COLOR[worst], "lat": lat, "lon": lon})
    cols = ["governorate", "facilities", "anomalies", "critical", "worst_severity", "color", "lat", "lon"]
    return pd.DataFrame(out, columns=cols).sort_values(["critical", "anomalies"], ascending=False, ignore_index=True)
