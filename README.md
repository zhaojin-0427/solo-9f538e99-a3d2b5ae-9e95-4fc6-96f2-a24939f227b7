# 村志 · 世系核对页

用 Flask + SQLite 做的过继前后宗支核对工具，Docker Compose 启动后从网页操作。

## 业务规则

- **生父表无环**：先录入人物，再登记生父；生父未详可留空（可随时清空）。
- **过继年段**：登记/更正过继父亲及起止年，年段一律 **含起年、不含止年** `[start, end)`，止年留空表示至今。
- **同一人的过继年段不得重叠**（边界相接，如前段止年=后段起年，允许）。
- **有效父亲**：某年若处于过继年段内取过继父，否则沿生父追溯。
- **任一年有效的父子关系都必须无环**：登记/更正时按全局过继边界分段抽样校验；
  一旦冲突，报**首个出错年份**，本次修改整体回滚退回（更正时恢复旧记载）。
- **分段查询**：选多个人物和起止年，按各人祖先链的**实际变化**分段，
  列出每段每个人的完整祖先链及链顶人物（宗支）；相邻且链无变化的段自动合并。
  段数只取决于过继边界数，**不逐年展开**，跨数百年也一样快。
- **查原谱不受核对干扰**：SQLite WAL + 只读快照事务，单次查询只用
  *开始查询时已保存的完整记载*，期间他人未提交/新提交的更正都不影响本次结果。

## 启动（Docker Compose）

```bash
docker compose up --build
# 浏览器打开 http://localhost:5000
```

数据库保存在命名卷 `genealogy-data`（容器内 `/data/genealogy.sqlite3`），重建容器不丢记载。

## 本地不使用 Docker 运行

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
DATABASE_PATH=./instance/genealogy.sqlite3 python wsgi.py
# 或 gunicorn --bind 0.0.0.0:5000 wsgi:app
```

## 自测

```bash
python -m unittest discover -s tests -v
```

覆盖：无环生父/生父未详、过继切换与止年回归、开放年段、年段重叠报首个冲突年并退回、
过继/生父成环（含他人过继导致环在中途才出现）报首个出错年、更正冲突整体回滚、
分段查询与宗支、数百年不逐年展开、多人交错边界、WAL 快照隔离、网页端到端。

## 目录

```
app/
  __init__.py    应用工厂
  db.py          SQLite 连接、WAL、表结构
  service.py     领域逻辑：有效父亲、无环校验、首个出错年、分段查询
  routes.py      网页路由
  templates/     登记页 / 查询页
  static/        样式
tests/           自测
Dockerfile  docker-compose.yml  wsgi.py  requirements.txt
```
