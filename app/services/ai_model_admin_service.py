"""Platform administration of the models offered by each paid plan."""

import logging
import math
import re
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from threading import Lock
from time import monotonic

import requests

from app.database import ai_plan_model_repository as model_repo
from app.services import model_catalog
from app.services.platform_admin_service import PlatformAdminServiceError


logger = logging.getLogger(__name__)
_MODEL_ID = re.compile(r"(openai|anthropic|google)/[a-z0-9][a-z0-9._:-]{1,80}")
_INVALID_DB_TEXT = re.compile(r"[\x00\ud800-\udfff]")
_catalog_lock = Lock()
_catalog_cache = None
_catalog_expires_at = 0.0
_save_lock = Lock()


def _price_per_million(value):
    try:
        amount = Decimal(str(value)) * 1_000_000
        if amount.is_finite() and amount >= 0:
            price = float(amount)
            if math.isfinite(price):
                return price
    except (ArithmeticError, ValueError):
        pass
    return None


def _catalog_entry(row):
    if not isinstance(row, dict):
        return None
    model_id = row.get("id")
    if not isinstance(model_id, str) or not model_id.startswith(("openai/", "anthropic/", "google/")) or ":free" in model_id:
        return None
    pricing = row.get("pricing")
    if not isinstance(pricing, dict):
        return None
    prompt = _price_per_million(pricing.get("prompt"))
    completion = _price_per_million(pricing.get("completion"))
    if prompt is None or completion is None:
        return None
    return {
        "id": model_id, "name": row.get("name") or model_id,
        "provider": model_id.split("/", 1)[0],
        "created": row["created"] if type(row.get("created")) is int else 0,
        "context_length": row["context_length"] if type(row.get("context_length")) is int else 0,
        "prompt_usd_per_million": prompt, "completion_usd_per_million": completion,
    }


def get_openrouter_catalog():
    global _catalog_cache, _catalog_expires_at
    with _catalog_lock:
        if _catalog_cache is not None and monotonic() < _catalog_expires_at:
            return _catalog_cache
    try:
        response = requests.get("https://openrouter.ai/api/v1/models", timeout=10, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError("Unexpected catalogue response status")
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError("Missing model list")
    except (requests.RequestException, ValueError) as exc:
        raise PlatformAdminServiceError(
            503, "openrouter_catalog_unavailable",
            "The OpenRouter model list is unavailable. Try again shortly.",
        ) from exc
    entries = filter(None, map(_catalog_entry, payload["data"]))
    catalog = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "models": sorted(entries, key=lambda row: (-row["created"], row["id"])),
    }
    with _catalog_lock:
        if _catalog_cache is None or monotonic() >= _catalog_expires_at:
            _catalog_cache = catalog
            _catalog_expires_at = monotonic() + 600
        return _catalog_cache


def _plan_bots():
    bots = model_repo.list_active_bots()
    plans = model_repo.company_plan_codes(bot["company_id"] for bot in bots)
    return [(plans.get(bot["company_id"]), bot) for bot in bots]


def _counts(plan_bots):
    return Counter((plan, (bot.get("ai_provider") or "").strip().lower(),
                    (bot.get("model_name") or "").strip()) for plan, bot in plan_bots)


def _plan_entry(plan, rows, counts):
    saved = sorted((r for r in rows if r["plan_code"] == plan), key=lambda r: r["sort_order"])
    if saved:
        models = [{"model_id": r["model_id"], "label": r["label"], "provider": r["provider"],
                   "tier": "premium" if plan == "pro" else "standard"} for r in saved]
    else:
        models = [{"model_id": m["value"], "label": m["label"], "provider": m["provider"],
                   "tier": m["tier"]} for m in model_catalog.PLAN_CHOICES[plan]]
    entry = {"plan_code": plan, "editable": plan != "free", "models": [
        dict(m, is_default=i == 0, bot_count=counts[plan, m["provider"], m["model_id"]])
        for i, m in enumerate(models)
    ]}
    if plan == "free":
        entry["note"] = "7-day trial: fixed model, not on OpenRouter"
    else:
        entry.update(source="database" if saved else "code_default",
                     updated_at=saved[0]["updated_at"] if saved else None,
                     updated_by=saved[0]["updated_by"] if saved else None)
    return entry


def _bot_counts():
    try:
        return _counts(_plan_bots())
    except Exception as exc:
        logger.warning("AI plan bot counts unavailable (%s)", type(exc).__name__)
        return Counter()


def get_plans():
    rows = model_repo.list_plan_models()
    counts = _bot_counts()
    return {"plans": [_plan_entry(plan, rows, counts) for plan in model_catalog.PLAN_CHOICES]}


def _invalid(message):
    raise PlatformAdminServiceError(400, "invalid_ai_models", message)


