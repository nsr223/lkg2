"""Add the earlier versions of every article to the search database, for search on a past date.

    python3 scripts/add_versions.py search.db data/hist              # laws in the database (in force)
    python3 scripts/add_versions.py search.db data/hist --dry-run    # only count what would be added

search.db holds each article as it reads today. A question about a past date ("en marzo de 2020") needs the
text that was in force then, which may have been rewritten since. This script reads the article history in
data/hist and adds every earlier version of each article of a consolidated law in the database, with the dates
it was in force: from the date of its version (since) up to the date of the next one (until, not included).

The earlier versions go into their own tables (vunits, and the word index vfts), with ids from 100,000,000 on,
so the tables used for questions without a date are not changed: search without a date gives the same results
as before. The server uses the new tables only when rag.dated_search is true in config.yaml and the question
asks about a past date. Running the script again first removes the versions it added before.

Limits: only laws that are still in force are covered (a law repealed before the snapshot is not in the
database at all), and only consolidated laws have a history (laws with only their original text have one
version). Dates are the dates in the BOE consolidated history, i.e. when each version came into force.
"""
import argparse
import glob
import gzip
import json
import os
import sqlite3
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(__file__))
from build_search import plain   # same text cleaning as the current articles

OFFSET = 100_000_000   # ids of earlier versions start here, after every current article (and the municipal layer)


def old_versions(H):
    """(heading context, unit, since, until, markdown text) for each earlier version of each unit of a law's history.

    A unit's history is a list of [version index, text index]; a text index of -1 means the unit was removed in
    that version. A version is in force from its own date to the date of the next entry. The last entry is the
    text today (already in the units table), unless it is a removal: then every entry before it is an earlier
    version and the last one ends on the date of the removal."""
    ctx_of, ctx = {}, ""
    for kind, x in H["order"]:
        if kind == "h":
            ctx = x
        else:
            ctx_of[x] = ctx
    out = []
    for unit, entries in H["units"].items():
        if unit == "_pre":
            continue
        dates = [H["versions"][v]["d"] for v, _ in entries]
        current_kept = entries[-1][1] >= 0
        for i, (v, ti) in enumerate(entries):
            if ti < 0 or (i == len(entries) - 1 and current_kept):
                continue
            since, until = dates[i], dates[i + 1]
            if until <= since:   # same-day or out-of-order entries in the history: the later one wins
                continue
            out.append((ctx_of.get(unit, ""), unit, since, until, H["texts"][ti]))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("db")
    ap.add_argument("hist")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    db = sqlite3.connect(a.db)
    laws = {lid: (title, num) for lid, title, num in db.execute("SELECT id, title, num FROM laws WHERE consolidated = 1")}
    if not laws:
        sys.exit(f"{a.db} has no consolidated laws: build it first with scripts/build_search.py")
    top = db.execute("SELECT max(id) FROM units").fetchone()[0] or 0
    if top >= OFFSET:
        sys.exit(f"{a.db} has unit ids up to {top}, which would clash with the version ids from {OFFSET}")
    if not a.dry_run:
        db.executescript("""
            DROP TABLE IF EXISTS vunits; DROP TABLE IF EXISTS vfts;
            CREATE TABLE vunits(id INTEGER PRIMARY KEY, law TEXT, unit TEXT, context TEXT, since TEXT, until TEXT, text BLOB);
            CREATE VIRTUAL TABLE vfts USING fts5(name, text, content='', tokenize='unicode61 remove_diacritics 2');
            DELETE FROM meta WHERE k IN ('versions_built', 'versions_count');
        """)
    t0, n, n_laws, chars, next_id = time.time(), 0, 0, 0, OFFSET
    for pack in sorted(glob.glob(os.path.join(a.hist, "*.json.gz"))):
        for law_id, H in json.load(gzip.open(pack, "rt", encoding="utf-8")).items():
            if law_id not in laws:
                continue
            title, num = laws[law_id]
            rows = old_versions(H)
            n_laws += bool(rows)
            for ctx, unit, since, until, md in sorted(rows, key=lambda r: (r[1], r[2])):
                t = plain(md)
                if not t.strip():
                    continue
                n += 1; chars += len(t)
                if a.dry_run:
                    continue
                db.execute("INSERT INTO vunits VALUES (?,?,?,?,?,?,?)",
                           (next_id, law_id, unit, ctx, since, until, zlib.compress(t.encode("utf-8"), 6)))
                first = t.split("\n", 1)[0][:200]
                name = f"{title} {num or ''} {ctx} {first if first.startswith(unit) else unit}"
                db.execute("INSERT INTO vfts(rowid, name, text) VALUES (?,?,?)", (next_id, name, t))
                next_id += 1
        if not a.dry_run:
            db.commit()
        print(f"  {os.path.basename(pack)}: {n_laws} laws, {n} earlier versions, {time.time() - t0:.0f} s", file=sys.stderr)
    if a.dry_run:
        print(f"would add {n} earlier versions of articles of {n_laws} laws ({chars / 1e6:.0f} million characters)", file=sys.stderr)
        return
    db.execute("CREATE INDEX vunits_law ON vunits(law, unit)")
    db.execute("INSERT INTO vfts(vfts) VALUES('optimize')")
    db.executemany("INSERT INTO meta VALUES (?,?)", [("versions_built", time.strftime("%Y-%m-%d")), ("versions_count", str(n))])
    db.commit(); db.execute("VACUUM"); db.close()
    print(f"added {n} earlier versions of articles of {n_laws} laws; {a.db} is now {os.path.getsize(a.db) / 1e6:.0f} MB, "
          f"{time.time() - t0:.0f} s", file=sys.stderr)


if __name__ == "__main__":
    main()
