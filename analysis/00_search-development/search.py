"""Functions and paths shared by the search development scripts in this folder."""
import csv, json, os, random, re, time, datetime
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "search-development"
PROCESSED = ROOT / "data" / "processed" / "search-development"
PROCESSED_FILES = {"reference_sources.csv", "reference_sources_coded.csv", "counts.csv", "verdict.csv",
                   "statement_matches.csv"}
CODES = "reference_codes_qwen3.5-122b.csv"  # the local model's codes of record
DATABASES = {"pubmed": "PubMed", "scopus": "Scopus", "web-of-science": "Web of Science"}


def path(name):
    """Files notebook 00 builds are in PROCESSED; every other file is in RAW."""
    return (PROCESSED if name in PROCESSED_FILES else RAW) / name
EMAIL = "zachary.batist@mcgill.ca"
TODAY = datetime.date.today().isoformat()
BATCH = 25


def _get(url, params=None, headers=None, pause=0.0, tries=4):
    for i in range(tries):
        r = requests.get(url, params=params, headers=headers, timeout=60)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 ** i)
            continue
        r.raise_for_status()
        time.sleep(pause)
        return r
    r.raise_for_status()


# ---------- The final query ----------

# The strings the exports run, with the date and language limits; run 6 in notebook 00 checks that they are the strings it measured.
QUERY = {
    'PubMed': '(((("sharing data"[tiab:~5] OR "shared data"[tiab:~5] OR "share data"[tiab:~5] OR "shares data"[tiab:~5] OR "sharer data"[tiab:~5] OR "sharers data"[tiab:~5] OR "shareable data"[tiab:~5] OR "sharable data"[tiab:~5]) OR ("open data"[tiab] OR "research data management"[tiab])) AND (research*[tiab] OR scienti*[tiab]))) AND 2015:2025[dp] AND (english[la] OR french[la])',
    'Scopus': '((((TITLE-ABS(shar* W/5 data) OR AUTHKEY(shar* W/5 data)) OR (TITLE-ABS("open data") OR AUTHKEY("open data") OR TITLE-ABS("research data management") OR AUTHKEY("research data management"))) AND (TITLE-ABS(research*) OR AUTHKEY(research*) OR TITLE-ABS(scienti*) OR AUTHKEY(scienti*)))) AND PUBYEAR > 2014 AND PUBYEAR < 2026 AND LANGUAGE(english OR french)',
    'Web of Science': '((((TI=(shar* NEAR/5 data) OR AB=(shar* NEAR/5 data) OR AK=(shar* NEAR/5 data)) OR (TI=("open data") OR AB=("open data") OR AK=("open data") OR TI=("research data management") OR AB=("research data management") OR AK=("research data management"))) AND (TI=(research*) OR AB=(research*) OR AK=(research*) OR TI=(scienti*) OR AB=(scienti*) OR AK=(scienti*)))) AND PY=(2015-2025) AND LA=(English OR French)',
}


# ---------- PubMed ----------
EU = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"


def pubmed_search(q, retmax=0):
    p = dict(db="pubmed", term=q, retmax=retmax, retmode="json",
             api_key=os.environ["NCBI_API_KEY"], email=EMAIL, tool="rds-review")
    j = _get(EU + "esearch.fcgi", p, pause=0.11).json()["esearchresult"]
    return int(j["count"]), j.get("idlist", [])


def pubmed_all_ids(q, years=range(2015, 2026)):
    """Every PMID q returns. PubMed's esearch returns at most 9,999 PMIDs for one search, so a larger
    result is fetched one publication year at a time, and a year still too large one month at a time."""
    def fetch(term):
        n, _ = pubmed_search(term)
        if n > 9999:
            raise ValueError(f"{n} records for one search, more than PubMed returns: {term}")
        p = dict(db="pubmed", term=term, retmax=9999, retmode="json",
                 api_key=os.environ["NCBI_API_KEY"], email=EMAIL, tool="rds-review")
        return _get(EU + "esearch.fcgi", p, pause=0.11).json()["esearchresult"]["idlist"] if n else []

    if pubmed_search(q)[0] <= 9999:
        return fetch(q)
    ids = []
    for y in years:
        if pubmed_search(f"({q}) AND {y}[dp]")[0] <= 9999:
            ids += fetch(f"({q}) AND {y}[dp]")
        else:
            for m in range(1, 13):
                ids += fetch(f"({q}) AND {y}/{m:02d}[dp]")
    return list(dict.fromkeys(ids))


