"""世系核对核心领域逻辑。

年段约定：所有年段含起年、不含止年 [start, end)，end 为 None 表示至今。
任一年的父子关系都必须无环；登记/更正冲突时抛出 ConflictError，
并给出首个出错年份，调用方整体回滚，本次修改退回。

查询按年段边界分段，绝不逐年展开，可覆盖数百年。
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence

from .db import get_db


class ConflictError(Exception):
    """登记/更正冲突，message 面向用户，error_year 为首个出错年份（可 None）。"""

    def __init__(self, message: str, error_year: int | None = None):
        super().__init__(message)
        self.error_year = error_year


# ---------------------------------------------------------------- 读辅助

def get_bio_father(conn: sqlite3.Connection, person_id: int) -> int | None:
    row = conn.execute(
        "SELECT father_id FROM bio_father WHERE person_id = ?", (person_id,)
    ).fetchone()
    return row["father_id"] if row else None


def get_adoption_at(
    conn: sqlite3.Connection, person_id: int, year: int
) -> sqlite3.Row | None:
    """取某人在 year 年生效的过继年段（至多一条）。"""
    return conn.execute(
        """
        SELECT * FROM adoption
         WHERE person_id = ?
           AND start_year <= ?
           AND (end_year IS NULL OR ? < end_year)
        """,
        (person_id, year, year),
    ).fetchone()


def get_father_at(
    conn: sqlite3.Connection, person_id: int, year: int
) -> int | None:
    """year 年的有效父亲：当年若在过继年段内取过继父，否则沿生父追溯。"""
    seg = get_adoption_at(conn, person_id, year)
    if seg is not None:
        return seg["father_id"]
    return get_bio_father(conn, person_id)


def ancestor_chain_at(conn: sqlite3.Connection, person_id: int, year: int) -> list[int]:
    """year 年的完整祖先链（含本人），链顶为最后一个元素（宗支）。

    数据已保证无环，这里仍加 visited 兜底，避免脏数据造成死循环。
    """
    chain: list[int] = []
    seen: set[int] = set()
    cur: int | None = person_id
    while cur is not None and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        cur = get_father_at(conn, cur, year)
    return chain


def adoption_boundaries(
    conn: sqlite3.Connection,
    person_ids: Iterable[int],
    lo: int,
    hi: int,
) -> list[int]:
    """取与 [lo, hi) 相关的过继起/止年（去重排序，且落在 (lo, hi] 内）。

    只有这些边界会改变某人的祖先链，段内链恒定，无需逐年展开。
    person_ids 必须覆盖查询期内可能出现在任何所查祖先链上的人物，
    否则中途才接入父链的祖先（本人过继）其改支边界会被漏掉。
    """
    ids = list(person_ids)
    if not ids:
        return []
    bounds: set[int] = set()
    query = """
        SELECT start_year, end_year FROM adoption
         WHERE person_id IN ({ids})
           AND (end_year IS NULL OR end_year > ?)
           AND start_year < ?
    """.format(ids=",".join("?" for _ in ids))
    params = [*ids, lo, hi]
    for row in conn.execute(query, params):
        for val in (row["start_year"], row["end_year"]):
            if val is not None and lo < val <= hi:
                bounds.add(val)
    return sorted(bounds)


def relevant_chain_persons(
    conn: sqlite3.Connection,
    person_ids: Iterable[int],
    lo: int,
    hi: int,
) -> set[int]:
    """查询期内可能出现在任何所查人物祖先链上的全部人物。

    把“恒定的生父边”和“与 [lo, hi) 有交集的过继边”合并成一张并集父图，
    再从所选人物沿父边求可达闭包。即便某祖先是中途才靠过继接入父链，
    只要他在查询期内的某一刻在链上，就一定落在闭包里，其改支边界因此不会漏。
    与所查父链完全无关的支系到不了所选人物，其过继年段不进入闭包，
    也就不会增加分段重算次数。

    并集图可能含环（不同年份合法、合并后才成环），用 visited 兜底，
    避免脏数据或合并边造成死循环。
    """
    relevant: set[int] = set()
    stack = list(person_ids)
    bio_sql = "SELECT father_id FROM bio_father WHERE person_id = ?"
    adopt_sql = """
        SELECT father_id FROM adoption
         WHERE person_id = ?
           AND (end_year IS NULL OR end_year > ?)
           AND start_year < ?
    """
    while stack:
        cur = stack.pop()
        if cur in relevant:
            continue
        relevant.add(cur)
        row = conn.execute(bio_sql, (cur,)).fetchone()
        if row is not None:
            stack.append(row["father_id"])
        for r in conn.execute(adopt_sql, (cur, lo, hi)):
            stack.append(r["father_id"])
    return relevant


def split_years(lo: int, hi: int, boundaries: Sequence[int]) -> list[int]:
    """按边界把 [lo, hi) 切成若干段，返回每段的代表年（段首年）。"""
    reps = [lo]
    reps.extend(b for b in boundaries if lo < b < hi)
    return reps


# ---------------------------------------------------------------- 无环校验

def _reaches(
    conn: sqlite3.Connection,
    start: int,
    target: int,
    year: int,
    override_child: int,
    override_father: int | None,
) -> bool:
    """从 start 沿 year 年的有效父亲链能否到达 target。

    override_child 的父亲临时按 override_father 计算（尚未保存的修改）。
    """
    seen: set[int] = set()
    cur: int | None = start
    while cur is not None:
        if cur == target:
            return True
        if cur in seen:  # 既有数据理论上无环，兜底
            return False
        seen.add(cur)
        if cur == override_child:
            cur = override_father
        else:
            cur = get_father_at(conn, cur, year)
    return False


def _all_adoption_boundaries(conn: sqlite3.Connection) -> list[int]:
    rows = conn.execute("SELECT start_year, end_year FROM adoption").fetchall()
    return sorted({v for r in rows for v in (r["start_year"], r["end_year"]) if v is not None})


def _years_to_check(
    conn: sqlite3.Connection, seg_start: int, seg_end: int | None
) -> list[int]:
    """过继年段 [seg_start, seg_end) 内需要抽样无环的年份：
    取全局过继边界所切各段的段首年（段内任何人的父亲都不变）。"""
    bounds = _all_adoption_boundaries(conn)
    if seg_end is None:
        clipped = [b for b in bounds if b > seg_start]
        return split_years(seg_start, clipped[-1] + 1 if clipped else seg_start + 1, clipped)
    clipped = [b for b in bounds if seg_start < b < seg_end]
    return split_years(seg_start, seg_end, clipped)


def _bio_years_to_check(
    conn: sqlite3.Connection, person_id: int
) -> list[int]:
    """改生父后需要抽样的年份。

    别人的过继段也可能让环在中途才出现，所以按全局过继边界把年份轴切段，
    段内任何人的有效父亲都不变；再剔除该人本人正在过继的段
    （过继年间其生父边不生效，无需校验）。
    """
    bounds = _all_adoption_boundaries(conn)
    # 候选代表年：最早边界之前、各边界点、最晚边界之后各取一个
    candidates: list[int] = []
    if bounds:
        candidates.append(bounds[0] - 1)
        candidates.extend(bounds)
        candidates.append(bounds[-1] + 1)
    else:
        candidates.append(0)

    years: list[int] = []
    for year in candidates:
        if get_adoption_at(conn, person_id, year) is None:
            years.append(year)
    return years or [bounds[0] if bounds else 0]


def _check_adoption_cycle(
    conn: sqlite3.Connection,
    person_id: int,
    father_id: int,
    seg_start: int,
    seg_end: int | None,
) -> None:
    for year in _years_to_check(conn, seg_start, seg_end):
        if _reaches(conn, father_id, person_id, year, person_id, father_id):
            raise ConflictError(
                f"该过继会在 {year} 年形成父子环（过继父的祖先链中包含被过继者本人），"
                "本次修改已退回。",
                error_year=year,
            )


def _check_bio_cycle(
    conn: sqlite3.Connection, person_id: int, father_id: int
) -> None:
    for year in _bio_years_to_check(conn, person_id):
        if _reaches(conn, father_id, person_id, year, person_id, father_id):
            raise ConflictError(
                f"该生父关系会在 {year} 年形成父子环，本次修改已退回。",
                error_year=year,
            )


# ---------------------------------------------------------------- 校验

def _check_year_order(start_year: int, end_year: int | None) -> None:
    if end_year is not None and not start_year < end_year:
        raise ConflictError("止年必须大于起年（年段含起年、不含止年）。")


def _require_person(conn: sqlite3.Connection, person_id: int) -> None:
    if conn.execute("SELECT 1 FROM person WHERE id = ?", (person_id,)).fetchone() is None:
        raise ConflictError(f"人物 id={person_id} 不存在。")


def _validate_adoption(
    conn: sqlite3.Connection,
    person_id: int,
    father_id: int,
    start_year: int,
    end_year: int | None,
    exclude_id: int | None = None,
) -> None:
    _check_year_order(start_year, end_year)
    _require_person(conn, person_id)
    _require_person(conn, father_id)
    if person_id == father_id:
        raise ConflictError("过继父不能是本人。")

    # 同一人的过继年段不得重叠（含起不含止；NULL 止年视为 +∞）
    rows = conn.execute(
        "SELECT * FROM adoption WHERE person_id = ? ORDER BY start_year",
        (person_id,),
    ).fetchall()
    for row in rows:
        if exclude_id is not None and row["id"] == exclude_id:
            continue
        r_start, r_end = row["start_year"], row["end_year"]
        overlap = start_year < (r_end if r_end is not None else float("inf")) and \
            r_start < (end_year if end_year is not None else float("inf"))
        if overlap:
            raise ConflictError(
                f"与该人已有的过继年段 [{r_start}, {r_end if r_end is not None else '至今'}) "
                f"重叠，首个冲突年份为 {max(start_year, r_start)} 年，本次修改已退回。",
                error_year=max(start_year, r_start),
            )

    _check_adoption_cycle(conn, person_id, father_id, start_year, end_year)


# ---------------------------------------------------------------- 写操作

def _begin_immediate(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")


def add_person(name: str) -> int:
    name = (name or "").strip()
    if not name:
        raise ConflictError("人物姓名不能为空。")
    conn = get_db()
    _begin_immediate(conn)
    try:
        cur = conn.execute("INSERT INTO person(name) VALUES (?)", (name,))
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise ConflictError(f"姓名「{name}」已存在。") from exc
    except Exception:
        conn.rollback()
        raise


def set_bio_father(person_id: int, father_id: int | None) -> None:
    """登记/更正生父；father_id 为 None 表示生父未详（清空）。"""
    conn = get_db()
    _begin_immediate(conn)
    try:
        _require_person(conn, person_id)
        if father_id is not None:
            _require_person(conn, father_id)
            if person_id == father_id:
                raise ConflictError("生父不能是本人。")
            # 仅在确实设置生父时做无环校验；清空不产生边
            _check_bio_cycle(conn, person_id, father_id)
        if father_id is None:
            conn.execute("DELETE FROM bio_father WHERE person_id = ?", (person_id,))
        else:
            conn.execute(
                """
                INSERT INTO bio_father(person_id, father_id) VALUES (?, ?)
                ON CONFLICT(person_id) DO UPDATE SET father_id = excluded.father_id
                """,
                (person_id, father_id),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def add_adoption(
    person_id: int, father_id: int, start_year: int, end_year: int | None
) -> int:
    conn = get_db()
    _begin_immediate(conn)
    try:
        _validate_adoption(conn, person_id, father_id, start_year, end_year)
        cur = conn.execute(
            "INSERT INTO adoption(person_id, father_id, start_year, end_year) VALUES (?, ?, ?, ?)",
            (person_id, father_id, start_year, end_year),
        )
        conn.commit()
        return cur.lastrowid
    except Exception:
        conn.rollback()
        raise


def update_adoption(
    adoption_id: int,
    person_id: int,
    father_id: int,
    start_year: int,
    end_year: int | None,
) -> None:
    """更正过继记载：先删旧记录再按新值整体校验，冲突则回滚（修改退回）。"""
    conn = get_db()
    _begin_immediate(conn)
    try:
        old = conn.execute("SELECT * FROM adoption WHERE id = ?", (adoption_id,)).fetchone()
        if old is None:
            raise ConflictError(f"过继记载 id={adoption_id} 不存在。")
        conn.execute("DELETE FROM adoption WHERE id = ?", (adoption_id,))
        try:
            _validate_adoption(
                conn, person_id, father_id, start_year, end_year, exclude_id=adoption_id
            )
        except ConflictError:
            # 恢复旧记载，保证本次修改完全退回
            conn.execute(
                "INSERT INTO adoption(id, person_id, father_id, start_year, end_year) "
                "VALUES (?, ?, ?, ?, ?)",
                (old["id"], old["person_id"], old["father_id"], old["start_year"], old["end_year"]),
            )
            raise
        conn.execute(
            "INSERT INTO adoption(id, person_id, father_id, start_year, end_year) "
            "VALUES (?, ?, ?, ?, ?)",
            (adoption_id, person_id, father_id, start_year, end_year),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def delete_adoption(adoption_id: int) -> None:
    conn = get_db()
    _begin_immediate(conn)
    try:
        cur = conn.execute("DELETE FROM adoption WHERE id = ?", (adoption_id,))
        if cur.rowcount == 0:
            raise ConflictError(f"过继记载 id={adoption_id} 不存在。")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ---------------------------------------------------------------- 查询

def query_chains(
    person_ids: Sequence[int], start_year: int, end_year: int
) -> dict:
    """按各人祖先链的实际变化分段，返回每段完整链与链顶人物（宗支）。

    边界不只取自所选人物本人：先沿生父边与查询期内有效的过继边求并集父图闭包，
    把中途才接入父链的祖先也纳入，再取闭包内人物的过继边界切年。
    相邻两段若每位所选人物的链都没变，则合并为一段。

    单次查询在一个只读事务快照上完成，只使用查询开始时已保存的完整记载；
    核对/更正期间的未提交改动不会进入结果。
    """
    if not person_ids:
        raise ConflictError("请至少选择一位人物。")
    if not start_year < end_year:
        raise ConflictError("查询止年必须大于起年。")

    conn = get_db()
    conn.execute("BEGIN")  # 开启只读快照事务，提交前读到的都是同一版本
    try:
        for pid in person_ids:
            _require_person(conn, pid)

        # 先求查询期内可能出现在任何所查父链上的人物闭包（含中途接入的祖先），
        # 只取这些人物的过继边界：无关支系的过继不增加重算次数。
        relevant = relevant_chain_persons(conn, person_ids, start_year, end_year)
        bounds = adoption_boundaries(conn, relevant, start_year, end_year)
        reps = split_years(start_year, end_year, bounds)

        # 两遍：先算每段签名，再合并相邻且全员链未变化的段
        computed: list[dict] = []
        for rep in reps:
            chains = {pid: ancestor_chain_at(conn, pid, rep) for pid in person_ids}
            sig = tuple(tuple(chains[pid]) for pid in person_ids)
            computed.append({"rep": rep, "chains": chains, "sig": sig})

        segments: list[dict] = []
        for item in computed:
            rep, sig = item["rep"], item["sig"]
            if segments and segments[-1]["sig"] == sig:
                # 与前一段链完全相同：跳过该代表年，前一段止年在下方统一计算
                continue
            segments.append(
                {
                    "start_year": rep,
                    "sig": sig,
                    "chains": item["chains"],
                }
            )
        for idx, seg in enumerate(segments):
            seg["end_year"] = segments[idx + 1]["start_year"] if idx + 1 < len(segments) else end_year

        # 链顶（宗支）= 每人链的最后一个元素；姓名取全量人物以覆盖链上祖先
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM person")}
        result = {
            "start_year": start_year,
            "end_year": end_year,
            "person_ids": list(person_ids),
            "names": names,
            "segments": [
                {
                    "start_year": s["start_year"],
                    "end_year": s["end_year"],
                    "chains": [
                        {
                            "person_id": pid,
                            "chain": s["chains"][pid],
                            "top_id": s["chains"][pid][-1],
                            "top_name": names[s["chains"][pid][-1]],
                        }
                        for pid in person_ids
                    ],
                }
                for s in segments
            ],
        }
        conn.commit()  # 结束快照事务
        return result
    except Exception:
        conn.rollback()
        raise
