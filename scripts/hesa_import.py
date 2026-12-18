#!/usr/bin/env python3
"""Build the course directory from the HESA Discover Uni dataset.

Usage:  python3 scripts/hesa_import.py DiscoverUni_latest.zip 10007790:edinburgh [...]

Reads KISCOURSE.csv / KISAIM.csv / INSTITUTION.csv straight out of the zip and
emits the COURSES literal for index.html. Nothing is invented: a field the
dataset leaves empty is emitted empty.

Discover Uni covers UK *undergraduate* courses only (KISLEVEL 03).
"""
import csv, io, json, sys, zipfile

LEVELS = {"03": "ug"}          # Discover Uni publishes undergraduate only
MODES  = {"01": "Full-time", "02": "Part-time", "03": "Both"}


def read_csv(zf, folder, name):
    with zf.open(f"{folder}/{name}") as fh:
        text = io.TextIOWrapper(fh, encoding="utf-8-sig", errors="replace")
        return list(csv.reader(text))


def build(zip_path, targets):
    zf = zipfile.ZipFile(zip_path)
    folder = zf.namelist()[0].split("/")[0]

    aim = {r[0]: r[1] for r in read_csv(zf, folder, "KISAIM.csv")[1:]}

    inst_rows = read_csv(zf, folder, "INSTITUTION.csv")
    ihdr = {h: i for i, h in enumerate(inst_rows[0])}
    inst = {r[ihdr["PUBUKPRN"]]: r for r in inst_rows[1:]}

    rows = read_csv(zf, folder, "KISCOURSE.csv")
    hdr = {}
    for i, h in enumerate(rows[0]):
        hdr.setdefault(h, i)

    out = {}
    for ukprn, slug in targets.items():
        seen, courses = set(), []
        for r in rows[1:]:
            if r[hdr["PUBUKPRN"]] != ukprn:
                continue
            if LEVELS.get(r[hdr["KISLEVEL"]]) != "ug":
                continue
            title = r[hdr["TITLE"]].strip()
            award = aim.get(r[hdr["KISAIMCODE"]], "").strip()
            key = (title, award)
            if not title or key in seen:
                continue
            seen.add(key)
            courses.append([title, award, r[hdr["CRSEURL"]].strip(),
                            MODES.get(r[hdr["KISMODE"]], "")])
        courses.sort(key=lambda c: c[0].lower())
        i = inst.get(ukprn)
        out[slug] = {
            "src": "HESA Discover Uni dataset",
            "ugYear": "2026-27 entry",
            "ukprn": ukprn,
            "addr": (i[ihdr["PROVADDRESS"]].title() if i else ""),
            "tel": (i[ihdr["PROVTEL"]] if i else ""),
            "ug": courses,
            "pg": [],          # Discover Uni does not cover postgraduate
        }
    return out


if __name__ == "__main__":
    zip_path, targets = sys.argv[1], dict(a.split(":") for a in sys.argv[2:])
    data = build(zip_path, targets)
    for slug, v in data.items():
        print(f"// {slug}: {len(v['ug'])} undergraduate courses", file=sys.stderr)
    print("const COURSES=" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";")
