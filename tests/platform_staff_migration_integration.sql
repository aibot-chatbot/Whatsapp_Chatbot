-- Run only against an empty, disposable PostgreSQL database as its test owner.
-- psql -v ON_ERROR_STOP=1 -f tests/platform_staff_migration_integration.sql
\set ON_ERROR_STOP on
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN CREATE ROLE anon NOLOGIN; END IF;
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF;
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN CREATE ROLE service_role NOLOGIN BYPASSRLS; END IF;
END $$;
CREATE TABLE public.companies(id bigint PRIMARY KEY);
CREATE TABLE public.users(id bigint PRIMARY KEY, company_id bigint REFERENCES companies(id), status text, role text, full_name text, email text);
GRANT SELECT, UPDATE ON public.users TO service_role;
GRANT SELECT ON public.companies TO service_role;
\ir ../data/023_create_platform_admin_users.sql
\ir ../data/024_create_platform_admin_audit_events.sql
\ir ../data/025_enable_platform_admin_rls.sql
\ir ../data/026_enforce_platform_admin_audit_append_only.sql
\ir ../data/034_platform_admin_user_management.sql
\ir ../data/053_platform_staff_roles_approvals.sql
-- Reapplying must be safe and retain the existing objects.
\ir ../data/053_platform_staff_roles_approvals.sql

INSERT INTO public.companies VALUES (100),(200);
INSERT INTO public.users VALUES
 (10,100,'active','member','Test Super','super@example.test'),
 (20,100,'active','member','Test Billing','billing@example.test'),
 (30,100,'active','member','Test Empty','empty@example.test'),
 (40,100,'active','member','Test New Staff','new@example.test'),
 (50,200,'active','owner','Test Tenant','tenant@example.test');
INSERT INTO public.platform_admin_protected_companies(company_id) VALUES (100);
INSERT INTO public.platform_admin_users(user_id,platform_role,modules) VALUES
 (10,'super_admin','{"billing":true,"support":true,"customers":true}'),
 (20,'admin','{"billing":true,"support":false,"customers":false}'),
 (30,'admin','{"billing":false,"support":false,"customers":false}');

-- Existing staff keep their original grants, and gain no model-management rights.
CREATE TABLE public.subscription_plans(id bigint PRIMARY KEY, code text);
CREATE TABLE public.company_subscriptions(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                                         company_id bigint, plan_id bigint, status text, created_at timestamptz);
CREATE TABLE public.chatbots(id bigint PRIMARY KEY, company_id bigint, ai_provider text, model_name text,
                            status text, deleted_at timestamptz, updated_at timestamptz, is_active boolean);
GRANT SELECT, UPDATE ON public.chatbots TO service_role;
-- A database with the original 096 signature must lose the unaudited entry point on reapply.
CREATE FUNCTION public.apply_ai_plan_lineup(bigint,text,jsonb,jsonb) RETURNS integer
LANGUAGE sql AS 'SELECT 0';
\ir ../data/096_ai_plan_models.sql
\ir ../data/096_ai_plan_models.sql
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM public.platform_admin_users WHERE modules->'ai_models' IS DISTINCT FROM 'false'::jsonb)
 OR NOT (SELECT relrowsecurity FROM pg_class WHERE oid='public.ai_plan_models'::regclass)
 OR has_table_privilege('authenticated','public.ai_plan_models','SELECT')
 OR has_table_privilege('anon','public.ai_plan_models','INSERT')
 OR to_regprocedure('public.apply_ai_plan_lineup(bigint,text,jsonb,jsonb)') IS NOT NULL
 OR has_function_privilege('authenticated','public.restore_paid_plan_bot(bigint,bigint,text,text,text)','EXECUTE')
 OR has_function_privilege('anon','public.restore_paid_plan_bot(bigint,bigint,text,text,text)','EXECUTE')
 OR has_function_privilege('authenticated','public.apply_ai_plan_lineup(bigint,text,jsonb,jsonb,text,jsonb,jsonb,text,integer,jsonb)','EXECUTE')
 OR has_function_privilege('anon','public.apply_ai_plan_lineup(bigint,text,jsonb,jsonb,text,jsonb,jsonb,text,integer,jsonb)','EXECUTE') THEN
   RAISE EXCEPTION 'Model management grants are incorrect';
 END IF;