def _validated_choices(plan, payload):
    if plan not in model_catalog.OPENROUTER_PLAN_MODELS:
        raise PlatformAdminServiceError(404, "plan_not_editable", "This plan cannot be edited.")
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list) or not 1 <= len(models) <= 6:
        _invalid("Choose between 1 and 6 models.")
    choices = []
    ids = set()
    for row in models:
        if not isinstance(row, dict):
            _invalid("Each model needs a model ID and label.")
        model_id, label = row.get("model_id"), row.get("label")
        if not isinstance(model_id, str) or not _MODEL_ID.fullmatch(model_id) or model_id in ids:
            _invalid("Choose unique model IDs from the available list.")
        if (not isinstance(label, str) or not 1 <= len(label.strip()) <= 60
                or "<" in label or ">" in label or _INVALID_DB_TEXT.search(label)):
            _invalid("Model labels must contain 1 to 60 characters and cannot contain < or >.")
        ids.add(model_id)
        choices.append({"value": model_id, "provider": model_id.split("/", 1)[0], "label": label.strip()})
    if not ids.issubset(row["id"] for row in get_openrouter_catalog()["models"]):
        _invalid("A selected model is unavailable in the current OpenRouter list.")
    return choices


def _changes(plan, choices, rows):
    current = [m["model_id"] for m in _plan_entry(plan, rows, Counter())["models"]]
    proposed = [m["value"] for m in choices]
    offered = {(m["provider"], m["value"]) for m in choices}
    moves = []
    for bot_plan, bot in _plan_bots():
        provider = (bot.get("ai_provider") or "").strip().lower()
        model = (bot.get("model_name") or "").strip()
        if bot_plan != plan or (provider, model) in offered:
            continue
        _, target = model_catalog.plan_target_for(plan, provider, choices=choices)
        moves.append({"bot_id": bot["id"], "company_id": bot["company_id"],
                      "bot_name": bot.get("bot_name"), "from_model": model, "to_model": target})
    return {
        "plan_code": plan, "added": [m for m in proposed if m not in current],
        "removed": [m for m in current if m not in proposed],
        "default_changed": current[0] != proposed[0], "bots_to_move": len(moves),
        "moves": moves,
    }


def preview_plan(plan_code, payload):
    choices = _validated_choices(plan_code, payload)
    changes = _changes(plan_code, choices, model_repo.list_plan_models())
    return {**changes, "moves": changes["moves"][:50]}


def _stale_preview():
    return PlatformAdminServiceError(
        409, "bot_moves_changed", "Bots changed since the preview. Review the preview again."
    )


def save_plan(actor_id, plan_code, payload):
    choices = _validated_choices(plan_code, payload)
    reason = payload.get("reason")
    if (not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500
            or _INVALID_DB_TEXT.search(reason)):
        _invalid("A reason of 3 to 500 characters is required.")
    confirm = payload.get("confirm_bot_moves")
    if type(confirm) is not int or confirm < 0:
        _invalid("Confirm the number of bots to move.")
    # Keep overlapping local saves from publishing their snapshots out of order.
    with _save_lock:
        rows, moved = _save_lineup(actor_id, plan_code, choices, reason.strip(), confirm)
    return {**_plan_entry(plan_code, rows, _bot_counts()), "bots_moved": moved}


def _save_lineup(actor_id, plan_code, choices, reason, confirm):
    previous_rows = model_repo.list_plan_models()
    # The repository returns plan rows in display order. Empty means code defaults.
    previous_ids = [row["model_id"] for row in previous_rows if row["plan_code"] == plan_code]
    changes = _changes(plan_code, choices, previous_rows)
    if confirm != changes["bots_to_move"]:
        raise _stale_preview()
    moves = [{"bot_id": m["bot_id"], "company_id": m["company_id"],
              "model": m["to_model"], "provider": m["to_model"].split("/", 1)[0]}
             for m in changes["moves"]]
    models = [{"model_id": m["value"], "label": m["label"]} for m in choices]
    try:
        moved = model_repo.apply_ai_plan_lineup(
            actor_id, plan_code, models, moves, reason=reason,
            added=changes["added"], removed=changes["removed"], previous_ids=previous_ids,
        )
    except Exception as exc:
        if getattr(exc, "code", None) == "40001":
            raise _stale_preview() from exc
        if getattr(exc, "code", None) == "42501":
            raise PlatformAdminServiceError(403, "platform_module_access_denied",
                                            "Your staff role does not permit this operation.") from exc
        raise
    # Moved bots can receive replies as soon as the RPC commits, even during readback.
    rows = [r for r in previous_rows if r["plan_code"] != plan_code]
    rows.extend({"model_id": choice["value"], "label": choice["label"], "provider": choice["provider"],
                 "plan_code": plan_code, "sort_order": i, "updated_by": actor_id, "updated_at": None}
                for i, choice in enumerate(choices))
    model_catalog.refresh_plan_lineup_cache(rows, retry_soon=True)
    try:
        rows = model_repo.list_plan_models()
    except Exception as exc:
        logger.warning("Could not read back saved AI plan models (%s).", type(exc).__name__)
    else:
        model_catalog.refresh_plan_lineup_cache(rows)
    return rows, moved