def pubmed_summary(ids):
    out = {}
    for i in range(0, len(ids), 200):
        p = dict(db="pubmed", id=",".join(ids[i:i + 200]), retmode="json",
                 api_key=os.environ["NCBI_API_KEY"], email=EMAIL, tool="rds-review")
        res = _get(EU + "esummary.fcgi", p, pause=0.11).json()["result"]
        for k in res.get("uids", []):
            r = res[k]
            doi = next((a["value"] for a in r.get("articleids", []) if a["idtype"] == "doi"), "")
            out[k] = dict(id=k, doi=doi.lower(), title=r.get("title", ""), year=r.get("pubdate", "")[:4])
    return out


# ---------- Scopus ----------
SC = "https://api.elsevier.com/content/search/scopus"


def scopus_search(q, count=25, start=0, cursor=None):
    h = {"X-ELS-APIKey": os.environ["SCOPUS_API_KEY"], "Accept": "application/json"}
    p = dict(query=q, count=count, view="STANDARD", field="eid,doi,title,coverDate")
    if cursor:
        p["cursor"] = cursor
    else:
        p["start"] = start
    r = _get(SC, p, h, pause=0.12)
    j = r.json()["search-results"]
    return j, r.headers


def scopus_count(q):
    j, _ = scopus_search(q, count=1)
    return int(j["opensearch:totalResults"])


def scopus_records(q, limit=None):
    recs, cursor = [], "*"
    while True:
        j, _ = scopus_search(q, count=200, cursor=cursor)
        ents = [e for e in j.get("entry", []) if "error" not in e]
        for e in ents:
            recs.append(dict(id=e.get("eid", ""), doi=e.get("prism:doi", "").lower(),
                             title=e.get("dc:title", ""), year=e.get("prism:coverDate", "")[:4]))
        nxt = j.get("cursor", {}).get("@next")
        if not ents or not nxt or nxt == cursor or (limit and len(recs) >= limit):
            return recs
        cursor = nxt


# ---------- Web of Science ----------
# The Expanded API, with short records (optionView=SR), which do not count against the yearly record quota.
WS = "https://api.clarivate.com/api/wos"


def wos_search(q, count=100, first=1):
    h = {"X-ApiKey": os.environ["WOS_EXPANDED_API_KEY"]}
    p = dict(databaseId="WOS", usrQuery=q, count=count, firstRecord=first, optionView="SR")
    return _get(WS, p, h, pause=0.5).json()


def wos_count(q):
    return int(wos_search(q, count=0)["QueryResult"]["RecordsFound"])


def _as_list(x):
    return x if isinstance(x, list) else ([x] if x else [])


def _wos_record(rec):
    summary = rec.get("static_data", {}).get("summary", {})
    title = next((t.get("content", "") for t in _as_list(summary.get("titles", {}).get("title"))
                  if t.get("type") == "item"), "")
    ids = _as_list(rec.get("dynamic_data", {}).get("cluster_related", {}).get("identifiers", {}).get("identifier"))
    doi = next((str(i.get("value", "")) for i in ids if i.get("type") == "doi"), "") or \
          next((str(i.get("value", "")) for i in ids if i.get("type") == "xref_doi"), "")
    return dict(id=rec.get("UID", ""), doi=doi.lower(), title=title,
                year=str(summary.get("pub_info", {}).get("pubyear", "")))


