"""Write the whole LKG 2.0 graph as RDF (N-Triples, gzip), for SPARQL.

    python3 scripts/build_rdf.py                     # -> lkg2.nt.gz (all laws, links, EuroVoc, article versions)
    python3 scripts/build_rdf.py --out x.nt.gz --no-articles

Each law gets the same triples as the "Linked data (ELI)" panel of the explorer page (lawTriples in index.html):
the BOE's own ELI metadata (data/eli), LKG 2.0's additions (status, level, rank, department, dates), its links
to other laws (data/refs.json, as ELI relations), its subjects with EuroVoc matches (data/eurovoc.json) and, for
consolidated laws, every article with every version and the dates each was in force (data/hist). Article text is
not included; the BOE serves it at each law's ELI address. urn:lkg2: names are provisional, as on the page.

To query it with SPARQL on a laptop (no server needed):
    pip install pyoxigraph
    python3 scripts/sparql.py lkg2.nt.gz --load          # once: builds lkg2.oxigraph/
    python3 scripts/sparql.py --query "SELECT ..."       # or --serve for a local endpoint
"""
import argparse
import glob
import gzip
import json
import os
import re
import sys
import time
import unicodedata

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NS = {"eli": "http://data.europa.eu/eli/ontology#", "skos": "http://www.w3.org/2004/02/skos/core#",
      "xsd": "http://www.w3.org/2001/XMLSchema#", "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
      "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#", "lkg2": "urn:lkg2:"}
ELI_REL = {"MODIFICA": "amends", "SE MODIFICA": "amended_by", "AÑADE": "amends", "SE AÑADE": "amended_by",
           "DEROGA": "repeals", "SE DEROGA": "repealed_by", "CITA": "cites",
           "DE CONFORMIDAD CON": "based_on", "SE DICTA DE CONFORMIDAD": "basis_for", "DESARROLLA": "based_on",
           "SE DESARROLLA": "basis_for", "TRANSPONE": "transposes", "CORRECCIÓN DE ERRORES": "corrects",
           "CORRECCIÓN DE ERRATAS": "corrects", "SE CORRIGEN ERRORES": "corrected_by"}
IN_FORCE = ["InForce-inForce", "InForce-notInForce", "InForce-notInForce", None]
FMT_EXT = {"text/html": "html", "application/pdf": "pdf", "application/xml": "xml", "application/epub+zip": "epub"}
RANKS = {"constitucion": ["constitucion"], "ley_organica": ["ley_organica"], "ley": ["ley", "ley_foral"],
         "rango": ["real_decreto_ley", "real_decreto_legislativo", "decreto_ley", "decreto_legislativo", "decreto_ley_foral",
                   "decreto_foral_legislativo"],
         "reglamento": ["real_decreto", "decreto", "decreto_foral", "reglamento"]}
LEVEL_RANKS = [RANKS["constitucion"], RANKS["ley_organica"], RANKS["ley"], RANKS["rango"], RANKS["reglamento"], None]
T_LEVEL_ES = ["Constitución", "Ley orgánica", "Ley", "Norma con rango de ley", "Reglamento", "Órdenes y otras disposiciones"]
INH = ["jurisdiction", "type_document", "id_local", "date_document", "number", "is_about"]


def norm(s):
    return "".join(c for c in unicodedata.normalize("NFD", (s or "").lower()) if not unicodedata.combining(c))


def slug(x):
    return re.sub(r"^-|-$", "", re.sub(r"[^a-z0-9]+", "-", norm(x)))


def level_of(rank):
    for i, r in enumerate(LEVEL_RANKS):
        if r and rank in r:
            return i
    return 5


def esc(v):
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r") + '"'


def expand(p):
    pre, _, local = p.partition(":")
    return NS[pre] + local


def term(o, k):
    """One N-Triples object. k: i IRI | s string | d date | n integer | l:xx language string."""
    if k == "i":
        return "<" + (expand(o) if re.match(r"^(eli|rdf|skos|lkg2):[A-Za-z0-9_-]+$", o) else o) + ">"
    if k == "d":
        return esc(o) + "^^<" + NS["xsd"] + "date>"
    if k == "n":
        return esc(o) + "^^<" + NS["xsd"] + "integer>"
    if k.startswith("l:"):
        return esc(o) + "@" + k[2:]
    return esc(o)


