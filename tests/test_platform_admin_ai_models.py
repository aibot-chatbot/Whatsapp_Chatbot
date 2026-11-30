"""AI model management contracts at the admin API, runtime and database boundaries."""

import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest
import requests
from flask import Flask

from app.routes.platform_admin_routes import platform_admin_bp


ROOT = "/api/platform-admin/ai-models"
HEADERS = {"Authorization": "Bearer mocked-token"}
NEW = "openai/test-next"
CLAUDE = "anthropic/test-claude"
OLD = "openai/gpt-6-luna"
GEMINI = "google/gemini-3.8-flash"
PROPOSAL = [{"model_id": NEW, "label": " Next "}, {"model_id": CLAUDE, "label": "Claude"}]
SAVE = {"models": PROPOSAL, "reason": "Update plan lineup", "confirm_bot_moves": 0}


@pytest.fixture
def identity(monkeypatch):
    monkeypatch.setattr("app.decorators.auth_decorator.get_jwt_secret", lambda: "test-secret")
    monkeypatch.setattr("app.decorators.auth_decorator.jwt.decode", lambda *a, **kw: {"user_id": 7})
    monkeypatch.setattr("app.database.user_repository.get_user_by_id", lambda _: {
        "id": 7, "company_id": 12, "status": "active", "role": "member",
    })
    mapping = {"id": 3, "user_id": 7, "platform_role": "super_admin", "is_active": True, "modules": {}}
    monkeypatch.setattr("app.decorators.platform_admin_decorator.get_active_platform_admin_by_user_id",
                        lambda _: mapping)
    return mapping


@pytest.fixture
def client(identity):
    app = Flask(__name__)
    app.register_blueprint(platform_admin_bp)
    return app.test_client()


def test_exact_ai_model_routes_require_authenticated_requests(client):
    expected = {"/plans": "GET", "/openrouter-catalog": "GET",
                "/plans/<plan_code>/preview": "POST", "/plans/<plan_code>": "PUT"}
    rules = {rule.rule[len(ROOT):]: rule.methods - {"HEAD", "OPTIONS"}
             for rule in client.application.url_map.iter_rules() if rule.rule.startswith(ROOT + "/")}
    assert rules == {path: {method} for path, method in expected.items()}
    for path, method in expected.items():
        response = client.open(ROOT + path.replace("<plan_code>", "essential"), method=method)
        assert response.status_code == 401


@pytest.mark.parametrize("role,granted,expected", [
    ("super_admin", False, 200), ("admin", False, 403), ("admin", True, 200),
])
@pytest.mark.parametrize("method,path,service_name", [
    ("GET", "/plans", "get_plans"),
    ("GET", "/openrouter-catalog", "get_openrouter_catalog"),
    ("POST", "/plans/pro/preview", "preview_plan"),
    ("PUT", "/plans/pro", "save_plan"),
])
def test_all_endpoints_require_module(client, identity, monkeypatch, method, path, service_name,
                                      role, granted, expected):
    identity.update(platform_role=role, modules={"customers": True, "ai_models": granted})
    operation = Mock(return_value={"authorized": True})
    monkeypatch.setattr("app.services.ai_model_admin_service." + service_name, operation)
    response = client.open(ROOT + path, method=method, headers=HEADERS, json={})
    assert response.status_code == expected
    if expected == 403:
        assert response.json["code"] == "platform_module_access_denied"
        operation.assert_not_called()
    else:
        assert response.json == {"status": "success", "data": {"authorized": True}}
        operation.assert_called_once()


def catalog_item(model_id, created=10):
    return {"id": model_id, "name": model_id.split("/")[1], "context_length": 8000,
            "created": created, "pricing": {"prompt": "0.00000125", "completion": "0.000010"}}


def bot(bot_id, model, company=12):
    return {"id": bot_id, "company_id": company, "bot_name": f"Bot {bot_id}",
            "ai_provider": model.partition("/")[0], "model_name": model}


