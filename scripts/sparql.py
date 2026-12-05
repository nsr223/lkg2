"""Query the LKG 2.0 RDF dump with SPARQL on a laptop, no server needed (Oxigraph).

    pip install pyoxigraph
    python3 scripts/sparql.py --load lkg2.nt.gz                 # once: builds the store in lkg2.oxigraph/ (a few minutes)
    python3 scripts/sparql.py --query "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"
    python3 scripts/sparql.py --query-file q.rq
    python3 scripts/sparql.py --examples                        # run the example queries below
    python3 scripts/sparql.py --serve                           # SPARQL endpoint at http://localhost:7878/query

The dump is made by scripts/build_rdf.py.
"""
import argparse
import sys
import time

PREFIXES = """PREFIX eli: <http://data.europa.eu/eli/ontology#>
PREFIX lkg2: <urn:lkg2:>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
"""
EXAMPLES = {
    "laws in force, by normative level": """
SELECT ?level (COUNT(?law) AS ?laws) WHERE {
  ?law a eli:LegalResource ; eli:in_force eli:InForce-inForce ; lkg2:normative_level ?level .
} GROUP BY ?level ORDER BY DESC(?laws)""",
    "laws that amended the Workers' Statute most often (articles changed)": """
SELECT ?by (COUNT(DISTINCT ?version) AS ?changes) WHERE {
  ?article eli:is_part_of <https://www.boe.es/eli/es/rdlg/2015/10/23/2> ; eli:has_member ?version .
  ?version lkg2:introduced_by ?by .
} GROUP BY ?by ORDER BY DESC(?changes) LIMIT 5""",
    "versions of Workers' Statute art. 48 and when each was in force": """
SELECT ?from ?until ?by WHERE {
  ?article eli:is_part_of <https://www.boe.es/eli/es/rdlg/2015/10/23/2> ; rdfs:label "Artículo 48"@es ; eli:has_member ?v .
  ?v eli:version_date ?from .
  OPTIONAL { ?v lkg2:valid_until ?until } OPTIONAL { ?v lkg2:introduced_by ?by }
} ORDER BY ?from""",
    "articles of the Civil Code in force on 2019-06-30 that changed since": """
SELECT (COUNT(DISTINCT ?article) AS ?n) WHERE {
  ?article eli:is_part_of <https://www.boe.es/eli/es/rd/1889/07/24/(1)> ; eli:has_member ?v .
  ?v eli:version_date ?from ; lkg2:valid_until ?until .
  FILTER (?from <= "2019-06-30"^^xsd:date && ?until > "2019-06-30"^^xsd:date)
}""",
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", default="lkg2.oxigraph")
    ap.add_argument("--load", metavar="DUMP")
    ap.add_argument("--query"); ap.add_argument("--query-file")
    ap.add_argument("--examples", action="store_true")
    ap.add_argument("--serve", action="store_true")
    a = ap.parse_args()
    try:
        import pyoxigraph as ox
    except ImportError:
        sys.exit("pip install pyoxigraph")
    if a.serve:
        sys.exit("For an endpoint, install the Oxigraph server (e.g. `cargo install oxigraph-cli` or the release binary) and run:\n"
                 f"  oxigraph serve-read-only --location {a.store}\nthen query http://localhost:7878/query")
    store = ox.Store(a.store)
    if a.load:
        t0 = time.time()
        if a.load.endswith(".gz"):
            import gzip
            with gzip.open(a.load, "rb") as f:
                store.bulk_load(input=f, format=ox.RdfFormat.N_TRIPLES)
        else:
            store.bulk_load(path=a.load, format=ox.RdfFormat.N_TRIPLES)
        store.optimize()
        print(f"loaded {len(store)} triples into {a.store} ({time.time() - t0:.0f} s)", file=sys.stderr)
    queries = {}
    if a.query:
        queries["query"] = a.query
    if a.query_file:
        queries[a.query_file] = open(a.query_file, encoding="utf-8").read()
    if a.examples:
        queries.update(EXAMPLES)
    for name, q in queries.items():
        t0 = time.time()
        res = store.query(PREFIXES + q)
        print(f"# {name}")
        vars_ = [v.value for v in res.variables] if hasattr(res, "variables") else []
        print("\t".join(vars_))
        for row in res:
            print("\t".join("" if row[v] is None else row[v].value for v in vars_))
        print(f"# {time.time() - t0:.1f} s\n")


if __name__ == "__main__":
    main()
