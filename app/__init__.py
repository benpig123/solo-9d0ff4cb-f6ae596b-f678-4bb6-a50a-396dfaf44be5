"""Flask 构建页应用工厂与路由。

注意：构建状态保存在单进程内存中，部署时必须使用单 worker
（Docker Compose 中 gunicorn 已固定 --workers 1，多 worker 会各自维护独立状态）。
"""

from __future__ import annotations

import os
from flask import (
    Flask,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

from .manager import (
    BROKEN_CHOICES,
    IMPORT_BROKEN_CHOICES,
    PACKAGE_FORMATS,
    PACKAGE_FORMAT_LABELS,
    SLOW_CHOICES,
    STEP_LABELS,
    VERIFY,
    BuildManager,
)


def create_app(data_dir: str | None = None, initial_capacity: int | None = None) -> Flask:
    app = Flask(__name__)

    data_dir = data_dir or os.environ.get("CI_DATA_DIR", os.path.join(os.getcwd(), "data"))
    capacity = initial_capacity or int(os.environ.get("CI_WORKSTATIONS", "2"))
    manager = BuildManager(data_dir=data_dir, capacity=capacity)
    app.config["MANAGER"] = manager

    @app.get("/")
    def index():
        return render_template(
            "index.html",
            state=manager.snapshot(),
            step_labels=STEP_LABELS,
            slow_choices=SLOW_CHOICES,
            broken_choices=BROKEN_CHOICES,
            package_formats=PACKAGE_FORMATS,
            package_format_labels=PACKAGE_FORMAT_LABELS,
            import_broken_choices=IMPORT_BROKEN_CHOICES,
        )

    @app.post("/builds")
    def create_build():
        name = request.form.get("name", "")
        slow = request.form.get("slow", "none")
        broken = request.form.get("broken_module", "none")
        package_format = request.form.get("package_format", "source")
        import_broken = request.form.get("import_broken", "none")
        try:
            build = manager.submit_build(
                name=name,
                slow=slow,
                broken_module=broken,
                package_format=package_format,
                import_broken=import_broken,
            )
        except ValueError as exc:
            return render_template("error.html", message=str(exc)), 400
        return redirect(url_for("show_build", build_id=build.id))

    @app.post("/workstations")
    def update_workstations():
        raw = request.form.get("capacity", "")
        try:
            new_capacity = int(raw)
            manager.set_capacity(new_capacity)
        except (ValueError, RuntimeError) as exc:
            return render_template("error.html", message=str(exc)), 400
        return redirect(url_for("index"))

    @app.get("/builds/<build_id>")
    def show_build(build_id: str):
        build = manager.get_build(build_id)
        if build is None:
            abort(404)
        return render_template(
            "build.html",
            build=build.to_dict(),
            pool=manager.snapshot()["pool"],
            step_labels=STEP_LABELS,
        )

    @app.get("/builds/<build_id>/artifact")
    def download_artifact(build_id: str):
        build = manager.get_build(build_id)
        if build is None:
            abort(404)
        # 验包通过才开放下载：构建成功且 verify 步骤明确成功。
        verify_ok = build.steps[VERIFY].state == "success"
        if build.state != "success" or not verify_ok or not build.artifact_path:
            abort(404)
        if not os.path.isfile(build.artifact_path):
            abort(404)
        suffix = "_bytecode" if build.package_format == "bytecode" else ""
        return send_file(
            build.artifact_path,
            as_attachment=True,
            download_name=f"artifact_{build.id}{suffix}.zip",
        )

    @app.get("/api/state")
    def api_state():
        return jsonify(manager.snapshot())

    @app.get("/api/builds/<build_id>")
    def api_build(build_id: str):
        build = manager.get_build(build_id)
        if build is None:
            abort(404)
        return jsonify(build.to_dict())

    return app