END $$;

DO $$ BEGIN
 IF has_function_privilege('anon','public.set_platform_staff_access(bigint,bigint,text,jsonb,text,boolean)','EXECUTE')
 OR has_function_privilege('authenticated','public.create_platform_approval_request(bigint,text,bigint,text,text)','EXECUTE')
 OR has_function_privilege('anon','public.protect_platform_staff_account_status()','EXECUTE')
 OR has_function_privilege('authenticated','public.protect_platform_staff_account_status()','EXECUTE')
 OR has_table_privilege('authenticated','public.platform_approval_requests','SELECT') THEN
   RAISE EXCEPTION 'Tenant role has staff privileges';
 END IF;
 IF (SELECT prosecdef FROM pg_proc WHERE oid='public.protect_platform_staff_account_status()'::regprocedure)
 OR NOT has_table_privilege('service_role','public.platform_admin_users','SELECT')
 OR NOT has_table_privilege('service_role','public.platform_admin_users','UPDATE') THEN
   RAISE EXCEPTION 'Status guard privilege boundary is incorrect';
 END IF;
 IF NOT (SELECT relrowsecurity FROM pg_class WHERE oid='public.platform_approval_requests'::regclass) THEN
   RAISE EXCEPTION 'RLS is disabled';
 END IF;
END $$;
SET ROLE service_role;
DO $$ BEGIN
 BEGIN
   PERFORM public.create_platform_admin_user_mapping(2,40);
   RAISE EXCEPTION 'Admin was allowed to create staff';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 BEGIN
   PERFORM public.create_platform_admin_user_mapping(1,50);
   RAISE EXCEPTION 'Tenant was allowed as platform staff';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 PERFORM public.create_platform_admin_user_mapping(1,40);
 IF NOT EXISTS(SELECT 1 FROM platform_admin_users WHERE user_id=40 AND platform_role='admin'
   AND modules='{"billing":false,"support":false,"customers":false,"ai_models":false}'::jsonb) THEN
   RAISE EXCEPTION 'New staff did not start with zero grants';
 END IF;
 BEGIN
   PERFORM public.create_platform_approval_request(3,'refund',200,'Test refund','Test reason');
   RAISE EXCEPTION 'Unassigned billing access was allowed';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 BEGIN
   PERFORM public.set_platform_staff_access(1,1,'admin','{"billing":true,"support":true,"customers":true,"ai_models":false}','Test self demotion');
   RAISE EXCEPTION 'Self demotion was allowed';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 BEGIN
   PERFORM public.set_platform_staff_access(1,2,'admin','{"billing":"true","support":true,"customers":true,"ai_models":false}','Test invalid grant');
   RAISE EXCEPTION 'String boolean was allowed';
 EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
 PERFORM public.set_platform_staff_access(1,2,'admin','{"billing":true,"support":true,"customers":false,"ai_models":false}','Test grant update');
 PERFORM public.create_platform_approval_request(2,'refund',200,'Test refund','Test approval reason');
 BEGIN
   PERFORM public.decide_platform_approval_request(2,1,'approved','Test unauthorized decision');
   RAISE EXCEPTION 'Admin decided an approval';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 PERFORM public.decide_platform_approval_request(1,1,'approved','Test accepted decision');
 BEGIN
   PERFORM public.decide_platform_approval_request(1,1,'rejected','Test conflicting decision');
   RAISE EXCEPTION 'Already decided approval changed';
 EXCEPTION WHEN unique_violation THEN NULL; END;
 IF (SELECT status FROM public.platform_approval_requests WHERE id=1) <> 'approved' THEN
   RAISE EXCEPTION 'Original decision was not retained';
 END IF;
 IF (SELECT count(*) FROM public.platform_admin_audit_events) <> 4 THEN
   RAISE EXCEPTION 'Denied writes changed audit state or successful audit missing';
 END IF;
