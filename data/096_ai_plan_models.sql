-- Staff model management. Model choices remain at code defaults until the first save.
BEGIN;

CREATE TABLE IF NOT EXISTS public.ai_plan_models (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plan_code TEXT NOT NULL CHECK (plan_code IN ('essential','advanced','pro')),
    model_id TEXT NOT NULL CHECK (model_id ~ '^(openai|anthropic|google)/[a-z0-9][a-z0-9._:-]{1,80}$'),
    provider TEXT NOT NULL CHECK (provider IN ('openai','anthropic','google') AND provider = split_part(model_id, '/', 1)),
    label TEXT NOT NULL CHECK (length(label) BETWEEN 1 AND 60 AND label = btrim(label) AND label !~ '[<>]'),
    sort_order SMALLINT NOT NULL CHECK (sort_order BETWEEN 0 AND 5),
    updated_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (plan_code, model_id),
    UNIQUE (plan_code, sort_order)
);

ALTER TABLE public.ai_plan_models ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ai_plan_models FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.ai_plan_models TO service_role;
REVOKE ALL ON SEQUENCE public.ai_plan_models_id_seq FROM PUBLIC, anon, authenticated, service_role;

ALTER TABLE public.platform_admin_users DROP CONSTRAINT platform_staff_modules_check;
ALTER TABLE public.platform_admin_users ALTER COLUMN modules SET DEFAULT '{"billing":false,"support":false,"customers":false,"ai_models":false}'::jsonb;
UPDATE public.platform_admin_users SET modules = modules || '{"ai_models":false}'::jsonb
WHERE NOT (modules ? 'ai_models');
ALTER TABLE public.platform_admin_users ADD CONSTRAINT platform_staff_modules_check CHECK (
    jsonb_typeof(modules) = 'object'
    AND modules ?& ARRAY['billing','support','customers','ai_models']
    AND modules - ARRAY['billing','support','customers','ai_models'] = '{}'::jsonb
    AND jsonb_typeof(modules->'billing') = 'boolean'
    AND jsonb_typeof(modules->'support') = 'boolean'
    AND jsonb_typeof(modules->'customers') = 'boolean'
    AND jsonb_typeof(modules->'ai_models') = 'boolean'
);

CREATE OR REPLACE FUNCTION public.require_platform_staff_access(
    p_actor BIGINT, p_module TEXT DEFAULT NULL, p_super_only BOOLEAN DEFAULT FALSE
)
RETURNS VOID LANGUAGE plpgsql SECURITY INVOKER SET search_path TO pg_catalog
AS $function$
DECLARE v_staff public.platform_admin_users%ROWTYPE;
BEGIN
    SELECT m.* INTO v_staff FROM public.platform_admin_users m
    JOIN public.users u ON u.id = m.user_id AND u.status = 'active'
    WHERE m.id = p_actor AND m.is_active = TRUE FOR UPDATE OF m;
    IF NOT FOUND OR v_staff.platform_role IS NULL OR v_staff.platform_role NOT IN ('super_admin','admin') THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Configured active platform staff required';
    END IF;
    IF p_super_only AND v_staff.platform_role <> 'super_admin' THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Super Admin required';
    END IF;
    IF p_module IS NOT NULL AND (p_module NOT IN ('billing','support','customers','ai_models') OR
        (v_staff.platform_role <> 'super_admin' AND (v_staff.modules -> p_module) IS DISTINCT FROM 'true'::jsonb)) THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Staff module is not assigned';
    END IF;
END;
$function$;