def lineup_row(model_id, label, order=0, plan="essential"):
    return {"model_id": model_id, "provider": model_id.partition("/")[0], "label": label,
            "plan_code": plan, "sort_order": order, "updated_by": 3, "updated_at": "2026-11-01T00:00:00Z"}


@pytest.fixture
def backend(monkeypatch):
    from app.database import ai_plan_model_repository as repo, platform_admin_repository as audit_repo
    from app.services import ai_model_admin_service as admin, model_catalog as runtime

    catalog = [catalog_item(NEW), catalog_item(CLAUDE)]
    response = Mock(status_code=200)
    response.json.return_value = {"data": catalog}
    get = Mock(return_value=response)
    monkeypatch.setattr(admin.requests, "get", get)
    monkeypatch.setattr(admin, "_catalog_cache", None)

    rows = Mock(return_value=[])
    bots = []
    monkeypatch.setattr(repo, "list_plan_models", rows)
    monkeypatch.setattr(repo, "list_active_bots", lambda: bots)
    monkeypatch.setattr(repo, "company_plan_codes", lambda _: {12: "essential", 13: "pro", 14: "free"})
    db = MagicMock()
    db.rpc.return_value.execute.return_value.data = 0
    db.table.return_value.insert.return_value.execute.return_value.data = [{"id": 42}]
    monkeypatch.setattr(repo.db, "supabase", db)
    monkeypatch.setattr(audit_repo, "supabase", db)
    runtime.invalidate_plan_lineup_cache()
    yield SimpleNamespace(catalog=catalog, get=get, bots=bots, rows=rows, db=db)
    # Restore the default snapshot even if a test simulated an unavailable database.
    rows.side_effect = None
    rows.return_value = []
    runtime.invalidate_plan_lineup_cache()
    runtime.get_plan_choices("essential")
    runtime.invalidate_plan_lineup_cache()


def assert_error(response, status, code):
    assert response.status_code == status, response.json
    assert response.json["status"] == "error"
    assert response.json["code"] == code
    assert response.json["message"]


def test_plans_show_default_source_trial_and_plan_scoped_counts(client, backend):
    backend.rows.return_value = [lineup_row(NEW, "Custom")]
    backend.bots.extend([bot(1, NEW), bot(2, NEW, 13), bot(3, OLD),
                         dict(bot(4, "deepseek-v4-flash", 14), ai_provider="deepseek")])
    response = client.get(ROOT + "/plans", headers=HEADERS)
    assert response.status_code == 200
    free, essential, advanced, pro = response.json["data"]["plans"]
    assert [p["plan_code"] for p in (free, essential, advanced, pro)] == ["free", "essential", "advanced", "pro"]
    assert free["editable"] is False and free["note"] == "7-day trial: fixed model, not on OpenRouter"
    assert free["models"] == [{"model_id": "deepseek-v4-flash", "label": "DeepSeek V4 Flash",
                               "provider": "deepseek", "tier": "economy", "is_default": True, "bot_count": 1}]
    assert essential["editable"] is True and essential["source"] == "database"
    assert (essential["updated_by"], essential["updated_at"]) == (3, "2026-11-01T00:00:00Z")
    assert essential["models"] == [{"model_id": NEW, "provider": "openai", "tier": "standard",
                                    "label": "Custom", "is_default": True, "bot_count": 1}]
    for plan in (advanced, pro):
        assert plan["source"] == "code_default" and plan["updated_at"] is None and plan["updated_by"] is None
        assert all(m["bot_count"] == 0 for m in plan["models"])


