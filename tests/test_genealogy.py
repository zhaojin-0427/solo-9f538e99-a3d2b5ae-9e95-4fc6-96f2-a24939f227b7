"""世系核对自测：过继切换、冲突退回、分段查询、快照隔离、网页操作。"""
import os
import sqlite3
import tempfile
import unittest

from app import create_app
from app import service
from app.db import connect
from app.service import ConflictError, ancestor_chain_at, get_father_at


class GenealogyTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.sqlite3")
        self.app = create_app(database_path=self.db_path)
        self.ctx = self.app.app_context()
        self.ctx.push()

    def tearDown(self):
        self.ctx.pop()
        self.tmp.cleanup()

    def add(self, name):
        return service.add_person(name)

    def bio(self, child, father):
        service.set_bio_father(child, father)

    def adopt(self, child, father, start, end=None):
        return service.add_adoption(child, father, start, end)

    # ---------- 基础：无环生父表 ----------

    def test_01_bio_chain_and_unknown_father(self):
        a, b, c = self.add("甲"), self.add("乙"), self.add("丙")
        self.bio(b, a)
        self.bio(c, b)
        # 生父未详可留空：新人物丁没有任何父亲
        d = self.add("丁")
        conn = self._conn()
        self.assertEqual(ancestor_chain_at(conn, c, 1000), [c, b, a])
        self.assertEqual(ancestor_chain_at(conn, d, 1000), [d])
        # 清空生父
        service.set_bio_father(c, None)
        self.assertEqual(ancestor_chain_at(conn, c, 1000), [c])
        conn.close()

    def test_02_bio_father_self_rejected(self):
        a = self.add("甲")
        with self.assertRaises(ConflictError):
            service.set_bio_father(a, a)

    def test_03_bio_father_cycle_rejected_with_year(self):
        # 甲→乙→丙 生父链，再试图令甲的生父为丙（成环）
        jia, yi, bing = self.add("甲"), self.add("乙"), self.add("丙")
        self.bio(yi, jia)
        self.bio(bing, yi)
        with self.assertRaises(ConflictError) as cm:
            service.set_bio_father(jia, bing)
        self.assertIsNotNone(cm.exception.error_year)
        self.assertIn(str(cm.exception.error_year), str(cm.exception))

    def test_03b_bio_cycle_emerging_mid_segment_via_other_adoption(self):
        # 乙→甲（生父），甲在 [1900,1950) 过继给丁。
        # 此时若把丁的生父设为乙：1900 年起 丁→乙→甲→丁 成环，
        # 1900 年前甲无父、不成环。必须在 1900 年报首个出错年并退回。
        jia, yi, ding = self.add("甲"), self.add("乙"), self.add("丁")
        self.bio(yi, jia)
        self.adopt(jia, ding, 1900, 1950)
        with self.assertRaises(ConflictError) as cm:
            service.set_bio_father(ding, yi)
        self.assertEqual(cm.exception.error_year, 1900)
        conn = self._conn()
        self.assertIsNone(conn.execute(
            "SELECT 1 FROM bio_father WHERE person_id=?", (ding,)).fetchone())
        conn.close()

    # ---------- 过继切换 ----------

    def _build_family(self):
        # 甲(1)-乙(2)-丙(3) 一支；丁(4)-戊(5) 另一支
        ids = {n: self.add(n) for n in ("甲", "乙", "丙", "丁", "戊")}
        self.bio(ids["乙"], ids["甲"])
        self.bio(ids["丙"], ids["乙"])
        self.bio(ids["戊"], ids["丁"])
        return ids

    def test_04_adoption_switch_and_fallback(self):
        ids = self._build_family()
        bing, wu, ding, yi, jia = ids["丙"], ids["戊"], ids["丁"], ids["乙"], ids["甲"]
        # 丙 1900-1950 过继给戊；含起年、不含止年
        self.adopt(bing, wu, 1900, 1950)
        conn = self._conn()
        # 过继前沿生父
        self.assertEqual(get_father_at(conn, bing, 1899), yi)
        # 起年生效
        self.assertEqual(get_father_at(conn, bing, 1900), wu)
        self.assertEqual(ancestor_chain_at(conn, bing, 1920), [bing, wu, ding])
        # 止年不包含，自动回到生父链
        self.assertEqual(get_father_at(conn, bing, 1950), yi)
        self.assertEqual(ancestor_chain_at(conn, bing, 1950), [bing, yi, jia])
        conn.close()

    def test_05_open_ended_adoption(self):
        ids = self._build_family()
        bing, wu = ids["丙"], ids["戊"]
        self.adopt(bing, wu, 2000, None)  # 至今
        conn = self._conn()
        self.assertEqual(get_father_at(conn, bing, 1999), ids["乙"])
        self.assertEqual(get_father_at(conn, bing, 2000), wu)
        self.assertEqual(get_father_at(conn, bing, 2999), wu)
        conn.close()

    # ---------- 冲突：年段重叠，报首个出错年份并退回 ----------

    def test_06_overlap_rejected_with_first_conflict_year(self):
        ids = self._build_family()
        bing, wu, ding = ids["丙"], ids["戊"], ids["丁"]
        self.adopt(bing, wu, 1900, 1950)
        # 与 [1900,1950) 重叠，首个冲突年应为 1920
        with self.assertRaises(ConflictError) as cm:
            service.add_adoption(bing, ding, 1920, 1980)
        self.assertEqual(cm.exception.error_year, 1920)
        # 边界相接不重叠：[1950, 1980) 允许
        aid = service.add_adoption(bing, ding, 1950, 1980)
        self.assertTrue(aid)
        # 开放年段与后续年段重叠
        with self.assertRaises(ConflictError):
            service.add_adoption(bing, wu, 1970, None)
        conn = self._conn()
        rows = conn.execute("SELECT id FROM adoption WHERE person_id=?", (bing,)).fetchall()
        self.assertEqual(len(rows), 2)  # 退回的插入没有留下数据
        conn.close()

    # ---------- 冲突：过继成环，报首个出错年份并退回 ----------

    def test_07_adoption_cycle_rejected(self):
        ids = self._build_family()
        bing, yi, jia = ids["丙"], ids["乙"], ids["甲"]
        # 让乙过继给丙 → 丙的父亲（未过继年）是乙，乙若过继给丙则乙-丙互指成环
        with self.assertRaises(ConflictError) as cm:
            service.add_adoption(yi, bing, 1900, 1950)
        self.assertEqual(cm.exception.error_year, 1900)
        conn = self._conn()
        self.assertIsNone(conn.execute(
            "SELECT 1 FROM adoption WHERE person_id=?", (yi,)).fetchone())
        conn.close()
        # 反向但合法：丙过继给乙的生父链之外的人不环；再测隔代环
        wu = ids["戊"]
        self.adopt(bing, wu, 1900, 1950)
        # 令甲（丙的祖父）过继给丙：1950 年后丙回到生父链 丙→乙→甲，甲→丙 成环
        with self.assertRaises(ConflictError) as cm:
            service.add_adoption(jia, bing, 1960, 2000)
        self.assertEqual(cm.exception.error_year, 1960)

    # ---------- 更正冲突整体退回（旧记载保留） ----------

    def test_08_update_conflict_rolls_back(self):
        ids = self._build_family()
        bing, wu, ding, yi = ids["丙"], ids["戊"], ids["丁"], ids["乙"]
        aid = self.adopt(bing, wu, 1900, 1950)
        service.add_adoption(bing, ding, 1950, 2000)
        # 更正第一段，使其与第二段重叠 → 报错，且旧记载原样保留
        with self.assertRaises(ConflictError) as cm:
            service.update_adoption(aid, bing, wu, 1900, 1960)
        self.assertEqual(cm.exception.error_year, 1950)
        conn = self._conn()
        row = conn.execute("SELECT * FROM adoption WHERE id=?", (aid,)).fetchone()
        self.assertEqual((row["start_year"], row["end_year"]), (1900, 1950))
        self.assertEqual(len(conn.execute(
            "SELECT id FROM adoption WHERE person_id=?", (bing,)).fetchall()), 2)
        conn.close()
        # 无冲突的更正可以成功
        service.update_adoption(aid, bing, yi, 1900, 1940)
        conn = self._conn()
        row = conn.execute("SELECT * FROM adoption WHERE id=?", (aid,)).fetchone()
        self.assertEqual((row["father_id"], row["start_year"], row["end_year"]),
                         (yi, 1900, 1940))
        conn.close()

    def test_09_delete_adoption(self):
        ids = self._build_family()
        bing, wu = ids["丙"], ids["戊"]
        aid = self.adopt(bing, wu, 1900, 1950)
        service.delete_adoption(aid)
        conn = self._conn()
        self.assertIsNone(conn.execute("SELECT 1 FROM adoption WHERE id=?", (aid,)).fetchone())
        conn.close()

    # ---------- 分段查询：按链的实际变化分段，不逐年展开 ----------

    def test_10_query_segments_and_branch_top(self):
        ids = self._build_family()
        bing, wu, ding, yi, jia = (ids["丙"], ids["戊"], ids["丁"], ids["乙"], ids["甲"])
        self.adopt(bing, wu, 1900, 1950)
        result = service.query_chains([bing], 1800, 2100)
        # 期望恰好 3 段：过继前 / 过继中 / 过继后，且不随年份数量膨胀
        self.assertEqual([(s["start_year"], s["end_year"]) for s in result["segments"]],
                         [(1800, 1900), (1900, 1950), (1950, 2100)])
        seg0, seg1, seg2 = result["segments"]
        self.assertEqual(seg0["chains"][0]["chain"], [bing, yi, jia])
        self.assertEqual(seg0["chains"][0]["top_name"], "甲")
        self.assertEqual(seg1["chains"][0]["chain"], [bing, wu, ding])
        self.assertEqual(seg1["chains"][0]["top_name"], "丁")
        self.assertEqual(seg2["chains"][0]["top_name"], "甲")

    def test_11_query_adjacent_identical_chains_merged(self):
        ids = self._build_family()
        bing, wu, yi, jia = ids["丙"], ids["戊"], ids["乙"], ids["甲"]
        # 过继父与生父链不同，但查另一不受影响的人物时不应产生多余分段
        self.adopt(bing, wu, 1900, 1950)
        result = service.query_chains([yi], 1800, 2100)
        self.assertEqual(len(result["segments"]), 1)
        self.assertEqual(result["segments"][0]["chains"][0]["chain"], [yi, jia])

    def test_12_query_multi_centuries_no_year_expansion(self):
        ids = self._build_family()
        bing, wu = ids["丙"], ids["戊"]
        self.adopt(bing, wu, 1500, 1600)
        # 四百年跨度，段数只由边界数决定
        result = service.query_chains([bing], 1300, 1700)
        self.assertEqual(len(result["segments"]), 3)
        self.assertEqual(result["segments"][1]["start_year"], 1500)

    def test_13_query_multi_person_interleaved_boundaries(self):
        ids = self._build_family()
        bing, yi, wu = ids["丙"], ids["乙"], ids["戊"]
        self.adopt(bing, wu, 1900, 1950)
        self.adopt(yi, wu, 1920, 1980)
        result = service.query_chains([bing, yi], 1850, 2000)
        # 边界：1900、1920、1950、1980 → 5 段
        self.assertEqual([s["start_year"] for s in result["segments"]],
                         [1850, 1900, 1920, 1950, 1980])
        # 每段都给出两人的链
        for seg in result["segments"]:
            self.assertEqual(len(seg["chains"]), 2)

    def _build_ancestor_join_family(self):
        # 己-庚-辛 一支；壬-癸 另一支；丁 是中途才接入父链的祖先
        ids = {n: self.add(n) for n in ("己", "庚", "辛", "壬", "癸", "丁")}
        ji, geng, xin, ren, gui, ding = (
            ids["己"], ids["庚"], ids["辛"], ids["壬"], ids["癸"], ids["丁"])
        self.bio(geng, ji)
        self.bio(xin, geng)       # 辛→庚→己
        self.bio(gui, ren)
        self.bio(ding, gui)       # 丁→癸→壬
        return ids

    def test_13b_query_ancestor_joins_chain_midway_then_switches_branch(self):
        # 后辈（辛）本人在查询范围内没有任何过继，但其祖先乙（庚）中途过继，
        # 使另一位祖先丁先接入父链；丁在链上期间又改支。
        # 旧实现只看辛本人的过继边界，会把两次改支错误并成一段。
        ids = self._build_ancestor_join_family()
        ji, geng, xin, ren, gui, ding = (
            ids["己"], ids["庚"], ids["辛"], ids["壬"], ids["癸"], ids["丁"])
        # 庚 1900 年起过继给丁（丁自此接入辛的父链，开放年段）
        self.adopt(geng, ding, 1900, None)
        # 丁在链上期间改支：1940 年起过继给辛所在支系之外的人 → 宗支变壬
        self.adopt(ding, ren, 1940, None)

        result = service.query_chains([xin], 1850, 2000)
        # 三段：接入前 / 丁接入（丁链顶癸）/ 丁改支（链顶壬）
        self.assertEqual([(s["start_year"], s["end_year"]) for s in result["segments"]],
                         [(1850, 1900), (1900, 1940), (1940, 2000)])
        chain0 = result["segments"][0]["chains"][0]
        chain1 = result["segments"][1]["chains"][0]
        chain2 = result["segments"][2]["chains"][0]
        self.assertEqual(chain0["chain"], [xin, geng, ji])
        self.assertEqual(chain0["top_name"], "己")
        self.assertEqual(chain1["chain"], [xin, geng, ding, gui, ren])
        self.assertEqual(chain1["top_name"], "壬")
        self.assertEqual(chain2["chain"], [xin, geng, ding, ren])
        self.assertEqual(chain2["top_name"], "壬")

    def test_13c_query_ancestor_adoption_ending_midway_is_split(self):
        # 祖先的过继在查询范围内结束（止年回归生父链）同样必须分段。
        ids = self._build_ancestor_join_family()
        geng, xin, ding, ji = ids["庚"], ids["辛"], ids["丁"], ids["己"]
        self.adopt(geng, ding, 1900, 1960)
        result = service.query_chains([xin], 1850, 2000)
        self.assertEqual([(s["start_year"], s["end_year"]) for s in result["segments"]],
                         [(1850, 1900), (1900, 1960), (1960, 2000)])
        # 止年不含：1960 年起回到生父链
        self.assertEqual(result["segments"][2]["chains"][0]["chain"],
                         [xin, geng, ji])

    def test_13d_query_unrelated_branch_adoptions_add_no_segments(self):
        # 无关支系（从所选人物沿任何有效父边都不可达）多出的过继年段，
        # 不进入所查父链闭包，不应产生额外分段/重算。
        ids = self._build_ancestor_join_family()
        geng, xin, ji, ren = ids["庚"], ids["辛"], ids["己"], ids["壬"]
        # 无关人物在查询范围内密集改支
        self.adopt(ren, geng, 1910, 1920)
        self.adopt(ren, ji, 1930, 1970)
        self.adopt(ren, geng, 1980, None)
        result = service.query_chains([xin], 1850, 2000)
        self.assertEqual(len(result["segments"]), 1)
        self.assertEqual(result["segments"][0]["chains"][0]["chain"],
                         [xin, geng, ji])
        # 闭包本身也不含无关支系人物
        conn = self._conn()
        relevant = service.relevant_chain_persons(conn, [xin], 1850, 2000)
        conn.close()
        self.assertNotIn(ren, relevant)

    def test_13e_query_boundary_outside_range_ignored(self):
        # 完全落在查询范围外的祖先过继不产生边界，链在查询期内恒定。
        ids = self._build_ancestor_join_family()
        geng, xin, ding = ids["庚"], ids["辛"], ids["丁"]
        self.adopt(geng, ding, 1700, 1800)  # 止年恰为查询起年，不含
        result = service.query_chains([xin], 1800, 2000)
        self.assertEqual(len(result["segments"]), 1)

    # ---------- 快照隔离：查询期间写入不影响本次查谱 ----------

    def test_14_snapshot_query_ignores_concurrent_write(self):
        ids = self._build_family()
        bing, wu = ids["丙"], ids["戊"]
        writer = connect(self.db_path)
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "INSERT INTO adoption(person_id, father_id, start_year, end_year) VALUES (?, ?, ?, ?)",
            (bing, wu, 1900, 1950),
        )  # 不提交：核对/更正进行中
        # 另开连接做查询，只能看到开始查询时已保存的记载
        reader = connect(self.db_path)
        reader.execute("BEGIN")
        rows = reader.execute("SELECT COUNT(*) AS n FROM adoption").fetchone()
        self.assertEqual(rows["n"], 0)
        chain = ancestor_chain_at(reader, bing, 1920)
        self.assertNotIn(wu, chain)  # 未提交的过继不进入查谱结果
        reader.commit()
        reader.close()
        writer.commit()
        writer.close()
        # 提交后新查询可见
        reader2 = connect(self.db_path)
        self.assertEqual(get_father_at(reader2, bing, 1920), wu)
        reader2.close()

    def test_14b_write_saved_during_open_query_visible_only_next_query(self):
        # 查谱期间（只读快照持有中），另一连接仍可提交过继/生父记载；
        # 本次查谱不受影响，下次查谱必须反映新记载。
        ids = self._build_family()
        bing, wu = ids["丙"], ids["戊"]

        reader = connect(self.db_path)
        reader.execute("BEGIN")  # 查谱开始，建立快照
        before = ancestor_chain_at(reader, bing, 1920)
        self.assertNotIn(wu, before)

        # 查谱进行中，登记页照常保存一条过继
        self.adopt(bing, wu, 1900, 1950)

        # 同一快照仍只看到查询开始时已入账的谱
        self.assertNotIn(wu, ancestor_chain_at(reader, bing, 1920))
        reader.commit()  # 查谱结束

        # 下一次查谱反映新记载：过继中段宗支为丁
        result = service.query_chains([bing], 1850, 2000)
        self.assertEqual([(s["start_year"], s["end_year"]) for s in result["segments"]],
                         [(1850, 1900), (1900, 1950), (1950, 2000)])
        self.assertEqual(result["segments"][1]["chains"][0]["top_name"], "丁")

    # ---------- 网页端到端 ----------

    def test_15_web_pages_and_conflict_flash(self):
        client = self.app.test_client()
        r = client.get("/")
        self.assertEqual(r.status_code, 200)
        r = client.get("/query")
        self.assertEqual(r.status_code, 200)

        client.post("/persons", data={"name": "甲"})
        client.post("/persons", data={"name": "乙"})
        client.post("/bio-father", data={"person_id": "2", "father_id": "1"})
        client.post("/persons", data={"name": "丙"})
        client.post("/bio-father", data={"person_id": "3", "father_id": "2"})
        client.post("/persons", data={"name": "丁"})
        client.post("/persons", data={"name": "戊"})
        client.post("/bio-father", data={"person_id": "5", "father_id": "4"})

        # 登记过继
        r = client.post("/adoptions", data={
            "person_id": "3", "father_id": "5", "start_year": "1900", "end_year": "1950"})
        self.assertEqual(r.status_code, 302)
        # 重叠登记 → 页面闪报错，且库里仍只有一条
        r = client.post("/adoptions", data={
            "person_id": "3", "father_id": "4", "start_year": "1920", "end_year": "1980"})
        self.assertEqual(r.status_code, 302)
        with client.session_transaction() as sess:
            flashes = sess["_flashes"]
            self.assertTrue(any("1920" in m for _c, m in flashes))

        conn = self._conn()
        self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM adoption").fetchone()["n"], 1)
        conn.close()

        # 查询页：3 段、宗支随过继切换
        r = client.get("/query?person_id=3&start_year=1850&end_year=2000")
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        self.assertIn("共 3 段", body)
        self.assertIn("丁", body)  # 过继中链顶为丁
        self.assertIn("甲", body)  # 过继前后链顶为甲

        # 更正冲突退回：把唯一记载改成与自身规则冲突（止年<=起年）
        aid = self._conn().execute("SELECT id FROM adoption").fetchone()["id"]
        r = client.post(f"/adoptions/{aid}/update", data={
            "person_id": "3", "father_id": "5", "start_year": "1900", "end_year": "1800"})
        self.assertEqual(r.status_code, 302)
        row = self._conn().execute("SELECT * FROM adoption WHERE id=?", (aid,)).fetchone()
        self.assertEqual((row["start_year"], row["end_year"]), (1900, 1950))

        # 正常更正
        r = client.post(f"/adoptions/{aid}/update", data={
            "person_id": "3", "father_id": "5", "start_year": "1900", "end_year": "1940"})
        row = self._conn().execute("SELECT * FROM adoption WHERE id=?", (aid,)).fetchone()
        self.assertEqual(row["end_year"], 1940)

        # 删除
        r = client.post(f"/adoptions/{aid}/delete")
        self.assertEqual(self._conn().execute("SELECT COUNT(*) AS n FROM adoption").fetchone()["n"], 0)

    def test_16_health(self):
        self.assertEqual(self.app.test_client().get("/healthz").status_code, 200)

    # ---------- 辅助 ----------

    def _conn(self) -> sqlite3.Connection:
        return connect(self.db_path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
