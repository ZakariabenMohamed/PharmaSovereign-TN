"""
Pure-Python domain rules for Track 2 (PharmaSovereign-TN). No Django imports,
so the simulator, the gRPC ingestion, the ML module and the agent skills can all reuse them.
"""
from datetime import datetime, timedelta

# Cold-chain thresholds (spec, Table 2 - Track 2)
TEMP_NORMAL_MIN_C = 2.0
TEMP_NORMAL_MAX_C = 8.0
TEMP_CRITICAL_C = 8.5
CRITICAL_EXCURSION_DURATION = timedelta(minutes=30)


def is_sustained_excursion(readings, threshold: float = TEMP_CRITICAL_C,
                           duration: timedelta = CRITICAL_EXCURSION_DURATION) -> bool:
    """
    readings: list[(datetime, float)] sorted ascending; the last item is the current reading.
    True if the trailing run of readings strictly above `threshold` lasts >= `duration`.
    """
    if not readings:
        return False
    end_ts = readings[-1][0]
    run_start = None
    for ts, value in reversed(readings):
        if value > threshold:
            run_start = ts
        else:
            break
    return run_start is not None and (end_ts - run_start) >= duration


def gs1_check_digit(body: str) -> int:
    """GS1 mod-10 check digit for the digits that precede it (GTIN-8/12/13/14)."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10


def is_valid_gtin(code: str) -> bool:
    return (
        code.isdigit()
        and len(code) in (8, 12, 13, 14)
        and gs1_check_digit(code[:-1]) == int(code[-1])
    )


def make_gtin14(body13: str) -> str:
    assert len(body13) == 13 and body13.isdigit()
    return body13 + str(gs1_check_digit(body13))