def test_catalog_filters_sorts_prices_and_expires_after_ten_minutes(client, backend, monkeypatch):
    from app.services import ai_model_admin_service as admin

    backend.catalog[:] = [catalog_item(NEW, 1), catalog_item(CLAUDE, 3), catalog_item("google/test", 2),
                          catalog_item("qwen/unavailable"), catalog_item("openai/test:free"),
                          dict(catalog_item("google/unpriced"), pricing={"prompt": "0.000002"})]
    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(admin, "monotonic", clock)
    url = ROOT + "/openrouter-catalog"
    result = client.get(url, headers=HEADERS).json["data"]
    assert [m["id"] for m in result["models"]] == [CLAUDE, "google/test", NEW]
    assert result["models"][0] == {
        "id": CLAUDE, "name": "test-claude", "provider": "anthropic", "created": 3, "context_length": 8000,
        "prompt_usd_per_million": 1.25, "completion_usd_per_million": 10.0,
    }
    datetime.fromisoformat(result["fetched_at"])
    assert backend.get.call_args.args == ("https://openrouter.ai/api/v1/models",)
    assert backend.get.call_args.kwargs["timeout"] == 10
    assert backend.get.call_args.kwargs["allow_redirects"] is False
    clock.return_value += 599
    assert client.get(url, headers=HEADERS).json["data"] == result
    backend.get.assert_called_once()
    clock.return_value += 2
    assert client.get(url, headers=HEADERS).status_code == 200
    assert backend.get.call_count == 2


@pytest.mark.parametrize("status", [201, 302])
def test_catalog_rejects_non_200_before_parsing_without_holding_cache_lock(client, backend, status):
    from app.services import ai_model_admin_service as admin

    response = Mock(status_code=status)

    def fetch(*args, **kwargs):
        assert not admin._catalog_lock.locked()
        return response

    backend.get.side_effect = fetch
    result = client.get(ROOT + "/openrouter-catalog", headers=HEADERS)
    assert_error(result, 503, "openrouter_catalog_unavailable")
    response.json.assert_not_called()


@pytest.mark.parametrize("method,path", [("GET", "/openrouter-catalog"), ("POST", "/plans/essential/preview"),
                                          ("PUT", "/plans/essential")])
def test_catalog_unavailable_blocks_validation_and_save(client, backend, method, path):
    backend.get.side_effect = requests.Timeout("private upstream response")
    response = client.open(ROOT + path, method=method, headers=HEADERS, json=SAVE)
    assert_error(response, 503, "openrouter_catalog_unavailable")
    assert response.json["message"] == "The OpenRouter model list is unavailable. Try again shortly."
    backend.db.rpc.assert_not_called()


@pytest.mark.parametrize("models", [
    None, [], [PROPOSAL[0], PROPOSAL[0]], [dict(PROPOSAL[0], model_id="openai/missing")],
    [dict(PROPOSAL[0], model_id="openai/A")], [dict(PROPOSAL[0], model_id="xai/grok")],
    [dict(PROPOSAL[0], label="  ")], [dict(PROPOSAL[0], label="x"*61)],
    [dict(PROPOSAL[0], label="A<B")], [dict(PROPOSAL[0], label="A>B")],
    [dict(PROPOSAL[0], label="test\ud800")],
])
def test_preview_rejects_invalid_lineups(client, backend, models):
    backend.catalog.extend([catalog_item("openai/A"), catalog_item("xai/grok")])
    response = client.post(ROOT + "/plans/essential/preview", headers=HEADERS, json={"models": models})
    assert_error(response, 400, "invalid_ai_models")
    backend.db.rpc.assert_not_called()


@pytest.mark.parametrize("count,status", [(6, 200), (7, 400)])
def test_lineup_size_boundary_with_distinct_listed_models(client, backend, count, status):
    models = [{"model_id": f"openai/test-{i}", "label": "x" * 60} for i in range(count)]
    backend.catalog[:] = [catalog_item(model["model_id"]) for model in models]
    response = client.post(ROOT + "/plans/pro/preview", headers=HEADERS, json={"models": models})
    assert response.status_code == status
    if status == 400:
        assert response.json["code"] == "invalid_ai_models"