def wos_records(q):
    recs, first = [], 1
    while True:
        j = wos_search(q, count=100, first=first)
        total = int(j["QueryResult"]["RecordsFound"])
        page = _as_list((j.get("Data", {}).get("Records", {}).get("records") or {}).get("REC"))
        recs += [_wos_record(r) for r in page]
        first += 100
        if not page or first > total:
            return recs

# The Starter API, which the exploratory runs in notebook 00's supplement used.
WS_STARTER = "https://api.clarivate.com/apis/wos-starter/v1/documents"


def wos_starter_search(q, limit=50, page=1):
    h = {"X-ApiKey": os.environ["WOS_API_KEY"]}
    p = dict(db="WOS", q=q, limit=limit, page=page)
    return _get(WS_STARTER, p, h, pause=0.21).json()


# ---------- database-neutral wrappers ----------
def date_limit(db, a, b):
    return {"PubMed": f"{a}:{b}[dp]",
            "Scopus": f"PUBYEAR > {a - 1} AND PUBYEAR < {b + 1}",
            "Web of Science": f"PY=({a}-{b})"}[db]


def id_clause(db, sources):
    """OR-joined identifier clause for a list of reference_sources rows."""
    parts = []
    for s in sources:
        if db == "PubMed":
            parts.append(f"{s['pmid']}[uid]" if s["pmid"] else f"{s['doi']}[doi]")
        elif db == "Scopus":
            parts.append(f"DOI({s['doi']})")
        else:
            parts.append(s["doi"])
    if db == "Web of Science":
        return "DO=(" + " OR ".join(parts) + ")"
    return "(" + " OR ".join(parts) + ")"


def testable(db, s):
    return bool(s["doi"]) or (db == "PubMed" and bool(s["pmid"]))


def count(db, q):
    return {"PubMed": lambda: pubmed_search(q)[0], "Scopus": lambda: scopus_count(q),
            "Web of Science": lambda: wos_count(q)}[db]()


def retrieved(db, q, sources):
    """ref_ids of sources in `sources` that query q retrieves, sending identifiers in batches."""
    hit = set()
    srcs = [s for s in sources if testable(db, s)]
    for i in range(0, len(srcs), BATCH):
        b = srcs[i:i + BATCH]
        full = f"({q}) AND {id_clause(db, b)}"
        if db == "PubMed":
            _, ids = pubmed_search(full, retmax=BATCH * 2)
            ids = set(ids)
            hit |= {s["ref_id"] for s in b if s["pmid"] in ids}
            rest = [s for s in b if not s["pmid"]]
            if rest and ids:
                dois = {r["doi"] for r in pubmed_summary(list(ids)).values()}
                hit |= {s["ref_id"] for s in rest if s["doi"].lower() in dois}
        elif db == "Scopus":
            dois = {r["doi"] for r in scopus_records(full)}
            hit |= {s["ref_id"] for s in b if s["doi"].lower() in dois}
        else:
            dois = {r["doi"] for r in wos_records(full)}
            hit |= {s["ref_id"] for s in b if s["doi"].lower() in dois}
    return hit


def records(db, q):
    if db == "PubMed":
        ids = pubmed_all_ids(q)
        return [dict(id=i) for i in ids]
    if db == "Scopus":
        return scopus_records(q)
    return wos_records(q)


def wilson(k, n, z=1.96):
    if n == 0:
        return ("", "", "")
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return (round(p, 3), round(max(0, c - h), 3), round(min(1, c + h), 3))


def read(name):
    return list(csv.DictReader(open(path(name), encoding="utf-8")))


def write(name, rows):
    path(name).parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path(name).write_text("")
        return
    with open(path(name), "w", newline="", encoding="utf-8") as f:
        fields = list(dict.fromkeys(k for r in rows for k in r))  # every column any row has, in first-seen order
        w = csv.DictWriter(f, fieldnames=fields, restval="")
        w.writeheader()
        w.writerows(rows)