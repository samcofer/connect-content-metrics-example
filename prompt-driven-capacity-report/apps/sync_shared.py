"""Copy apps/_shared/labcommon.py into every app directory (Connect bundles are per-dir).

    python apps/sync_shared.py          # copy
    python apps/sync_shared.py --check  # exit 1 if any copy is stale
"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
APPS = ["search-svc", "geo-svc", "lookup-svc", "sandbox-dev", "nightly-batch", "resource-burner"]


def sync(check: bool = False) -> int:
    src = (HERE / "_shared" / "labcommon.py").read_bytes()
    stale = 0
    for app in APPS:
        dst = HERE / app / "labcommon.py"
        if dst.exists() and dst.read_bytes() == src:
            continue
        stale += 1
        if check:
            print(f"stale: {dst}")
        else:
            dst.write_bytes(src)
            print(f"synced: {dst}")
    return 1 if (check and stale) else 0


if __name__ == "__main__":
    sys.exit(sync(check="--check" in sys.argv))