@pytest.mark.parametrize("plan", ["free", "unknown"])
def test_trial_and_unknown_plans_cannot_be_edited(client, backend, plan):
    response = client.put(ROOT + "/plans/" + plan, headers=HEADERS, json=SAVE)
    assert_error(response, 404, "plan_not_editable")
    backend.db.rpc.assert_not_called()


@pytest.mark.parametrize("bad", [{"reason": " x "}, {"reason": "x"*501}, {"reason": "reason\x00text"},
                                 {"confirm_bot_moves": True},
                                 {"confirm_bot_moves": -1}, {"confirm_bot_moves": None}])
def test_save_requires_reason_and_move_count(client, backend, bad):
    response = client.put(ROOT + "/plans/essential", headers=HEADERS, json={**SAVE, **bad})
    assert_error(response, 400, "invalid_ai_models")
    backend.db.rpc.assert_not_called()


def test_preview_uses_proposed_brand_or_default_and_limits_list_only(client, backend):
    old_claude = "anthropic/old-claude"
    backend.rows.return_value = [lineup_row(GEMINI, "Gemini"), lineup_row(old_claude, "Previous Claude", 1)]
    backend.bots.extend([bot(1, old_claude), bot(2, GEMINI), bot(3, CLAUDE), bot(4, old_claude, 13)])
    backend.bots.extend(bot(i, GEMINI) for i in range(5, 55))
    response = client.post(ROOT + "/plans/essential/preview", headers=HEADERS, json={"models": PROPOSAL})
    assert response.status_code == 200, response.json
    result = response.json["data"]
    assert result["added"] == [NEW, CLAUDE] and result["removed"] == [GEMINI, old_claude]
    assert result["default_changed"] is True and result["bots_to_move"] == 52
    assert len(result["moves"]) == 50
    moves = {m["bot_id"]: m for m in result["moves"]}
    assert moves[1] == {"bot_id": 1, "company_id": 12, "bot_name": "Bot 1",
                        "from_model": old_claude, "to_model": CLAUDE}
    assert moves[2]["to_model"] == NEW
    assert not {3, 4}.intersection(moves)
    backend.db.rpc.assert_not_called()
    backend.db.table.assert_not_called()


def test_save_recounts_after_preview_and_refuses_stale_confirmation(client, backend):
    url = ROOT + "/plans/essential"
    preview = client.post(url + "/preview", headers=HEADERS, json={"models": PROPOSAL}).json["data"]
    assert preview["bots_to_move"] == 0
    backend.bots.append(bot(1, OLD))
    response = client.put(url, headers=HEADERS, json={**SAVE, "confirm_bot_moves": preview["bots_to_move"]})
    assert_error(response, 409, "bot_moves_changed")
    assert response.json["message"] == "Bots changed since the preview. Review the preview again."
    backend.db.rpc.assert_not_called()
    backend.db.table.assert_not_called()