END $$;
RESET ROLE;
REVOKE INSERT ON public.platform_admin_audit_events FROM service_role;
SET ROLE service_role;
DO $$ BEGIN
 BEGIN
   PERFORM public.set_platform_staff_access(1,2,'admin','{"billing":false,"support":false,"customers":true,"ai_models":false}','Test unavailable audit');
   RAISE EXCEPTION 'Write succeeded without an audit';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 IF (SELECT modules FROM public.platform_admin_users WHERE id=2) <> '{"billing":true,"support":true,"customers":false,"ai_models":false}'::jsonb THEN
   RAISE EXCEPTION 'Permission write did not roll back with failed audit';
 END IF;
END $$;
RESET ROLE;
GRANT INSERT ON public.platform_admin_audit_events TO service_role;
SET ROLE service_role;
DO $$ DECLARE v_user_id bigint; BEGIN
 -- The sole Super and every active staff mapping are protected, regardless of
 -- their underlying tenant role or whether the writer uses a platform RPC.
 FOREACH v_user_id IN ARRAY ARRAY[10,20,30,40] LOOP
   BEGIN
     UPDATE public.users SET status='inactive' WHERE id=v_user_id;
     RAISE EXCEPTION 'Tenant status write deactivated active platform staff';
   EXCEPTION WHEN insufficient_privilege THEN
     IF SQLERRM <> 'platform_staff_account_protected' THEN RAISE; END IF;
   END;
 END LOOP;
 BEGIN
   UPDATE public.users SET status=NULL WHERE id=10;
   RAISE EXCEPTION 'NULL status disabled the sole Super';
 EXCEPTION WHEN insufficient_privilege THEN
   IF SQLERRM <> 'platform_staff_account_protected' THEN RAISE; END IF;
 END;
 -- A bulk update also rolls back ordinary users when a protected user matches.
 BEGIN
   UPDATE public.users SET status='inactive' WHERE id IN (10,50);
   RAISE EXCEPTION 'Bulk status write disabled platform staff';
 EXCEPTION WHEN insufficient_privilege THEN
   IF SQLERRM <> 'platform_staff_account_protected' THEN RAISE; END IF;
 END;
 IF EXISTS (SELECT 1 FROM public.users WHERE status IS DISTINCT FROM 'active') THEN
   RAISE EXCEPTION 'Rejected status changes were not atomic';
 END IF;
 UPDATE public.users SET status='inactive' WHERE id=50;
 IF (SELECT status FROM public.users WHERE id=50) <> 'inactive' THEN
   RAISE EXCEPTION 'Ordinary tenant deactivation was blocked';
 END IF;
 UPDATE public.users SET status='active' WHERE id=50;
 UPDATE public.users SET status='active', full_name='Test Super renamed' WHERE id=10;
 -- Revocation must happen first through the audited Super-only lifecycle RPC.
 PERFORM public.set_platform_admin_user_active(1,3,FALSE);
 UPDATE public.users SET status='inactive' WHERE id=30;
 IF (SELECT status FROM public.users WHERE id=30) <> 'inactive' THEN
   RAISE EXCEPTION 'Revoked staff could not be deactivated';
 END IF;
 BEGIN
   PERFORM public.set_platform_admin_user_active(1,3,TRUE);
   RAISE EXCEPTION 'Inactive identity regained an active mapping';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 UPDATE public.users SET status='active' WHERE id=30;
 PERFORM public.set_platform_admin_user_active(1,3,TRUE);
 IF NOT EXISTS (SELECT 1 FROM public.platform_admin_users m JOIN public.users u ON u.id=m.user_id
                WHERE m.platform_role='super_admin' AND m.is_active AND u.status='active') THEN
   RAISE EXCEPTION 'No usable Super remains';
 END IF;
