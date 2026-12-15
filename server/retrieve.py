"""Retrieval over LKG 2.0 for the RAG scenario.

Finds the articles most likely to answer a question in the search database built by
scripts/build_search.py, and adds a short record (status, repealed by, ...) for any law the
question names, from data/laws.json and data/refs.json.
"""
import bisect
import json
import os
import re
import time
import sqlite3
import unicodedata
import zlib

STOP = set("""
a al algo algun alguna alguno ante antes aqui asi aun cada como con contra cual cuales cualquier cuando cuanta cuantas cuanto
cuantos de debe deben debo del desde donde dos durante e el ella ellas ellos en entre era eres es esa esas ese eso esos esta
estan estar estas este esto estos fue fueron ha haber hace hacer han has hasta hay la las le les lo los mas me mi mis mucho
muy nada ni no nos nosotros o os otra otras otro otros para pero poco por porque puede pueden puedo que quien quienes se sea
segun ser si sido sin sobre son su sus tal tambien tanto te tener tengo tiene tienen todo todos tu un una uno unos usted y ya yo
ley leyes norma normas articulo articulos espana espanol espanola espanoles cosa caso tipo forma manera dar dice decir
what which who when how does the of in and or for to is are law laws spain spanish article
""".split())

# Common names and abbreviations for the laws people ask about most.
ALIASES = {
    "constitucion": "BOE-A-1978-31229", "ce": "BOE-A-1978-31229",
    "codigo civil": "BOE-A-1889-4763", "cc": "BOE-A-1889-4763",
    "codigo penal": "BOE-A-1995-25444", "cp": "BOE-A-1995-25444",
    "estatuto de los trabajadores": "BOE-A-2015-11430", "et": "BOE-A-2015-11430",
    "enjuiciamiento civil": "BOE-A-2000-323", "lec": "BOE-A-2000-323",
    "enjuiciamiento criminal": "BOE-A-1882-6036", "lecrim": "BOE-A-1882-6036",
    "poder judicial": "BOE-A-1985-12666", "lopj": "BOE-A-1985-12666",
    "arrendamientos urbanos": "BOE-A-1994-26003", "lau": "BOE-A-1994-26003",
    "proteccion de datos": "BOE-A-2018-16673", "lopdgdd": "BOE-A-2018-16673", "lopd": "BOE-A-2018-16673",
    "procedimiento administrativo comun": "BOE-A-2015-10565", "lpac": "BOE-A-2015-10565",
    "regimen juridico del sector publico": "BOE-A-2015-10566", "lrjsp": "BOE-A-2015-10566",
    "seguridad social": "BOE-A-2015-11724", "lgss": "BOE-A-2015-11724",
    "jurisdiccion social": "BOE-A-2011-15936", "lrjs": "BOE-A-2011-15936",
    "contencioso-administrativa": "BOE-A-1998-16718", "ljca": "BOE-A-1998-16718",
    "libertad sindical": "BOE-A-1985-16660", "lols": "BOE-A-1985-16660",
    "prevencion de riesgos laborales": "BOE-A-1995-24292", "lprl": "BOE-A-1995-24292",
    "trabajo a distancia": "BOE-A-2021-11472",
    "propiedad horizontal": "BOE-A-1960-10906", "lph": "BOE-A-1960-10906",
    "consumidores y usuarios": "BOE-A-2007-20555", "trlgdcu": "BOE-A-2007-20555",
    "renta de las personas fisicas": "BOE-A-2006-20764", "irpf": "BOE-A-2006-20764",
    "extranjeria": "BOE-A-2000-544", "loex": "BOE-A-2000-544",
    "trafico": "BOE-A-2015-11722", "seguridad vial": "BOE-A-2015-11722",
    "general tributaria": "BOE-A-2003-23186", "lgt": "BOE-A-2003-23186",
    "ley de la ciencia": "BOE-A-2011-9617",
    "relaciones de trabajo": "BOE-A-1977-6061", "derecho de huelga": "BOE-A-1977-6061",
}
RANK_WORDS = [("ley organica", "ley_organica"), ("real decreto legislativo", "real_decreto_legislativo"),
              ("real decreto-ley", "real_decreto_ley"), ("real decreto ley", "real_decreto_ley"), ("real decreto", "real_decreto"),
              ("decreto legislativo", "decreto_legislativo"), ("decreto-ley", "decreto_ley"), ("decreto", "decreto"),
              ("orden", "orden"), ("ley foral", "ley_foral"), ("ley", "ley")]
RANK_BOOST = {"constitucion": 1.0, "ley_organica": 0.9, "ley": 0.8, "ley_foral": 0.7, "real_decreto_legislativo": 0.8,
              "decreto_legislativo": 0.7, "real_decreto_ley": 0.6, "decreto_ley": 0.5, "decreto_ley_foral": 0.5,
              "decreto_foral_legislativo": 0.6, "real_decreto": 0.4, "decreto": 0.3, "decreto_foral": 0.3}
# Everyday words and the words the laws use instead, added to the search.
SYNONYMS = {"alquil": "arrendamiento", "inquilin": "arrendatario", "casero": "arrendador", "empleado": "trabajador",
            "empleador": "empresario", "jefe": "empresario", "sueldo": "salario", "paro": "desempleo", "baja": "incapacidad temporal",
            "multa": "sancion", "denuncia": "denuncia", "piso": "vivienda", "herencia": "sucesion", "divorcio": "divorcio",
            "deposito": "fianza", "despedir": "despido", "echar": "despido", "vacaciones": "vacaciones"}
