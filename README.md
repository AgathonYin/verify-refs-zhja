# verify-refs 中日文版

核对论文的参考文献和脚注：文献是否存在，题名、作者、刊名、年份、卷期、页码和 DOI 是否写对。支持中文、日文和英文文献。只出报告，不改稿件。

这是一个 Claude Skill，脚本也可以单独运行，只需 Python 3.9 以上，无其他依赖。

## 安装

**Claude 网页版或桌面版**：下载 [`dist/verify-refs.skill`](dist/verify-refs.skill)，在 Claude 的技能设置里上传。

**Claude Code**：

```text
/plugin marketplace add AgathonYin/verify-refs-zhja
/plugin install verify-refs@verify-refs-zhja
```

**手动**：把 `skills/verify-refs` 复制到 `~/.claude/skills/`。

装好后，把稿件发给 Claude，说“核查参考文献”。

## 能读什么

- **稿件**：`.docx`（文献表、脚注、尾注）、`.md`、`.txt`、`.bib`、`.tsv`
- **引用格式**：GB/T 7714、中文法学脚注、日文论文格式、APA、Vancouver、BibTeX
- **题录**：知网、万方、CiNii 等导出的 RefWorks、EndNote、NoteExpress、RIS、自定义、BibTeX、GB/T 7714 文件

简体、繁体和日文字形互通，“川岛武宜”与“川島武宜”视为同一人。日文题名里混入简体字会单独提示。

## 中文文献怎么核

知网没有面向个人的开放接口，所以要自己导出一次题录：

1. 先跑一遍，报告末尾会给出“知网批量检索式”
2. 在知网“高级检索”的“专业检索”里粘贴，勾选对应文献，导出 RefWorks 格式
3. 把导出的文件连同稿件一起交给 Claude，或用 `--records` 传给脚本

## 单独运行脚本

```bash
python3 skills/verify-refs/scripts/verify_refs.py 稿件.docx --project-root . --records cnki.txt
```

结果在 `qc/reference_audit.md`。脚本会查 CrossRef、JaLC、doi.org、J-STAGE、国立国会図書館サーチ和 PubMed。设了环境变量 `CINII_APPID` 时加查 CiNii。查询时会把文献的题名、作者或 DOI 发给这些网站，稿件正文不会发送。

## 结果怎么看

| 状态 | 含义 |
|---|---|
| 已核实 | 找到同一文献，来源所载各项与稿件无冲突 |
| 有出入 | 找到原文献但著录项不同，或 DOI 指向另一篇 |
| 标识符无效 | DOI 未注册或 PMID 不存在 |
| 未核实 | 没查到、没查成，或信息不足 |

未核实不等于文献是假的，数据库收录不全。

## 已知局限

- 不判断文献内容是否支持论点，图书页码不核对
- NDL 和 CiNii 的直连查询是按官方文档写的，尚未用真实返回数据验证
- 知网改动导出格式后，解析可能失效，欢迎提 issue

## 测试

```bash
python3 skills/verify-refs/tests/test_zhja.py
```

## 来源与许可

改编自 [Aperivue/verify-refs](https://github.com/Aperivue/verify-refs)（MIT）。字形对照表取自 [OpenCC](https://github.com/BYVoid/OpenCC)（Apache-2.0）。本仓库代码以 MIT 许可发布，详见 LICENSE 和 NOTICE。

Powered by [J-STAGE](https://www.jstage.jst.go.jp/)