class Graph:
    def __init__(self, raw, eli_packs, hist_packs, refs, ev, articles=True):
        D = raw["dict"]
        self.D, self.eli_packs, self.hist_packs, self.refs, self.ev, self.articles = D, eli_packs, hist_packs, refs, ev, articles
        self.eli_of = {a[0]: a[8] for a in raw["laws"]}

    def law_iri(self, lid):
        e = self.eli_of.get(lid)
        return "https://www.boe.es/eli/" + e if e else "https://www.boe.es/buscar/doc.php?id=" + lid

    def jur_iri(self, j):
        return "http://publications.europa.eu/resource/authority/country/ESP" if j == "es" else NS["lkg2"] + "jurisdiction:" + j

    def law_triples(self, a):
        D = self.D
        l = {"id": a[0], "title": a[1], "rank": D["rank"][a[2]], "jur": D["jur"][a[3]], "status": a[4], "pub": a[5],
             "force": a[6], "eli": a[8], "dept": D["dept"][a[9]] if a[9] is not None else None, "subjIdx": a[10],
             "arts": a[12], "repeal": a[15], "bucket": a[16], "enacted": a[17] == 1, "enact": a[19] if len(a) > 19 else None}
        l["level"] = level_of(l["rank"])
        T, seen = [], set()

        def add(s, p, o, k="i"):
            if o is None or o == "":
                return
            key = (s, p, o)
            if key not in seen:
                seen.add(key); T.append((s, p, o, k))

        E = self.eli_packs.get(l["bucket"][0], {}).get(l["id"])
        if E:
            work = E["work"]

            def X(v):
                if v.startswith("~"):
                    return work + v[1:]
                if v.startswith("E:"):
                    return "http://www.elidata.es/mdr/authority/" + v[2:]
                if v.startswith("M:"):
                    return "https://www.boe.es/legislacion/eli/materias/" + v[2:]
                if v.startswith("T:"):
                    return "http://www.iana.org/assignments/media-types/" + v[2:]
                return v
            work_node = E["n"].get("~", {})
            for key, props in E["n"].items():
                s = X(key)
                allp = {}
                if props.get("inh"):
                    allp.update({p: work_node[p] for p in INH if work_node.get(p)})
                allp.update(props)
                for p, vals in allp.items():
                    if p == "inh":
                        continue
                    if p == "_formats":
                        for f in vals:
                            if not f:
                                continue
                            ft = X(f); ext = FMT_EXT.get(ft.split("/media-types/")[-1], "file"); fs = s + "/" + ext
                            add(fs, "eli:format", ft); add(fs, "eli:embodies", s); add(s, "eli:is_embodied_by", fs)
                        continue
                    for v, k in vals:
                        o = X(v) if k == "i" else v
                        add(s, "eli:" + p, o, k)
                        if p == "is_member_of":
                            add(o, "eli:has_member", s)
                        if p == "realizes":
                            add(o, "eli:is_realized_by", s)
        else:
            work = self.law_iri(l["id"])
            add(work, "rdf:type", NS["eli"] + "LegalResource")
            add(work, "eli:id_local", l["id"], "s")
            add(work, "eli:jurisdiction", self.jur_iri(l["jur"]))
            m = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", l["eli"] or "")
            add(work, "eli:date_document", l["enact"] or (f"{m[1]}-{m[2]}-{m[3]}" if m else None), "d")
            ex = work + "/spa"
            add(work, "eli:is_realized_by", ex); add(ex, "eli:realizes", work)
            add(ex, "eli:title", l["title"], "l:es"); add(ex, "eli:date_publication", l["pub"], "d")
        add(work, "rdf:type", NS["eli"] + "LegalResource")
        add(work, "lkg2:normative_level", T_LEVEL_ES[l["level"]], "l:es")
        add(work, "lkg2:rank", l["rank"], "s")
        add(work, "eli:first_date_entry_in_force", l["force"], "d")
        if IN_FORCE[l["status"]]:
            add(work, "eli:in_force", NS["eli"] + IN_FORCE[l["status"]])
        if l["status"] != 0:
            add(work, "eli:date_no_longer_in_force", l["repeal"], "d")
        add(work, "lkg2:text_state", "as_enacted" if l["enacted"] else "consolidated", "s")
        if l["dept"]:
            ag = NS["lkg2"] + "agent:" + slug(l["dept"])
            add(work, "eli:passed_by", ag); add(ag, "skos:prefLabel", l["dept"], "l:es")
        if l["arts"]:
            add(work, "lkg2:article_count", l["arts"], "n")
        subjcode = self.D.get("subjcode")
        for si in l["subjIdx"]:
            name = self.D["subj"][si]
            code = subjcode[si] if subjcode else None
            s_iri = "https://www.boe.es/legislacion/eli/materias/" + str(code) if code else NS["lkg2"] + "materia:" + slug(name)
            if not E or not code:
                add(work, "eli:is_about", s_iri)
            add(s_iri, "skos:prefLabel", name, "l:es")
            m = self.ev["map"].get(str(si)) if self.ev else None
            if m:
                c = self.ev["concepts"][m[0]]
                evi = "http://eurovoc.europa.eu/" + str(c[0])
                add(s_iri, ["skos:exactMatch", "skos:closeMatch", "skos:broadMatch"][m[1]], evi)
                if m[1] == 0:
                    add(work, "eli:is_about", evi)
        for side in self.refs.get(l["id"], []):
            for r, to in side:
                rel = " ".join(self.D["rel"][r].split())
                add(work, "eli:" + ELI_REL.get(rel, "related_to"), self.law_iri(to))
        H = self.hist_packs.get(l["bucket"][0], {}).get(l["id"]) if self.articles else None
        if H:
            members = {t[2] for t in T if t[1] == "eli:has_member"}
            for unit, entries in H["units"].items():
                if unit.startswith("_"):
                    continue
                art = NS["lkg2"] + "unit:" + l["id"] + "/" + slug(unit)
                add(art, "rdf:type", NS["eli"] + "LegalResourceSubdivision"); add(art, "eli:is_part_of", work)
                add(art, "rdfs:label", unit, "l:es")
                for k, (vi, ti) in enumerate(entries):
                    if ti < 0:
                        add(art, "eli:date_no_longer_in_force", H["versions"][vi]["d"], "d"); continue
                    v = H["versions"][vi]
                    nxt = H["versions"][entries[k + 1][0]] if k + 1 < len(entries) else None
                    av = art + "/" + v["d"]
                    add(av, "rdf:type", NS["eli"] + "LegalResourceSubdivision"); add(art, "eli:has_member", av)
                    add(av, "eli:is_member_of", art); add(av, "eli:version_date", v["d"], "d")
                    if nxt:
                        add(av, "lkg2:valid_until", nxt["d"], "d")
                    if v.get("by"):
                        add(av, "lkg2:introduced_by", self.law_iri(v["by"]))
                    con = work + "/con/" + (v.get("pub") or "").replace("-", "")
                    if con in members:
                        add(av, "eli:is_part_of", con)
        return T