FOLLOW = {"SE DESARROLLA": "que desarrolla", "DESARROLLA": "desarrollada por", "DE CONFORMIDAD CON": "en la que se basa",
          "SE DICTA DE CONFORMIDAD": "dictada de conformidad con", "CITA": "citada por", "EN RELACIÓN CON": "relacionada con",
          "SE DICTA EN RELACIÓN": "relacionada con", "TRANSPONE": "transpuesta por"}
ART_REF = re.compile(r"art[ií]culos?\s+(\d+(?:\s(?:bis|ter|quater))?)", re.I)
NAMED_EXTRA = 1   # a law the question names, or the model suggests, may fill one more of the result slots
REGIONS = {"andalucia": "es-an", "aragon": "es-ar", "asturias": "es-as", "cantabria": "es-cb", "castilla y leon": "es-cl",
           "castilla-la mancha": "es-cm", "castilla la mancha": "es-cm", "canarias": "es-cn", "cataluna": "es-ct", "catalunya": "es-ct",
           "extremadura": "es-ex", "galicia": "es-ga", "baleares": "es-ib", "illes balears": "es-ib", "murcia": "es-mc",
           "madrid": "es-md", "navarra": "es-nc", "pais vasco": "es-pv", "euskadi": "es-pv", "la rioja": "es-ri",
           "valenciana": "es-vc", "valencia": "es-vc", "ceuta": "es-ce", "melilla": "es-ml"}
# words that place a question in a region without naming it: demonyms, provinces and big cities. Used only to allow
# that region's laws when regional law is limited to regions the question mentions (see Index.search).
REGION_PLACES = {
    "es-an": "andaluz, andaluza, sevilla, malaga, cadiz, cordoba, granada, almeria, huelva, jaen",
    "es-ar": "aragones, aragonesa, zaragoza, huesca, teruel",
    "es-as": "asturiano, asturiana, oviedo, gijon",
    "es-cb": "cantabro, cantabra, santander",
    "es-cl": "castellano leones, castellanoleones, castellanoleonesa, valladolid, burgos, salamanca, segovia, avila, soria, "
             "zamora, palencia",
    "es-cm": "castellano manchego, castellanomanchego, castellanomanchega, toledo, albacete, ciudad real, cuenca",
    "es-cn": "canario, canaria, tenerife, gran canaria, las palmas, lanzarote, fuerteventura",
    "es-ct": "catalan, catalana, catalanes, barcelona, girona, gerona, lleida, lerida, tarragona",
    "es-ex": "extremeno, extremena, badajoz, caceres",
    "es-ga": "gallego, gallega, a coruna, la coruna, ourense, orense, pontevedra, vigo, santiago de compostela",
    "es-ib": "balear, mallorca, menorca, ibiza, eivissa, formentera, palma de mallorca",
    "es-mc": "murciano, murciana, cartagena",
    "es-md": "madrileno, madrilena",
    "es-nc": "navarro, pamplona, iruna",
    "es-pv": "vasco, vasca, vascos, bizkaia, vizcaya, gipuzkoa, guipuzcoa, alava, araba, bilbao, vitoria, donostia, "
             "san sebastian",
    "es-ri": "riojano, riojana, logrono",
    "es-vc": "valenciano, alicante, castellon, elche",
}
FORAL_JURS = ("es-ar", "es-ct", "es-ga", "es-ib", "es-nc", "es-pv")   # regions with their own civil (foral) law
BOILERPLATE = re.compile(r"entrar[aá] en vigor|entrada en vigor|t[ií]tulo competencial|se dicta al amparo|habilitaci[oó]n "
                         r"(normativa|para el desarrollo)|desarrollo reglamentario|facultad(es)? de desarrollo", re.I)
AMENDING = re.compile(r"\b(se modifica|se modifican|se a[ñn]ade|se a[ñn]aden|se introduce|se introducen|se da nueva redacci[oó]n|"
                      r"queda(n)? redactad[oa]s?|queda(n)? modificad[oa]s?|tendr[aá](n)? la siguiente redacci[oó]n)\b", re.I)
OPTION_LINE = re.compile(r"^\s*\(?[a-d][\)\.]\s.*$", re.M)
VERSION_OFFSET = 100_000_000   # ids of earlier article versions (scripts/add_versions.py) start here


def search_text(question):
    """The question as used for searching: without multiple-choice option lines ("a) ...") and the instruction to pick
    one, which add many unrelated words. The model still sees the whole question."""
    q = OPTION_LINE.sub("", question)
    q = re.sub(r"Señala la opci[oó]n.*$", "", q, flags=re.I | re.M)
    q = re.sub(r"\n{3,}", "\n\n", q).strip()
    return q if len(q) >= 15 else question


def places(question):
    """Regions a question mentions by name, demonym, province or city (as jurisdiction codes)."""
    q = norm(question)
    found = {j for name, j in REGIONS.items() if re.search(rf"(?<![a-z]){name}(?![a-z])", q)}
    for j, words in REGION_PLACES.items():
        for w in words.split(", "):
            if re.search(rf"(?<![a-z]){w}(?![a-z])", q):
                found.add(j)
    if re.search(r"(?<![a-z])(derecho|ley|legislacion|vecindad) (civil )?foral", q):
        found.update(FORAL_JURS)
    return found