END $$;
RESET ROLE;
INSERT INTO public.subscription_plans VALUES (10,'essential'),(20,'pro');
INSERT INTO public.company_subscriptions(company_id,plan_id,status,created_at) VALUES
 (200,20,'active','2026-02-01'),(200,10,'active','2026-02-01'),(200,20,'cancelled','2026-03-01');
INSERT INTO public.chatbots(id,company_id,ai_provider,model_name,status) VALUES
 (500,200,'google','google/retired','active'),(600,200,'google','google/retired','archived');
-- A constraint also rejects the SECURITY DEFINER owner's audit insert.
ALTER TABLE public.platform_admin_audit_events ADD CONSTRAINT test_fail_model_audit
 CHECK (action <> 'ai_models.plan_updated');
SET ROLE service_role;
DO $$
DECLARE
 models jsonb := '[{"model_id":"openai/model-new","label":"First"},{"model_id":"google/model-new","label":"Second"}]';
 move jsonb := '[{"bot_id":500,"company_id":200,"provider":"google","model":"google/model-new"}]';
 added jsonb := '["openai/model-new","google/model-new"]';
 removed jsonb := '["openai/gpt-6-luna","google/gemini-3.8-flash"]';
 default_id text := 'openai/model-new';
BEGIN
 BEGIN
   PERFORM public.apply_ai_plan_lineup(2,'essential',models,move,'Update models',added,removed,default_id,1,'[]');
   RAISE EXCEPTION 'Model management was allowed without a module grant';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 BEGIN
   PERFORM public.apply_ai_plan_lineup(1,'essential',models,jsonb_set(move,'{0,company_id}','100'::jsonb),
                                      'Update models',added,removed,default_id,1,'[]');
   RAISE EXCEPTION 'Cross-company move was allowed';
 EXCEPTION WHEN serialization_failure THEN NULL; END;
 BEGIN
   PERFORM public.apply_ai_plan_lineup(1,'essential',models,jsonb_set(move,'{0,model}','"google/outside"'::jsonb),
                                      'Update models',added,removed,default_id,1,'[]');
   RAISE EXCEPTION 'Move outside the new lineup was allowed';
 EXCEPTION WHEN serialization_failure THEN NULL; END;
 BEGIN
   PERFORM public.apply_ai_plan_lineup(1,'essential',models,'[]'::jsonb,'Update models',added,removed,default_id,0,'[]');
   RAISE EXCEPTION 'Save ignored a newly stale bot';
 EXCEPTION WHEN serialization_failure THEN NULL; END;
 BEGIN
   PERFORM public.apply_ai_plan_lineup(1,'essential',models,move,'Update models',added,removed,default_id,0,'[]');
   RAISE EXCEPTION 'Incorrect audit move count was accepted';
 EXCEPTION WHEN serialization_failure THEN NULL; END;
 IF EXISTS (SELECT 1 FROM public.ai_plan_models) THEN RAISE EXCEPTION 'Invalid move changed lineup'; END IF;
 PERFORM public.set_platform_staff_access(1,2,'admin','{"billing":true,"support":true,"customers":false,"ai_models":true}','Grant model editing');
 BEGIN
   PERFORM public.apply_ai_plan_lineup(2,'essential',models,move,'Update models',added,removed,default_id,1,'[]');
   RAISE EXCEPTION 'Model write succeeded without audit';
 EXCEPTION WHEN check_violation THEN
   IF SQLERRM NOT LIKE '%test_fail_model_audit%' THEN RAISE; END IF;
 END;
END $$;
RESET ROLE;
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM public.ai_plan_models)
 OR (SELECT model_name FROM public.chatbots WHERE id=500) IS DISTINCT FROM 'google/retired'
 OR EXISTS (SELECT 1 FROM public.platform_admin_audit_events WHERE action='ai_models.plan_updated') THEN
   RAISE EXCEPTION 'Failed audit did not roll back the lineup and bot move';
 END IF;
