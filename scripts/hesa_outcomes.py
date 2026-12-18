#!/usr/bin/env python3
"""Provider-level KPIs from the HESA Discover Uni dataset.

Usage:  python3 scripts/hesa_outcomes.py DiscoverUni_latest.zip 10007790:edinburgh [...]

Discover Uni publishes WORKSTUDY (in work or study 15 months after graduating)
per course, not per provider, so this weights each course by its EMPPOP
population to produce one comparable figure per university. It is a derived
statistic, so label it as computed rather than as a published HESA figure.
"""
import csv, io, json, sys, zipfile


def build(zip_path, targets):
    zf = zipfile.ZipFile(zip_path)
    folder = zf.namelist()[0].split("/")[0]
    # (file, population column, measure column, output key)
    METRICS = [("EMPLOYMENT.csv", "EMPPOP", "WORKSTUDY", "workStudy"),
               ("CONTINUATION.csv", "CONTPOP", "UCONT", "continuation")]

    out = {slug: {} for slug in targets.values()}
    for fname, popcol, valcol, key in METRICS:
        with zf.open(f"{folder}/{fname}") as fh:
            rows = list(csv.reader(io.TextIOWrapper(fh, encoding="utf-8-sig", errors="replace")))
        idx = {h: i for i, h in enumerate(rows[0])}
        acc = {slug: [0.0, 0, 0] for slug in targets.values()}
        for r in rows[1:]:
            slug = targets.get(r[idx["PUBUKPRN"]])
            if not slug:
                continue
            pop, val = r[idx[popcol]], r[idx[valcol]]
            if not pop.isdigit() or not val.isdigit():
                continue
            acc[slug][0] += int(pop) * int(val)
            acc[slug][1] += int(pop)
            acc[slug][2] += 1
        for slug, (tot, pop, n) in acc.items():
            if pop:
                out[slug][key] = f"{tot / pop:.1f}%"
                out[slug][key + "Courses"] = n
    return {k: v for k, v in out.items() if v}


if __name__ == "__main__":
    path, targets = sys.argv[1], dict(a.split(":") for a in sys.argv[2:])
    print(json.dumps(build(path, targets), indent=1))
