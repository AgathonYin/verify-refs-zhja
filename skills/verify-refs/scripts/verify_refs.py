#!/usr/bin/env python3
"""Audit references (Chinese, Japanese, English) against bibliographic sources.

Writes qc/reference_audit.json and qc/reference_audit.md. Never edits the input.
Standard library only.

  direct    verify_refs.py paper.docx --project-root .
  with records exported from CNKI etc.:
            verify_refs.py paper.docx --records cnki.txt [more files]
  no network in this shell, look-ups done by other means:
            verify_refs.py paper.docx --plan                 -> qc/reference_queries.json
            verify_refs.py paper.docx --evidence qc/evidence.json

Exit: 0 clean | 1 MISMATCH / INVALID_ID / duplicates (with --strict also UNVERIFIED)
      2 usage error | 3 no references found
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import asdict
from difflib import SequenceMatcher
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from refparse import (HAN, PARTICLES, Ref, clean_doi, fold, load, nfkc,  # noqa: E402
                      script_of, strip_punct, to_ja)
from records import load_records  # noqa: E402

UA = {"User-Agent": "verify-refs/2.1 (citation audit script)"}
q = urllib.parse.quote
PLACEHOLDER = re.compile(r"e0{3}\s*[-–—]+\s*e0{3}|\bin press\b|\bTBD\b|\bforthcoming\b|待刊|即将出版|即将刊出|印刷中|掲載予定|近刊|刊行予定", re.I)


# ------------------------------------------------------------------- queries

def no_edition(t: str) -> str:
    return re.sub(r"\s*[〔\[(（【](?:第?[\d一二三四五六七八九十]+版|新版|改訂版|补充版|増補版|修订版|补订版|增订版|修订本)[^〕\])）】]*[〕\])）】]\s*", "", t) or t


def main_title(t: str) -> str:
    """Title without subtitle or quotes: long exact strings make search APIs return nothing."""
    head = re.split(r"\s*(?:--+|[:：]|\s-\s|〜|~|\?|!)\s*", nfkc(no_edition(t)))[0]
    if len(fold(head)) < 5:
        head = t
    return re.sub(r"[「」『』《》〈〉\"“”()\[\]]", " ", head).strip()


def queries(r: Ref) -> list:
    """Look-ups for one reference, in order. by = doi | pmid | search."""
    out = []
    t = q(to_ja(main_title(r.title)) if r.lang in ("ja", "han") else main_title(r.title))
    au = q(to_ja(r.authors[0])) if r.authors and script_of(r.authors[0]) == "cjk" else ""
    if r.pmid:
        out.append(("pubmed", "pmid", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed&retmode=json&id=" + r.pmid))
    if r.doi:
        d = q(r.doi, safe="/")
        out += [("crossref", "doi", "https://api.crossref.org/works/" + d),
                ("jalc", "doi", "https://api.japanlinkcenter.org/dois/" + d),
                ("doi.org", "doi", "https://doi.org/api/handles/" + d)]
    if not r.title:
        return [dict(source=s, by=b, url=u) for s, b, u in out]
    if r.lang in ("ja", "han"):
        if r.kind != "book":
            out.append(("jstage", "search", f"https://api.jstage.jst.go.jp/searchapi/do?service=3&article={t}&count=10"))
        app = os.environ.get("CINII_APPID", "")
        if app:
            kind = "books" if r.kind == "book" else "dissertations" if r.kind == "thesis" else "articles"
            out.append(("cinii", "search", f"https://cir.nii.ac.jp/opensearch/{kind}?format=json&count=20&title={t}&appid={app}"))
        out.append(("ndl", "search", f"https://ndlsearch.ndl.go.jp/api/opensearch?cnt=20&title={t}" + (f"&creator={au}" if au else "")))
    if r.lang == "en":
        bib = q(" ".join([r.title] + r.authors[:1]))
        out.append(("crossref", "search", f"https://api.crossref.org/works?rows=5&query.bibliographic={bib}"))
    return [dict(source=s, by=b, url=u) for s, b, u in out]


def manual_links(r: Ref) -> dict:
    t = q(nfkc(r.title))
    if not r.title:
        return {}
    if r.lang in ("zh", "han"):
        fields = f"TI='{r.title}'" + (f" AND AU='{r.authors[0]}'" if r.authors else "")
        out = {"知网专业检索式": fields, "百度学术": f"https://xueshu.baidu.com/s?wd={t}"}
        if r.lang == "zh":
            return out
    else:
        out = {}
    if r.lang in ("ja", "han"):
        out.update({"CiNii": f"https://cir.nii.ac.jp/all?title={t}", "NDL": f"https://ndlsearch.ndl.go.jp/search?cs=bib&keyword={t}"})
    if r.lang in ("en", "ko"):
        out["Google Scholar"] = f"https://scholar.google.com/scholar?q={t}"
    return out


# ---------------------------------------------------------- source responses
# Every parser returns candidates: titles[], authors[[...]] (one list per language),
# years[], containers[], volume, issue, pages, doi, url, lang-independent.

def cnki_batches(refs, size=10) -> list:
    """CNKI 专业检索 expressions covering several titles each."""
    ts = list(dict.fromkeys(main_title(r.title).replace("'", "") for r in refs if r.title and r.lang in ("zh", "han")))
    return [" OR ".join(f"TI='{t}'" for t in ts[i:i + size]) for i in range(0, len(ts), size)]


def cand(source, by, url, **k):
    c = dict(source=source, by=by, url=url, titles=[], authors=[], years=[], containers=[], volume="", issue="", pages="", doi="")
    c.update(k)
    c["titles"] = [html.unescape(re.sub(r"<[^>]+>", "", t)).strip() for t in c["titles"] if t]
    c["authors"] = [a for a in c["authors"] if a]
    c["years"] = sorted({str(y)[:4] for y in c["years"] if y})
    c["containers"] = [html.unescape(x) for x in c["containers"] if x]
    c["doi"] = clean_doi(c["doi"] or "")
    for k2 in ("volume", "issue", "pages"):
        c[k2] = str(c[k2] or "")
    return c


def p_crossref(data, by, url):
    m = json.loads(data)["message"]
    for w in (m.get("items", []) if by == "search" else [m]):
        yrs = [((w.get(k) or {}).get("date-parts") or [[None]])[0][0] for k in ("issued", "published-print", "published-online")]
        t = w.get("title") or []
        sub = w.get("subtitle") or []
        titles = t + ([f"{t[0]}: {sub[0]}"] if t and sub else []) + (w.get("original-title") or [])
        yield cand("crossref", by, "https://doi.org/" + w.get("DOI", ""), titles=titles, years=yrs,
                   authors=[[a.get("family") or a.get("name") or "" if script_of(a.get("family", "")) != "cjk"
                             else a.get("family", "") + a.get("given", "") for a in (w.get("author") or w.get("editor") or [])]],
                   containers=(w.get("container-title") or []) + (w.get("short-container-title") or []),
                   volume=w.get("volume"), issue=w.get("issue"), pages=w.get("page"), doi=w.get("DOI"))


def p_jalc(data, by, url):
    d = json.loads(data)
    d = d.get("data") or d
    names: dict = {}
    for c in d.get("creator_list") or []:
        for n in c.get("names") or []:
            names.setdefault(n.get("lang", ""), []).append((n.get("last_name") or "") + ((" " if script_of(n.get("last_name", "")) == "latin" else "") + (n.get("first_name") or "")))
    yield cand("jalc", by, url, titles=[t.get("title", "") + (t.get("subtitle") and " " + t["subtitle"] or "") for t in d.get("title_list") or []],
               authors=list(names.values()), years=[(d.get("publication_date") or {}).get("publication_year")],
               containers=[j.get("journal_title_name") for j in d.get("journal_title_name_list") or []],
               volume=d.get("volume"), issue=d.get("issue"),
               pages="-".join(x for x in (d.get("first_page"), d.get("last_page")) if x), doi=d.get("doi"))


def _ln(e):
    return e.tag.rsplit("}", 1)[-1]


def p_jstage(data, by, url):
    root = ET.fromstring(data)
    for e in (x for x in root if _ln(x) == "entry"):
        g: dict = {}
        for c in e:
            g.setdefault(_ln(c), c)

        def bi(k, deep=False):
            out = []
            for lg in (g.get(k) if g.get(k) is not None else []):
                v = [" ".join((n.text or "").split()) for n in (lg.iter() if deep else [lg]) if (n.text or "").strip()]
                if v:
                    out.append(v if deep else v[0])
            return out
        tx = lambda k: (g[k].text or "").strip() if k in g else ""
        links = bi("article_link")
        yield cand("jstage", by, links[-1] if links else url, titles=bi("article_title"), authors=bi("author", True),
                   years=[tx("pubyear")], containers=bi("material_title"), volume=tx("volume"), issue=tx("number"),
                   pages="-".join(x for x in (tx("startingPage"), tx("endingPage")) if x), doi=tx("doi"))


def p_cinii(data, by, url):
    for w in json.loads(data).get("items") or []:
        ids = [i.get("@value", "") for i in w.get("dc:identifier") or [] if "doi" in str(i.get("@type", "")).lower()]
        yield cand("cinii", by, (w.get("link") or {}).get("@id") or w.get("@id", ""), titles=[w.get("title")],
                   authors=[[re.sub(r",\s*", "", a) if script_of(a) == "cjk" else a for a in w.get("dc:creator") or []]],
                   years=[w.get("prism:publicationDate") or w.get("dc:date")], containers=[w.get("prism:publicationName")],
                   volume=w.get("prism:volume"), issue=w.get("prism:number"),
                   pages="-".join(x for x in (w.get("prism:startingPage"), w.get("prism:endingPage")) if x), doi=ids[0] if ids else "")


def p_ndl(data, by, url):
    for it in ET.fromstring(data).iter("item"):
        g: dict = {}
        for c in it:
            if (c.text or "").strip():
                g.setdefault(_ln(c), []).append(c.text.strip())
        # "川島, 武宜, 1909-1992" / "川島武宜 著"
        people = [re.sub(r"[,\s]+|\d{4}-(\d{4})?", "", re.sub(r"\s*\[?(共?著|編著|共?編|訳|監修|校注).*$", "", a)) if script_of(a) == "cjk" else a
                  for a in g.get("creator", [])]
        people = list(dict.fromkeys(people))
        yield cand("ndl", by, (g.get("link") or [url])[0], titles=g.get("title", [])[:2], authors=[people],
                   years=[y for d in g.get("issued", []) + g.get("date", []) for y in re.findall(r"(?:18|19|20)\d\d", d)],
                   containers=g.get("publicationName", []))


def p_pubmed(data, by, url):
    res = json.loads(data).get("result") or {}
    for pid in res.get("uids") or []:
        w = res[pid]
        if w.get("error"):
            continue
        doi = next((i["value"] for i in w.get("articleids") or [] if i.get("idtype") == "doi"), "")
        yield cand("pubmed", by, f"https://pubmed.ncbi.nlm.nih.gov/{pid}/", titles=[w.get("title"), w.get("vernaculartitle")],
                   authors=[[re.sub(r"\s+[A-Z]{1,4}$", "", a["name"]) for a in w.get("authors") or [] if a.get("authtype", "Author") == "Author"]],
                   years=re.findall(r"\b(?:19|20)\d\d", f"{w.get('pubdate', '')} {w.get('epubdate', '')}"),
                   containers=[w.get("fulljournalname"), w.get("source")], volume=w.get("volume"), issue=w.get("issue"), pages=w.get("pages"), doi=doi)


PARSE = dict(crossref=p_crossref, jalc=p_jalc, jstage=p_jstage, cinii=p_cinii, ndl=p_ndl, pubmed=p_pubmed)
_last: dict = {}
_dead: Counter = Counter()


def http(url, timeout):
    """-> (status, body); status 0 means the request never got an answer."""
    host = urllib.parse.urlsplit(url).netloc
    if _dead[host] >= 2:
        return 0, b""
    wait = 1.0 - (time.time() - _last.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as resp:
            out = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        out = e.code, e.read()
    except Exception:
        _dead[host] += 1
        out = 0, b""
    _last[host] = time.time()
    return out


def lookup(qr, timeout):
    """-> (outcome, candidates). outcome: found | not_found | registered | error"""
    st, body = http(qr["url"], timeout)
    if qr["source"] == "doi.org":
        try:
            rc = json.loads(body).get("responseCode")
        except Exception:
            return "error", []
        return {1: "registered", 100: "not_found"}.get(rc, "error"), []
    if st in (404, 410):
        return "not_found", []
    if st != 200:
        return "error", []
    try:
        c = list(PARSE[qr["source"]](body, qr["by"], qr["url"]))
    except Exception:
        return "error", []
    return ("found" if c else "not_found"), c


# ---------------------------------------------------------------- comparison

def sim_title(a, b):
    """-> (score, kind); kind: exact | subtitle | near | far | na"""
    if script_of(a) != script_of(b):
        return 0.0, "na"
    a, b = no_edition(a), no_edition(b)
    x, y = fold(a), fold(b)
    if not x or not y:
        return 0.0, "na"
    if x == y:
        return 1.0, "exact"
    s, l = sorted((x, y), key=len)
    if l.startswith(s) and len(s) >= (6 if script_of(a) == "cjk" else 15):
        # what follows must really be a subtitle in the longer original
        longer = a if len(x) > len(y) else b
        if re.search(r"[-—―─:：〜~～(（?？!！「『\s]", longer):
            return 0.97, "subtitle"
    v = SequenceMatcher(None, x, y, autojunk=False).ratio()
    return v, "near" if v >= 0.8 else "far"


def same_name(c, a):
    """True / False / None (different scripts, cannot judge)."""
    sc, sa = script_of(c), script_of(a)
    if sc != sa or not sc:
        return None
    x, y = fold(c), fold(a)
    if x == y:
        return True
    if sc == "cjk":
        return (len(x) <= 2 and y.startswith(x)) or (len(y) <= 2 and x.startswith(y))
    tok = lambda s: {fold(t) for t in re.split(r"[\s,-]+", s) if fold(t) and t.lower() not in PARTICLES}
    tc, ta = tok(c), tok(a)
    big = {t for t in tc if len(t) > 1}
    return bool(big) and (big <= ta or {t for t in ta if len(t) > 1} <= tc)


def cmp_authors(r: Ref, lists):
    """-> (state, detail); state: match | mismatch | na"""
    if not r.authors:
        return "na", "稿件中未识别出作者"
    best = ("na", "来源无同一文字的作者名")
    for al in lists:
        al = [a for a in al if a]
        v = [same_name(c, a) for c, a in zip(r.authors, al)]
        if not v or None in v:
            continue
        bad = [f"第{i + 1}作者：稿件“{c}”，来源“{a}”" for i, (c, a, ok) in enumerate(zip(r.authors, al, v)) if not ok]
        if len(r.authors) > len(al):
            bad.append(f"稿件多出作者：{'、'.join(r.authors[len(al):])}")
        elif len(r.authors) < len(al) and not (r.et_al or r.audit_truncated):
            bad.append(f"作者数：稿件{len(r.authors)}人，来源{len(al)}人（{'、'.join(al)}）")
        if not bad:
            return "match", ""
        best = ("mismatch", "；".join(bad))
    return best


def cmp_container(r, cs):
    if not r.container or not cs:
        return "na", ""
    got = None
    key = lambda z: fold(re.sub(r"\b(the|and|of)\b|&", " ", nfkc(z), flags=re.I))
    for c in cs:
        if script_of(c) != script_of(r.container):
            continue
        got = got or c
        if key(r.container) == key(c):
            return "match", ""
        # "XX大学学报" = "XX大学学报(哲学社会科学版)", "Title" = "Title : subtitle"
        x, y = (re.split(r"\s*[(:=]", nfkc(z))[0] for z in (r.container, c))
        if key(x) == key(y) and (x == nfkc(r.container) or y == nfkc(c)):
            return "match", ""
        wx, wy = ([fold(w) for w in re.split(r"[\s.&]+", z) if fold(w) and w.lower() not in ("of", "the", "and", "in", "for")]
                  for z in (r.container, c))  # abbreviated titles: "J Exp Psychol"
        if script_of(c) == "latin" and len(wx) == len(wy) and all(i.startswith(j) or j.startswith(i) for i, j in zip(wx, wy)):
            return "match", ""
    return ("mismatch", f"刊名或书名：稿件“{r.container}”，来源“{got}”") if got else ("na", "")


def _n(s):
    m = re.search(r"\d+", nfkc(str(s)))
    return int(m[0]) if m else None


def cmp_pages(r, p):
    c = [int(x) for x in re.findall(r"\d+", nfkc(r.pages))]
    s = [int(x) for x in re.findall(r"\d+", nfkc(p))]
    if not c or not s:
        return "na", ""
    if len(s) > 1 and s[1] < s[0]:  # 436-44
        s[1] = int(str(s[0])[:len(str(s[0])) - len(str(s[1]))] + str(s[1]))
    if len(c) > 1 and c[1] < c[0]:
        c[1] = int(str(c[0])[:max(0, len(str(c[0])) - len(str(c[1])))] + str(c[1]))
    pin = r.origin == "footnote" or len(c) == 1
    if pin and len(s) > 1 and s[0] <= c[0] <= s[1]:
        return "match", ""
    if c[0] == s[0] and (len(c) < 2 or len(s) < 2 or c[1] == s[1]):
        return "match", ""
    if r.kind == "book":
        return "na", ""
    return "mismatch", f"页码：稿件{r.pages}，来源{p}"


def compare(r: Ref, c: dict) -> dict:
    f = {}
    best = max((sim_title(r.title, t) + (t,) for t in c["titles"]), default=(0.0, "na", ""), key=lambda z: (z[1] != "na", z[0]))
    f["title"] = dict(score=round(best[0], 3), kind=best[1], source=best[2])
    f["authors"] = cmp_authors(r, c["authors"])
    f["year"] = ("na", "") if not r.year or not c["years"] else \
        ("match", "") if r.year in c["years"] else ("mismatch", f"年份：稿件{r.year}，来源{'/'.join(c['years'])}")
    f["container"] = cmp_container(r, c["containers"])
    for k, zh in (("volume", "卷"), ("issue", "期")):
        a, b = _n(getattr(r, k)), _n(c[k])
        f[k] = ("na", "") if a is None or b is None else ("match", "") if a == b else ("mismatch", f"{zh}：稿件{a}，来源{b}")
    # A journal numbered only by issue is often stored as a volume, and vice versa
    if bool(r.volume) != bool(r.issue) and not (c["volume"] and c["issue"]):
        a, b = _n(r.volume or r.issue), _n(c["volume"] or c["issue"])
        if a is not None and a == b:
            f["issue"], f["volume"] = ("match", ""), ("na", "")
    f["pages"] = cmp_pages(r, c["pages"])
    return f


def st(f, k):
    return f[k][0]


def verdict(r: Ref, c: dict):
    """-> (rank, status, reason, problems, fields). status None = not the cited work."""
    f = compare(r, c)
    kind, score = f["title"]["kind"], f["title"]["score"]
    corr = sum(st(f, k) == "match" for k in ("authors", "container", "year", "pages"))
    probs = [f[k][1] for k in ("authors", "container", "year", "volume", "issue", "pages") if st(f, k) == "mismatch"]
    by_id = c["by"] in ("doi", "pmid")
    tgood = kind in ("exact", "subtitle")
    rank = score * 4 + corr - 0.5 * len(probs)

    if by_id:
        if kind == "na":
            # Registered under a title in another language; other fields may still expose a wrong DOI
            if st(f, "year") == "mismatch" or st(f, "authors") == "mismatch":
                return rank, "MISMATCH", "标识符指向的记录与稿件不符", probs, f
            return rank, "UNVERIFIED", "标识符有效，但登记的题名为另一种语言，题名未能比对", [], f
        if kind == "far":
            return rank, "MISMATCH", "标识符指向另一篇文献", [f"题名：稿件“{r.title}”，来源“{f['title']['source']}”"] + probs, f
    else:
        if kind in ("na", "far"):
            return rank, None, "", [], f
        same = (tgood and corr >= 2) or (tgood and st(f, "authors") == "match") or (kind == "near" and st(f, "authors") == "match" and corr >= 2)
        if not same:
            return rank, "UNVERIFIED", "只找到题名相近的文献，不能确定是同一篇", [], f
    if kind == "near":
        probs.insert(0, f"题名：稿件“{r.title}”，来源“{f['title']['source']}”")
    if probs:
        return rank, "MISMATCH", "找到原文献，但著录项有出入", probs, f
    if st(f, "authors") != "match":
        return rank, "UNVERIFIED", f"题名已核对，作者未能比对（{f['authors'][1]}）", [], f
    has = [k for k in ("year", "container", "pages") if getattr(r, k)]
    if has and not any(st(f, k) == "match" for k in has):
        return rank, "UNVERIFIED", "题名和作者已核对，来源未载年份、刊名等其余项", [], f
    return rank, "OK", "题名、作者及来源所载各项一致", [], f


def glyph_note(r: Ref, src_title: str) -> str:
    """Same title after folding, but simplified glyphs inside a Japanese title (or the reverse)."""
    a, b = strip_punct(r.title), strip_punct(src_title)
    if fold(a) != fold(b) or a == b or len(a) != len(b):
        return ""
    d = [f"{x}→{y}" for x, y in zip(a, b) if x != y and HAN.match(x)]
    return "字形与来源不同：" + "、".join(dict.fromkeys(d)) if d else ""


def judge(r: Ref, log: list, cands: list) -> dict:
    out = dict(asdict(r), status="UNVERIFIED", reason="", problems=[], notes=[], matched=None, candidates=[], checked=log)
    scored = []
    for c in cands:
        rank, s, why, probs, f = verdict(r, c)
        if s:
            scored.append((rank, s, why, probs, f, c))
    ids = [x for x in scored if x[5]["by"] in ("doi", "pmid")]
    found = sorted((x for x in scored if x[5]["by"] == "search"), key=lambda x: -x[0])
    solid = [x for x in found if x[1] in ("OK", "MISMATCH")]
    pick = None
    if ids:
        # Prefer the id record whose title could actually be compared (JaLC over CrossRef for Japanese)
        ids.sort(key=lambda x: (x[4]["title"]["kind"] == "na", x[1] != "OK", -x[0]))
        pick = ids[0]
        if pick[4]["title"]["kind"] == "na" and pick[1] != "MISMATCH" and solid:
            s0 = solid[0]
            if s0[5]["doi"] and r.doi and s0[5]["doi"] != r.doi:
                pick = (*s0[:1], "MISMATCH", "DOI 与所引文献不对应", [f"DOI：稿件{r.doi}，来源{s0[5]['doi']}"] + s0[3], *s0[4:])
            else:
                pick = s0
        elif pick[1] == "MISMATCH" and pick[4]["title"]["kind"] == "far" and solid:
            out["notes"].append("按题名检索到的文献：" + solid[0][5]["url"])
    elif found:
        # Several sources may hold the work: take an OK over a mismatch only for the same item
        pick = next((x for x in found if x[1] == "OK"), None) or (solid[0] if solid else found[0])
        if pick[1] == "MISMATCH" and r.kind == "book" and any("年份" in p for p in pick[3]):
            out["notes"].append("图书年份不同可能是版次或印次差异，请核对所用版本")
    if pick:
        _, out["status"], out["reason"], out["problems"], f, c = pick
        out["matched"] = {k: c[k] for k in ("source", "by", "url", "titles", "authors", "years", "containers", "volume", "issue", "pages", "doi")}
        out["fields"] = {k: (v["kind"] if k == "title" else v[0]) for k, v in f.items()}
        if out["status"] == "OK":
            left = [zh for k, zh in (("year", "年份"), ("container", "刊名或书名"), ("volume", "卷"), ("issue", "期"), ("pages", "页码"))
                    if getattr(r, k) and f[k][0] == "na" and not (k == "volume" and st(f, "issue") == "match")]
            if left:
                out["notes"].append("来源未载、未核对：" + "、".join(left))
        g = glyph_note(r, f["title"]["source"])
        if g:
            out["notes"].append(g)
        if f["title"]["kind"] == "subtitle":
            out["notes"].append(f"来源题名为“{f['title']['source']}”，与稿件相差副标题部分")
        if c.get("online_first"):
            out["notes"].append("题录为网络首发，尚无正式卷期页码，页码未核对")
        if out["status"] == "OK" and c["source"].startswith("web"):
            out["notes"].append("依据网页核对，非书目数据库接口")
    out["candidates"] = [dict(title=x[4]["title"]["source"], url=x[5]["url"], score=x[4]["title"]["score"]) for x in found[:3]] \
        if out["status"] != "OK" else []

    oc = {(x["source"], x["by"]): x["outcome"] for x in log}
    if r.pmid and oc.get(("pubmed", "pmid")) == "not_found":
        out.update(status="INVALID_ID", reason=f"PMID {r.pmid} 在 PubMed 中不存在")
    if r.doi and oc.get(("doi.org", "doi")) == "not_found" and not any(x[5]["by"] == "doi" for x in ids):
        out.update(status="INVALID_ID", reason=f"DOI {r.doi} 未注册")
    if out["status"] == "INVALID_ID" and solid:
        out["problems"] = [f"按题名检索到的文献：{solid[0][5]['url']}"] + solid[0][3]
    if not pick and out["status"] == "UNVERIFIED":
        absent = any(x["outcome"] == "absent" for x in log)
        log = [x for x in log if x["source"] != "export"]
        asked = [x for x in log if x["outcome"] != "error"]
        if not r.title and not (r.doi or r.pmid):
            out["reason"] = "未能解析这条文献的格式"
        elif r.doi and oc.get(("doi.org", "doi")) == "registered":
            out["reason"] = "DOI 已注册，但 CrossRef 与 JaLC 均无其元数据，内容未核对"
        elif not log and r.lang == "zh":
            out["reason"] = "所给导出题录中没有这一条，请在知网补查" if absent else "中文文献没有可用的开放接口，请从知网导出题录后再核"
        elif not asked:
            out["reason"] = "未查询或查询失败"
        else:
            out["reason"] = "已查来源中未找到：" + "、".join(dict.fromkeys(SRC.get(x["source"], x["source"]) for x in asked)) + "。收录不全，查无不等于不存在"
            if len(asked) < len(log):
                out["reason"] += "（另有来源查询失败：" + "、".join(dict.fromkeys(SRC.get(x["source"], x["source"]) for x in log if x["outcome"] == "error")) + "）"
    if PLACEHOLDER.search(r.raw):
        out["notes"].append("含待刊类占位信息")
        if out["status"] == "OK":
            out.update(status="UNVERIFIED", reason="文献已找到，但稿件仍标为待刊，请补全卷期页码")
    if out["status"] != "OK":
        out["manual"] = manual_links(r)
    return out


def run_direct(r: Ref, timeout: int):
    log, cands = [], []
    for qr in queries(r):
        ids = [c for c in cands if c["by"] == "doi"]
        if qr["source"] == "jalc" and any(compare(r, c)["title"]["kind"] != "na" for c in ids):
            continue
        if qr["source"] == "doi.org" and ids:
            continue
        if qr["by"] == "search" and any(verdict(r, c)[1] == "OK" for c in cands):
            break
        o, cs = lookup(qr, timeout)
        log.append(dict(source=qr["source"], by=qr["by"], url=re.sub(r"&appid=[^&]*", "", qr["url"]), outcome=o))
        cands += cs
    return log, cands


def from_evidence(ev: list, refs: list):
    """Evidence gathered outside this script -> {ref_id: (log, cands)}."""
    ids = {r.ref_id for r in refs}
    out: dict = {}
    for i, e in enumerate(ev):
        rid, oc = e.get("ref_id"), e.get("outcome", "found")
        if rid not in ids:
            raise SystemExit(f"evidence[{i}]: unknown ref_id {rid!r}")
        if oc not in ("found", "not_found", "registered", "error"):
            raise SystemExit(f"evidence[{i}]: bad outcome {oc!r}")
        if not str(e.get("url", "")).startswith("http"):
            raise SystemExit(f"evidence[{i}] ({rid}): url of the page actually read is required")
        by = e.get("by", "search")
        log, cs = out.setdefault(rid, ([], []))
        log.append(dict(source=e.get("source", "web"), by=by, url=e["url"], outcome=oc))
        if oc == "found":
            if not e.get("titles"):
                raise SystemExit(f"evidence[{i}] ({rid}): outcome found needs titles[]")
            au = e.get("authors") or []
            if au and isinstance(au[0], str):
                au = [au]
            yr = e.get("years") or e.get("year") or []
            cs.append(cand(e.get("source", "web"), by, e["url"], titles=e["titles"], authors=au,
                           years=yr if isinstance(yr, list) else [yr],
                           containers=e.get("containers") or [], volume=e.get("volume"), issue=e.get("issue"),
                           pages=e.get("pages"), doi=e.get("doi")))
    return out


def from_records(r: Ref, recs: list):
    """Candidates for r among exported records -> (log, cands)."""
    cs = []
    for x in recs:
        by = "doi" if r.doi and x["doi"] and clean_doi(x["doi"]) == r.doi else "search"
        best = max((sim_title(r.title, t)[0] for t in x["titles"]), default=0)
        if by == "doi" or best >= 0.8:
            c = cand("cnki" if x["cnki"] else "export", by, x["url"] or f"导出题录 {x['file']}",
                     **{k: x[k] for k in ("titles", "authors", "years", "containers", "volume", "issue", "pages", "doi")})
            c["online_first"] = x["online_first"]
            cs.append(c)
    # "absent" only says the export lacks it, not that the database does
    return [dict(source="export", by="search", url="", outcome="found" if cs else "absent")], cs


def duplicates(refs):
    seen, out = {}, []
    for r in refs:
        if r.origin == "footnote":  # repeated notes are normal
            continue
        for k in filter(None, (r.doi and "doi:" + r.doi, r.pmid and "pmid:" + r.pmid,
                               r.title and r.authors and f"题名+作者:{fold(r.title)}/{fold(r.authors[0])}/{r.year}")):
            if k in seen and seen[k] != r.ref_id:
                pair = [seen[k], r.ref_id]
                if pair not in [d["ref_ids"] for d in out]:
                    out.append(dict(ref_ids=pair, key=k))
            seen.setdefault(k, r.ref_id)
    return out


# -------------------------------------------------------------------- output

SRC = {"cnki": "知网题录", "export": "导出题录", "crossref": "CrossRef", "jalc": "JaLC", "jstage": "J-STAGE", "cinii": "CiNii", "ndl": "NDL", "pubmed": "PubMed"}
LABEL = {"MISMATCH": "有出入", "INVALID_ID": "标识符无效", "UNVERIFIED": "未核实", "OK": "已核实"}


def link(m, label=None):
    n = SRC.get(m["source"], m["source"])
    if not m["url"].startswith("http"):
        return m["url"]
    return f"[{n}]({m['url']})" if label else f"{n} {m['url']}"


def report(a: dict) -> str:
    n = a["counts"]
    L = ["# 参考文献核验报告", "", f"来源文件：{Path(a['source']).name}", "",
         "共 %d 条：" % a["total_references"] + "，".join(f"{LABEL[k]} {n.get(k, 0)}" for k in LABEL) + "。", ""]
    if a["duplicate_findings"]:
        L += ["## 重复条目", ""] + [f"- {' 与 '.join(d['ref_ids'])}（{d['key']}）" for d in a["duplicate_findings"]] + [""]
    for k in ("INVALID_ID", "MISMATCH", "UNVERIFIED"):
        rows = [r for r in a["records"] if r["status"] == k]
        if not rows:
            continue
        L += [f"## {LABEL[k]}", ""]
        for r in rows:
            L += [f"**{r['ref_id']}** {r['raw']}", "", f"- {r['reason']}"]
            L += [f"- {p}" for p in r["problems"] + r["notes"]]
            if r["matched"]:
                L.append(f"- 依据：{link(r['matched'])}")
            for m, u in (r.get("manual") or {}).items():
                L.append(f"- {m}：" + (f"<{u}>" if u.startswith("http") else f"`{u}`"))
            L.append("")
    if a["cnki_batches"]:
        L += ["## 知网批量检索式", "", "未核实的中文文献，可在知网“高级检索”的“专业检索”里粘贴下列检索式，勾选对应文献，导出 RefWorks 格式后再核。", ""]
        for b in a["cnki_batches"]:
            L += ["```", b, "```", ""]
    ok = [r for r in a["records"] if r["status"] == "OK"]
    if ok:
        L += ["## 已核实", "", "| 编号 | 题名 | 依据 | 备注 |", "|---|---|---|---|"]
        L += [f"| {r['ref_id']} | {r['title'].replace('|', '/')} | {link(r['matched'], True)} | {'；'.join(r['notes']).replace('|', '/')} |" for r in ok] + [""]
    if a["skipped"]:
        L += ["## 未纳入核验", ""] + [f"- {s['ref_id']}（{s['reason']}）{s['raw'][:60]}" for s in a["skipped"]] + [""]
    if any(x["source"] == "jstage" for r in a["records"] for x in r["checked"]):
        L += ["Powered by [J-STAGE](https://www.jstage.jst.go.jp/)", ""]
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit references against bibliographic sources.")
    ap.add_argument("input", help=".docx .md .txt .bib or .tsv")
    ap.add_argument("--project-root", default=".")
    ap.add_argument("--plan", action="store_true", help="write the look-up list to qc/reference_queries.json and stop")
    ap.add_argument("--evidence", help="JSON list of look-up results gathered outside this script")
    ap.add_argument("--records", nargs="+", metavar="FILE", help="records exported from CNKI, Wanfang, CiNii ...")
    ap.add_argument("--offline", action="store_true", help="parse only")
    ap.add_argument("--strict", action="store_true", help="exit 1 on any UNVERIFIED")
    ap.add_argument("--timeout", type=int, default=15)
    a = ap.parse_args()
    if a.strict and a.offline:
        print("--strict is incompatible with --offline", file=sys.stderr)
        return 2
    src = Path(a.input).resolve()
    if not src.is_file() or src.suffix.lower() not in (".docx", ".md", ".qmd", ".txt", ".bib", ".tsv"):
        print(f"Not found or unsupported: {src}", file=sys.stderr)
        return 2
    refs, skipped = load(src)
    if not refs:
        print("No references detected.", file=sys.stderr)
        return 3
    qc = Path(a.project_root).resolve() / "qc"
    qc.mkdir(parents=True, exist_ok=True)
    dump = lambda p, d: p.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")

    if a.plan:
        plan = [dict(ref_id=r.ref_id, raw=r.raw, lang=r.lang, kind=r.kind,
                     parsed={k: getattr(r, k) for k in ("title", "authors", "year", "container", "volume", "issue", "pages", "doi", "pmid")},
                     queries=queries(r), manual=manual_links(r)) for r in refs]
        dump(qc / "reference_queries.json", dict(source=str(src), refs=plan, skipped=skipped, cnki_batches=cnki_batches(refs)))
        print(json.dumps(dict(total=len(refs), skipped=len(skipped), lang=Counter(r.lang for r in refs),
                              unparsed=[r.ref_id for r in refs if not r.title], wrote=str(qc / "reference_queries.json")), ensure_ascii=False, indent=2))
        return 0

    ev = {}
    if a.evidence:
        ev = from_evidence(json.loads(Path(a.evidence).read_text(encoding="utf-8")), refs)
    exported = [x for f in a.records or [] for x in load_records(Path(f))]
    recs = []
    for r in refs:
        log, cands = from_records(r, exported) if a.records else ([], [])
        if any(verdict(r, c)[1] == "OK" for c in cands) and not r.doi and not r.pmid:
            pass
        else:
            l2, c2 = ev.get(r.ref_id, ([], [])) if a.evidence or a.offline else run_direct(r, a.timeout)
            log, cands = log + l2, cands + c2
        recs.append(judge(r, log, cands))
    dup = duplicates(refs)
    n = Counter(x["status"] for x in recs)
    bad = n["MISMATCH"] + n["INVALID_ID"] + len(dup)
    tried = [x for r in recs for x in r["checked"] if x["source"] != "export"]
    blocked = not a.evidence and not a.offline and bool(tried) and all(x["outcome"] == "error" for x in tried)
    audit = dict(schema_version=5, source=str(src), total_references=len(recs), counts=dict(n), duplicate_findings=dup,
                 submission_safe=bad == 0 and n["UNVERIFIED"] == 0, network_blocked=blocked, records=recs, skipped=skipped,
                 cnki_batches=cnki_batches([r for r, x in zip(refs, recs) if x["status"] == "UNVERIFIED"]))
    dump(qc / "reference_audit.json", audit)
    (qc / "reference_audit.md").write_text(report(audit), encoding="utf-8")
    print(json.dumps(dict(total=len(recs), counts=n, duplicates=len(dup), skipped=len(skipped), network_blocked=blocked, records_read=len(exported)), ensure_ascii=False, indent=2))
    if blocked:
        print("No source could be reached from this shell. Use --plan, look the items up another way, then --evidence.", file=sys.stderr)
    return 1 if bad or (a.strict and n["UNVERIFIED"]) else 0


if __name__ == "__main__":
    sys.exit(main())
