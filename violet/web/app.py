"""Channel-agnostic Flask app factory for Violet Control Center.

Decouples the HTTP control plane from WeChat's ``ILinkClient``: ``client`` is
now completely optional so Violet can boot and run QQ-only (or Telegram-only)
without instantiating a WeChat client.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Callable

from flask import Flask, Response, jsonify, redirect, request

from ai.settings import env_bool, env_str

if TYPE_CHECKING:
    from ai.agents.base_agent import BaseAgent
    from ai.chat import VioletDatabase
    from ai.proactive_scheduler import ProactiveScheduler
    from wx_ilink_py.client import ILinkClient


def _asset_dirs() -> tuple[str, str]:
    web_dir = os.path.dirname(os.path.abspath(__file__))
    web_tpl = os.path.join(web_dir, "templates")
    web_static = os.path.join(web_dir, "static")
    if os.path.isfile(os.path.join(web_tpl, "control.html")):
        return web_tpl, web_static
    legacy_dir = os.path.join(os.path.dirname(web_dir), "wx_ilink_py")
    return os.path.join(legacy_dir, "templates"), os.path.join(legacy_dir, "static")


def create_app(
    client: "ILinkClient | None" = None,
    violetdb: "VioletDatabase | None" = None,
    proactive_scheduler: "ProactiveScheduler | None" = None,
    all_agents: "list[BaseAgent] | None" = None,
    reload_debug_mode: "Callable | None" = None,
    extra_reload_hooks: "list[Callable] | None" = None,
    runtime=None,
    admin_token: str | None = None,
    data_dir: str | None = None,
) -> Flask:
    """Create and return the configured Violet Flask application.

    ``client`` (WeChat ILinkClient) is optional: when omitted, WeChat login
    endpoints report ``enabled=False`` and every other channel (QQ, Telegram,
    Control Center) operates normally.
    """
    from wx_ilink_py.auth import install_auth, resolve_admin_token

    tpl_dir, static_dir = _asset_dirs()
    app = Flask(
        "violet",
        template_folder=tpl_dir,
        static_folder=static_dir,
        static_url_path="/static",
    )
    resolved_data_dir = data_dir or getattr(client, "data_dir", None) or env_str("VIOLET_DATA_DIR", "./data")
    if not admin_token:
        admin_token, _source = resolve_admin_token(resolved_data_dir)
    install_auth(app, admin_token, resolved_data_dir)

    def _status() -> dict:
        if client is not None:
            state = dict(client.get_status())
        else:
            state = {"logged_in": False, "enabled": False, "login_mode": "disabled"}
        if runtime is not None:
            try:
                state["queue_size"] = int(runtime.turn_queue.unfinished_tasks)
            except Exception:  # noqa: BLE001
                pass
        return state

    @app.get("/")
    def index() -> Response:
        return redirect("/control")

    @app.get("/memories")
    def memories_page() -> Response:
        return redirect("/control#memories")

    @app.get("/api/status")
    def api_status() -> Response:
        return jsonify(_status())

    @app.get("/api/memories")
    def api_memories() -> Response:
        if not violetdb:
            return jsonify({"error": "violetdb not configured"}), 503
        import json as _json

        recent_msgs = violetdb.get_recent_messages(limit=50)
        msg_stats = violetdb.get_message_stats()
        tasks = violetdb.list_task_sessions(limit=30)
        active_task = violetdb.get_active_task_session()
        core_mems = violetdb.list_core_memories(limit=100)
        core_cats = list({m["category"] for m in core_mems})
        event_mems = violetdb.list_event_memories(limit=100)
        event_status_counts: dict = {}
        for em in event_mems:
            s = em.get("status", "unknown")
            event_status_counts[s] = event_status_counts.get(s, 0) + 1
        proactive_evts = violetdb.fetch_all(
            "SELECT * FROM proactive_events ORDER BY created_at DESC LIMIT 30"
        )
        for pe in proactive_evts:
            try:
                pe["decision"] = _json.loads(pe["decision"]) if pe.get("decision") else None
            except Exception:  # noqa: BLE001
                pass
            try:
                pe["sent_messages"] = _json.loads(pe["sent_messages"]) if pe.get("sent_messages") else []
            except Exception:  # noqa: BLE001
                pe["sent_messages"] = []
        ps_rows = violetdb.fetch_all("SELECT key, value, updated_at FROM proactive_settings")
        proactive_settings = {r["key"]: r for r in ps_rows}

        return jsonify({
            "msg_stats": msg_stats,
            "recent_messages": recent_msgs,
            "active_task": active_task,
            "tasks": tasks,
            "core_memories": core_mems,
            "core_categories": sorted(core_cats),
            "event_memories": event_mems,
            "event_status_counts": event_status_counts,
            "proactive_events": proactive_evts,
            "proactive_settings": proactive_settings,
        })

    def reload_all() -> None:
        from ai.control_config import reload_env
        reload_env()
        if all_agents:
            for agent in all_agents:
                agent.reload()
        if proactive_scheduler:
            proactive_scheduler.reload()
        if reload_debug_mode:
            reload_debug_mode()
        for hook in (extra_reload_hooks or []):
            hook()

    @app.post("/reload-env")
    def trigger_reload_env() -> Response:
        reload_all()
        reloaded = [a.__class__.__name__ for a in (all_agents or [])]
        return jsonify({"status": "ok", "reloaded_agents": reloaded})

    @app.get("/proactive/status")
    def proactive_status() -> Response:
        if not proactive_scheduler:
            return jsonify({"error": "proactive_scheduler not configured"}), 503
        return jsonify(proactive_scheduler.status_snapshot())

    @app.post("/proactive/test")
    def proactive_test() -> Response:
        if not proactive_scheduler:
            return jsonify({"error": "proactive_scheduler not configured"}), 503
        payload = request.get_json(silent=True) or {}
        send = bool(payload.get("send", False))
        if send and not env_bool("VIOLET_ALLOW_MANUAL_PROACTIVE_SEND", False):
            return jsonify({
                "error": "manual proactive sending is disabled; set VIOLET_ALLOW_MANUAL_PROACTIVE_SEND=1 to allow it",
            }), 403
        event_context_patch = payload.get("event_context") or {}
        try:
            pipeline = proactive_scheduler.force_run(
                send=send,
                event_context_patch=event_context_patch,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 409
        return jsonify({
            "ok": True,
            "send": send,
            "event_id": pipeline.get("event_id"),
            "should_send": pipeline.get("should_send"),
            "chat_content": (pipeline.get("chat") or {}).get("content"),
            "error": pipeline.get("error"),
        })

    @app.post("/proactive/schedule-now")
    def proactive_schedule_now() -> Response:
        if not violetdb:
            return jsonify({"error": "violetdb not configured"}), 503
        violetdb.set_proactive_setting("next_proactive_at", violetdb.now())
        return jsonify({"ok": True, "next_proactive_at": violetdb.get_proactive_setting("next_proactive_at")})

    @app.post("/shutdown")
    def trigger_shutdown() -> Response:
        import signal
        os.kill(os.getpid(), signal.SIGTERM)
        return jsonify({"status": "shutting_down"})

    if violetdb is not None:
        from wx_ilink_py.profile_routes import register_profile_routes
        register_profile_routes(app, violetdb)
        from wx_ilink_py.persona_routes import register_persona_routes
        register_persona_routes(app, violetdb, all_agents=all_agents)
        from wx_ilink_py.web_routes import register_web_routes
        register_web_routes(app, violetdb)
        from wx_ilink_py.image_routes import register_image_routes
        register_image_routes(app, violetdb)
        from wx_ilink_py.ops_routes import register_ops_routes
        register_ops_routes(app, violetdb)
        from wx_ilink_py.control_routes import register_control_routes
        register_control_routes(app, violetdb, client=client, proactive_scheduler=proactive_scheduler,
                                all_agents=all_agents, runtime=runtime, reload_all=reload_all)
        from wx_ilink_py.schedule_routes import register_schedule_routes
        register_schedule_routes(app, violetdb)
        from wx_ilink_py.restart import register_restart_routes
        register_restart_routes(app)
        from wx_ilink_py.ops_page_routes import register_ops_page_routes
        register_ops_page_routes(app, client)
    if runtime is not None:
        from wx_ilink_py.channel_routes import register_channel_routes
        register_channel_routes(app, runtime)
    else:
        @app.get("/api/control/channels")
        def control_channels_empty() -> Response:
            return jsonify({"ok": True, "data": {"channels": []}})
    if violetdb is not None:
        from wx_ilink_py.qq_routes import register_qq_routes
        register_qq_routes(app, violetdb, runtime)
    from wx_ilink_py.setup_routes import register_setup_routes
    register_setup_routes(app, all_agents=all_agents, runtime=runtime)

    def _reload_agents() -> None:
        for agent in all_agents or []:
            agent.reload()
    from wx_ilink_py.mcp_routes import register_mcp_routes
    register_mcp_routes(app, reload_agents=_reload_agents)
    from wx_ilink_py.phone_mcp_routes import register_phone_mcp_routes
    register_phone_mcp_routes(app, reload_agents=_reload_agents)

    @app.get("/api/health")
    def api_health() -> Response:
        if runtime is None:
            return jsonify({"error": "runtime not configured"}), 503
        return jsonify(runtime.health())

    @app.get("/api/pipeline-status")
    def api_pipeline_status() -> Response:
        import ai.pipeline_state as _ps
        return jsonify(_ps.get_state())

    return app
