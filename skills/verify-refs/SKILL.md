---
name: verify-refs
description: "核验论文参考文献与脚注是否真实、著录是否准确，支持中文、日文、英文文献（GB/T 7714、中文法学脚注、日文论文格式、APA、BibTeX）。核对题名、作者、刊名、年份、卷期、页码和 DOI，可比对知网等数据库导出的题录。只出报告，不改稿件。Use for: 核查参考文献, 参考文献核验, 查假文献, 核对脚注, 文献是否存在, DOI 核对, 参考文献のチェック, verify refs, citation audit, reference hallucination, fabricated references, DOI check, PMID check."
license: MIT
---

# 参考文献核验（中日英）

核对已有稿件里的参考文献和脚注。不改稿件，不代找替换文献，不凭记忆判断任何一条文献的真伪。

## 状态

| 状态 | 含义 |
|---|---|
| OK 已核实 | 来源中找到同一文献，题名和作者一致，年份、刊名、页码中至少一项一致，来源所载各项无冲突 |
| MISMATCH 有出入 | 找到原文献但著录项不同，或 DOI、PMID 指向另一篇 |
| INVALID_ID 标识符无效 | DOI 未注册或 PMID 不存在。可能是抄错，也可能是编造 |
| UNVERIFIED 未核实 | 没查到、没查成，或信息不足以判定 |

本技能不下“伪造”的结论。日文数据库收录不全，中文文献没有可用的开放接口，要靠用户从知网导出的题录，查无不等于不存在。

## 流程

输入支持 `.docx`（正文文献表、脚注、尾注）、`.md`、`.txt`、`.bib`、`.tsv`。PDF 先抽成文本，另存 `.txt`。

### 1. 先直接跑

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/verify_refs.py" 稿件.docx --project-root .
```

用户给了知网、万方、CiNii 等导出的题录文件时，加 `--records 文件1 文件2 …`。支持 RefWorks、EndNote、NoteExpress、RIS、自定义（txt 和 xls）、BibTeX、GB/T 7714，自动识别格式和编码。先比对题录，题录里核实不了的再联网查。

脚本依次查 CrossRef、JaLC、doi.org、J-STAGE、NDL、PubMed。设了环境变量 `CINII_APPID` 时加查 CiNii。输出里 `network_blocked` 为 `false` 就跳到第 4 步。为 `true` 说明当前环境连不上这些站点，走第 2 步。

### 2. 生成查询清单

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/verify_refs.py" 稿件.docx --project-root . --plan
```

读 `qc/reference_queries.json`。先看 `parsed` 是否切对了作者、题名、年份。切错的条目，把正确字段整理成 `.tsv`（列名 id, title, author, year, journal, volume, issue, pages, doi）再跑，不动原稿。

### 3. 代查并记录证据

按 `queries` 里的 URL 原样用 WebFetch 抓取。顺序是有 DOI 的、日文和英文的、中文的。条目多时分批，先告诉用户本批范围。

- 抓取时的提问只要求照抄字段：“List title, all author names in order, year, journal, volume, issue, pages, doi, link for every entry. Copy exactly; write absent if missing.” 不要把稿件里的作者、年份告诉抓取工具，否则它可能顺着说。
- NDL、CiNii 的接口拒绝抓取工具访问，被拒就记 `error`，不要换路绕过。改用 WebSearch 查“题名 作者”，只采用结果中实际写出著录信息的页面。
- `doi.org` 一项只在 CrossRef 和 JaLC 都查不到时才需要。抓取工具对不存在的 DOI 只报 client_error。要记 `not_found`，须满足三条：CrossRef、JaLC、doi.org 三处都报 client_error，且同一时刻用一个确知有效的 DOI 抓 `https://doi.org/api/handles/…` 能成功。缺一条就记 `error`。
- 中文文献用 WebSearch 查“题名 作者 刊名”，看期刊官网、知网摘要页、高校或出版社页面。查不到就不写证据，留作人工核对。
- 只记页面上实际看到的字段，没有的留空，不拿稿件内容补。

写成 `qc/evidence.json`，每查一次一条：

```json
[
  {"ref_id": "ref_1", "source": "jstage", "by": "search", "url": "实际读取的页面", "outcome": "found",
   "titles": ["国会会議録…"], "authors": [["大山 英久"]], "year": "1997",
   "containers": ["情報知識学会誌"], "volume": "7", "issue": "1", "pages": "19-26", "doi": ""},
  {"ref_id": "ref_5", "source": "doi.org", "by": "doi", "url": "https://doi.org/api/handles/…", "outcome": "not_found"}
]
```

- `by`：按 DOI 查到的写 `doi`，按 PMID 写 `pmid`，按题名检索的写 `search`
- `outcome`：`found`、`not_found`、`registered`（DOI 已注册但无元数据）、`error`
- `titles` 并列各语种题名；`authors` 每个语种一个列表
- 网页来源写 `web:站点名`
- 检索返回多条时，题名相近的都写进去，由脚本挑

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/verify_refs.py" 稿件.docx --project-root . --evidence qc/evidence.json
```

### 4. 汇报

读 `qc/reference_audit.json`，在回复里按这个顺序说：标识符无效、有出入、重复条目、未核实。每条给出稿件写法、来源写法和链接。然后把 `qc/reference_audit.md` 发给用户。

- 未核实的条目分开说：哪些是查过没有，哪些是没查成，哪些是中文文献待人工核对。报告里已附知网检索式和百度学术、CiNii、NDL 的链接。
- 判为有出入的，先看是不是版次、印次或解析造成的，再告诉用户。
- `notes` 里的“字形与来源不同”指日文题名里混入简体字之类，投稿前应改。
- `skipped` 是同前注、法条等未纳入的脚注，扫一眼有没有误伤。
- 有未核实条目时，不说“全部通过”或“可以投稿”。

### 5. 中文文献

报告末尾有“知网批量检索式”，每条最多含 10 个题名。有中文文献未核实时，把检索式直接贴给用户，请他：

1. 打开知网“高级检索”里的“专业检索”，粘贴检索式
2. 勾选对应文献，选“导出与分析”，导出 RefWorks 格式
3. 把文件发过来

收到后加 `--records` 重跑。已有 `qc/evidence.json` 的，同时带上 `--evidence qc/evidence.json`，两边结果会合并。

题录必须是从数据库导出的。用户自己手打的、或从稿件里复制出来的文献表不能当题录用，那等于拿稿件核对稿件。拿不准就问一句来源。

## 规则

- 判定由脚本做。不得手改 `reference_audit.json`，也不得为了过关去改证据。
- 修改建议须来自查到的来源，由用户决定是否采纳。用户改完稿后重跑。
- 本技能只核对文献是否存在和著录是否准确，不判断引文内容是否支持论点。脚注页码只检查是否落在文章页码范围内，图书页码不核对。

`--strict` 有未核实条目时也返回非零；`--offline` 只解析不查询。测试：`python3 "${CLAUDE_SKILL_DIR}/tests/test_zhja.py"`。

改编自 Aperivue/verify-refs（MIT）。字形对照表取自 OpenCC（Apache-2.0）。
