"""网页路由：人物/生父录入、过继登记与更正、世系分段查询。"""
from flask import Blueprint, flash, redirect, render_template, request, url_for

from . import service
from .db import get_db
from .service import ConflictError

bp = Blueprint("genealogy", __name__)


def _parse_int(value: str, field: str, required: bool = True) -> int | None:
    value = (value or "").strip()
    if not value:
        if required:
            raise ConflictError(f"{field}不能为空。")
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise ConflictError(f"{field}必须是整数年份。") from exc


def _list_persons():
    return get_db().execute("SELECT * FROM person ORDER BY id").fetchall()


def _list_adoptions():
    return get_db().execute(
        """
        SELECT a.*, p.name AS person_name, f.name AS father_name
          FROM adoption a
          JOIN person p ON p.id = a.person_id
          JOIN person f ON f.id = a.father_id
         ORDER BY a.person_id, a.start_year, a.id
        """
    ).fetchall()


def _list_bio():
    return get_db().execute(
        """
        SELECT b.*, p.name AS person_name, f.name AS father_name
          FROM bio_father b
          JOIN person p ON p.id = b.person_id
          JOIN person f ON f.id = b.father_id
         ORDER BY b.person_id
        """
    ).fetchall()


@bp.route("/")
def index():
    return render_template(
        "index.html",
        persons=_list_persons(),
        bio_rows=_list_bio(),
        adoptions=_list_adoptions(),
    )


@bp.route("/persons", methods=["POST"])
def create_person():
    try:
        pid = service.add_person(request.form.get("name", ""))
        flash(f"已录入人物（id={pid}）。", "ok")
    except ConflictError as exc:
        flash(str(exc), "err")
    return redirect(url_for("index"))


@bp.route("/bio-father", methods=["POST"])
def update_bio_father():
    try:
        person_id = _parse_int(request.form.get("person_id"), "人物")
        raw_father = request.form.get("father_id", "").strip()
        father_id = int(raw_father) if raw_father else None
        service.set_bio_father(person_id, father_id)
        flash("生父记载已保存。" if father_id is not None else "已登记为生父未详（清空生父）。", "ok")
    except ConflictError as exc:
        flash(str(exc), "err")
    return redirect(url_for("index"))


@bp.route("/adoptions", methods=["POST"])
def create_adoption():
    try:
        person_id = _parse_int(request.form.get("person_id"), "被过继人")
        father_id = _parse_int(request.form.get("father_id"), "过继父亲")
        start_year = _parse_int(request.form.get("start_year"), "起年")
        end_year = _parse_int(request.form.get("end_year"), "止年", required=False)
        aid = service.add_adoption(person_id, father_id, start_year, end_year)
        flash(f"过继年段已登记（id={aid}）。", "ok")
    except ConflictError as exc:
        flash(str(exc), "err")
    return redirect(url_for("index"))


@bp.route("/adoptions/<int:adoption_id>/update", methods=["POST"])
def edit_adoption(adoption_id: int):
    try:
        person_id = _parse_int(request.form.get("person_id"), "被过继人")
        father_id = _parse_int(request.form.get("father_id"), "过继父亲")
        start_year = _parse_int(request.form.get("start_year"), "起年")
        end_year = _parse_int(request.form.get("end_year"), "止年", required=False)
        service.update_adoption(adoption_id, person_id, father_id, start_year, end_year)
        flash("过继记载已更正。", "ok")
    except ConflictError as exc:
        flash(str(exc), "err")
    return redirect(url_for("index"))


@bp.route("/adoptions/<int:adoption_id>/delete", methods=["POST"])
def remove_adoption(adoption_id: int):
    try:
        service.delete_adoption(adoption_id)
        flash("过继记载已删除。", "ok")
    except ConflictError as exc:
        flash(str(exc), "err")
    return redirect(url_for("index"))


@bp.route("/query")
def query():
    persons = _list_persons()
    result = None
    error = None
    person_ids_raw = request.args.getlist("person_id")
    start_raw = request.args.get("start_year", "").strip()
    end_raw = request.args.get("end_year", "").strip()

    if person_ids_raw and start_raw and end_raw:
        try:
            person_ids = [int(v) for v in person_ids_raw]
            start_year = int(start_raw)
            end_year = int(end_raw)
            result = service.query_chains(person_ids, start_year, end_year)
        except (ConflictError, ValueError) as exc:
            error = str(exc) if isinstance(exc, ConflictError) else "年份必须是整数。"

    selected = [int(v) for v in person_ids_raw if v.lstrip("-").isdigit()]
    return render_template(
        "query.html",
        persons=persons,
        result=result,
        error=error,
        selected=selected,
        start_year=start_raw,
        end_year=end_raw,
    )