END $$;
ALTER TABLE public.platform_admin_audit_events DROP CONSTRAINT test_fail_model_audit;
SET ROLE service_role;
DO $$ BEGIN
 IF public.apply_ai_plan_lineup(2,'essential',
     '[{"model_id":"openai/model-new","label":"First"},{"model_id":"google/model-new","label":"Second"}]',
     '[{"bot_id":500,"company_id":200,"provider":"google","model":"google/model-new"}]',
     'Update models','["openai/model-new","google/model-new"]','["openai/gpt-6-luna","google/gemini-3.8-flash"]',
     'openai/model-new',1,'[]') <> 1 THEN RAISE EXCEPTION 'Move count incorrect'; END IF;
 -- A second writer read the old defaults. Its bot move count still matches.
 BEGIN
   PERFORM public.apply_ai_plan_lineup(2,'essential','[{"model_id":"google/model-new","label":"Second"}]',
       '[]','Concurrent edit','["google/model-new"]','["openai/gpt-6-luna","google/gemini-3.8-flash"]',
       'google/model-new',0,'[]');
   RAISE EXCEPTION 'An outdated lineup produced a new audit event';
 EXCEPTION WHEN serialization_failure THEN
   IF SQLERRM <> 'bot_moves_changed' THEN RAISE; END IF;
 END;
 IF (SELECT count(*) FROM public.platform_admin_audit_events WHERE action='ai_models.plan_updated') <> 1 OR
    NOT EXISTS (SELECT 1 FROM public.platform_admin_audit_events WHERE action='ai_models.plan_updated'
       AND platform_admin_user_id=2 AND resource_type='ai_plan_models' AND resource_id='essential'
       AND metadata='{"outcome":"success","http_method":"PUT","endpoint":"/api/platform-admin/ai-models/plans/<plan_code>",
         "plan":"essential","default":"openai/model-new","bots_moved":1,"reason":"Update models",
         "added":["openai/model-new","google/model-new"],"removed":["openai/gpt-6-luna","google/gemini-3.8-flash"]}'::jsonb)
 THEN RAISE EXCEPTION 'Model update audit missing or incorrect'; END IF;
 IF (SELECT jsonb_agg(model_id ORDER BY sort_order) FROM public.ai_plan_models WHERE plan_code='essential')
     IS DISTINCT FROM '["openai/model-new","google/model-new"]'::jsonb THEN
   RAISE EXCEPTION 'Plan order changed';
 END IF;
 IF public.apply_ai_plan_lineup(2,'essential','[{"model_id":"google/model-new","label":"Second"}]',
     '[]','Refreshed edit','[]','["openai/model-new"]','google/model-new',0,
     '["openai/model-new","google/model-new"]') <> 0 THEN
   RAISE EXCEPTION 'Refreshed zero-move save failed';
 END IF;
END $$;
RESET ROLE;
DO $$ BEGIN
 IF (SELECT model_name FROM public.chatbots WHERE id=500) <> 'google/model-new'
 OR (SELECT model_name FROM public.chatbots WHERE id=600) <> 'google/retired' THEN
   RAISE EXCEPTION 'Move changed the wrong bots';
 END IF;
END $$;
INSERT INTO public.subscription_plans VALUES (30,'advanced'),(40,'free');
INSERT INTO public.company_subscriptions(company_id,plan_id,status,created_at) VALUES
 (300,30,'past_due','2026-02-01'),(400,20,'active','2026-02-01'),
 (500,10,'active','2026-01-01'),(500,40,'trialing','2026-02-01');
INSERT INTO public.chatbots(id,company_id,ai_provider,model_name,status,deleted_at) VALUES
 (601,200,'anthropic','anthropic/retired','archived',now()),
 (602,300,'anthropic','anthropic/retired','active',NULL),
 (603,400,'google','google/retired','active',NULL),
 (604,400,'openai','openai/gpt-6.1-sol','active',NULL),
 (605,500,'deepseek','deepseek-v4-flash','active',NULL),
 (606,999,'google','google/retired','archived',now()),
 (607,200,'google','google/gemini-3.8-flash ','active',NULL),
 (608,400,'google','google/still-offered','archived',now()),
 (609,400,'google','google/removed','archived',now()),
 (610,400,'anthropic','anthropic/removed','archived',now()),
 (611,300,'anthropic','anthropic/removed','archived',now());