def test_save_commits_ordered_lineup_and_all_moves_audits_and_refreshes_runtime(client, backend):
    from app.services import model_catalog as runtime

    assert runtime.default_model_for_plan("essential") == OLD
    backend.bots.extend(bot(i, GEMINI) for i in range(1, 53))
    persisted_rows = [lineup_row(NEW, "Next"), lineup_row(CLAUDE, "Claude", 1)]

    def commit():
        backend.rows.return_value = persisted_rows
        backend.bots[:] = [bot(i, NEW) for i in range(1, 53)]
        return SimpleNamespace(data=52)

    backend.db.rpc.return_value.execute.side_effect = commit
    response = client.put(ROOT + "/plans/essential", headers=HEADERS, json={**SAVE, "confirm_bot_moves": 52})
    assert response.status_code == 200, response.json
    result = response.json["data"]
    assert result["bots_moved"] == 52
    assert result["plan_code"] == "essential" and result["source"] == "database"
    assert [m["model_id"] for m in result["models"]] == [NEW, CLAUDE]
    assert result["models"][0]["label"] == "Next" and result["models"][0]["bot_count"] == 52
    assert [m["is_default"] for m in result["models"]] == [True, False]
    backend.rows.side_effect = RuntimeError("database unavailable after the save")
    assert runtime.default_model_for_plan("essential") == NEW
    assert runtime.validate_plan_selection("openai", NEW, SimpleNamespace(access_state="essential")) == ("openai", NEW)
    backend.db.rpc.assert_called_once()
    rpc, params = backend.db.rpc.call_args.args
    assert rpc == "apply_ai_plan_lineup" and (params["p_actor"], params["p_plan"]) == (3, "essential")
    assert params["p_models"] == [{"model_id": NEW, "label": "Next"}, {"model_id": CLAUDE, "label": "Claude"}]
    assert [(m["bot_id"], m["company_id"], m["provider"], m["model"]) for m in params["p_moves"]] == [
        (i, 12, "openai", NEW) for i in range(1, 53)
    ]
    assert params["p_reason"] == "Update plan lineup"
    assert params["p_added"] == [NEW, CLAUDE] and params["p_removed"] == [OLD, GEMINI]
    assert params["p_default"] == NEW and params["p_bots_moved"] == 52
    assert params["p_previous_ids"] == []
    backend.db.table.assert_not_called()


def test_rpc_concurrency_conflict_returns_new_preview_required(client, backend):
    from postgrest.exceptions import APIError

    backend.rows.return_value = [lineup_row(NEW, "Other plan", plan="advanced"),
                                 lineup_row(CLAUDE, "First"), lineup_row(OLD, "Second", 1)]
    backend.db.rpc.return_value.execute.side_effect = APIError({
        "code": "40001", "message": "snapshot changed", "details": "", "hint": "",
    })
    response = client.put(ROOT + "/plans/essential", headers=HEADERS, json=SAVE)
    assert_error(response, 409, "bot_moves_changed")
    assert backend.db.rpc.call_args.args[1]["p_previous_ids"] == [CLAUDE, OLD]
    backend.db.table.assert_not_called()


def test_save_seeds_committed_models_even_if_immediate_readback_fails(client, backend, monkeypatch):
    from app.services import model_catalog as runtime

    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(runtime, "monotonic", clock)
    other_plan = lineup_row("google/test-pro", "Pro", plan="pro")
    assert runtime.default_model_for_plan("essential") == OLD
    observed_during_readback = []

    def read():
        if backend.rows.call_count == 2:
            return [other_plan]
        observed_during_readback.append(runtime.default_model_for_plan("essential"))
        raise RuntimeError("readback unavailable")

    backend.rows.side_effect = read
    response = client.put(ROOT + "/plans/essential", headers=HEADERS, json=SAVE)
    assert response.status_code == 200, response.json
    data = response.json["data"]
    assert data["source"] == "database" and data["updated_by"] == 3 and data["updated_at"] is None
    assert [m["model_id"] for m in data["models"]] == [NEW, CLAUDE]
    assert runtime.default_model_for_plan("essential") == NEW
    assert runtime.default_model_for_plan("pro") == "google/test-pro"
    assert observed_during_readback == [NEW]
    assert backend.rows.call_count == 3
    backend.rows.side_effect = None
    backend.rows.return_value = [lineup_row(CLAUDE, "Subsequent change")]
    clock.return_value += 5
    assert runtime.default_model_for_plan("essential") == CLAUDE


def test_save_returns_confirmed_result_if_followup_count_unavailable(client, backend, monkeypatch):
    from app.database import ai_plan_model_repository as repo

    monkeypatch.setattr(repo, "list_active_bots", Mock(side_effect=[
        [bot(1, OLD)], RuntimeError("bot counts unavailable"),
    ]))
    backend.db.rpc.return_value.execute.return_value.data = 1
    backend.rows.side_effect = [[], [lineup_row(NEW, "Next"), lineup_row(CLAUDE, "Claude", 1)]]
    response = client.put(ROOT + "/plans/essential", headers=HEADERS, json={**SAVE, "confirm_bot_moves": 1})
    assert response.status_code == 200, response.json
    result = response.json["data"]
    assert result["bots_moved"] == 1 and result["models"][0]["model_id"] == NEW
    backend.db.rpc.assert_called_once()
    backend.db.table.assert_not_called()


