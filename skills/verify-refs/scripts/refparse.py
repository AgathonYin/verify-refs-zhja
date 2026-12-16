"""Parse Chinese, Japanese and English references into structured records.

Standard library only. Nothing here touches the network.
"""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

# ---------------------------------------------------------------- characters

_D = json.loads((Path(__file__).parent / "data" / "han_fold.json").read_text(encoding="utf-8"))
_FOLD = {ord(c): g[0] for g in _D["groups"] for c in g}
SIMP_ONLY = set(_D["simp_only"])
JP_ONLY = set(_D["jp_only"])

KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff々]")
HANGUL = re.compile(r"[\uac00-\ud7af]")
LATIN = re.compile(r"[A-Za-z\u00c0-\u024f]")


def nfkc(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = re.sub(r"[‐‑‒–—―─−]", "-", s)
    return re.sub(r"\s+", " ", s).strip()


def fold(s: str) -> str:
    """Collapse width, case, punctuation, accents and simplified/traditional/
    Japanese glyph differences, for comparison only."""
    s = unicodedata.normalize("NFKC", s or "").translate(_FOLD).lower()
    out = []
    for c in s:
        if KANA.match(c) or HAN.match(c) or c == "ー":
            out.append(c)
            continue
        for d in unicodedata.normalize("NFKD", c):
            if d.isalnum():
                out.append({"ı": "i", "ł": "l", "đ": "d", "ø": "o", "ß": "ss", "æ": "ae", "œ": "oe"}.get(d, d))
    return "".join(out)


def _sjis(c):
    try:
        return bool(c.encode("shift_jis"))
    except UnicodeEncodeError:
        return False


_TO_JA = {ord(c): next((x for x in sorted(g, key=lambda x: x not in JP_ONLY) if x not in SIMP_ONLY and _sjis(x)), c)
          for g in _D["groups"] for c in g if c in SIMP_ONLY and not _sjis(c)}


def to_ja(s: str) -> str:
    """Japanese glyphs for simplified ones typed inside a Japanese title (for searching)."""
    return (s or "").translate(_TO_JA)


def strip_punct(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", s or "") if c.isalnum() or c == "ー").lower()


def script_of(s: str) -> str:
    """'cjk', 'latin' or ''."""
    if KANA.search(s or "") or HAN.search(s or "") or HANGUL.search(s or ""):
        return "cjk"
    return "latin" if LATIN.search(s or "") else ""


def detect_lang(title: str, container: str = "", raw: str = "") -> str:
    """'ja', 'zh', 'han' (kanji/hanzi only, undecidable), 'ko' or 'en'."""
    t = (title or "") + (container or "")
    if HANGUL.search(t):
        return "ko"
    if KANA.search(t):
        return "ja"
    if not HAN.search(t):
        return "en" if LATIN.search(t) else ("zh" if HAN.search(raw) else "en")
    jp = sum(c in JP_ONLY for c in t)
    cn = sum(c in SIMP_ONLY for c in t)
    if jp > cn:
        return "ja"
    if cn:
        return "zh"
    if re.search(r"[「『]", raw) and re.search(r"[頁巻号]", raw):
        return "ja"
    return "han"


# -------------------------------------------------------------------- record


@dataclass
class Ref:
    ref_id: str
    raw: str
    origin: str = "list"  # list | footnote | bib | tsv
    lang: str = ""
    kind: str = ""  # article | book | chapter | thesis | web | news | other
    title: str = ""
    authors: list = field(default_factory=list)
    et_al: bool = False
    year: str = ""
    container: str = ""
    volume: str = ""
    issue: str = ""
    pages: str = ""
    publisher: str = ""
    translated: bool = False
    doi: str = ""
    pmid: str = ""
    audit_truncated: bool = False


DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9<>\[\]]+", re.I)
PMID_RE = re.compile(r"\bPMID\s*:?\s*(\d{1,9})\b", re.I)


def clean_doi(d: str) -> str:
    d = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", (d or "").strip(), flags=re.I)
    d = d.rstrip(".,;:/ ")
    while d.endswith(")") and d.count(")") > d.count("("):
        d = d[:-1].rstrip(".,;")
    while d.endswith("]") and d.count("]") > d.count("["):
        d = d[:-1].rstrip(".,;")
    return d.lower()


# ------------------------------------------------------------------- numbers

_KN = {c: i for i, c in enumerate("〇一二三四五六七八九")}
_KN["零"] = 0


def _kanji_num(s: str) -> str:
    if not re.search(r"[十百]", s):
        return "".join(str(_KN[c]) for c in s)
    total = cur = 0
    for c in s:
        if c == "百":
            total += (cur or 1) * 100
            cur = 0
        elif c == "十":
            total += (cur or 1) * 10
            cur = 0
        else:
            cur = _KN[c]
    return str(total + cur)


def arabic(s: str) -> str:
    """二〇一九年 -> 2019年, 二一巻二号 -> 21巻2号, 令和2年 -> 2020年."""
    s = re.sub(r"([〇零一二三四五六七八九十百]+)(?=[年巻卷号期頁页輯辑])", lambda m: _kanji_num(m[1]), s)

    def era(m):
        n = 1 if m[2] == "元" else int(m[2])
        return f"{ {'昭和': 1925, '平成': 1988, '令和': 2018, '大正': 1911, '明治': 1867}[m[1]] + n}年"

    return re.sub(r"(明治|大正|昭和|平成|令和)\s*(\d{1,2}|元)\s*年", era, s)


# ------------------------------------------------------------------- authors

_ROLE = (r"(共?编著|共?編著|主编|主編|总主编|副主编|编译|編訳|共著|共編|校注|译注|訳注|监译|監訳|监修|監修|"
         r"执笔|執筆|著|编|編|译|譯|訳|撰|校)")
_ETAL = re.compile(r"[,、\s]*(等人?|ほか|他\d*名?|外\d+名|et\.? al\.?|and others|others)\s*[,.]?\s*" + _ROLE + r"?\s*$", re.I)
_NATION = re.compile(r"^\s*[\[(〔【]\s*[^\])〕】]{1,4}\s*[\])〕】]\s*")


def split_authors(s: str) -> tuple[list, bool]:
    s = nfkc(s).strip(" ,.:;、。")
    s = re.sub(r"^(参见|参閱|参阅|详见|另见|又见|见|例如|如|See( also)?|参照)\s*[:,]?\s*", "", s)
    et = bool(_ETAL.search(s))
    s = _ETAL.sub("", s)
    if not s:
        return [], et
    if script_of(s) == "cjk":
        names = []
        for p in re.split(r"\s*[,、;/&]\s*|\s+(?:and|和|与)\s+", s):
            p = _NATION.sub("", p)
            p = re.sub(r"\s*\(?" + _ROLE + r"\)?\s*$", "", p).strip()
            p = re.sub(r"\(.*?\)", "", p).strip()
            # ・ separates Japanese authors, but is internal to katakana names
            sub = re.split(r"\s*[・·]\s*", p)
            if len(sub) > 1 and all(re.search(HAN, x) and len(x) >= 2 for x in sub):
                names += sub
            elif p:
                names.append(p)
        return [re.sub(r"(?<=[^\x00-\x7f])\s+(?=[^\x00-\x7f])", "", n) for n in names if n], et
    return _latin_families(s), et


def _latin_families(s: str) -> list:
    s = re.sub(r"\(?\b[Ee]ds?\.?\)?\s*$", "", s).strip(" ,.")
    s = re.sub(r"\s*(,?\s*&|,?\s+and)\s+", " ; ", s)
    ini = r"(?:[A-Z]\.?[\s-]*){1,4}"
    out = []
    for chunk in s.split(";"):
        chunk = chunk.strip(" ,")
        if not chunk:
            continue
        # "Smith, J. A., Doe, J."
        ms = re.findall(r"([^,]+?),\s*(" + ini + r")(?:,|$)", chunk)
        if ms and sum(len(a) + len(b) for a, b in ms) > 0.6 * len(chunk):
            out += [a.strip() for a, _ in ms]
            continue
        parts = [p.strip() for p in chunk.split(",") if p.strip()]
        vanc = [re.match(r"^(.+?)\s+[A-Z]{1,4}$", re.sub(r"[.\s](?=[A-Z]\b)", " ", p).strip()) for p in parts]
        if parts and all(re.match(r"^.+?\s+" + ini + r"$", p) for p in parts):  # "LeCun Y, Bengio Y"
            out += [re.sub(r"\s+" + ini + r"$", "", p) for p in parts]
        elif len(parts) == 2 and " " not in parts[0] and len(parts[1].split()) <= 3 and not out:
            out.append(parts[0])  # "Smith, John"
        else:
            for p in parts:  # "John Smith"
                t = p.split()
                k = len(t) - 1
                while k > 0 and t[k - 1].lower() in PARTICLES:
                    k -= 1
                out.append(" ".join(t[k:]))
    return [o for o in out if LATIN.search(o)]


PARTICLES = {"von", "van", "de", "del", "della", "dos", "da", "le", "la", "du", "den", "der", "ten"}

# -------------------------------------------------------- locator (vol/iss/pp)


def locator(ref: Ref, s: str) -> None:
    """Fill year, volume, issue, pages from the tail of a reference."""
    s = arabic(nfkc(s))
    s = re.sub(DOI_RE, " ", s)
    s = re.sub(r"https?://\S+", " ", s)

    def put(attr, val):
        if val and not getattr(ref, attr):
            setattr(ref, attr, val.lstrip("0") or val)

    m = re.search(r"第?\s*(\d+)\s*[巻卷]\s*,?\s*(?:第?\s*(\d+)(?:\s*[-・/]\s*\d+)?\s*[号期])?", s)
    if m:
        put("volume", m[1]); put("issue", m[2])
    m = re.search(r"(?:第|通巻第?|no\.?\s*)?\s*(\d+)(?:\s*[-・/]\s*\d+)?\s*[号期輯辑]", s, re.I)
    if m:
        put("issue", m[1])
    m = re.search(r"vol\.?\s*(\d+)", s, re.I)
    if m:
        put("volume", m[1])
    m = re.search(r"(?:(?<!\d)(\d+)\s*,\s*)?\bno\.?\s*(\d+)", s, re.I)
    if m:
        put("volume", m[1]); put("issue", m[2])
    m = re.search(r"\b((?:18|19|20)\d\d)\s*年?\s*\(\s*(?:第?\s*)(\d{1,3})(?:\s*[-/]\s*\d+)?\s*(?:期|号)?\s*\)", s)
    if m:  # 2020(3)
        put("year", m[1]); put("issue", m[2])
    else:
        m = re.search(r"(?<!\d)(\d{1,4})\s*\(\s*(\d{1,4})(?:\s*[-/]\s*\d+)?\s*\)", s)
        if m and not re.match(r"(18|19|20)\d\d$", m[2]):
            put("volume", m[1]); put("issue", m[2])
        elif not ref.issue:
            m = re.search(r"\(\s*(\d{1,3})(?:\s*[-/]\s*\d+)?\s*\)\s*[:,]", s)
            if m:
                put("issue", m[1])
    if not ref.year:
        ys = re.findall(r"(?<![\d-])((?:18|19|20)\d\d)(?!\d)(?!\s*[-]\s*\d)", s)
        if ys:
            put("year", ys[0])
    m = (re.search(r"(?:pp?\.?|第|:|,|\))\s*([A-Za-z]?\d+)\s*[-~〜～]\s*([A-Za-z]?\d+)\s*(?:页|頁)?", s)
         or re.search(r"([A-Za-z]?\d+)\s*[-~〜～]\s*([A-Za-z]?\d+)\s*(?:页|頁)", s))
    if m and not re.match(r"(19|20)\d\d$", m[1]):
        put("pages", f"{m[1]}-{m[2]}")
    else:
        m = re.search(r"(?:第\s*)?(\d+)\s*(?:页|頁)", s) or re.search(r"\bpp?\.?\s*(\d+)", s) \
            or re.search(r":\s*(\d+)\s*\.?\s*$", s)
        if m:
            put("pages", m[1])
    if not ref.volume and ref.container:
        m = re.search(r"^[\s,]*((?:18|19|20)\d\d)\s*[,;]\s*(\d{1,3})\b", s)
        if m:
            put("volume", m[2])


# ------------------------------------------------------------ format parsers

_GB = re.compile(r"\s*\[\s*(J|M|C|D|N|R|P|S|A|G|Z|K|EB|DB|CP|OL|M/C)\s*(?:/\s*(?:OL|CD|MT|DK))?\s*\]\s*", re.I)
_GBKIND = {"J": "article", "M": "book", "C": "chapter", "A": "chapter", "G": "chapter", "D": "thesis",
           "N": "news", "EB": "web", "DB": "web", "OL": "web"}
PREFIX = re.compile(r"^\s*(?:\[\s*\d+\s*\]|［\s*\d+\s*］|【\d+】|[（(]\s*\d+\s*[)）]|\d{1,3}\s*[.)．、](?!\d)|[①-⑳㉑-㉟㊱-㊿]|[-*•]\s+|\[\^[^\]]+\]:)\s*")


def _quoted(s: str, o: str, c: str, start: int = 0):
    """First balanced o…c span at or after start -> (begin, end, text)."""
    i = s.find(o, start)
    if i < 0:
        return None
    d = 0
    for j in range(i, len(s)):
        if s[j] == o:
            d += 1
        elif s[j] == c:
            d -= 1
            if d == 0:
                return i, j + 1, s[i + 1:j].strip()
    return None


def _au_year(s: str):
    m = re.search(r"[\s,.]*[\[(]?\s*((?:18|19|20)\d\d)\s*年?[a-z]?\s*[\])]?[\s:,.]*$", s)
    return (s[:m.start()], m[1]) if m else (s, "")


def parse_one(raw: str, ref_id: str, origin: str = "list") -> Ref | None:
    r = Ref(ref_id=ref_id, raw=re.sub(r"\s+", " ", raw).strip(), origin=origin)
    s = PREFIX.sub("", r.raw)
    s = nfkc(re.sub(r"[*_`]{1,2}(?=\S)|(?<=\S)[*_`]{1,2}", "", s) if origin != "bib" else s)
    m = DOI_RE.search(s)
    if m:
        r.doi = clean_doi(m[0])
    m = PMID_RE.search(s)
    if m:
        r.pmid = m[1]
    body = re.sub(r"(https?://(dx\.)?doi\.org/|doi\s*:?\s*)?" + DOI_RE.pattern, " ", s, flags=re.I).strip()

    ok = _gb(r, body) or _zh_note(r, body) or _ja(r, body) or _latin(r, body) or _plain_cjk(r, body)
    r.title = r.title.strip(" .,。:;")
    r.container = r.container.strip(" .,。:;《》『』")
    r.translated = bool(re.search(r"[译譯訳]", re.sub(re.escape(r.title), "", body))) and script_of(r.title) == "cjk"
    r.lang = detect_lang(r.title, r.container, raw)
    if not ok and not (r.doi or r.pmid):
        return r if origin == "list" else None
    return r


def _gb(r: Ref, s: str) -> bool:
    m = _GB.search(s)
    if not m or m.start() == 0:
        return False
    pre, post = s[:m.start()], s[m.end():]
    r.kind = _GBKIND.get(m[1].upper(), "other")
    _split_pre(r, pre)
    post = re.sub(r"^[\s.,]+", "", post)
    if r.kind == "article":
        j = re.match(r"^(.*?)(?=\s*[,.]?\s*(?:(?:18|19|20)\d\d\b|\(\s*\d|第?\s*\d+\s*[巻卷期号(]|vol\b|\d+\s*[,:(]))", post, re.I)
        r.container = j[1] if j and j[1] else re.split(r"[,.]", post)[0]
        locator(r, post[len(r.container):])
    else:
        p = re.search(r"(?:^|[.。]\s*)[^.:。]{1,20}:\s*([^,，:]+?)\s*,\s*((?:18|19|20)\d\d)", post)
        if post.startswith("//") or (r.kind == "chapter" and _GB.search(post)):
            r.kind = "chapter"
            # "//编者. 论文集[C]. 地: 社, 年": the container is the last segment before the imprint
            head = re.sub(r"\[[A-Z/]+\]", "", post[:p.start()] if p else post).strip("/ .。")
            r.container = re.split(r"[.。:]\s*", head)[-1] if p else re.split(r"[.。]", head)[0]
        if p:
            r.publisher, r.year = p[1].strip(), r.year or p[2]
            locator(r, post[p.end():])
        else:
            locator(r, post)
        if r.kind in ("book", "thesis"):
            r.volume = r.issue = ""
    return bool(r.title)


def _split_pre(r: Ref, pre: str) -> None:
    """'张三, 李四. 题名' / '张三. 2020. 题名' / '张三(2020)题名' / 'Smith J. Title'."""
    pre = pre.strip()
    m = re.match(r"^(.{1,80}?)[\s.,:]*[(\[]?\s*((?:18|19|20)\d\d)[a-z]?\s*[)\]]?\s*[.,:。]+\s*(.+)$", pre) or \
        re.match(r"^(.{1,80}?)\s*[(]\s*((?:18|19|20)\d\d)[a-z]?\s*[)]\s*(.+)$", pre)
    if m and not re.search(r"[.。:]\s*\S{4,}", m[1]):
        r.authors, r.et_al = split_authors(m[1])
        r.year, r.title = m[2], m[3]
        return
    if script_of(pre[:12]) == "cjk":
        m = re.match(r"^(.{1,60}?)[.。:]\s*(.+)$", pre)
        if m:
            r.authors, r.et_al = split_authors(m[1])
            r.title = m[2]
        else:
            r.title = pre
        return
    for m in re.finditer(r"[.:]\s+", pre):
        rest = pre[m.end():]
        w = rest.split()
        if len(w) >= 2 and len(w[0].strip(".,")) > 1 or (w and len(w) == 1 and len(w[0]) > 5):
            if re.match(r"(&|and|et)\b", rest) or re.match(r"^[A-Z][\w'-]+,?\s+([A-Z]\.?){1,3}(,|\s*$)", rest):
                continue
            r.authors, r.et_al = split_authors(pre[:m.start()])
            r.title = rest
            return
    r.title = pre


def _zh_note(r: Ref, s: str) -> bool:
    """作者:《题名》,载《刊名》2020年第3期,第1-10页。 / 作者:《书名》,译者译,出版社2010年版"""
    q = _quoted(s, "《", "》")
    if not q or q[0] > 80:
        return False
    if re.search(r"[「『]", s[:q[0]]):
        return False
    au, y = _au_year(s[:q[0]].rstrip(" :,"))
    r.authors, r.et_al = split_authors(au)
    r.year, r.title = y, q[2]
    rest = s[q[1]:]
    q2 = _quoted(rest, "《", "》")
    if q2 and q2[0] <= 40:
        r.container = q2[2]
        tail = rest[q2[1]:]
        if re.search(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日", tail):
            r.kind = "news"
        elif re.search(r"出版社|书局|书店|印书馆", tail):
            r.kind = "chapter"
        else:
            r.kind = "article"
        locator(r, tail)
    else:
        p = re.search(r"([^,，.:。\s]*(?:出版社|书局|书店|印书馆|出版公司|书房|书院))", rest)
        if p:
            r.kind, r.publisher = "book", p[1]
            m = re.search(r"((?:18|19|20)\d\d)\s*年", rest[p.start():])
            r.year = r.year or (m[1] if m else "")
            locator(r, re.sub(r"(?:18|19|20)\d\d\s*年", " ", rest[p.end():]))
            r.volume = r.issue = ""
        elif re.search(r"学位论文", rest):
            r.kind = "thesis"
            locator(r, rest)
        else:
            r.kind = "other"
            locator(r, rest)
            return bool(r.authors and r.year)
    return True


def _ja(r: Ref, s: str) -> bool:
    """著者「題名」『誌名』21巻2号(2019年)5-20頁 / 著者(2019)『書名』出版社"""
    s = arabic(s)
    a, b = _quoted(s, "「", "」"), _quoted(s, "『", "』")
    if a and a[0] <= 80 and (not b or a[0] < b[0]):
        au, r.year = _au_year(s[:a[0]])
        r.authors, r.et_al = split_authors(au)
        r.title = a[2]
        rest = s[a[1]:]
        c = _quoted(rest, "『", "』")
        if c:
            r.container, tail = c[2], rest[c[1]:]
            edited = re.search(r"[編编]|所収|監修", rest[:c[0]] + tail[:6])
            pub = re.search(r"\(\s*([^()\d,、]{2,20})\s*[,、]?\s*(?:18|19|20)\d\d", tail)
            vol = re.search(r"\d+\s*[巻卷号(]|vol|no\.", re.sub(r"\((?:18|19|20)\d\d\)", "", tail), re.I)
            r.kind = "chapter" if edited or (pub and not vol) else "article"
            if r.kind == "chapter" and pub:
                r.publisher = pub[1].strip()
            locator(r, tail)
            if r.kind == "chapter":
                r.volume = r.issue = ""
        else:
            j = re.match(r"^[\s,、.]*([^\d(,、]+?)\s*(?=第?\s*\d|\(|,|vol)", rest, re.I)
            r.container, r.kind = (j[1].rstrip("第 ") if j else ""), "article"
            locator(r, rest[j.end(1):] if j else rest)
        return True
    if b and b[0] <= 80:
        au, r.year = _au_year(s[:b[0]])
        r.authors, r.et_al = split_authors(au)
        r.title, r.kind = b[2], "book"
        rest = s[b[1]:]
        p = re.search(r"[(\s,、]*([^()\d,、\s:]{2,20})", re.sub(r"^\s*\([^)]*[版巻]\)", "", rest))
        r.publisher = p[1] if p else ""
        m = re.search(r"((?:18|19|20)\d\d)", rest)
        r.year = r.year or (m[1] if m else "")
        m = re.search(r"(\d+)\s*(?:[-~〜]\s*(\d+)\s*)?頁", rest)
        r.pages = (m[1] + (f"-{m[2]}" if m[2] else "")) if m else ""
        return True
    return False


def _latin(r: Ref, s: str) -> bool:
    if script_of(s[:20]) != "latin" or HAN.search(s[:60]):
        return False
    # Author, "Title," Journal ...
    m = re.match(r"^(.{2,120}?)[,.]?\s*(?:\(((?:19|20)\d\d)[a-z]?\)[.,]?\s*)?[\"“](.+?)[,.]?[\"”][,.]?\s*(.*)$", s)
    if m:
        r.authors, r.et_al = split_authors(m[1])
        r.year, r.title, rest = m[2] or "", m[3], m[4]
        j = re.match(r"^(?:in\s+)?([^\d(]+?)[,\s]*(?=\d|\(|vol|no\.|$)", rest, re.I)
        r.container, r.kind = (j[1].strip(" ,") if j else ""), "article"
        locator(r, rest[len(j[0]):] if j else rest)
        return True
    # APA
    m = re.match(r"^(.{2,300}?)\s*\(((?:18|19|20)\d\d)[a-z]?(?:,[^)]*)?\)[.,:]?\s*(.+)$", s)
    if m and not re.match(r"^\d", m[3]):
        r.authors, r.et_al = split_authors(m[1])
        r.year = m[2]
        t = re.split(r"(?<=[a-z\d)?!])[.?!]\s+(?=[A-Z])", m[3], maxsplit=1)
        r.title = t[0].rstrip(".")
        rest = t[1] if len(t) > 1 else ""
        j = re.match(r"^([^\d]+?),\s*(?=\d|vol)", rest, re.I)
        if j:
            r.container, r.kind = j[1], "article"
            v = re.match(r"\s*(\d+)\s*(?:\(([^)]+)\))?\s*,?\s*(?:pp?\.\s*)?(\w?\d+(?:\s*-\s*\w?\d+)?)?", rest[j.end():])
            if v:
                r.volume, r.issue, r.pages = v[1], v[2] or "", re.sub(r"\s", "", v[3] or "")
        else:
            r.kind, r.publisher = "book", rest.rstrip(". ")
        return True
    # Vancouver: Authors. Title. Journal. 2015;521(7553):436-444
    m = re.match(r"^(.+?)\.\s+(.+?)[.?]\s+([^.]+(?:\.[^.\d]+)*?)\.?\s+((?:19|20)\d\d)[^;]*;\s*(\d+)?\s*(?:\(([^)]+)\))?\s*:?\s*([\w-]+)?", s)
    if m:
        r.authors, r.et_al = split_authors(m[1])
        r.title, r.container, r.year, r.kind = m[2], m[3], m[4], "article"
        r.volume, r.issue, r.pages = m[5] or "", m[6] or "", m[7] or ""
        return True
    return False


def _plain_cjk(r: Ref, s: str) -> bool:
    """张三(2020). 题名. 刊名, 3(2), 1-10. / 张三,2020,题名,刊名第3期"""
    m = re.match(r"^([^\d()]{2,60}?)[\s.,:]*[(]?\s*((?:18|19|20)\d\d)\s*年?[a-z]?\s*[)]?[\s.,:。]+(.{4,}?)\s*[.。,]\s*(.+)$", s)
    if not m or not HAN.search(m[1]):
        return False
    r.authors, r.et_al = split_authors(m[1])
    if not r.authors or len(max(r.authors, key=len)) > 20:
        return False
    r.year, r.title, rest = m[2], m[3], m[4]
    if re.search(r"出版社|书局|書店|書房|印书馆|出版会", rest):
        r.kind, r.publisher = "book", re.sub(r"^.*:\s*", "", rest).strip(" .。")
    else:
        r.kind = "article"
        r.container = re.split(r"[,.(]|第?\s*\d", rest)[0]
        locator(r, rest[len(r.container):])
    return True


# -------------------------------------------------------------- file reading

HEAD = re.compile(
    r"^\s*#{0,6}\s*\**\s*[【\[]?\s*(?:[一二三四五六七八九十\d]+\s*[、.．]\s*)?"
    r"(?:主要|引用)?\s*(参\s*考\s*文\s*献|参\s*考\s*資\s*料|引用文献(?:一覧)?|引用・参考文献|参考書目|参考书目|文\s*献\s*一\s*覧|"
    r"references?(?:\s+list)?|bibliography|works\s+cited|reference\s+list)"
    r"\s*[】\]]?\s*[（(]?[A-Za-z\s]*[)）]?\s*[:：]?\s*\**\s*$", re.I)
STOP = re.compile(r"^\s*#{0,6}\s*\**[【\[]?\s*(附\s*录|付\s*録|附\s*録|致\s*谢|謝\s*辞|作者简介|作者信息|执筆者紹介|英文摘要|Abstract|Appendix|"
                  r"Acknowledge?ments?|注\s*释|注\s*記|收稿日期|基金项目|责任编辑)", re.I)
SHORT = re.compile(r"(同前注|前注|同上注|^\W*同上|前引|前揭|前掲|同注|同書|同书|\bibid\b|\bop\. ?cit\b|\bsupra\b|\bid\. at)", re.I)
LAW = re.compile(r"^(参见|见)?\s*《[^》]{2,40}(法|典|条例|规定|解释|办法|决定|意见|宪法)》\s*(\([^)]*\))?\s*第?[\d一二三四五六七八九十百]+条")


def _docx(path: Path):
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

    def paras(el):
        out = []
        for p in el.iter(ns + "p"):
            t = "".join((n.text or "") if n.tag == ns + "t" else " " for n in p.iter()
                        if n.tag in (ns + "t", ns + "tab", ns + "br"))
            out.append(t)
        return out

    with zipfile.ZipFile(path) as z:
        body = paras(ET.fromstring(z.read("word/document.xml")))
        notes = []
        for part, tag in (("word/footnotes.xml", "footnote"), ("word/endnotes.xml", "endnote")):
            if part in z.namelist():
                for n in ET.fromstring(z.read(part)).iter(ns + tag):
                    if n.get(ns + "type") in (None, "normal"):
                        t = " ".join(paras(n)).strip()
                        if t:
                            notes.append((f"{'fn' if tag == 'footnote' else 'en'}{n.get(ns + 'id')}", t))
    return body, notes


def _section(lines: list) -> list | None:
    """Lines of the last reference section that has content."""
    for i in range(len(lines) - 1, -1, -1):
        if HEAD.match(lines[i]):
            sec = []
            for ln in lines[i + 1:]:
                if STOP.match(ln) or re.match(r"^\s*#{1,6}\s+\S", ln):
                    break
                sec.append(ln)
            if any(x.strip() for x in sec):
                return sec
    return None


def _entries(sec: list) -> list:
    lines = [x.strip() for x in sec if x.strip()]
    numbered = sum(bool(PREFIX.match(x)) for x in lines)
    if numbered < max(1, 0.5 * len(lines)) and numbered < 3:
        return lines
    out = []
    for x in lines:
        if PREFIX.match(x) or not out:
            out.append(x)
        else:
            out[-1] += " " + x
    return out


def load(path: Path) -> tuple[list, list]:
    """Return (refs, skipped). skipped explains what was left out and why."""
    ext = path.suffix.lower()
    if ext == ".bib":
        return _bib(path.read_text(encoding="utf-8-sig", errors="replace")), []
    if ext == ".tsv":
        return _tsv(path.read_text(encoding="utf-8-sig", errors="replace")), []
    notes: list = []
    if ext == ".docx":
        lines, notes = _docx(path)
    else:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        lines = text.splitlines()
        notes = [(f"fn{m[1]}", m[2]) for m in re.finditer(r"(?m)^\[\^([^\]]+)\]:\s*(.+)$", text)]
        lines = [x for x in lines if not re.match(r"^\[\^[^\]]+\]:", x)]
    refs, skipped = [], []
    sec = _section(lines)
    if sec is None and ext in (".txt", ".md") and not notes:
        # A bare list of references without heading: accept only if every line looks like one
        cand = _entries(lines)
        parsed = [parse_one(x, f"ref_{i}") for i, x in enumerate(cand, 1)]
        if parsed and sum(bool(p.title and (p.year or p.doi)) for p in parsed) >= 0.7 * len(parsed):
            return parsed, []
    for i, x in enumerate(_entries(sec or []), 1):
        refs.append(parse_one(x, f"ref_{i}"))
    for nid, t in notes:
        parts = [p for p in re.split(r"[;；]", t) if p.strip()]
        if len(parts) > 1 and not all(re.search(r"[《「『\"“\[]", p) for p in parts):
            parts = [t]
        for k, p in enumerate(parts):
            rid = nid + (chr(97 + k) if len(parts) > 1 else "")
            short = SHORT.search(p)
            r = parse_one(p, rid, "footnote")
            full = bool(r and r.title and (r.year or r.container or r.doi))
            if short and not (full and r.year):
                skipped.append({"ref_id": rid, "reason": "简略注（同前注、前掲等）", "raw": p.strip()})
            elif LAW.match(nfkc(p)):
                skipped.append({"ref_id": rid, "reason": "法条", "raw": p.strip()})
            else:
                if full:
                    refs.append(r)
                else:
                    skipped.append({"ref_id": rid, "reason": "未识别为文献", "raw": p.strip()})
    return refs, skipped


# ---------------------------------------------------------------- bib / tsv

_ACC = {"`": "\u0300", "'": "\u0301", "^": "\u0302", "~": "\u0303", '"': "\u0308", "=": "\u0304", ".": "\u0307",
        "c": "\u0327", "v": "\u030c", "u": "\u0306", "H": "\u030b", "k": "\u0328", "r": "\u030a"}


def _delatex(s: str) -> str:
    s = re.sub(r"\\([`'^~\"=.])\s*\{?\\?([A-Za-z])\}?", lambda m: unicodedata.normalize("NFC", m[2] + _ACC[m[1]]), s)
    s = re.sub(r"\\([cvuHkr])\{([A-Za-z])\}", lambda m: unicodedata.normalize("NFC", m[2] + _ACC[m[1]]), s)
    for a, b in {r"\o": "ø", r"\l": "ł", r"\ss": "ß", r"\ae": "æ", r"\&": "&", "--": "-"}.items():
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", re.sub(r"[{}]", "", s)).strip()


def _fields(entry: str) -> dict:
    out, i = {}, entry.find(",") + 1
    while True:
        m = re.compile(r"\s*,?\s*([\w-]+)\s*=\s*").match(entry, i)
        if not m:
            return out
        i = m.end()
        if i >= len(entry):
            return out
        if entry[i] in "{\"":
            close, d, j = ("}" if entry[i] == "{" else '"'), 0, i + 1
            while j < len(entry):
                if entry[j] == close and d == 0 and entry[j - 1] != "\\":
                    break
                d += (entry[j] == "{") - (entry[j] == "}")
                j += 1
            val, i = entry[i + 1:j], j + 1
        else:
            j = re.compile(r"[^,}\n]*").match(entry, i).end()
            val, i = entry[i:j], j
        out[m[1].lower()] = val.strip()


def _bib(text: str) -> list:
    refs = []
    for e in re.split(r"(?m)^\s*(?=@\w+\s*\{)", text):
        m = re.match(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", e.strip())
        if not m or m[1].lower() in ("comment", "string", "preamble"):
            continue
        e = e.strip()
        f = _fields(e)
        r = Ref(ref_id=m[2], raw=re.sub(r"\s+", " ", e), origin="bib")
        r.title = _delatex(f.get("title", ""))
        for a in re.split(r"\s+and\s+", re.sub(r"\s+", " ", f.get("author", "") or f.get("editor", ""))):
            a = _delatex(a)
            if a.lower() == "others":
                r.et_al = True
            elif a:
                if script_of(a) == "cjk":
                    r.authors.append(re.sub(r"[,\s]+", "", a))
                elif "," in a:
                    r.authors.append(a.split(",")[0].strip())
                else:
                    r.authors += _latin_families(a)
        ym = re.search(r"(1[89]|20)\d\d", f.get("year", "") or f.get("date", ""))
        r.year = ym[0] if ym else ""
        r.container = _delatex(f.get("journal", "") or f.get("journaltitle", "") or f.get("booktitle", ""))
        r.volume, r.issue = f.get("volume", ""), f.get("number", "") or f.get("issue", "")
        r.pages, r.publisher = _delatex(f.get("pages", "")).replace("–", "-"), _delatex(f.get("publisher", ""))
        r.doi, r.pmid = clean_doi(f.get("doi", "")), re.sub(r"\D", "", f.get("pmid", ""))
        r.kind = {"article": "article", "book": "book", "incollection": "chapter", "inproceedings": "chapter",
                  "phdthesis": "thesis", "mastersthesis": "thesis", "thesis": "thesis", "online": "web"}.get(m[1].lower(), "other")
        r.audit_truncated = f.get("_audit_truncated", "").lower() not in ("", "0", "no", "false")
        r.lang = detect_lang(r.title, r.container, r.raw)
        refs.append(r)
    return refs


def _tsv(text: str) -> list:
    refs = []
    for i, row in enumerate(csv.DictReader(io.StringIO(text), delimiter="\t"), 1):
        g = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if isinstance(v, str)}
        r = Ref(ref_id=g.get("id") or f"ref_{i}", raw=" ".join(v for v in g.values() if v), origin="tsv")
        r.title = g.get("title") or g.get("题名") or ""
        r.authors, r.et_al = split_authors(g.get("author") or g.get("authors") or g.get("作者") or "")
        r.year = g.get("year") or g.get("年") or ""
        r.container = g.get("journal") or g.get("刊名") or ""
        r.volume, r.issue, r.pages = g.get("volume", ""), g.get("issue", ""), g.get("pages", "")
        r.doi, r.pmid = clean_doi(g.get("doi", "")), re.sub(r"\D", "", g.get("pmid", ""))
        r.kind = "article" if r.container else "other"
        r.lang = detect_lang(r.title, r.container, r.raw)
        refs.append(r)
    return refs