CREATE OR REPLACE FUNCTION public.create_platform_admin_user_mapping(
    p_actor_platform_admin_user_id BIGINT,
    p_target_user_id BIGINT
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path TO pg_catalog
AS $function$
DECLARE
    v_actor public.platform_admin_users%ROWTYPE;
    v_target_user public.users%ROWTYPE;
    v_existing_mapping_id BIGINT;
    v_new_mapping public.platform_admin_users%ROWTYPE;
    v_audit public.platform_admin_audit_events%ROWTYPE;
    v_now TIMESTAMPTZ := pg_catalog.now();
BEGIN
    IF p_actor_platform_admin_user_id IS NULL OR p_actor_platform_admin_user_id <= 0 THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid platform-admin actor ID';
    END IF;
    IF p_target_user_id IS NULL OR p_target_user_id <= 0 THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid target user ID';
    END IF;

    LOCK TABLE public.platform_admin_users IN SHARE ROW EXCLUSIVE MODE;

    PERFORM public.require_platform_staff_access(p_actor_platform_admin_user_id, NULL, TRUE);

    SELECT * INTO v_actor
    FROM public.platform_admin_users
    WHERE id = p_actor_platform_admin_user_id
      AND is_active = TRUE
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Active platform-admin mapping is required';
    END IF;

    SELECT * INTO v_target_user
    FROM public.users
    WHERE id = p_target_user_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'Target user not found';
    END IF;
    IF v_target_user.status IS DISTINCT FROM 'active' THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Target user must be active';
    END IF;
    IF v_target_user.company_id IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Target user must belong to a protected company';
    END IF;

    PERFORM 1
    FROM public.platform_admin_protected_companies
    WHERE company_id = v_target_user.company_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Target user must belong to a protected company';
    END IF;

    SELECT id INTO v_existing_mapping_id
    FROM public.platform_admin_users
    WHERE user_id = p_target_user_id
    FOR UPDATE;

    IF FOUND THEN
        RAISE EXCEPTION USING ERRCODE = '23505', MESSAGE = 'Platform-admin mapping already exists';
    END IF;

    INSERT INTO public.platform_admin_users (
        user_id,
        is_active,
        created_by_user_id,
        platform_role
    ) VALUES (
        p_target_user_id,
        TRUE,
        v_actor.user_id,
        'admin'
    )
    RETURNING * INTO v_new_mapping;

    INSERT INTO public.platform_admin_audit_events (
        platform_admin_user_id,
        action,
        resource_type,
        resource_id,
        metadata,
        created_at
    ) VALUES (
        p_actor_platform_admin_user_id,
        'platform_admin.user.create',
        'platform_admin_users',
        v_new_mapping.id::TEXT,
        pg_catalog.jsonb_build_object(
            'endpoint', '/api/platform-admin/platform-admin-users',
            'http_method', 'POST',
            'outcome', 'success',
            'target_platform_admin_user_id', v_new_mapping.id,
            'target_user_id', p_target_user_id,
            'old_is_active', NULL,
            'new_is_active', TRUE
        ),
        v_now
    )
    RETURNING * INTO v_audit;

    RETURN pg_catalog.jsonb_build_object(
        'platform_admin_user', pg_catalog.to_jsonb(v_new_mapping),
        'audit_event', pg_catalog.to_jsonb(v_audit)
    );
END;
$function$;

CREATE OR REPLACE FUNCTION public.set_platform_staff_access(
    p_actor_platform_admin_user_id BIGINT,
    p_target_platform_admin_user_id BIGINT,
    p_platform_role TEXT,
    p_modules JSONB,
    p_reason TEXT,
    p_is_active BOOLEAN DEFAULT NULL
)
RETURNS JSONB LANGUAGE plpgsql SECURITY INVOKER SET search_path TO pg_catalog
AS $function$
DECLARE
    v_target public.platform_admin_users%ROWTYPE;
    v_old public.platform_admin_users%ROWTYPE;
    v_audit public.platform_admin_audit_events%ROWTYPE;
    v_role TEXT;
    v_active BOOLEAN;
    v_modules JSONB;
    v_action TEXT;
BEGIN
    IF p_reason IS NULL OR length(btrim(p_reason)) NOT BETWEEN 1 AND 2000 THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'A reason is required';
    END IF;
    -- Serializes every access/active-state change, including the legacy endpoint.
    LOCK TABLE public.platform_admin_users IN SHARE ROW EXCLUSIVE MODE;
    PERFORM public.require_platform_staff_access(p_actor_platform_admin_user_id, NULL, TRUE);
    SELECT * INTO v_old FROM public.platform_admin_users WHERE id = p_target_platform_admin_user_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'Platform-admin mapping not found';
    END IF;
    v_role := coalesce(p_platform_role, v_old.platform_role);
    v_active := coalesce(p_is_active, v_old.is_active);
    v_modules := coalesce(p_modules, v_old.modules);
    IF v_role IS NULL OR v_role NOT IN ('super_admin','admin') OR v_modules IS NULL
       OR jsonb_typeof(v_modules) IS DISTINCT FROM 'object'
       OR NOT (v_modules ?& ARRAY['billing','support','customers','ai_models'])
       OR v_modules - ARRAY['billing','support','customers','ai_models'] <> '{}'::jsonb
       OR jsonb_typeof(v_modules->'billing') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(v_modules->'support') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(v_modules->'customers') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(v_modules->'ai_models') IS DISTINCT FROM 'boolean' THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid staff role or module grants';
    END IF;
    IF p_actor_platform_admin_user_id = p_target_platform_admin_user_id AND (NOT v_active OR v_role <> 'super_admin') THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Self-demotion is not allowed';
    END IF;
    IF v_old.is_active AND v_old.platform_role = 'super_admin' AND (NOT v_active OR v_role <> 'super_admin')
       AND NOT EXISTS (SELECT 1 FROM public.platform_admin_users m JOIN public.users u ON u.id = m.user_id
           WHERE m.id <> v_old.id AND m.is_active AND m.platform_role = 'super_admin' AND u.status = 'active') THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'At least one active Super Admin is required';
    END IF;
    IF v_active AND NOT EXISTS (SELECT 1 FROM public.users u
        JOIN public.platform_admin_protected_companies p ON p.company_id = u.company_id
        WHERE u.id = v_old.user_id AND u.status = 'active') THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Active staff must belong to a protected company';
    END IF;
    IF v_role = 'super_admin' THEN v_modules := '{"billing":true,"support":true,"customers":true,"ai_models":true}'::jsonb; END IF;
    UPDATE public.platform_admin_users SET platform_role = v_role, modules = v_modules,
        is_active = v_active, updated_at = now() WHERE id = v_old.id RETURNING * INTO v_target;
    v_action := CASE WHEN p_is_active IS NULL THEN 'platform_admin.user.access.update'
        WHEN p_is_active THEN 'platform_admin.user.activate' ELSE 'platform_admin.user.deactivate' END;
    INSERT INTO public.platform_admin_audit_events(platform_admin_user_id, action, resource_type, resource_id, metadata)
    VALUES (p_actor_platform_admin_user_id, v_action, 'platform_admin_users', v_target.id::text,
        jsonb_build_object('outcome','success','http_method','PATCH',
          'endpoint', CASE WHEN p_is_active IS NULL THEN '/api/platform-admin/platform-admin-users/<platform_admin_user_id>/access'
                          ELSE '/api/platform-admin/platform-admin-users/<platform_admin_user_id>/active' END,
          'target_platform_admin_user_id',v_target.id,'target_user_id',v_target.user_id,
          'old_is_active',v_old.is_active,'new_is_active',v_target.is_active,
          'old_platform_role',v_old.platform_role,'new_platform_role',v_role,
          'old_modules',v_old.modules,'new_modules',v_modules,'reason',btrim(p_reason))) RETURNING * INTO v_audit;
    RETURN jsonb_build_object('platform_admin_user',to_jsonb(v_target),'audit_event',to_jsonb(v_audit));
END;
$function$;

DROP FUNCTION IF EXISTS public.apply_ai_plan_lineup(BIGINT,TEXT,JSONB,JSONB);
CREATE OR REPLACE FUNCTION public.apply_ai_plan_lineup(
    p_actor BIGINT, p_plan TEXT, p_models JSONB, p_moves JSONB,
    p_reason TEXT, p_added JSONB, p_removed JSONB, p_default TEXT, p_bots_moved INTEGER, p_previous_ids JSONB
) RETURNS INTEGER LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog
AS $function$
DECLARE
    v_expected INTEGER;
    v_moved INTEGER;
BEGIN
    PERFORM public.require_platform_staff_access(p_actor, 'ai_models');
    IF p_plan IS NULL OR p_plan NOT IN ('essential','advanced','pro')
       OR jsonb_typeof(p_models) IS DISTINCT FROM 'array'
       OR jsonb_typeof(p_moves) IS DISTINCT FROM 'array'
       OR jsonb_typeof(p_added) IS DISTINCT FROM 'array' OR jsonb_typeof(p_removed) IS DISTINCT FROM 'array'
       OR p_reason IS NULL OR length(btrim(p_reason)) NOT BETWEEN 3 AND 500
       OR p_default IS DISTINCT FROM (p_models->0->>'model_id') THEN
        RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='invalid_ai_models';
    END IF;
    IF jsonb_array_length(p_models) NOT BETWEEN 1 AND 6 OR EXISTS (
        SELECT 1 FROM jsonb_array_elements(p_models) AS m(model)
        WHERE jsonb_typeof(model->'model_id') IS DISTINCT FROM 'string'
           OR jsonb_typeof(model->'label') IS DISTINCT FROM 'string'
    ) THEN
        RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='invalid_ai_models';
    END IF;

    -- Also serialize each plan's first save, when there are no rows to lock yet.
    PERFORM pg_advisory_xact_lock(96, hashtext(p_plan));
    -- The audit's added/removed IDs were calculated from this ordered lineup.
    IF p_previous_ids IS DISTINCT FROM (
        SELECT coalesce(jsonb_agg(model_id ORDER BY sort_order), '[]'::jsonb)
        FROM public.ai_plan_models WHERE plan_code = p_plan
    ) THEN
        RAISE EXCEPTION USING ERRCODE='40001', MESSAGE='bot_moves_changed';
    END IF;
    DELETE FROM public.ai_plan_models WHERE plan_code = p_plan;
    INSERT INTO public.ai_plan_models(plan_code, model_id, provider, label, sort_order, updated_by)
    SELECT p_plan, model->>'model_id', split_part(model->>'model_id','/',1), model->>'label', ord - 1, p_actor
    FROM jsonb_array_elements(p_models) WITH ORDINALITY AS m(model, ord);

    -- Recheck membership and the required moves against one database snapshot.
    WITH current_subscriptions AS (
        SELECT DISTINCT ON (company_id) company_id, plan_id
        FROM public.company_subscriptions
        WHERE status IN ('trialing','active','past_due')
        ORDER BY company_id, created_at DESC, id DESC
    ), required AS (
        SELECT b.id, b.company_id, b.ai_provider, b.model_name, target.provider, target.model_id
        FROM public.chatbots b
        JOIN current_subscriptions cs ON cs.company_id = b.company_id
        JOIN public.subscription_plans p ON p.id = cs.plan_id AND lower(btrim(p.code)) = p_plan
        CROSS JOIN LATERAL (
            SELECT m.provider, m.model_id FROM public.ai_plan_models m
            WHERE m.plan_code = p_plan
            ORDER BY (m.provider = lower(btrim(b.ai_provider))) DESC NULLS LAST, m.sort_order
            LIMIT 1
        ) target
        WHERE b.deleted_at IS NULL AND b.status <> 'archived'
        AND NOT EXISTS (
            SELECT 1 FROM public.ai_plan_models m WHERE m.plan_code = p_plan
            AND m.provider = lower(btrim(b.ai_provider)) AND m.model_id = btrim(b.model_name)
        )
    ), moved AS (
        UPDATE public.chatbots b
        SET ai_provider = r.provider, model_name = r.model_id, updated_at = now()
        FROM required r
        JOIN jsonb_to_recordset(p_moves) AS m(bot_id bigint, company_id bigint, provider text, model text)
          ON m.bot_id = r.id AND m.company_id = r.company_id AND m.provider = r.provider AND m.model = r.model_id
        WHERE b.id = r.id AND b.company_id = r.company_id AND b.deleted_at IS NULL AND b.status <> 'archived'
          AND b.ai_provider IS NOT DISTINCT FROM r.ai_provider AND b.model_name IS NOT DISTINCT FROM r.model_name
        RETURNING b.id
    )
    SELECT (SELECT count(*) FROM required), count(*) INTO v_expected, v_moved FROM moved;

    IF v_moved <> v_expected OR v_moved <> jsonb_array_length(p_moves) OR v_moved IS DISTINCT FROM p_bots_moved THEN
        RAISE EXCEPTION USING ERRCODE='40001', MESSAGE='bot_moves_changed';
    END IF;
    INSERT INTO public.platform_admin_audit_events(platform_admin_user_id, action, resource_type, resource_id, metadata)
    VALUES (p_actor, 'ai_models.plan_updated', 'ai_plan_models', p_plan,
        jsonb_build_object('outcome','success','http_method','PUT','endpoint','/api/platform-admin/ai-models/plans/<plan_code>',
            'plan',p_plan,'added',p_added,'removed',p_removed,'default',p_default,
            'bots_moved',v_moved,'reason',btrim(p_reason)));
    RETURN v_moved;
END;
$function$;
REVOKE ALL ON FUNCTION public.apply_ai_plan_lineup(BIGINT,TEXT,JSONB,JSONB,TEXT,JSONB,JSONB,TEXT,INTEGER,JSONB) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.apply_ai_plan_lineup(BIGINT,TEXT,JSONB,JSONB,TEXT,JSONB,JSONB,TEXT,INTEGER,JSONB) TO service_role;

CREATE OR REPLACE FUNCTION public.restore_paid_plan_bot(
    p_bot_id BIGINT, p_company_id BIGINT, p_plan TEXT, p_fallback_provider TEXT, p_fallback_model TEXT
) RETURNS SETOF public.chatbots LANGUAGE plpgsql SECURITY INVOKER SET search_path TO pg_catalog
AS $function$
BEGIN
    IF p_plan IS NULL OR p_plan NOT IN ('essential','advanced','pro') THEN
        RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='invalid_paid_plan';
    END IF;
    PERFORM pg_advisory_xact_lock(96, hashtext(p_plan));
    RETURN QUERY
    UPDATE public.chatbots b
    SET status = 'active', is_active = TRUE, deleted_at = NULL, updated_at = now(),
        (ai_provider, model_name) = (
            SELECT m.provider, m.model_id
            FROM (
                SELECT provider, model_id, sort_order FROM public.ai_plan_models WHERE plan_code = p_plan
                UNION ALL SELECT p_fallback_provider, p_fallback_model, NULL
            ) m
            ORDER BY (m.sort_order IS NULL),
                (m.provider = b.ai_provider AND m.model_id = b.model_name) DESC NULLS LAST,
                (m.provider = lower(btrim(b.ai_provider))) DESC NULLS LAST, m.sort_order
            LIMIT 1
        )
    WHERE b.id = p_bot_id AND b.company_id = p_company_id AND b.status = 'archived'
    RETURNING b.*;
END;
$function$;
REVOKE ALL ON FUNCTION public.restore_paid_plan_bot(BIGINT,BIGINT,TEXT,TEXT,TEXT) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.restore_paid_plan_bot(BIGINT,BIGINT,TEXT,TEXT,TEXT) TO service_role;

COMMIT;