def test_audit_events_show_bounded_model_changes_only_for_plan_updates(client, backend, monkeypatch):
    from app.database import platform_admin_repository as audit_repo

    metadata = {"plan": "essential", "added": [NEW, {"private": "omit"}, "x" * 1000, CLAUDE],
                "removed": [f"google/model-{i}" for i in range(8)], "default": NEW, "bots_moved": 52,
                "reason": "Update plan lineup", "outcome": "success", "raw_payload": "omit"}
    rows = [{"action": action, "metadata": metadata}
            for action in ("ai_models.plan_updated", "platform_admin.company.read")]
    monkeypatch.setattr(audit_repo, "list_platform_admin_audit_events_for_platform_admin",
                        lambda **kwargs: (rows, len(rows)))
    response = client.get("/api/platform-admin/audit-events", headers=HEADERS)
    assert response.status_code == 200, response.json
    model_event, other_event = response.json["data"]["audit_events"]
    assert model_event["metadata"] == {
        "plan": "essential", "added": [NEW, CLAUDE], "removed": metadata["removed"][:6],
        "default": NEW, "bots_moved": 52, "reason": "Update plan lineup", "outcome": "success",
    }
    assert other_event["metadata"] == {"outcome": "success"}


def test_repository_pages_active_bots_and_current_company_subscriptions(monkeypatch):
    import httpx
    from postgrest import SyncPostgrestClient
    from app.database import ai_plan_model_repository as repo

    bots = [bot(i + 1, OLD) for i in range(3)]
    subscriptions = [{"company_id": 12, "plan_id": 4}, {"company_id": 12, "plan_id": 2},
                     {"company_id": 13, "plan_id": 3}]
    lookup = Mock(side_effect={3: {"code": "advanced"}, 4: {"code": " Pro "}}.get)
    monkeypatch.setattr(repo, "get_plan_by_id", lookup)

    def respond(request):
        params = request.url.params
        # Calling range twice on the same PostgREST builder appends a second offset/limit.
        assert len(params.get_list("offset")) == 1 and params.get_list("limit") == ["2"]
        offset = int(params["offset"])
        if request.url.path.endswith("/chatbots"):
            assert params["deleted_at"] == "is.null" and params["status"] == "neq.archived"
            assert params["order"].startswith("id.asc")
            rows = bots
        else:
            assert request.url.path.endswith("/company_subscriptions")
            assert params["status"] == "in.(trialing,active,past_due)" and params["company_id"] == "in.(12,13)"
            assert params["order"].startswith("created_at.desc") and "id.desc" in params["order"]
            rows = subscriptions
        return httpx.Response(200, json=rows[offset:offset + 2])

    monkeypatch.setattr(repo, "_PAGE_SIZE", 2)
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        client = SyncPostgrestClient("https://test.invalid/rest/v1", http_client=http)
        monkeypatch.setattr(repo.db, "supabase", client)
        assert repo.list_active_bots() == bots
        assert repo.company_plan_codes([12, 13]) == {12: "pro", 13: "advanced"}
        assert sorted(call.args[0] for call in lookup.call_args_list) == [3, 4]


def test_runtime_empty_table_uses_code_defaults_and_caches_read(backend):
    from app.services import model_catalog as runtime

    assert runtime.default_model_for_plan("essential") == OLD
    assert runtime.default_provider_for_plan("essential") == "openai"
    assert runtime.is_plan_selection("advanced", "openai", OLD)
    assert runtime.default_model_for_plan("free") == "deepseek-v4-flash"
    backend.rows.assert_called_once()


