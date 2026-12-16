#!/usr/bin/env python3
"""Offline regression tests. Run: python3 tests/test_zhja.py"""
import json, subprocess, sys, tempfile, unittest, zipfile
from pathlib import Path
H = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(H.parent / "scripts"))
import refparse as P, verify_refs as V, records as R  # noqa


def ref(s, origin="list"):
    return P.parse_one(s, "r", origin)


def c(by="search", **k):
    return V.cand("jstage", by, "https://x", **k)


def run(r, *cs):
    return V.judge(r, [], list(cs))


JA = "山田太郎「国会会議録の計量分析」『社会言語科学』21巻2号（2019年）5-20頁。"
REC = dict(titles=["国会会議録の計量分析"], authors=[["山田 太郎"]], years=[2019], containers=["社会言語科学"], volume="21", issue="2", pages="5-20")


class Parse(unittest.TestCase):
    def test_list(self):
        refs, _ = P.load(H / "fixtures/refs_zhja.md")
        self.assertEqual(len(refs), 18)
        d = {r.ref_id: r for r in refs}
        self.assertEqual((d["ref_2"].year, d["ref_2"].volume, d["ref_2"].issue, d["ref_2"].pages), ("2021", "53", "2", "201-213"))
        self.assertEqual((d["ref_1"].year, d["ref_1"].volume, d["ref_1"].issue), ("2020", "", "3"))
        self.assertEqual(d["ref_6"].container, "比较法论文集")
        self.assertEqual(d["ref_8"].authors, ["山田太郎", "鈴木花子"])
        self.assertEqual((d["ref_10"].title, d["ref_10"].year, d["ref_10"].volume, d["ref_10"].issue, d["ref_10"].pages),
                         ("消費者契約と「つけ込み型」勧誘", "2018", "90", "11", "34"))
        self.assertEqual((d["ref_11"].kind, d["ref_11"].container, d["ref_11"].publisher), ("chapter", "現代の立法", "有斐閣"))
        self.assertEqual(d["ref_4"].authors, ["川岛武宜"])

    def test_docx_footnotes(self):
        W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        p = lambda t: f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>"
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "a.docx"
            with zipfile.ZipFile(f, "w") as z:
                z.writestr("word/document.xml", f"<w:document {W}><w:body>{p('正文，提到 2020 年的研究，很长很长。')}</w:body></w:document>")
                z.writestr("word/footnotes.xml", f"<w:footnotes {W}><w:footnote w:id='-1' w:type='separator'>{p('')}</w:footnote>"
                           f"<w:footnote w:id='1'>{p('参见苏力：《法治及其本土资源》，中国政法大学出版社2004年版，第15页；季卫东：《法律程序的意义》，载《中国社会科学》1993年第1期，第83页。')}</w:footnote>"
                           f"<w:footnote w:id='2'>{p('同前注①，第20页。')}</w:footnote>"
                           f"<w:footnote w:id='3'>{p('《中华人民共和国消费者权益保护法》第五十五条。')}</w:footnote></w:footnotes>")
            refs, sk = P.load(f)
        self.assertEqual([r.ref_id for r in refs], ["fn1a", "fn1b"])
        self.assertEqual((refs[1].authors, refs[1].container, refs[1].issue), (["季卫东"], "中国社会科学", "1"))
        self.assertEqual(len(sk), 2)

    def test_body_is_not_a_reference(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "a.md"
            f.write_text("# 题目\n\n" + "这是正文（2020），不含参考文献。" * 10, encoding="utf-8")
            self.assertEqual(P.load(f)[0], [])


class Judge(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(run(ref(JA), c(**REC))["status"], "OK")

    def test_glyphs(self):
        r = run(ref(JA.replace("会議録", "会议录")), c(**REC))
        self.assertEqual(r["status"], "OK")
        self.assertTrue(any("议→議" in n for n in r["notes"]))
        self.assertEqual(run(ref("川岛武宜「国会会議録の計量分析」『社会言語科学』21巻2号（2019年）5-20頁"), c(**{**REC, "authors": [["川島 武宜"]]}))["status"], "OK")

    def test_wrong_author_cjk(self):
        self.assertEqual(run(ref(JA), c(**{**REC, "authors": [["佐藤 一郎"]]}))["status"], "MISMATCH")

    def test_wrong_fields(self):
        for k, v in dict(years=[2018], volume="20", issue="3", pages="50-60", containers=["社会言語学"]).items():
            self.assertEqual(run(ref(JA), c(**{**REC, k: v}))["status"], "MISMATCH", k)

    def test_similar_journals(self):
        r = ref("张三. 题目甲乙丙丁[J]. 日语学习与研究, 2020(3): 1-10.")
        self.assertEqual(V.cmp_container(r, ["日语教学与研究"])[0], "mismatch")
        r.container = "Policy Studies"
        self.assertEqual(V.cmp_container(r, ["Critical Policy Studies"])[0], "mismatch")
        r.container = "Discourse & Society"
        self.assertEqual(V.cmp_container(r, ["Discourse and Society"])[0], "match")
        r.container = "某某大学学报"
        self.assertEqual(V.cmp_container(r, ["某某大学学报（哲学社会科学版）"])[0], "match")

    def test_doi_points_elsewhere(self):
        r = ref("Smith, J. (2019). My own title about law. Law Review, 2(1), 1-9. https://doi.org/10.1234/x")
        self.assertEqual(run(r, c("doi", titles=["Something entirely different"], authors=[["Smith"]], years=[2019]))["status"], "MISMATCH")

    def test_foreign_title_is_not_ok(self):
        r = ref(JA + " doi:10.1234/x")
        self.assertEqual(run(r, c("doi", titles=["A quantitative analysis"], authors=[["Yamada"]], years=[2019]))["status"], "UNVERIFIED")
        self.assertEqual(run(r, c("doi", titles=["A quantitative analysis"], years=[2019], doi="10.1234/x"), c(**REC, doi="10.1234/x"))["status"], "OK")

    def test_same_title_other_work(self):
        r = run(ref(JA), c(**{**REC, "authors": [["別人"]], "years": [1980], "containers": ["別雑誌"], "volume": "1", "pages": "1-2"}))
        self.assertEqual(r["status"], "UNVERIFIED")

    def test_title_author_only_is_not_ok(self):
        self.assertEqual(run(ref(JA), c(titles=REC["titles"], authors=REC["authors"]))["status"], "UNVERIFIED")

    def test_not_found_is_not_fabricated(self):
        r = V.judge(ref(JA), [dict(source="jstage", by="search", url="u", outcome="not_found")], [])
        self.assertEqual(r["status"], "UNVERIFIED")

    def test_edition(self):
        self.assertEqual(V.sim_title("消費者法〔第4版〕", "消費者法")[1], "exact")

    def test_surname_tokens(self):
        self.assertFalse(V.same_name("Li", "Liu"))
        self.assertTrue(V.same_name("van Dijk", "Dijk"))
        self.assertTrue(V.same_name("Çolakoğlu", "Colakoglu"))

    def test_et_al(self):
        r = ref("张三, 等. 题目甲乙丙丁[J]. 中国翻译, 2020(3): 1-10.")
        self.assertEqual(V.cmp_authors(r, [["张三", "李四", "王五"]])[0], "match")
        r = ref("张三. 题目甲乙丙丁[J]. 中国翻译, 2020(3): 1-10.")
        self.assertEqual(V.cmp_authors(r, [["张三", "李四", "王五"]])[0], "mismatch")

    def test_placeholder(self):
        r = run(ref("山田太郎「国会会議録の計量分析」『社会言語科学』（2019年）掲載予定"), c(**REC))
        self.assertEqual(r["status"], "UNVERIFIED")
        self.assertFalse(V.PLACEHOLDER.search("Elgin Press"))

    def test_footnote_pinpoint(self):
        self.assertEqual(run(ref("山田太郎「国会会議録の計量分析」『社会言語科学』21巻2号（2019年）12頁", "footnote"), c(**REC))["status"], "OK")


class Exports(unittest.TestCase):
    def test_every_format(self):
        r = ref("张三, 李四. 日本立法话语研究[J]. 日语学习与研究, 2020(3): 1-10.")
        bad = ref("张三, 王五. 日本立法话语研究[J]. 日语学习与研究, 2019(3): 1-10.")
        files = sorted((H / "fixtures/export").iterdir())
        self.assertEqual(len(files), 9)
        for f in files:
            with self.subTest(f.name):
                recs = R.load_records(f)
                out = V.judge(r, *V.from_records(r, recs))
                self.assertEqual((out["status"], out["fields"]["issue"], out["fields"]["pages"]), ("OK", "match", "match"), out["problems"])
                out = V.judge(bad, *V.from_records(bad, recs))
                self.assertEqual((out["status"], len(out["problems"])), ("MISMATCH", 2))

    def test_absent_online_first_and_year(self):
        load = lambda n: R.load_records(H / "fixtures/export" / n)
        r = ref("无名. 从未导出的文章题目[J]. 中国翻译, 2020(3): 1-10.")
        out = V.judge(r, *V.from_records(r, load("refworks.txt")))
        self.assertEqual(out["status"], "UNVERIFIED")
        self.assertIn("导出题录中没有", out["reason"])
        r = ref("吴十：《日本消费者契约法的修改》，《法学研究》2019年第4期，第150-165页。")
        out = V.judge(r, *V.from_records(r, load("endnote.txt")))
        self.assertEqual(out["status"], "OK")
        self.assertTrue(any("网络首发" in n for n in out["notes"]))
        r = ref("周九(2022). 国会审议中的模糊表达. 日语学习与研究, (4), 33-45.")
        self.assertEqual(V.judge(r, *V.from_records(r, load("refworks.txt")))["status"], "MISMATCH")
        r = ref("赵六. 靈感商法規制研究[D]. 广州: 某某大学, 2018.")
        self.assertEqual(V.judge(r, *V.from_records(r, load("refworks.txt")))["status"], "OK")


class Sources(unittest.TestCase):
    def test_jstage_xml(self):
        x = ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/"><entry>'
             '<article_title><en><![CDATA[Quant]]></en><ja><![CDATA[国会会議録の計量分析]]></ja></article_title>'
             '<article_link><ja>https://j/ja/</ja></article_link><author><en><name>Taro Yamada</name></en><ja><name>山田 太郎</name></ja></author>'
             '<material_title><ja>社会言語科学</ja></material_title><prism:volume>21</prism:volume><prism:number>2</prism:number>'
             '<prism:startingPage>5</prism:startingPage><prism:endingPage>20</prism:endingPage><pubyear>2019</pubyear></entry></feed>')
        got = list(V.p_jstage(x.encode(), "search", "u"))
        self.assertEqual(got[0]["authors"], [["Taro Yamada"], ["山田 太郎"]])
        self.assertEqual(run(ref(JA), *got)["status"], "OK")

    def test_ndl_rss(self):
        x = ('<rss xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/"><channel><item><title>日本人の法意識</title>'
             '<link>https://n/1</link><dc:title>日本人の法意識</dc:title><dc:creator>川島, 武宜, 1909-1992</dc:creator><dcterms:issued>1967</dcterms:issued></item></channel></rss>')
        self.assertEqual(run(ref("川島武宜『日本人の法意識』（岩波書店、1967年）15頁"), *V.p_ndl(x.encode(), "search", "u"))["status"], "OK")

    def test_real_evidence(self):
        with tempfile.TemporaryDirectory() as t:
            p = subprocess.run([sys.executable, str(H.parent / "scripts/verify_refs.py"), str(H / "fixtures/real_refs.md"), "--project-root", t,
                                "--evidence", str(H / "fixtures/real_evidence.json")], capture_output=True, text=True)
            a = json.loads((Path(t) / "qc/reference_audit.json").read_text(encoding="utf-8"))
        self.assertEqual(p.returncode, 1)
        self.assertEqual([r["status"] for r in a["records"]], ["OK", "MISMATCH", "OK", "MISMATCH", "INVALID_ID", "UNVERIFIED", "MISMATCH"])


if __name__ == "__main__":
    unittest.main()