def load_packs(folder, ext):
    out = {}
    for p in glob.glob(os.path.join(ROOT, "data", folder, "*" + ext)):
        k = os.path.basename(p)[:-len(ext)]
        if k == "index":
            continue
        out[k] = json.load(gzip.open(p, "rt", encoding="utf-8") if ext.endswith(".gz") else open(p, encoding="utf-8"))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(ROOT, "lkg2.nt.gz"))
    ap.add_argument("--no-articles", action="store_true", help="laws, links and subjects only (no article versions)")
    a = ap.parse_args()
    t0 = time.time()
    raw = json.load(open(os.path.join(ROOT, "data", "laws.json"), encoding="utf-8"))
    refs = json.load(open(os.path.join(ROOT, "data", "refs.json"), encoding="utf-8"))
    ev_path = os.path.join(ROOT, "data", "eurovoc.json")
    ev = json.load(open(ev_path, encoding="utf-8")) if os.path.exists(ev_path) else None
    eli = load_packs("eli", ".json")
    hist = {} if a.no_articles else load_packs("hist", ".json.gz")
    print(f"loaded {len(raw['laws'])} laws, {len(eli)} ELI packs, {len(hist)} history packs ({time.time() - t0:.0f} s)", file=sys.stderr)
    g = Graph(raw, eli, hist, refs, ev, articles=not a.no_articles)
    n = 0
    with gzip.open(a.out, "wt", encoding="utf-8", compresslevel=6) as f:
        f.write("# LKG 2.0 as RDF: BOE ELI metadata (via legalize-es) + LKG 2.0 additions. urn:lkg2: names are provisional.\n")
        for i, law in enumerate(raw["laws"]):
            for s, p, o, k in g.law_triples(law):
                f.write(f"<{s if not s.startswith(('eli:', 'lkg2:')) else expand(s)}> <{expand(p)}> {term(o, k)} .\n")
                n += 1
            if i % 5000 == 0:
                print(f"  {i} laws, {n} triples, {time.time() - t0:.0f} s", file=sys.stderr)
    print(f"wrote {n} triples for {len(raw['laws'])} laws to {a.out} ({os.path.getsize(a.out) / 1e6:.0f} MB, {time.time() - t0:.0f} s)", file=sys.stderr)


if __name__ == "__main__":
    main()