def test_runtime_override_applies_to_membership_defaults_routing_and_validity(backend):
    from app.services import model_catalog as runtime
    from app.services.billing_guard import BillingLimitError

    backend.rows.return_value = [lineup_row(NEW, "Next", 1, "pro"), lineup_row(CLAUDE, "Claude", 0, "pro")]
    assert runtime.default_model_for_plan("pro") == CLAUDE
    assert runtime.default_provider_for_plan("pro") == "anthropic"
    assert runtime.plan_target_for("pro", "openai") == ("openai", NEW)
    assert runtime.get_models_for_plan("pro")["anthropic"]["models"][0]["label"] == "Claude"
    assert runtime.validate_provider_model_pair("openai", NEW) == ("openai", NEW)
    assert runtime.is_valid_model("openai", NEW) and not runtime.is_valid_model("google", NEW)
    assert runtime.get_model_provider(NEW) == "openai" and runtime.is_openrouter_model(NEW)
    assert runtime.get_model_tier(NEW) == "premium"
    assert runtime.same_tier_fallback(NEW) == CLAUDE
    assert runtime.validate_plan_selection("openai", NEW, SimpleNamespace(access_state="pro")) == ("openai", NEW)
    with pytest.raises(BillingLimitError):
        runtime.validate_plan_selection("openai", NEW, SimpleNamespace(access_state="advanced"))
    assert runtime.default_model_for_plan("advanced") == OLD


def test_tenant_can_select_save_and_route_a_database_added_model(backend, identity, monkeypatch):
    from app.routes.ai_model_routes import ai_model_blueprint
    from app.services import ai_access_policy, ai_router, bot_service

    backend.rows.return_value = [lineup_row(NEW, "New default")]
    policy = ai_access_policy.AIAccessPolicy(allowed=True, access_state="essential",
                                              api_route=ai_access_policy.ROUTE_OPENROUTER, model_editable=True)
    for module in (ai_access_policy, ai_router, bot_service):
        monkeypatch.setattr(module, "resolve_ai_access", lambda _: policy)
    monkeypatch.setattr("app.database.user_repository.get_user_by_id", lambda _: {
        "id": 7, "company_id": 12, "status": "active", "role": "owner",
    })
    tenant_app = Flask(__name__)
    tenant_app.register_blueprint(ai_model_blueprint)
    response = tenant_app.test_client().get("/api/ai-models", headers=HEADERS)
    assert response.status_code == 200
    assert set(response.json["data"]) == {"openai"}
    assert [m["value"] for m in response.json["data"]["openai"]["models"]] == [NEW]
    create = Mock(return_value={"id": 1})
    monkeypatch.setattr(bot_service, "create_bot", create)
    bot_service.add_bot({"bot_name": "Sample", "ai_provider": "openai", "model_name": NEW}, 12)
    saved, company = create.call_args.args
    assert (saved["ai_provider"], saved["model_name"], company) == ("openai", NEW, 12)
    assert ai_router._route_for_enforcement("openai", NEW, company) == ("openai", NEW)


def test_runtime_database_failure_keeps_last_good_choices_and_retries_after_five_seconds(backend, caplog, monkeypatch):
    from app.services import model_catalog as runtime

    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(runtime, "monotonic", clock)
    backend.rows.return_value = [lineup_row(NEW, "Next")]
    assert runtime.default_model_for_plan("essential") == NEW
    backend.rows.side_effect = RuntimeError("database unavailable")
    runtime.invalidate_plan_lineup_cache()
    assert runtime.default_model_for_plan("essential") == NEW
    assert runtime.validate_provider_model_pair("openai", NEW) == ("openai", NEW)
    assert backend.rows.call_count == 2
    assert any(record.levelname == "WARNING" for record in caplog.records)
    backend.rows.side_effect = None
    backend.rows.return_value = [lineup_row(CLAUDE, "Updated")]
    clock.return_value += 4
    assert runtime.default_model_for_plan("essential") == NEW
    assert backend.rows.call_count == 2
    clock.return_value += 1
    assert runtime.default_model_for_plan("essential") == CLAUDE
    assert backend.rows.call_count == 3