INSERT INTO public.ai_plan_models(plan_code,model_id,provider,label,sort_order)
VALUES ('pro','openai/current','openai','First',0), ('pro','google/current','google','Second',1),
       ('pro','google/still-offered','google','Third',2);
SET ROLE service_role;
DO $$
DECLARE result public.chatbots; sample record;
BEGIN
 IF EXISTS (SELECT 1 FROM public.restore_paid_plan_bot(608,999,'pro','openai','openai/code')) THEN
   RAISE EXCEPTION 'Cross-company restore changed a bot';
 END IF;
 FOR sample IN SELECT * FROM (VALUES
    (608,400,'pro','google','google/still-offered'), -- keep a valid nondefault model of the same brand
    (609,400,'pro','google','google/current'), (610,400,'pro','openai','openai/current'),
    (611,300,'advanced','anthropic','anthropic/claude-haiku-4.5')
 ) AS cases(id,company_id,plan,provider,model) LOOP
   SELECT * INTO STRICT result FROM public.restore_paid_plan_bot(
       sample.id,sample.company_id,sample.plan,'anthropic','anthropic/claude-haiku-4.5');
   IF (result.ai_provider,result.model_name,result.status,result.is_active)
       IS DISTINCT FROM (sample.provider,sample.model,'active'::text,TRUE)
      OR result.deleted_at IS NOT NULL OR result.updated_at IS NULL THEN
       RAISE EXCEPTION 'Restore failed for sample %',sample.id;
   END IF;
 END LOOP;
 IF EXISTS (SELECT 1 FROM public.restore_paid_plan_bot(608,400,'pro','openai','openai/code')) THEN
   RAISE EXCEPTION 'Restore changed an already active bot';
 END IF;
END $$;
RESET ROLE;
\ir ../data/096_ai_plan_models_rollback.sql
DO $$ BEGIN
 IF to_regclass('public.ai_plan_models') IS NOT NULL
 OR to_regprocedure('public.restore_paid_plan_bot(bigint,bigint,text,text,text)') IS NOT NULL
 OR to_regprocedure('public.apply_ai_plan_lineup(bigint,text,jsonb,jsonb,text,jsonb,jsonb,text,integer,jsonb)') IS NOT NULL
 OR EXISTS (SELECT 1 FROM public.platform_admin_users WHERE modules ? 'ai_models') THEN
   RAISE EXCEPTION 'Rollback failed to restore the staff schema';
 END IF;
 PERFORM public.set_platform_staff_access(1,2,'admin','{"billing":true,"support":true,"customers":false}','Three module grants');
 IF EXISTS (
   SELECT 1 FROM (VALUES
      (500,'google','google/gemini-3.8-flash'), (600,'google','google/gemini-3.8-flash'),
      (601,'openai','openai/gpt-6-luna'), (602,'anthropic','anthropic/claude-haiku-4.5'),
      (603,'google','google/gemini-3.1-pro-preview'), (604,'openai','openai/gpt-6.1-sol'),
      (605,'deepseek','deepseek-v4-flash'), (606,'google','google/retired'),
      (607,'google','google/gemini-3.8-flash')
   ) AS expected(id,provider,model)
   LEFT JOIN public.chatbots b USING (id)
   WHERE (b.ai_provider,b.model_name) IS DISTINCT FROM (expected.provider,expected.model)
      OR (expected.id IN (604,605,606) AND b.updated_at IS NOT NULL)
 ) THEN RAISE EXCEPTION 'Rollback did not restore only off-plan paid bots to their code defaults'; END IF;
END $$;
SELECT 'PASS: staff gates, 096 reapply, atomic model audit and moves, paid restore and rollback' AS result;
