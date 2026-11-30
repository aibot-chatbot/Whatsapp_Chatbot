"""Service-role access to plan lineups and the saved bot selections they affect."""

from app.database import db
from app.database.company_subscription_repository import current_subscriptions_first
from app.database.subscription_plan_repository import get_plan_by_id


_PAGE_SIZE = 500


def list_plan_models():
    return (db.supabase.table("ai_plan_models")
            .select("plan_code,model_id,provider,label,sort_order,updated_by,updated_at")
            .order("plan_code").order("sort_order").execute().data or [])


def _pages(build_query):
    offset = 0
    while True:
        rows = build_query().range(offset, offset + _PAGE_SIZE - 1).execute().data or []
        yield from rows
        if len(rows) < _PAGE_SIZE:
            return
        offset += _PAGE_SIZE


def list_active_bots():
    def query():
        return (db.supabase.table("chatbots").select("id,company_id,bot_name,ai_provider,model_name")
                .is_("deleted_at", "null").neq("status", "archived").order("id"))

    return list(_pages(query))


def company_plan_codes(company_ids):
    """Same current subscription as get_company_subscription, fetched in batches."""
    ids = sorted(set(company_ids))
    plan_ids = {}

    def subscriptions(batch):
        query = (db.supabase.table("company_subscriptions")
                 .select("company_id,plan_id").in_("company_id", batch))
        return current_subscriptions_first(query)

    # Keep PostgREST's URL bounded even for large fleets.
    for start in range(0, len(ids), 100):
        batch = ids[start:start + 100]
        for row in _pages(lambda: subscriptions(batch)):
            plan_ids.setdefault(row["company_id"], row["plan_id"])
    codes = {}
    for plan_id in set(plan_ids.values()):
        plan = get_plan_by_id(plan_id)
        codes[plan_id] = ((plan or {}).get("code") or "").strip().lower()
    return {company: codes[plan_id] for company, plan_id in plan_ids.items()}


def apply_ai_plan_lineup(actor_id, plan_code, models, moves, *, reason, added, removed, previous_ids):
    count = db.supabase.rpc("apply_ai_plan_lineup", {
        "p_actor": actor_id, "p_plan": plan_code, "p_models": models, "p_moves": moves,
        "p_reason": reason, "p_added": added, "p_removed": removed,
        "p_default": models[0]["model_id"], "p_bots_moved": len(moves), "p_previous_ids": previous_ids,
    }).execute().data
    if type(count) is not int or count != len(moves):
        raise RuntimeError("Unexpected moved count from apply_ai_plan_lineup")
    return count
