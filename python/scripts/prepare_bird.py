"""Build a versioned BIRD bundle with private reference results"""

import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from typing import NotRequired, TypedDict

from rolloutd.artifacts import fetch, sha256_file
from rolloutd.env.query import run

REV = "4068469807b255fcfc0816bdd520946fe460d256"
FILTERED = (f"https://huggingface.co/datasets/birdsql/bird23-train-filtered/resolve/{REV}"
            "/data/train-00000-of-00001.jsonl")
ARCHIVES = "https://bird-bench.oss-cn-beijing.aliyuncs.com"


class BirdItem(TypedDict):
    """Fields used from one BIRD annotation before assigning a split"""
    db_id: str
    question: str
    SQL: str
    question_id: NotRequired[int]
    evidence: NotRequired[str | None]
    difficulty: NotRequired[str]

type IndexedItem = tuple[int, BirdItem]

def unpack(archive: Path, directory: Path) -> None:
    """Extract a BIRD release and its nested database archives."""
    with zipfile.ZipFile(archive) as z:
        z.extractall(directory)
    for nested in directory.rglob("*databases.zip"):
        if "__MACOSX" in nested.parts or nested.name.startswith("._"):
            continue
        with zipfile.ZipFile(nested) as z:
            z.extractall(nested.parent)

def demo(directory: Path) -> list[BirdItem]:
    """Create the offline refunds database and return its single labeled task."""
    with closing(sqlite3.connect(directory / "refunds.sqlite")) as db:
        db.executescript("""
            CREATE TABLE refunds(id INTEGER, cents INTEGER);
            CREATE TABLE settlements(id INTEGER, cents INTEGER);
            INSERT INTO refunds VALUES (1,1000),(2,2500),(3,700);
            INSERT INTO settlements VALUES (1,1000),(2,1500);
        """)
    return [{
        "db_id": "refunds",
        "question": "How many refunded cents remain unsettled?",
        "evidence": "Each refund has at most one settlement. Missing means zero.",
        "SQL": "SELECT (SELECT SUM(cents) FROM refunds) - (SELECT SUM(cents) FROM settlements)",
    }]

def prepare(
    root: Path, split: str, items: list[IndexedItem], dbs: dict[str, Path]
) -> dict[str, str]:
    """Write the split's databases and private manifests, then retun manifest hashes"""
    # create directories
    public = root / split / "db"
    private = root / split / "private"
    public.mkdir(parents=True)
    public.chmod(0o755)
    private.mkdir()

    hashes: dict[str, str] = {}
    seen: set[str] = set()

    with (
        (private / "tasks.jsonl").open("w") as tasks,
        (private / "excluded.jsonl").open("w") as excluded,
    ):
        for index, item in items:
            # generate task ids - assign each question a unique identifier and reject duplicates
            db_id = item["db_id"]
            source = dbs[db_id]
            task_id = f"{split}-{item.get('question_id', index)}"
            if task_id in seen:
                raise ValueError(task_id)
            seen.add(task_id)

            # validate reference SQL - execute each gold query twice to check for successful and
            # consistent results
            gold = item['SQL'].strip()
            result = run(source, gold, final=True)

            # write invalid or unstable tasks to excluded.jsonl
            if result['status'] != "ok" or run(source, gold, final=True) != result:
                reason = result["status"] if result["status"] != "ok" else "unstable"
                excluded.write(json.dumps({"id": task_id, "db": db_id, "reason": reason}) + "\n")
                continue
            if "digest" not in result:
                raise RuntimeError(f"missing final digest for {task_id}")

            # prepare databases - hash each required database, copy it once
            if db_id not in hashes:
                digest = sha256_file(source)
                target = public / f"{digest}.sqlite"
                shutil.copyfile(source, target)
                # make it read-only
                target.chmod(0o444)
                hashes[db_id] = digest

            # Create task records
            record = {"id": task_id, "db": db_id, "file": hashes[db_id] + ".sqlite",
                            "question": item["question"], "hint": item.get("evidence") or "",
                            "difficulty": item.get("difficulty", "unknown"),
                            "gold": gold, "expected": result["digest"]}
            tasks.write(json.dumps(record, sort_keys=True) + "\n")
        # return manifest hashes - compute SHA-256 hashes of the private files for reproducibility and integrity checks
        return {p.name: sha256_file(p) for p in sorted(private.iterdir())}

def split_key(db_id: str) -> bytes:
    """Order database IDs reproducibly with the fixed split seed of 42."""
    return hashlib.sha256(f"42/{db_id}".encode()).digest()

def build(root: Path, cache: Path, sample: bool) -> None:
    """Build the demo or database-disjoint BIRD splits and record their provenance."""
    inputs: dict[str, str | dict[str, str]] = {"sqlite": sqlite3.sqlite_version, "revision": REV}
    groups: dict[str, list[IndexedItem]]
    if sample:
        groups = {"demo": list(enumerate(demo(cache)))}
    else:
        for split in ("train", "dev"):
            archive = fetch(f"{ARCHIVES}/{split}.zip", cache / f"{split}.zip")
            inputs[split] = sha256_file(archive)
            unpack(archive, cache / split)
        path = fetch(FILTERED, cache / "filtered.jsonl")
        inputs["filtered"] = sha256_file(path)
        train: list[BirdItem] = [
            json.loads(line) for line in path.read_text().splitlines() if line.strip()
        ]
        (dev_path,) = (cache / "dev").rglob("dev.json")
        dev: list[BirdItem] = json.loads(dev_path.read_text())
        if (len(train), len(dev)) != (6601, 1534):
            raise ValueError("check release and annotation files")
        ids = {t["db_id"] for t in train}
        if ids.intersection(t["db_id"] for t in dev):
            raise ValueError("database overlap")
        ordered = sorted(ids, key=split_key)
        held = set(ordered[:max(1, len(ids) // 10)])
        groups = {"fit": [], "validation": [], "dev": list(enumerate(dev))}
        for i, t in enumerate(train):
            groups["validation" if t["db_id"] in held else "fit"].append((i, t))
    dbs: dict[str, Path] = {}
    for path in cache.rglob("*.sqlite"):
        if "__MACOSX" in path.parts or path.name.startswith("._"):
            continue
        if path.stem in dbs:
            raise ValueError(f"ambiguous database {path.stem}")
        dbs[path.stem] = path
    used: set[str] = set()
    for name, items in groups.items():
        fingerprints = {sha256_file(dbs[k]) for k in {t["db_id"] for _, t in items}}
        if used & fingerprints:
            raise ValueError("identical database bytes cross split boundary")
        used.update(fingerprints)
        inputs[name + "_hashes"] = prepare(root, name, items, dbs)
        print(name, "input", len(items), "see private/excluded.jsonl for failures")
    (root / "sources.json").write_text(json.dumps(inputs, sort_keys=True, indent=2) + "\n")




def main() -> None:
    """Publish a complete bundle at a new destination after preparation succeeds."""
    parser = argparse.ArgumentParser(description="Prepare a versioned BIRD dataset for rolloutd.")
    parser.add_argument("destination", type=Path, help="new directory for the prepared bundle")
    parser.add_argument("--demo", action="store_true", help="build the offline refunds fixture")
    args = parser.parse_args()
    dest: Path = args.destination.resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise FileExistsError("choose a fresh version directory")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work = Path(tmp)
        build(work / "bundle", work, sample=args.demo)
        (work / "bundle").rename(dest)

if __name__ == "__main__":
    main()
