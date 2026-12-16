"""Read bibliographic records exported from CNKI, Wanfang, CiNii and the like.

Formats: RefWorks, EndNote, NoteExpress, RIS, CNKI custom export (.txt and the
HTML table saved as .xls), BibTeX, and GB/T 7714 text. Standard library only.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from refparse import _bib, nfkc, parse_one, script_of


def read_text(path: Path) -> str:
    b = path.read_bytes()
    if b[:4] == b"PK\x03\x04" or b[:4] == b"\xd0\xcf\x11\xe0":
        raise SystemExit(f"{path.name}: 这是真正的 Excel 文件，请改用知网的 RefWorks、EndNote 或 BibTeX 格式导出")
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16")
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            pass
    return b.decode("utf-8", "replace")


def _people(vals):
    out = []
    for v in vals:
        v = nfkc(v)
        parts = re.split(r"\s*[;；]\s*", v)
        if len(parts) == 1 and script_of(v) == "cjk" and not re.match(r"^[^,]{1,3},\s*[^,]{1,3}$", v):
            parts = v.split(",")
        for p in parts:
            p = p.strip(" ,;")
            if p:  # RIS / CiNii: "山田, 太郎"
                out.append(re.sub(r"[,\s]+", "", p) if script_of(p) == "cjk" else p)
    return out


def _rec(g: dict) -> dict:
    """g maps normalized keys to lists of strings."""
    one = lambda k: next((v.strip() for v in g.get(k, []) if v and v.strip()), "")
    year = re.search(r"(?:18|19|20)\d\d", one("year") or one("date"))
    # CNKI conference records give a page count first, then the range
    pages = next((v.strip() for v in g.get("pages", []) if "-" in v), one("pages"))
    if one("endpage") and "-" not in pages:
        pages = f"{pages}-{one('endpage')}"
    r = dict(titles=[t for t in g.get("title", []) if t.strip()], authors=[_people(g.get("author", []))], years=[year[0]] if year else [],
             containers=[c for c in g.get("container", []) if c.strip()], volume=one("volume"), issue=one("issue"),
             pages=pages, doi=one("doi"), url=one("url"), cnki="cnki" in " ".join(g.get("db", []) + g.get("url", [])).lower())
    # Online-first items carry provisional page numbers and no issue
    r["online_first"] = bool(r["containers"]) and not r["issue"] and not r["volume"] and bool(re.match(r"1-\d+$", pages))
    if r["online_first"]:
        r["pages"] = ""
    return r


REFWORKS = {"T1": "title", "A1": "author", "JF": "container", "JO": "container", "T2": "container", "YR": "year", "FD": "date",
            "VO": "volume", "IS": "issue", "OP": "pages", "SP": "pages", "DO": "doi", "LK": "url", "UL": "url", "URL": "url", "DS": "db"}
ENDNOTE = {"%T": "title", "%A": "author", "%J": "container", "%B": "container", "%D": "year", "%8": "date", "%V": "volume", "%N": "issue",
           "%P": "pages", "%R": "doi", "%U": "url", "%W": "db"}
RIS = {"TI": "title", "T1": "title", "TT": "title", "AU": "author", "A1": "author", "JO": "container", "JF": "container", "T2": "container",
       "PY": "year", "Y1": "year", "DA": "date", "VL": "volume", "IS": "issue", "SP": "pages", "EP": "endpage", "DO": "doi", "UR": "url", "DB": "db", "DP": "db"}
NOTEEXP = {"title": "title", "author": "author", "journal": "container", "secondary title": "container", "tertiary title": "container",
           "year": "year", "date": "date", "volume": "volume", "issue": "issue", "pages": "pages", "doi": "doi", "url": "url",
           "link": "url", "database provider": "db"}
CUSTOM = {"title": "title", "author": "author", "source": "container", "year": "year", "pubtime": "date", "volume": "volume",
          "period": "issue", "pagecount": "pages", "page": "pages", "doi": "doi", "url": "url", "link": "url"}


def _tagged(text, line_re, keymap, start, norm=lambda k: k):
    """Generic 'TAG value' reader. Unknown tags end the previous field; untagged lines are ignored."""
    recs, g = [], None
    for ln in text.splitlines():
        m = re.match(line_re, ln)
        if not m:
            continue
        k, v = norm(m[1]), m[2].strip()
        if start(k, g):
            g = {}
            recs.append(g)
        if g is not None and k in keymap:
            g.setdefault(keymap[k], []).append(v)
    return [_rec(g) for g in recs if g.get("title")]


class _Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.cell = [], None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th") and self.rows:
            self.cell = []

    def handle_data(self, d):
        if self.cell is not None:
            self.cell.append(d)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.rows[-1].append("".join(self.cell).strip())
            self.cell = None


def _ckey(h):
    return re.split(r"[-\s]", h.strip())[0].lower()


def _table(text):
    t = _Table()
    t.feed(text)
    out, head = [], None
    for row in t.rows:
        if any(_ckey(c) == "title" for c in row):
            head = [CUSTOM.get(_ckey(c)) for c in row]
        elif head:
            g: dict = {}
            for k, v in zip(head, row):
                if k and v:
                    g.setdefault(k, []).append(v)
            if g.get("title"):
                out.append(_rec(g))
    return out


def _from_ref(r):
    return dict(titles=[r.title], authors=[r.authors], years=[r.year] if r.year else [], containers=[r.container] if r.container else [],
                volume=r.volume, issue=r.issue, pages=r.pages, doi=r.doi, url="", cnki="cnki" in r.raw.lower(), online_first=False)


def load_records(path: Path) -> list:
    s = read_text(path)
    if re.search(r"<t[dr]\b", s, re.I):
        recs = _table(s)
    elif re.search(r"(?m)^RT\s+\S", s):
        recs = _tagged(s, r"^([A-Z][A-Z0-9]{1,2}|vo)(?:\s+|(?=[^\x00-\x7f]))(.*)$", REFWORKS, lambda k, g: k == "RT", str.upper)
    elif re.search(r"(?m)^%0 ", s):
        recs = _tagged(s, r"^(%\S)\s+(.*)$", ENDNOTE, lambda k, g: k == "%0")
    elif re.search(r"(?m)^TY  - ", s):
        recs = _tagged(s, r"^([A-Z][A-Z0-9])  -\s?(.*)$", RIS, lambda k, g: k == "TY")
    elif re.search(r"(?m)^\{Reference Type\}:", s):
        recs = _tagged(s, r"^\{([^}]+)\}:\s*(.*)$", NOTEEXP, lambda k, g: k == "reference type", str.lower)
    elif re.search(r"(?m)^\s*Title-题名\s*[:：]", s):
        recs = _tagged(s, r"^\s*([A-Za-z]+)-[^:：]{1,12}[:：]\s*(.*)$", CUSTOM,
                       lambda k, g: g is None or k in ("srcdatabase", "datatype") or (k == "title" and "title" in g), str.lower)
    elif re.search(r"(?m)^\s*@\w+\s*\{", s):
        recs = [_from_ref(r) for r in _bib(s) if r.title]
    else:
        recs = []
        for i, ln in enumerate(x for x in s.splitlines() if x.strip()):
            r = parse_one(ln, str(i))
            if r and r.title and r.authors and (r.year or r.container):
                recs.append(_from_ref(r))
    if not recs:
        raise SystemExit(f"{path.name}: 没有读出题录。支持 RefWorks、EndNote、NoteExpress、RIS、自定义、BibTeX、GB/T 7714")
    for r in recs:
        r["file"] = path.name
    return recs
