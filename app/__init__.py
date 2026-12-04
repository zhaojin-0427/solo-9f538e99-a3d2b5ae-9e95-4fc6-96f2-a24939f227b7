"""Flask 应用工厂。"""
import os

from flask import Flask

from . import db


def create_app(database_path: str | None = None) -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")
    app.config["DATABASE"] = database_path or os.environ.get(
        "DATABASE_PATH", os.path.join(app.instance_path, "genealogy.sqlite3")
    )

    os.makedirs(app.instance_path, exist_ok=True)

    db.init_app(app)
    db.init_schema(app.config["DATABASE"])

    from . import routes

    app.register_blueprint(routes.bp)
    app.add_url_rule("/", endpoint="index")

    @app.route("/healthz")
    def healthz():
        return "ok"

    return app
