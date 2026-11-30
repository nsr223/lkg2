"""Retrieval check on the Cibelex questions (Madrid municipal law): is the gold ordinance / article in the top 6?

    python3 scripts/add_madrid.py search.db          # first, add the municipal layer
    python3 scripts/eval_cibelex.py search.db        # downloads the 102 questions if needed

Uses the 89 questions whose sources are in the Cibelex core sampler (field sources_in_kg). Words and, if search.vec
exists, meaning. Evaluation only: do not tune search settings on these questions."""
import sys, json, os, re, unicodedata, pathlib, urllib.request
sys.path.insert(0, "server")
import retrieve, llm, yaml
_cfg = pathlib.Path(os.environ.get("LKG_CONFIG", "config.yaml"))
CFG = yaml.safe_load(open(_cfg if _cfg.exists() else "config.example.yaml"))
SEM = CFG.get("rag", {}).get("semantic", {})
def n(s): return re.sub(r"\s+", " ", unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()).strip()
db = sys.argv[1] if len(sys.argv) > 1 else "search.db"
ix = retrieve.Index(db, pathlib.Path("data/laws.json"), pathlib.Path("data/refs.json"), municipal=True)
mad = {lid: n(l["title"]) for lid, l in ix.laws.items() if (l.get("jur") or "").endswith("-mun")}
qa = sys.argv[2] if len(sys.argv) > 2 else "data/madrid/cibelex-qa.jsonl"
if not os.path.exists(qa):
    os.makedirs(os.path.dirname(qa), exist_ok=True)
    urllib.request.urlretrieve("https://huggingface.co/datasets/MAIA-Madrid-IA/cibelex-qa-rag-evals/resolve/main/test.jsonl", qa)
Q = [json.loads(l) for l in open(qa)]
def gold_of(cit):
    out = []
    for part in re.split(r"\n\s*\n|\s\|\s", cit):
        p = n(part)
        laws = [lid for lid, t in mad.items() if len(t) > 15 and p.startswith(t)]
        if not laws:
            laws = [lid for lid, t in mad.items() if len(t) > 15 and t in p[:len(t) + 40]]
        laws = sorted(laws, key=lambda l: -len(mad[l]))[:3]
        m = re.search(r"art[ií]?culos?\.?\s*(.*)", p)
        arts = re.findall(r"(\d+)", m.group(1)) if m else []
        if laws: out.append((laws, arts))
    return out
tot = matched = law_hit = art_hit = 0
for q in Q:
    if not q["sources_in_kg"]: continue
    tot += 1
    gold = gold_of(q["source_citation"])
    if not gold: continue
    matched += 1
    qvec = None
    if ix.vectors:   # same embedding settings as the server (rag.semantic in config.yaml, e.g. bge-m3 via Ollama)
        try:
            qvec = llm.embed(SEM, q["question"])
        except Exception as e:
            print("no vector for the question:", e, file=sys.stderr)
    units, _ = ix.search(q["question"], k=6, regional="all", qvec=qvec)
    got = [(u["law"], (re.findall(r"\d+", u["unit"]) or [""])[0]) for u in units]
    law_hit += any(l in g[0] for l, _ in got for g in gold)
    art_hit += any(l in g[0] and a in g[1] for l, a in got for g in gold)
print(f"{tot} questions with sources in the corpus; gold ordinance identified for {matched}")
print(f"top 6: right ordinance {law_hit}/{matched} ({100*law_hit/max(1,matched):.0f}%), right article {art_hit}/{matched} ({100*art_hit/max(1,matched):.0f}%)")
