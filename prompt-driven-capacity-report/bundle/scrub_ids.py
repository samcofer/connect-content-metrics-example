#!/usr/bin/env python3
"""Replace content GUIDs and Connect job keys in an exported bundle, in place, with readable labels.

Run it on `bundle/out` (and optionally `load/out`) before committing them to a public repo. The
labels come from the bundle's own data:

- GUID in the `content` inventory: the item's name (`search-svc`).
- GUID not in the inventory whose `content_name` (series labels or `connect_jobs`) is not a live
  item's name: that name (`otel-smoke`).
- Any other GUID (an earlier, deleted deploy of a live app, or no known name): `stale-1` to
  `stale-N`, the GUID carried by the most series first, ties by GUID.
- Connect job key: `<label> #k`, numbered by job start time within each content item.
- Series for the all-zero synthetic test GUID (`00000000-0000-0000-0000-...`) are dropped and
  listed under `missing`.

Values, dict keys, series ids, queries and CSV contents are rewritten. CSV files are renamed with
the exporter's naming rule, so `series[].csv` stays valid. A second run is a no-op. Exit 1 if a
GUID, job key, IPv4 address, EC2-style host name or a `--forbid` string is still there afterwards.

    python3 scrub_ids.py --bundle out --load ../load/out [--forbid "$(ssh <host> hostname)"]

`--dry-run` prints the mapping and writes nothing. `--map-out FILE` saves the GUID/job-key mapping
(it holds the raw identifiers: keep it outside the repo). Standard library only.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, List

GUID = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-z]{12}(?![0-9A-Za-z])")
SYNTHETIC = "00000000-0000-0000-0000-"
LABELED_KEY = re.compile(r" #\d+$")
RAW_KEY = re.compile(r"(?<![0-9A-Za-z])(?=[0-9A-Za-z]*[a-z])(?=[0-9A-Za-z]*[A-Z])(?=[0-9A-Za-z]*[0-9])[0-9A-Za-z]{16}(?![0-9A-Za-z])")
LEAKS = {
    "guid": GUID,
    "ipv4": re.compile(r"\b(?!(?:127\.0\.0\.1|0\.0\.0\.0)\b)(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b"),
    "ec2-host": re.compile(r"\bip-[0-9]+-[0-9]+-[0-9]+-[0-9]+\b|[A-Za-z0-9.-]+\.(?:compute|ec2)\.internal\b"),
    "instance-id": re.compile(r"\bi-[0-9a-f]{8,17}\b"),
    "job-key-shape": RAW_KEY,
}
JOB_KEY_LABELS = ("job_key", "job.key", "span.job.key")


def csv_name(series_id: str) -> str:
    """Same rule as export_bundle.write_csvs."""
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", series_id).strip("_")[:90]
    return f"csv/{stem}_{hashlib.sha1(series_id.encode()).hexdigest()[:6]}.csv"


def build_maps(b: dict, texts: List[str]) -> tuple[Dict[str, str], Dict[str, str]]:
    found = set()
    for t in [json.dumps(b)] + texts:
        found.update(g for g in GUID.findall(t) if not g.startswith(SYNTHETIC))
    inventory = {c["guid"]: c.get("name") or c.get("title") or "" for c in b.get("content", []) if c.get("guid")}
    live_names = set(inventory.values())
    names: Dict[str, set] = defaultdict(set)
    for s in b.get("series", []):
        lab = s.get("labels", {})
        g, n = lab.get("content_guid") or lab.get("content.guid"), lab.get("content_name") or lab.get("content.name")
        if g and n:
            names[g].add(n)
    for j in b.get("connect_jobs", []):
        if j.get("content_guid") and j.get("content_name"):
            names[j["content_guid"]].add(j["content_name"])
    n_series = Counter(g for s in b.get("series", []) for g in set(GUID.findall(json.dumps(s))))

    gmap: Dict[str, str] = {}
    used: set = set()

    def assign(g: str, label: str) -> None:
        base, k = label, 2
        while label in used:
            label, k = f"{base}-{k}", k + 1
        gmap[g] = label
        used.add(label)

    for g in sorted(found & set(inventory)):
        if inventory[g]:
            assign(g, inventory[g])
    by_name: Dict[str, List[str]] = defaultdict(list)
    for g in sorted(found - set(gmap)):
        if len(names.get(g, ())) == 1 and (n := next(iter(names[g]))) not in live_names:
            by_name[n].append(g)
    for n, gs in by_name.items():
        if len(gs) == 1:
            assign(gs[0], n)
    for i, g in enumerate(sorted(found - set(gmap), key=lambda g: (-n_series[g], g)), 1):
        assign(g, f"stale-{i}")

    jobs: Dict[str, List[tuple]] = defaultdict(list)
    for j in b.get("connect_jobs", []):
        k = j.get("job_key")
        if k and not LABELED_KEY.search(k):
            jobs[j.get("content_guid") or ""].append((j.get("start_time") or "", k))
    for s in b.get("series", []):  # job keys that only appear as series labels sort after the jobs
        lab = s.get("labels", {})
        for name in JOB_KEY_LABELS:
            k = lab.get(name)
            if k and not LABELED_KEY.search(k):
                jobs[lab.get("content_guid") or lab.get("content.guid") or ""].append(("~", k))
    kmap: Dict[str, str] = {}
    for g, lst in jobs.items():
        base = gmap.get(g, g) or "job"
        for i, k in enumerate(dict.fromkeys(k for _, k in sorted(lst)), 1):
            kmap[k] = f"{base} #{i}"
    return gmap, kmap


def make_sub(gmap: Dict[str, str], kmap: Dict[str, str]) -> Callable[[str], str]:
    krx = re.compile("(?<![0-9A-Za-z])(" + "|".join(map(re.escape, sorted(kmap, key=len, reverse=True))) +
                     ")(?![0-9A-Za-z])") if kmap else None

    def sub(s: str) -> str:
        s = GUID.sub(lambda m: gmap.get(m.group(), "synthetic" if m.group().startswith(SYNTHETIC) else m.group()), s)
        return krx.sub(lambda m: kmap[m.group(1)], s) if krx else s
    return sub


def walk(o: Any, sub: Callable[[str], str]) -> Any:
    if isinstance(o, dict):
        return {sub(k) if isinstance(k, str) else k: walk(v, sub) for k, v in o.items()
                if not (isinstance(k, str) and k.startswith(SYNTHETIC))}
    if isinstance(o, list):
        return [walk(v, sub) for v in o]
    return sub(o) if isinstance(o, str) else o


def has_synthetic(o: Any) -> bool:
    return any(g.startswith(SYNTHETIC) for g in GUID.findall(json.dumps(o)))


def read(path: Path) -> str:
    with open(path, newline="", errors="replace") as fh:  # keep the csv module's \r\n line ends
        return fh.read()


def write_atomic(path: Path, data: str) -> None:
    tmp = path.with_name(f".{path.name}.scrub-tmp")
    with open(tmp, "w", newline="") as fh:
        fh.write(data)
    os.replace(tmp, path)


def csv_from_points(s: dict) -> str:
    """Same columns as export_bundle.write_csvs, for a series whose CSV file is gone."""
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(["timestamp", "value", "series_id", "metric", "source", "unit"])
    for ts, v in s.get("points", []):
        w.writerow([ts, v, s["id"], s["metric"], s["source"], s["unit"]])
    return buf.getvalue()


def text_files(d: Path) -> List[Path]:
    return sorted(p for p in d.iterdir() if p.is_file() and not p.name.startswith(".")) if d.is_dir() else []


def leak_check(paths: List[Path], kmap: Dict[str, str], forbid: List[str]) -> List[str]:
    hits = []
    for p in paths:
        t = p.name + "\n" + read(p)
        for kind, rx in LEAKS.items():
            hits += [f"{p}: {kind}: {m}" for m in sorted(set(rx.findall(t)))]
        hits += [f"{p}: job-key: {k}" for k in kmap if k in t]
        hits += [f"{p}: forbidden string" for f in forbid if f and f in t]
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bundle", required=True, help="exporter output dir (bundle.json + csv/)")
    ap.add_argument("--load", help="load generator output dir (timeline.json, summary.json, ...)")
    ap.add_argument("--forbid", action="append", default=[], help="literal that must not remain (host name)")
    ap.add_argument("--map-out", help="write the GUID/job-key mapping here (raw ids: keep it outside the repo)")
    ap.add_argument("--dry-run", action="store_true", help="print the mapping, write nothing")
    args = ap.parse_args()

    bdir, ldir = Path(args.bundle), Path(args.load) if args.load else None
    b = json.loads((bdir / "bundle.json").read_text())
    load_files = text_files(ldir) if ldir else []
    old_csv = {i: bdir / s["csv"] for i, s in enumerate(b.get("series", [])) if s.get("csv")}
    texts = [read(p) for p in load_files] + [read(p) for p in old_csv.values() if p.exists()] + \
            [p.name for p in (bdir / "csv").glob("*.csv")]
    gmap, kmap = build_maps(b, texts)
    sub = make_sub(gmap, kmap)

    if args.map_out:
        Path(args.map_out).write_text(json.dumps({"guids": gmap, "job_keys": kmap}, indent=1) + "\n")
    if args.dry_run:
        print(json.dumps({"guids": gmap, "job_keys": kmap}, indent=1))
        return 0

    kept, dropped = [], []
    for i, s in enumerate(b.get("series", [])):
        (dropped if has_synthetic(s) else kept).append((i, s))
    for key in ("content", "connect_jobs"):
        b[key] = [x for x in b.get(key, []) if not has_synthetic(x)]
    b["series"] = [s for _, s in kept]
    out = walk(b, sub)
    for _, s in dropped:
        out.setdefault("missing", []).append({
            "metric": s.get("metric"), "id": sub(s.get("id", "")), "source": s.get("source"), "query": s.get("query"),
            "reason": f"dropped by scrub_ids.py: series for the all-zero synthetic test GUID (test residue, not lab "
                      f"content; {len(s.get('points', []))} points, max {s.get('stats', {}).get('max')})"})
    out.setdefault("meta", {})["scrub"] = {
        "by": "bundle/scrub_ids.py",
        "labels": "content GUID -> content name; GUID of deleted content -> its name, or stale-N when it shares a "
                  "live item's name or has none (most series first); job key -> '<label> #k' by start time",
        "labels_used": sorted(set(gmap.values()) | {s["labels"].get("content_guid") for s in out["series"]
                                                     if s.get("labels", {}).get("content_guid")}),
        "dropped_series": sum(str(m.get("reason", "")).startswith("dropped by scrub_ids.py")
                              for m in out.get("missing", [])),
    }

    ids = [s["id"] for s in out["series"]]
    if len(ids) != len(set(ids)):
        sys.exit("duplicate series ids after scrubbing; not writing")
    written = set()
    for (i, _), s in zip(kept, out["series"]):
        if i not in old_csv:
            continue
        s["csv"] = csv_name(s["id"])
        new = bdir / s["csv"]
        if not old_csv[i].exists():
            write_atomic(new, csv_from_points(s))
        elif old_csv[i] != new or sub(read(new)) != read(new):
            write_atomic(new, sub(read(old_csv[i])))
        written.add(new.name)
    write_atomic(bdir / "bundle.json", json.dumps(out, indent=1, default=str))
    removed = [p for p in (bdir / "csv").glob("*.csv") if p.name not in written]
    for p in removed:
        p.unlink()
    changed = []
    for p in load_files:
        t = read(p)
        if sub(t) != t:
            write_atomic(p, sub(t))
            changed.append(p.name)

    hits = leak_check([bdir / "bundle.json", *sorted((bdir / "csv").glob("*.csv")), *load_files], kmap, args.forbid)
    print(json.dumps({"guids": len(gmap), "job_keys": len(kmap), "labels": sorted(set(gmap.values())),
                      "series": len(out["series"]), "dropped_series": [sub(s["id"]) for _, s in dropped],
                      "csv_written": len(written), "csv_removed": len(removed), "load_files_changed": changed,
                      "leaks": hits[:50]}, indent=1))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
