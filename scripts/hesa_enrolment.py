#!/usr/bin/env python3
"""Derive enrolment and international share from HESA Table 1.

Usage:  python3 scripts/hesa_enrolment.py dt051-table-1.csv 10007790:edinburgh [...]

Table 1 is "HE student enrolments by HE provider" shown by permanent address,
published by HESA under a Creative Commons Attribution 4.0 licence. Numbers are
rounded by HESA to the nearest 5, so the percentage is reported to one decimal.
Nothing is inferred: a provider missing from the file produces no output.
"""
import csv, json, sys


def num(x):
    x = (x or "").strip().replace(",", "")
    return int(x) if x.isdigit() else 0


def build(path, targets):
    rows = list(csv.reader(open(path, encoding="utf-8-sig", errors="replace")))
    hi = next(i for i, r in enumerate(rows) if r and r[0] == "UKPRN")
    idx = {h.strip(): i for i, h in enumerate(rows[hi])}
    year = ""
    for r in rows[:hi]:
        if len(r) > 2 and r[1].strip() == "Academic year":
            year = r[2].strip()

    out = {}
    for r in rows[hi + 1:]:
        if not r or r[0] not in targets:
            continue
        total, nonuk = num(r[idx["Total"]]), num(r[idx["Total Non-UK"]])
        if not total:
            continue
        out[targets[r[0]]] = {
            "students": f"{total:,}",
            "intlPct": f"{nonuk / total * 100:.1f}%",
            "intlCount": f"{nonuk:,}",
            "eu": f"{num(r[idx['European Union']]):,}",
            "nonEu": f"{num(r[idx['Non-European Union']]):,}",
            "year": year,
        }
    return out


if __name__ == "__main__":
    path, targets = sys.argv[1], dict(a.split(":") for a in sys.argv[2:])
    print(json.dumps(build(path, targets), indent=1))