JUR_NAMES = {"es": "estatal", "es-an": "Andalucía", "es-ar": "Aragón", "es-as": "Asturias", "es-cb": "Cantabria",
             "es-cl": "Castilla y León", "es-cm": "Castilla-La Mancha", "es-cn": "Canarias", "es-ct": "Cataluña",
             "es-ex": "Extremadura", "es-ga": "Galicia", "es-ib": "Illes Balears", "es-mc": "Región de Murcia",
             "es-md": "Comunidad de Madrid", "es-md-mun": "Ayuntamiento de Madrid", "es-nc": "Navarra", "es-pv": "País Vasco", "es-ri": "La Rioja",
             "es-vc": "Comunitat Valenciana", "es-ce": "Ceuta", "es-ml": "Melilla"}
STATUS_ES = {0: "vigente", 1: "derogada", 2: "sin efecto (expirada)"}
REL_SHOW = {"SE DEROGA": "derogada por", "SE MODIFICA": "modificada por", "DEROGA": "deroga", "SE DESARROLLA": "desarrollada por"}


def norm(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def eli_url(eli):
    return f"https://www.boe.es/eli/{eli}" if eli else None


def best_window(text, terms, max_chars):
    """The part of a long article to give the model: the run of paragraphs that best matches the search terms.

    Articles are kept whole when they fit. A long one (the Workers' Statute has articles of 20,000 characters)
    is cut to its heading plus the consecutive paragraphs where most search terms appear, counting a term for
    more when few paragraphs of the article contain it. If the cut starts inside a numbered paragraph, a note
    says which one, so the model can still cite "apartado 1, letra n)".
    """
    if len(text) <= max_chars:
        return text
    paras = [p for p in text.split("\n\n") if p.strip()]
    head, body = paras[0], paras[1:]
    if not body:   # one very long paragraph: keep the part around the first term found
        flat = norm(text)
        pos = min([flat.find(t) for t in terms if flat.find(t) > 0] or [0])
        start = max(0, pos - max_chars // 3)
        return ("…" if start else "") + text[start:start + max_chars] + "…"
    flat = [norm(p) for p in body]
    has = [[t in f for t in terms] for f in flat]
    freq = [sum(h[i] for h in has) for i in range(len(terms))]
    weight = [sum(1.0 / freq[i] for i in range(len(terms)) if h[i]) for h in has]
    head = head[:max_chars // 3]
    budget = max_chars - len(head) - 60
    best, best_score = (0, 0), -1.0
    for i in range(len(body)):
        size, score, j = 0, 0.0, i
        while j < len(body) and size + len(body[j]) + 2 <= budget:
            size += len(body[j]) + 2; score += weight[j]; j += 1
        if j == i:   # this paragraph alone is too long: take its start
            j, score = i + 1, weight[i]
        if score > best_score + 1e-9:
            best, best_score = (i, j), score
    i, j = best
    chunk = "\n\n".join(body[i:j])[:budget]
    note = ""
    if i > 0:
        note = "[…]"
        if not re.match(r"\d+\. ", body[i]):   # say which numbered paragraph the cut starts in
            inside = next((m.group(1) for p in reversed(body[:i]) for m in [re.match(r"(\d+)\. ", p)] if m), None)
            if inside:
                note += f" (dentro del apartado {inside})"
        note += "\n\n"
    return head + "\n\n" + note + chunk + ("\n\n[…]" if j < len(body) or len(chunk) == budget else "")


class Vectors:
    """Article vectors made by scripts/build_vectors.py, for search by meaning: one or more rows per article, in the order of unit ids."""

    def __init__(self, base):
        import numpy as np   # only needed when the vectors have been built
        self.np = np
        self.meta = json.load(open(base + ".json", encoding="utf-8"))
        self.ids = np.fromfile(base + ".ids", dtype=np.int32)
        self.vec = np.memmap(base, dtype=np.float16, mode="r", shape=(len(self.ids), self.meta["dim"]))

    def top(self, q, n, lo=None, hi=None):
        """The n articles closest in meaning to the query vector, as [(unit id, similarity)], optionally within an id range."""
        np = self.np
        q = np.asarray(q, dtype=np.float32)
        a = 0 if lo is None else int(np.searchsorted(self.ids, lo))
        b = len(self.ids) if hi is None else int(np.searchsorted(self.ids, hi, side="right"))
        if b <= a:
            return []
        sims = np.concatenate([self.vec[i:min(i + 50000, b)].astype(np.float32) @ q for i in range(a, b, 50000)])
        m = min(n * 4, len(sims))   # an article can have several vectors (one per piece): keep its best one
        best = np.argpartition(-sims, m - 1)[:m]
        best = best[np.argsort(-sims[best])]
        out, seen = [], set()
        for i in best:
            uid = int(self.ids[a + i])
            if uid not in seen:
                seen.add(uid); out.append((uid, float(sims[i])))
                if len(out) == n:
                    break
        return out


class Index:
    def __init__(self, db_path, laws_path, refs_path, municipal=False):
        """municipal: also search municipal regulations (jurisdiction ending in "-mun", added by scripts/add_madrid.py).
        Off by default, so runs on state and regional law are unchanged when the database has a municipal layer."""
        self.municipal = municipal
        self.db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False)
        raw = json.load(open(laws_path, encoding="utf-8"))
        D = raw["dict"]
        self.rel = D["rel"]
        self.laws = {r[0]: {"id": r[0], "title": r[1], "num": r[11], "rank": D["rank"][r[2]], "jur": D["jur"][r[3]],
                            "status": r[4], "eli": r[8]} for r in raw["laws"]}
        self.by_num = {}
        for law in self.laws.values():
            if law["num"]:
                self.by_num.setdefault(law["num"], []).append(law)
        self.refs = json.load(open(refs_path, encoding="utf-8"))
        self.in_db = {row[0] for row in self.db.execute("SELECT id FROM laws")}
        # laws that are only in the database (e.g. the municipal layer), not in data/laws.json
        status = {"in_force": 0, "repealed": 1, "expired": 2}
        for lid, title, num, rank, jur, st, eli in self.db.execute("SELECT id, title, num, rank, jur, status, eli FROM laws"):
            if lid not in self.laws:
                self.laws[lid] = {"id": lid, "title": title, "num": num, "rank": rank, "jur": jur,
                                  "status": status.get(st, 3), "eli": eli}
        # each law's articles have consecutive ids: keep the ranges to find a row's law quickly
        self.ranges = sorted(self.db.execute("SELECT min(id), max(id), law FROM units GROUP BY law").fetchall())
        self.starts = [r[0] for r in self.ranges]
        base = os.path.splitext(str(db_path))[0] + ".vec"
        self.vectors = Vectors(base) if os.path.exists(base + ".json") else None
        # earlier versions of articles (scripts/add_versions.py), for search on a past date; unused without a date
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.has_versions = "vunits" in tables
        if self.has_versions:   # version ids come after every article id, so the ranges stay sorted
            self.ranges += sorted(self.db.execute("SELECT min(id), max(id), law FROM vunits GROUP BY law").fetchall())
            self.starts = [r[0] for r in self.ranges]
        vbase = os.path.splitext(str(db_path))[0] + ".vvec"
        self.vvectors = Vectors(vbase) if self.has_versions and os.path.exists(vbase + ".json") else None
        self._since = None      # article id -> date of its current version, loaded on the first search with a date
        self._valid = {}        # date -> ids of the earlier versions in force on that date

    # --- understanding the question -------------------------------------------------------------
    @staticmethod
    def terms(text):
        """Search terms: content words, cut to a stem so that 'prescriben' also finds 'prescripción'."""
        out = []
        for w in re.findall(r"[a-z0-9ñ]+", norm(text)):
            if w in STOP or (len(w) < 4 and not w.isdigit()) or (w.isdigit() and len(w) < 2):
                continue
            stem = w if len(w) <= 4 or w.isdigit() else w[:max(5, len(w) - 3)]
            if stem not in out:
                out.append(stem)
            for k, v in SYNONYMS.items():
                if w.startswith(k):
                    for x in v.split():
                        x = x[:max(5, len(x) - 3)]
                        if x not in out:
                            out.append(x)
        return out

    def mentioned(self, question):
        """Laws the question names, by number (Ley 30/1992) or by a common name (LAU, Código Civil)."""
        q = norm(question); found = []
        for m in re.finditer(r"(\d{1,4}/\d{4})", q):
            cands = self.by_num.get(m.group(1), [])
            before = q[max(0, m.start() - 30):m.start()]
            rank = next((r for w, r in RANK_WORDS if w in before), None)
            best = sorted(cands, key=lambda l: (l["rank"] != rank, l["jur"] != "es", l["status"] != 0))
            if best:
                found.append(best[0]["id"])
        for name, lid in ALIASES.items():
            if re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", q) and lid not in found:
                found.append(lid)
        return found

    def resolve(self, name):
        """The law a name refers to ("Estatuto de los Trabajadores", "Ley 10/2021", "LGSS"), or None.

        Used for the laws the model suggests before the search. Tries the number and the common names first,
        then the titles: every content word of the name must be in the title; state laws in force of
        higher rank and with shorter titles win.
        """
        found = self.mentioned(name)
        if found:
            return found[0]
        words = [w for w in re.findall(r"[a-z0-9ñ]+", norm(name)) if w not in STOP and len(w) > 2
                 and w not in ("real", "decreto", "legislativo", "organica", "texto", "refundido", "general")]
        if len(words) < 2:
            return None
        best = None
        for law in self.laws.values():
            if law["id"] not in self.in_db:
                continue
            title = norm(law["title"])
            if all(re.search(rf"(?<![a-z]){re.escape(w)}", title) for w in words):
                key = (law["jur"] != "es", -RANK_BOOST.get(law["rank"], 0), len(title))
                if best is None or key < best[0]:
                    best = (key, law["id"])
        return best[1] if best else None

    # --- search -------------------------------------------------------------------------------
    def _fts(self, terms, law=None, limit=40):
        if not terms:
            return []
        query = " OR ".join(f'"{t}"' if (len(t) <= 4 or t.isdigit()) else f'"{t}"*' for t in terms)
        sql = "SELECT rowid, bm25(fts, 3.0, 1.0) FROM fts WHERE fts MATCH ?"
        args = [query]
        if law:   # a law's articles have consecutive ids, so a range keeps this fast
            lo, hi = self.db.execute("SELECT min(id), max(id) FROM units WHERE law = ?", (law,)).fetchone()
            if lo is None:
                return []
            sql += " AND rowid BETWEEN ? AND ?"
            args += [lo, hi]
        sql += " ORDER BY bm25(fts, 3.0, 1.0) LIMIT ?"
        args.append(limit)
        return self.db.execute(sql, args).fetchall()

    # --- search on a past date ---------------------------------------------------------------------
    def in_force_on(self, date):
        """(current article ids in force on `date`, as a test; ids of the earlier versions in force on `date`).
        A current article was in force on that date if its current version started on or before it."""
        if self._since is None:
            self._since = dict(self.db.execute("SELECT id, since FROM units"))
        if date not in self._valid:
            self._valid = {date: {r[0] for r in self.db.execute(
                "SELECT id FROM vunits WHERE since <= ? AND until > ?", (date, date))} if self.has_versions else set()}
        since = self._since
        return (lambda rowid: (since.get(rowid) or "9999") <= date), self._valid[date]

    def _match(self, table, query, law, limit):
        """bm25 matches in one word index (fts: current articles, vfts: earlier versions), best first."""
        ids = "units" if table == "fts" else "vunits"
        sql, args = f"SELECT rowid, bm25({table}, 3.0, 1.0) FROM {table} WHERE {table} MATCH ?", [query]
        if law:
            lo, hi = self.db.execute(f"SELECT min(id), max(id) FROM {ids} WHERE law = ?", (law,)).fetchone()
            if lo is None:
                return []
            sql += " AND rowid BETWEEN ? AND ?"
            args += [lo, hi]
        sql += f" ORDER BY bm25({table}, 3.0, 1.0)" + (" LIMIT ?" if limit >= 0 else "")
        return self.db.execute(sql, args + ([limit] if limit >= 0 else [])).fetchall()

    def _fts_at(self, terms, date, law=None, limit=40):
        """Like _fts, over the texts in force on `date`: current articles unchanged since then, and earlier versions
        in force that day. The two word indexes score separately; their bm25 scores are merged as they are."""
        if not terms:
            return []
        query = " OR ".join(f'"{t}"' if (len(t) <= 4 or t.isdigit()) else f'"{t}"*' for t in terms)
        current_ok, old_ok = self.in_force_on(date)
        want = limit if limit >= 0 else None
        cur, n = [], (limit * 3 if limit >= 0 else -1)
        while True:   # most current articles are older than the date: ask for a few more, then filter
            rows = self._match("fts", query, law, n)
            cur = [r for r in rows if current_ok(r[0])]
            if want is None or len(cur) >= want or len(rows) < n:
                break
            n *= 4
        old = [r for r in self._match("vfts", query, law, -1) if r[0] in old_ok] if self.has_versions else []
        both = sorted(cur + old, key=lambda r: r[1])
        return both[:want] if want is not None else both

    def _sem(self, qvec, n, date, lo=None, hi=None, law=None):
        """Search by meaning on a past date: the n closest texts in force on `date`, from the vectors of the current
        articles and (if built) of the earlier versions."""
        current_ok, old_ok = self.in_force_on(date)
        out = []
        if law:
            lo, hi = self.db.execute("SELECT min(id), max(id) FROM units WHERE law = ?", (law,)).fetchone()
        if self.vectors is not None and (not law or lo is not None):
            out += [h for h in self.vectors.top(qvec, n * 3, lo, hi) if current_ok(h[0])][:n]
        if self.vvectors is not None:
            vlo, vhi = (self.db.execute("SELECT min(id), max(id) FROM vunits WHERE law = ?", (law,)).fetchone()
                        if law else (None, None))
            if not law or vlo is not None:
                out += [h for h in self.vvectors.top(qvec, n * 3, vlo, vhi) if h[0] in old_ok][:n]
        return sorted(out, key=lambda h: -h[1])[:n]

    def _unit(self, rowid):
        if rowid >= VERSION_OFFSET:   # an earlier version (search on a past date)
            law, unit, ctx, since, until, blob = self.db.execute(
                "SELECT law, unit, context, since, until, text FROM vunits WHERE id = ?", (rowid,)).fetchone()
            return {"rowid": rowid, "law": law, "unit": unit, "context": ctx, "since": since, "until": until, "old": True,
                    "text": zlib.decompress(blob).decode("utf-8")}
        law, unit, ctx, since, blob = self.db.execute(
            "SELECT law, unit, context, since, text FROM units WHERE id = ?", (rowid,)).fetchone()
        return {"rowid": rowid, "law": law, "unit": unit, "context": ctx, "since": since,
                "text": zlib.decompress(blob).decode("utf-8")}

    def _law_of(self, rowid):
        i = bisect.bisect_right(self.starts, rowid) - 1
        return self.laws.get(self.ranges[i][2], {}) if i >= 0 and rowid <= self.ranges[i][1] else {}

    def article(self, law, number, date=None):
        """The id of an article of a law; with a date, of the text in force on that date (or None)."""
        if date is None:
            row = self.db.execute("SELECT id FROM units WHERE law = ? AND (unit = ? OR unit LIKE ?)",
                                  (law, f"Artículo {number}", f"Artículo {number} %")).fetchone()
            return row[0] if row else None
        args = (law, f"Artículo {number}", f"Artículo {number} %", date)
        row = self.db.execute("SELECT id FROM units WHERE law = ? AND (unit = ? OR unit LIKE ?) AND since <= ?", args).fetchone()
        if not row and self.has_versions:
            row = self.db.execute("SELECT id FROM vunits WHERE law = ? AND (unit = ? OR unit LIKE ?) AND since <= ? AND until > ?",
                                  args + (date,)).fetchone()
        return row[0] if row else None

    def search(self, question, extra_terms=(), k=6, per_law=3, hints=(), qvec=None, sem_weight=1.0, regional="mentioned",
               boilerplate=0.5, transitional=0.5, amending=0.5, date=None):
        """date: search the texts in force on this date (YYYY-MM-DD) instead of today's: current articles unchanged
        since then and earlier versions in force that day (needs scripts/add_versions.py). None: today's texts only.
        hints: names of laws that probably govern the question (suggested by the model before the search).
        qvec: the question as a vector (same model as the article vectors); adds search by meaning to search by words.
        regional: "mentioned" keeps regional laws only for regions the question mentions (by name, demonym, province or
        city, or "derecho foral"), or laws the question names; "all" keeps every law.
        boilerplate: score taken off final provisions (and treaty articles) that only say when a law comes into force,
        under what power it is made or who may develop it, unless the question names that law; they match many
        questions and answer few.
        amending: score taken off provisions of other laws that only amend a law ("se modifica el artículo X, que queda
        redactado..."), unless the question names their law: the amended law's own consolidated article holds the same
        words in force, and for a past date the amending text is the newer wording.
        transitional: score taken off transitional provisions of laws the question does not name or the model does not
        suggest, unless the question asks about a past date: they settle one law's changeover and crowd out general rules."""
        past = question_date(question, time.strftime("%Y-%m-%d")) is not None
        terms = self.terms(question)
        for t in self.terms(" ".join(extra_terms)):
            if t not in terms:
                terms.append(t)
        named = [l for l in self.mentioned(question) if l in self.in_db]
        hinted = []
        for name in list(hints)[:3]:
            lid = self.resolve(name)
            if lid and lid in self.in_db and lid not in named and lid not in hinted:
                hinted.append(lid)
        q = norm(question)
        regions = sorted({j for name, j in REGIONS.items() if re.search(rf"(?<![a-z]){name}(?![a-z])", q)})
        region_words = {w for name in REGIONS for w in name.split()}
        terms = [t for t in terms if not regions or not any(w.startswith(t) for w in region_words)] or terms
        fts = self._fts if date is None else (lambda t, law=None, limit=40: self._fts_at(t, date, law=law, limit=limit))
        cand = {}
        for rowid, score in fts(terms, limit=400):
            cand[rowid] = -score
        # laws with many matching articles are probably the main law on the subject
        per_law_hits = {}
        for rowid in cand:
            lid = self._law_of(rowid).get("id")
            per_law_hits[lid] = per_law_hits.get(lid, 0) + 1
        if regions:   # make sure each region the question names gets its own results
            rows = fts(terms, limit=-1)
            for j in regions:
                for rowid, score in [r for r in rows if self._law_of(r[0]).get("jur") == j][:15]:
                    cand[rowid] = max(cand.get(rowid, 0), -score)
        for law in named + hinted:
            for rowid, score in fts(terms, law=law, limit=15):
                cand[rowid] = max(cand.get(rowid, 0), -score)
        sem = {}
        if qvec is not None and self.vectors is not None:   # search by meaning: overall, and inside each law we were pointed to
            for rowid, sim in (self.vectors.top(qvec, 200) if date is None else self._sem(qvec, 200, date)):
                sem[rowid] = sim
            s_hi, s_lo = (max(sem.values()), min(sem.values())) if sem else (1.0, 0.0)
            for law in named + hinted:
                if date is not None:
                    for rowid, sim in self._sem(qvec, 15, date, law=law):
                        sem.setdefault(rowid, sim)
                    continue
                lo, hi = self.db.execute("SELECT min(id), max(id) FROM units WHERE law = ?", (law,)).fetchone()
                for rowid, sim in (self.vectors.top(qvec, 15, lo, hi) if lo is not None else []):
                    sem.setdefault(rowid, sim)
            for rowid in sem:
                sem[rowid] = min(1.0, max(0.0, (sem[rowid] - s_lo) / max(1e-9, s_hi - s_lo)))
                cand.setdefault(rowid, 0.0)
                lid = self._law_of(rowid).get("id")
                per_law_hits.setdefault(lid, 0)
        pinned = []
        for m in re.finditer(r"art[ií]culo\s+(\d+(?:\s*(?:bis|ter))?)", norm(question)):
            for law in named:
                rid = self.article(law, m.group(1).replace(" ", " "), date)
                if rid:
                    pinned.append(rid)
        if not cand and not pinned:
            return [], terms
        if not self.municipal:        # municipal regulations only when asked for (config rag.municipal)
            local = lambda rowid: (self._law_of(rowid).get("jur") or "").endswith("-mun")
            cand = {r: v for r, v in cand.items() if not local(r)}
            pinned = [r for r in pinned if not local(r)]
        if regional == "mentioned":   # drop other regions' laws: they mislead more than they help
            allowed = places(question) | set(regions)
            region = lambda j: j[:-4] if j and j.endswith("-mun") else j     # a city's regulations go with its region
            keep = lambda rowid: (self._law_of(rowid).get("jur") in ("es", None) or region(self._law_of(rowid).get("jur")) in allowed
                                  or self._law_of(rowid).get("id") in named)
            cand = {r: v for r, v in cand.items() if keep(r)}
            pinned = [r for r in pinned if keep(r)]
            if not cand and not pinned:
                return [], terms
        top = (max(cand.values()) if cand else 1.0) or 1.0
        scored = []
        for rowid, s in cand.items():
            u = self._unit(rowid)
            law = self.laws.get(u["law"], {})
            junk = u["unit"].startswith("_text_after_") or "presupuestos generales" in norm(law.get("title", ""))
            title = norm(law.get("title", ""))
            in_title = sum(1 for t in terms if re.search(rf"(?<![a-z]){re.escape(t)}", title)) / max(1, len(terms))
            place = (0.4 if law.get("jur") in regions else 0) if regions else (0.25 if law.get("jur") == "es" else 0)
            score = (s / top) + sem_weight * sem.get(rowid, 0.0) + 0.15 * RANK_BOOST.get(law.get("rank"), 0) + (0.5 if u["law"] in named else 0.4 if u["law"] in hinted else 0) \
                + 0.2 * in_title + 0.3 * min(1.0, per_law_hits.get(u["law"], 0) / 15) + place - (0.3 if junk else 0)
            if boilerplate and u["law"] not in named and len(u["text"]) < 1500 and BOILERPLATE.search(u["text"]) \
                    and (u["unit"].lower().startswith("disposición final") or law.get("rank") == "acuerdo_internacional"):
                score -= boilerplate
            if transitional and not past and u["law"] not in named and u["law"] not in hinted \
                    and u["unit"].lower().startswith("disposición transitoria"):
                score -= transitional
            if amending and u["law"] not in named and AMENDING.search(u["text"][:400]):
                score -= amending
            scored.append((score, u))
        scored.sort(key=lambda x: -x[0])
        out, per = [], {}
        if regions:   # at least one result for each region named
            for j in regions:
                best = next((u for _, u in scored if self.laws.get(u["law"], {}).get("jur") == j), None)
                if best and len(out) < k:
                    out.append(best); per[best["law"]] = per.get(best["law"], 0) + 1
        for rid in pinned:
            u = self._unit(rid)
            out.append(u); per[u["law"]] = per.get(u["law"], 0) + 1
        for score, u in scored:
            if len(out) >= k:
                break
            cap = per_law + NAMED_EXTRA if u["law"] in named or u["law"] in hinted else per_law   # more room for a law we were pointed to
            if any(o["rowid"] == u["rowid"] for o in out) or per.get(u["law"], 0) >= cap:
                continue
            out.append(u); per[u["law"]] = per.get(u["law"], 0) + 1
        return out, terms

    # --- following links (scenario 3) -------------------------------------------------------------
    def cited_in(self, unit):
        """Articles that the text of an article refers to: [(law id, article number)].

        "el artículo 45.1.d)" points inside the same law; "el artículo 139 de la Ley 36/2011" points to the law
        named in the words that follow. References a unit makes to itself are left out.
        """
        out, text = [], unit["text"]
        for m in ART_REF.finditer(text):
            number = re.sub(r"\s+", " ", m.group(1))
            after = text[m.end():m.end() + 90]
            other = self.mentioned(after.split(".\n")[0]) if re.match(r"[\d.\s)a-z,]*\s*(?:de|del)\s+(?:la|el|los|las)?\s*[A-ZÁÉÍÓÚ]", after) else []
            law = other[0] if other else unit["law"]
            if (law, number) not in out and not (law == unit["law"] and unit["unit"] == f"Artículo {number}"):
                out.append((law, number))
        return out

    def linked_laws(self, lid):
        """Laws officially linked to a law, with the relation, leaving out amendments and repeals: [(law id, label)]."""
        earlier, later = (self.refs.get(lid) or [[], []])[:2]
        out = []
        for r, to in list(earlier) + list(later):
            label = FOLLOW.get(self.rel[r])
            if label and to in self.in_db and to != lid and all(to != o[0] for o in out):
                out.append((to, label))
        return out

    def expand(self, units, terms, qvec=None, slots=1, links=("text",), top=3, date=None):
        """Scenario 3: articles reached by following links from the best results, most relevant first.

        From the top results it follows (a) the articles their text refers to and (b) the laws officially
        linked to their laws, searched with the same question. An article reached this way is kept only if it
        shares at least two search terms with the question, so a link alone is not enough. Each one records
        how it was reached ("via"), which is shown to the model. date: follow links to the texts in force on that date.
        """
        have = {u["rowid"] for u in units}
        cands = {}

        def add(rowid, via):
            if rowid is not None and rowid not in have and rowid not in cands:
                cands[rowid] = via

        def short(lid):
            return re.sub(r",? de \d+ de \w+,?", "", self.laws[lid]["title"])[:70]
        for i, u in enumerate(units[:top]):
            if "text" in links:
                for law, number in self.cited_in(u)[:12]:
                    if law in self.in_db:
                        add(self.article(law, number, date), f"citado en [{i + 1}] {u['unit']}")
            if "official" in links:
                for law, label in self.linked_laws(u["law"])[:8]:
                    for rowid, _ in (self._fts(terms, law=law, limit=2) if date is None else self._fts_at(terms, date, law=law, limit=2)):
                        add(rowid, f"norma {label} {short(u['law'])}")
        scored = []
        for rowid, via in cands.items():
            x = self._unit(rowid)
            flat = norm(x["text"])
            shared = sum(1 for t in terms if t in flat)
            if shared < 2:
                continue
            sim = 0.0
            vectors = self.vvectors if rowid >= VERSION_OFFSET else self.vectors
            if qvec is not None and vectors is not None:
                hit = vectors.top(qvec, 1, rowid, rowid)
                sim = hit[0][1] if hit else 0.0
            scored.append((shared / max(1, len(terms)) + sim, dict(x, via=via)))
        scored.sort(key=lambda p: -p[0])
        return [x for _, x in scored[:slots]]

    # --- records for the model ------------------------------------------------------------------
    def law_record(self, lid):
        """A short record of a named law: status and its most important links (from the graph)."""
        law = self.laws[lid]
        lines = [f"{law['title']} ({lid}). Rango: {law['rank'].replace('_', ' ')}. "
                 f"Ámbito: {JUR_NAMES.get(law['jur'], law['jur'])}. Estado: {STATUS_ES.get(law['status'], 'otro')}."]
        later = (self.refs.get(lid) or [[], []])[1]
        for rel, label in REL_SHOW.items():
            if rel not in self.rel or rel in ("DEROGA",):
                continue
            ids = [to for r, to in later if self.rel[r] == rel]
            if ids:
                names = [f"{self.laws[t]['title']} ({t})" for t in ids[:5] if t in self.laws]
                more = f" y {len(ids) - 5} más" if len(ids) > 5 else ""
                lines.append(f"{label.capitalize()}: " + "; ".join(names) + more + ".")
        return "\n".join(lines)

    def context(self, question, extra_terms=(), k=6, max_chars=3000, hints=(), qvec=None, sem_weight=1.0, earlier=None, graph=None,
                records=True, regional="mentioned", boilerplate=0.5, transitional=0.5, amending=0.5, date=None):
        """The sources to give the model: records of named laws first (only with records=True), then the articles found.

        records: add a record of each law the question names (rank, scope, status and its links in the graph).
        Scenario 2 (text only) passes False; scenario 3 passes True.

        earlier: in a conversation, (first question, its vector or None). The first question is searched alone
        and keeps half of the places, so a later message (which may be wrong, or off the subject) can add
        sources but cannot push out what the original question found.
        graph: scenario 3 settings, e.g. {"slots": 1, "links": ["text"]}. The last `slots` places go
        to articles reached by following links from the best results (see expand); the total stays k.
        date: give the texts in force on this date (see search); an earlier version has "old" and "until" set.
        """
        units, terms = self.search(question, extra_terms, k=k, hints=hints, qvec=qvec, sem_weight=sem_weight,
                                   regional=regional, boilerplate=boilerplate, transitional=transitional, amending=amending,
                                   date=date)
        if earlier:
            first, _ = self.search(earlier[0], extra_terms, k=k, hints=hints, qvec=earlier[1], sem_weight=sem_weight,
                                   regional=regional, boilerplate=boilerplate, transitional=transitional, amending=amending,
                                   date=date)
            keep = first[:(k + 1) // 2]
            units = (keep + [u for u in units if all(u["rowid"] != f["rowid"] for f in keep)])[:k]
        if graph:
            slots = int(graph.get("slots", 1))
            extra = self.expand(units, terms, qvec=qvec, slots=slots, links=tuple(graph.get("links", ("text",))), date=date)
            if extra:
                units = units[:max(0, k - len(extra))] + extra
        sources = []
        for lid in (self.mentioned(question)[:3] if records else []):
            law = self.laws[lid]
            sources.append({"kind": "law", "law": lid, "title": law["title"], "unit": "", "where": JUR_NAMES.get(law["jur"], law["jur"]),
                            "status": STATUS_ES.get(law["status"], "otro"),
                            "eli": eli_url(law["eli"]), "text": self.law_record(lid)})
        for u in units:
            law = self.laws.get(u["law"], {"title": u["law"], "eli": None})
            text = best_window(u["text"], terms, max_chars)
            sources.append({"kind": "article", "law": u["law"], "title": law["title"], "unit": u["unit"],
                            "where": JUR_NAMES.get(law.get("jur"), law.get("jur")), "status": STATUS_ES.get(law.get("status"), "otro"),
                            "context": u["context"], "since": u["since"], "eli": eli_url(law.get("eli")), "text": text, "full": u["text"],
                            "via": u.get("via"), "until": u.get("until"), "old": u.get("old", False)})
        return sources, terms


MONTHS = {m: i for i, m in enumerate(("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
                                      "octubre", "noviembre", "diciembre"), 1)}
SEASONS = {"invierno": 2, "primavera": 5, "verano": 7, "otono": 10}


def question_date(question, today):
    """The past date a question asks about, as YYYY-MM-DD, or None if it asks about today's law.

    Understands "el 3 de marzo de 2020", "en marzo de 2020", "en el verano de 2018", "en 2014" and "antes de 2015"
    (the day before). Only years before today's year count: "en 2026" or a law's number ("Ley 39/2015") do not.
    today: YYYY-MM-DD.
    """
    q = norm(question)
    year_now = int(today[:4])
    pats = [
        (r"(?:el|del|desde el)\s+(\d{1,2})\s+de\s+(" + "|".join(MONTHS) + r")\s+de(?:l)?\s+((?:19|20)\d\d)",
         lambda m: (int(m[3]), MONTHS[m[2]], int(m[1]))),
        (r"antes\s+de(?:l)?\s+(?:ano\s+)?((?:19|20)\d\d)\b", lambda m: (int(m[1]) - 1, 12, 31)),
        (r"(?:en|de|durante)\s+(" + "|".join(MONTHS) + r")\s+de(?:l)?\s+((?:19|20)\d\d)", lambda m: (int(m[2]), MONTHS[m[1]], 15)),
        (r"(?:en|durante)\s+(?:el\s+)?(" + "|".join(SEASONS) + r")\s+de(?:l)?\s+((?:19|20)\d\d)", lambda m: (int(m[2]), SEASONS[m[1]], 15)),
        (r"(?:en|durante)\s+(?:el\s+(?:ano\s+)?)?((?:19|20)\d\d)\b(?!\s*/)", lambda m: (int(m[1]), 6, 30)),
    ]
    for pat, get in pats:
        for m in re.finditer(pat, q):
            y, mo, d = get(m)
            if y < year_now and 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y:04d}-{mo:02d}-{d:02d}"
    return None