def test_runtime_readers_use_cached_lineup_during_refresh_and_saved_rows_win(backend):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.services import model_catalog as runtime

    assert runtime.default_model_for_plan("essential") == OLD
    started, release = Event(), Event()

    def slow_read():
        started.set()
        assert release.wait(5)
        return [lineup_row(CLAUDE, "Old database snapshot")]

    backend.rows.side_effect = slow_read
    runtime.invalidate_plan_lineup_cache()
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(runtime.default_model_for_plan, "essential")
        try:
            assert started.wait(2)
            assert pool.submit(runtime.default_model_for_plan, "essential").result(2) == OLD
            assert backend.rows.call_count == 2
            runtime.refresh_plan_lineup_cache([lineup_row(NEW, "Saved")])
        finally:
            release.set()
        assert pending.result(2) == NEW
    assert runtime.default_model_for_plan("essential") == NEW


def test_runtime_refreshes_other_process_changes_after_sixty_seconds(backend, monkeypatch):
    from app.services import model_catalog as runtime

    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(runtime, "monotonic", clock)
    assert runtime.default_model_for_plan("essential") == OLD
    backend.rows.return_value = [lineup_row(NEW, "Next")]
    clock.return_value += 59
    assert runtime.default_model_for_plan("essential") == OLD
    clock.return_value += 1
    assert runtime.default_model_for_plan("essential") == NEW
    assert backend.rows.call_count == 2


@pytest.mark.parametrize("method,path", [("POST", "/plans/essential/preview"), ("PUT", "/plans/essential")])
def test_writes_are_rate_limited(client, backend, method, path):
    from app.rate_limit import init_limiter, limiter

    app = client.application
    app.config.update(RATELIMIT_ENABLED=True, RATELIMIT_STORAGE_URI="memory://")
    with patch.dict(vars(limiter)):
        init_limiter(app)
        for status in (400, 400, 400, 400, 400, 429):
            assert client.open(ROOT + path, method=method, headers=HEADERS, json={}).status_code == status
    backend.db.rpc.assert_not_called()


def test_migration_and_rollback_preserve_staff_boundary():
    data = Path(__file__).resolve().parents[1] / "data"
    sql = " ".join((data / "096_ai_plan_models.sql").read_text(encoding="utf-8").lower().split())
    rollback = " ".join((data / "096_ai_plan_models_rollback.sql").read_text(encoding="utf-8").lower().split())
    assert "alter table public.ai_plan_models enable row level security" in sql
    assert "create policy" not in sql
    table = r"(?:table )?public\.ai_plan_models\b"
    rpc = r"function public\.apply_ai_plan_lineup\([^)]*\)"
    for resource in (table, rpc):
        revoke = re.search(r"revoke all(?: privileges)? on " + resource + r" from ([^;]+);", sql)
        assert revoke and {"public", "anon", "authenticated"} <= {r.strip() for r in revoke[1].split(",")}
    assert re.search(r"grant select[^;]* on " + table + r" to service_role;", sql)
    assert re.search(r"grant execute on " + rpc + r" to service_role;", sql)
    assert "security definer set search_path to pg_catalog" in sql
    assert "require_platform_staff_access(p_actor, 'ai_models')" in sql
    assert not re.search(r"(grant [^;]*update[^;]* on|update) (?:table )?public\.subscription_plans", sql)
    assert '"ai_models":false' in sql and "add constraint platform_staff_modules_check" in sql
    assert "'billing','support','customers','ai_models'" in sql
    assert "drop table if exists public.ai_plan_models" in rollback
    assert "drop function if exists public.apply_ai_plan_lineup" in rollback
    assert "modules - 'ai_models'" in rollback and "'billing','support','customers'" in rollback
    assert "create or replace function public.require_platform_staff_access" in rollback
