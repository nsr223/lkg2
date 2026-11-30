"""Add Madrid's municipal regulations (Cibelex) to the search database, as an optional municipal layer.

    python3 scripts/add_madrid.py search.db                   # downloads the corpus if needed, then adds it
    python3 scripts/add_madrid.py search.db --dry-run         # only report what would be added
    python3 scripts/build_vectors.py search.db                # then add vectors for the new articles (continues)

Source: "Cibelex Knowledge Graph — Core Sampler" (MAIA, Ayuntamiento de Madrid, CC BY 4.0,
https://huggingface.co/datasets/MAIA-Madrid-IA/cibelex-graph-core-sampler): 144 municipal ordinances and
regulations, current and historical versions, as ELI/LoRO RDF. Each article's text is the eli:description of its
LegalExpression; its paragraphs and letters (Apartado, Letra) are joined into the article, in order.

The regulations get jurisdiction "es-md-mun" (Ayuntamiento de Madrid). The server leaves them out unless
rag.municipal is true in config.yaml, so the benchmark runs are unchanged; turn it on for the Cibelex evaluation.
Running the script again first removes the municipal rows it added before.
"""
import argparse
import collections
import os
import re
import sqlite3
import sys
import urllib.request
import zlib

URL = ("https://huggingface.co/datasets/MAIA-Madrid-IA/cibelex-graph-core-sampler/resolve/main/"
       "data/train-00000-of-00001.parquet")
ELI = "http://data.europa.eu/eli/ontology#"
LORO = "http://maia.madrid.es/ontologies/def/local-regulations#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
JUR = "es-md-mun"
UNIT = re.compile(r"^(Art[ií]culo|Disposici[oó]n|ANEXO|Anexo)\b")
CONTEXT = re.compile(r"^(T[IÍ]TULO|CAP[IÍ]TULO|SECCI[OÓ]N|Secci[oó]n|Cap[ií]tulo|T[ií]tulo)\b")


def natural(number):
    """'ANM 1985\\8 - 3.3.3 - 51' -> a sort key, so parts come in the order of the text."""
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", number or "")]


def day(v):
    v = str(v or "")
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}" if re.match(r"\d{8}", v) else ""


def load(path):
    import pandas as pd
    df = pd.read_parquet(path, columns=["subject", "predicate", "object"])
    P = collections.defaultdict(lambda: collections.defaultdict(list))
    for s, p, o in df.itertuples(index=False):
        P[s][p].append(o)
    return P


def build(P):
    one = lambda s, p: (P[s][p] or [""])[0]
    resources = [s for s in P if LORO + "LegalResource" in P[s][RDF_TYPE]]
    laws, units, seen = [], [], set()
    for lr in resources:
        num = one(lr, ELI + "number")
        lid = "MAD-" + re.sub(r"[^A-Za-z0-9]+", "-", num).strip("-")
        if lid in seen:
            lid += "-" + one(lr, ELI + "version_date")[:8]
        seen.add(lid)
        eli = re.sub(r"/dof/spa/(html|pdf)$", "", one(lr, ELI + "uri_schema"))
        status = "repealed" if P[lr][ELI + "repealed_by"] else "in_force"
        laws.append((lid, one(lr, ELI + "title"), num, "ordenanza_municipal", JUR, status, eli,
                     day(one(lr, ELI + "date_publication")), 1))

        def text_of(sub):
            return "\n".join(one(e, ELI + "description") for e in P[sub][ELI + "is_realized_by"]).strip()

        def walk(node, ctx, out):
            for sub in sorted(P[node][ELI + "has_part"], key=lambda s: natural(one(s, ELI + "number"))):
                title = one(sub, ELI + "title").strip()
                if UNIT.match(title):
                    parts = [title, text_of(sub)]
                    stack = sorted(P[sub][ELI + "has_part"], key=lambda s: natural(one(s, ELI + "number")))
                    while stack:     # paragraphs and letters, depth first, in order
                        x = stack.pop(0)
                        t = one(x, ELI + "title").strip()
                        parts.append(" ".join(v for v in (t if not t.startswith("sec") else "", text_of(x)) if v))
                        stack = sorted(P[x][ELI + "has_part"], key=lambda s: natural(one(s, ELI + "number"))) + stack
                    body = "\n\n".join(p for p in parts if p)
                    name = re.sub(r"\s+", " ", title.split(".")[0]).strip()
                    out.append((lid, name, ctx, day(one(lr, ELI + "version_date")), body))
                else:
                    walk(sub, title if CONTEXT.match(title) else ctx, out)
        walk(lr, "", units)
    return laws, units


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("db")
    ap.add_argument("--parquet", default="data/madrid/cibelex-core-sampler.parquet")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not os.path.exists(a.parquet):
        os.makedirs(os.path.dirname(a.parquet), exist_ok=True)
        print("downloading the Cibelex corpus (9 MB) ...", file=sys.stderr)
        urllib.request.urlretrieve(URL, a.parquet)
    laws, units = build(load(a.parquet))
    per = collections.Counter(u[0] for u in units)
    print(f"{len(laws)} regulations, {len(units)} articles/provisions "
          f"({sum(1 for l in laws if per[l[0]])} with articles; "
          f"{sum(len(u[4]) for u in units) / 1e6:.1f} M characters)", file=sys.stderr)
    if a.dry_run:
        return
    db = sqlite3.connect(a.db)
    old = [r[0] for r in db.execute("SELECT id FROM laws WHERE jur = ?", (JUR,))]
    if old:     # remove a previous run (the FTS index is contentless: delete with the values it was given)
        q = ",".join("?" * len(old))
        old_titles = dict(db.execute(f"SELECT id, title FROM laws WHERE id IN ({q})", old).fetchall())
        for rid, law, ctx, blob in db.execute(f"SELECT id, law, context, text FROM units WHERE law IN ({q})", old).fetchall():
            body = zlib.decompress(blob).decode("utf-8")
            name = f"{old_titles[law]} Ayuntamiento de Madrid {ctx} {body.split(chr(10), 1)[0][:200]}"
            db.execute("INSERT INTO fts(fts, rowid, name, text) VALUES ('delete', ?, ?, ?)", (rid, name, body))
        db.execute(f"DELETE FROM units WHERE law IN ({q})", old)
        db.execute("DELETE FROM laws WHERE jur = ?", (JUR,))
        print(f"removed the previous municipal layer ({len(old)} regulations)", file=sys.stderr)
    titles = {l[0]: l[1] for l in laws}
    db.executemany("INSERT INTO laws VALUES (?,?,?,?,?,?,?,?,?)", laws)
    for lid, name, ctx, since, body in units:     # one law after another, so each law's rows are consecutive
        cur = db.execute("INSERT INTO units(law, unit, context, since, text) VALUES (?,?,?,?,?)",
                         (lid, name, ctx, since, zlib.compress(body.encode("utf-8"), 6)))
        first = body.split("\n", 1)[0][:200]
        db.execute("INSERT INTO fts(rowid, name, text) VALUES (?,?,?)",
                   (cur.lastrowid, f"{titles[lid]} Ayuntamiento de Madrid {ctx} {first}", body))
    db.commit()
    print(f"added to {a.db}. Next: python3 scripts/build_vectors.py {a.db}  (only the new articles are embedded)",
          file=sys.stderr)


if __name__ == "__main__":
    main()
