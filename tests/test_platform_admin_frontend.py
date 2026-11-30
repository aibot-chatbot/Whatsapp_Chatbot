"""Contracts for the Super Admin and Admin portals and their shared API client."""

import re
import unittest
from pathlib import Path

from tests.frontend_pages import page_source_path, WEB_PUBLIC_JS

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
PAGES = [page_source_path(name) for name in ("superadmin.html", "admin.html")]
API = FRONTEND / "assets/js/platform-admin-api.js"
SHELL = FRONTEND / "assets/js/platform-admin-shell.js"
PORTAL = FRONTEND / "assets/js/superadmin-portal.js"
SIDEBAR = FRONTEND / "sidebar-component.js"
SUPPORT_JS = WEB_PUBLIC_JS / "support.js"


def read(path):
    return path.read_text(encoding="utf-8")


class TestPlatformAdminPageGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shell = read(SHELL)
        cls.controllers = [read(PORTAL), read(FRONTEND / "assets/js/admin-portal.js")]

    def test_both_portals_start_hidden_and_load_auth_before_data(self):
        for page, app_id in zip(PAGES, ("platform-app", "admin-app")):
            html = read(page)
            self.assertRegex(html, rf'<div id="{app_id}"[^>]* hidden')
            for marker in ('aria-busy="true"', "Checking access", 'class="skip-link"', "<main", "aria-live"):
                self.assertIn(marker, html)
            self.assertLess(html.index("assets/js/auth.js"), html.index("assets/js/platform-admin-api.js"))
            self.assertLess(html.index("assets/js/platform-admin-api.js"), html.index(f"assets/js/{page.stem}-portal.js"))
        self.assertIn("shell.start({ onAuthorized:", self.controllers[0])
        self.assertLess(self.shell.index("PlatformAdminApi.getMe"), self.shell.index("await lifecycle.onAuthorized(identity)"))
        self.assertIn("await api.getMe(", self.controllers[1])

    def test_no_tenant_role_or_forged_local_flag_can_bypass_gate(self):
        sources = "\n".join([self.shell] + self.controllers + [read(API)])
        forbidden = [
            "requireAdminOrOwner",
            'sessionStorage.getItem("user")',
            "users.role",
            "jwt_decode",
            "atob(",
            "platform_admin_claim",
            "platformAdminFlag",
        ]
        for marker in forbidden:
            self.assertNotIn(marker, sources)
        self.assertIn('sessionStorage.getItem("token")', self.shell)

    def test_platform_state_is_not_persisted(self):
        sources = "\n".join([read(API), self.shell] + self.controllers)
        self.assertNotIn("localStorage", sources)
        self.assertNotIn("sessionStorage.setItem", sources)


class TestPlatformAdminShell(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shell = read(SHELL)

    def test_retired_platform_pages_and_links_are_absent(self):
        self.assertEqual(list((ROOT / "web/src/pages").glob("platform-admin*.astro")), [])
        pattern = re.compile(r"platform-admin(?:-[a-z-]+)?\.html")
        for folder, extension in (("frontend/assets/js", "*.js"), ("web/src", "*.astro"),
                                  ("web/public", "*.js")):
            for source in (ROOT / folder).rglob(extension):
                self.assertIsNone(pattern.search(read(source)), str(source))

    def test_return_to_tenant_app_points_to_bots(self):
        self.assertGreaterEqual(self.shell.count('href = "bots.html"'), 1)

    def test_access_failures_clear_state_before_fixed_screen(self):
        for category, state in [
            ("access_denied", "access_denied"),
            ("unavailable", "unavailable"),
        ]:
            branch = re.search(
                rf'if \(category === "{category}"\) \{{(.*?)\n        \}}',
                self.shell,
                flags=re.S,
            )
            self.assertIsNotNone(branch)
            body = branch.group(1)
            self.assertLess(body.index("clearPlatformState();"), body.index(f'showBlockingState("{state}")'))

    def test_unauthorized_clears_state_then_logs_out(self):
        branch = re.search(
            r'if \(category === "unauthenticated"\) \{(.*?)\n        \}',
            self.shell,
            flags=re.S,
        ).group(1)
        self.assertLess(branch.index("clearPlatformState();"), branch.index("logout();"))

    def test_request_registry_aborts_replaced_and_all_active_requests(self):
        self.assertIn("requests: new Map()", self.shell)
        self.assertIn("if (previous) previous.controller.abort();", self.shell)
        self.assertIn("entry.controller.abort();", self.shell)
        self.assertIn('window.addEventListener("pagehide", clearPlatformState)', self.shell)

    def test_epoch_prevents_late_response_from_restoring_data(self):
        self.assertIn("lifecycle.epoch += 1", self.shell)
        self.assertIn("if (requestEpoch !== lifecycle.epoch)", self.shell)
        self.assertIn("node.replaceChildren();", self.shell)


class TestPlatformAdminApiClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = read(API)
        cls.auth = read(FRONTEND / "assets" / "js" / "auth.js")

    def test_public_client_exposes_approved_platform_methods(self):
        exported = re.search(
            r"window\.PlatformAdminApi = Object\.freeze\(\{(.*?)\}\);",
            self.api,
            flags=re.S,
        ).group(1)
        keys = re.findall(r"^\s*([A-Za-z][A-Za-z0-9]*):", exported, flags=re.M)
        self.assertEqual(
            keys,
            [
                "getMe",
                "listOpenRouterKeys",
                "addOpenRouterKey",
                "getOpenRouterKeyCompanies",
                "setOpenRouterKeyMaxClients",
                "replaceOpenRouterKey",
                "listApprovalRequests",
                "getApprovalRequest",
                "createApprovalRequest",
                "decideApprovalRequest",
                "updatePlatformAdminAccess",
                "recheckCompanyBillingOrder",
                "getOverview",
                "getBillingOverview",
                "listBillingCompanies",
                "listCompanies",
                "listSafetyFlags",
                "listAuditEvents",
                "listPlatformAdminUsers",
                "getPlatformAdminUser",
                "createPlatformAdminUser",
                "setPlatformAdminUserActive",
                "getCompany",
                "suspendCompany",
                "restoreCompany",
                "getCompanySubscription",
                "listCompanySubscriptionHistory",
                "getCompanyAiCreditUsage",
                "listCompanyAiCreditTransactions",
                "listCompanyBillingOrders",
                "listCompanyUsers",
                "listCompanyChatbots",
                "listSupportCases",
                "createSupportCase",
                "getSupportCase",
                "listSupportCaseAssignees",
                "listTenantSupportRequests",
                "getTenantSupportRequest",
                "updateTenantSupportRequest",
                "convertTenantSupportRequest",
                "addSupportCaseNote",
                "listSupportCaseReplies",
                "createSupportCaseReply",
                "assignSupportCase",
                "updateSupportCaseStatus",
                "updateSupportCasePriority",
            ],
        )

    def test_client_uses_allowlisted_methods_and_has_no_generic_public_request(self):
        self.assertIn('const requestMethod = method || "GET"', self.api)
        self.assertIn('method: requestMethod', self.api)
        self.assertNotIn('method: "PUT"', self.api)
        self.assertNotIn('method: "DELETE"', self.api)
        self.assertNotIn('"PUT"', self.api)
        self.assertNotIn('"DELETE"', self.api)
        self.assertNotIn("request: platformFetch", self.api)
        self.assertNotIn("mutation: platformFetch", self.api)
        self.assertNotIn("publicRequest", self.api)
        self.assertNotIn("genericMutation", self.api)
        self.assertNotIn("/api/admin/billing", self.api)
        approved_mutations = {
            "addOpenRouterKey": ("/openrouter-keys", "POST"),
            "setOpenRouterKeyMaxClients": ('/openrouter-keys/" + id + "/max-clients', "PATCH"),
            "replaceOpenRouterKey": ('/openrouter-keys/" + id + "/replace', "POST"),
            "createSupportCase": ("/support-cases", "POST"),
            "updateTenantSupportRequest": ("/tenant-support-requests/\" + String(requestId)", "PATCH"),
            "convertTenantSupportRequest": ("/tenant-support-requests/\" + String(requestId) + \"/convert", "POST"),
            "addSupportCaseNote": ("/support-cases/\" + id + \"/notes", "POST"),
            "createSupportCaseReply": ("/support-cases/\" + id + \"/replies", "POST"),
            "assignSupportCase": ("/support-cases/\" + id + \"/assignment", "PATCH"),
            "updateSupportCaseStatus": ("/support-cases/\" + id + \"/status", "PATCH"),
            "updateSupportCasePriority": ("/support-cases/\" + id + \"/priority", "PATCH"),
            "createPlatformAdminUser": ("/platform-admin-users", "POST"),
            "setPlatformAdminUserActive": ("/platform-admin-users/\" + id + \"/active", "PATCH"),
            "suspendCompany": ("/companies/\" + id + \"/suspend", "POST"),
            "restoreCompany": ("/companies/\" + id + \"/restore", "POST"),
            "createApprovalRequest": ("/approval-requests", "POST"),
            "decideApprovalRequest": ('approvalPath(approvalId) + "/decision"', "POST"),
            "updatePlatformAdminAccess": ('requirePlatformAdminUserId(mappingId) + "/access"', "PATCH"),
            "recheckCompanyBillingOrder": ('String(orderId) + "/recheck"', "POST"),
        }
        seen_mutations = {}
        for function_name, body in re.findall(
            r"function (\w+)\([^)]*\) \{(.*?)\n    \}",
            self.api,
            flags=re.S,
        ):
            if '"POST"' not in body and '"PATCH"' not in body:
                continue
            seen_mutations[function_name] = body
        self.assertEqual(set(seen_mutations), set(approved_mutations))
        for function_name, (path_fragment, method) in approved_mutations.items():
            body = seen_mutations[function_name]
            self.assertIn(path_fragment, body)
            self.assertIn(f'"{method}"', body)
        for forbidden in (
            "/billing",
            "/companies/\" + id + \"/users",
            "/companies/\" + id + \"/subscription",
            "/companies/\" + id + \"/ai-credit",
            "/companies/\" + id + \"/billing-orders",
            "/chatbots",
            "/imperson",
            "/export",
            "/delete",
            "/messages",
        ):
            # The approved, ID-scoped recheck retries an existing payment only.
            other_mutations = (body for name, body in seen_mutations.items()
                               if name != "recheckCompanyBillingOrder")
            self.assertNotIn(forbidden, "\n".join(other_mutations))

    def test_tenant_support_intake_viewer_is_get_only_and_validates_display_paths(self):
        list_function = re.search(
            r"function listTenantSupportRequests\(options\) \{(.*?)\n    \}",
            self.api, flags=re.S,
        ).group(1)
        detail_function = re.search(
            r"function getTenantSupportRequest\(requestId, options\) \{(.*?)\n    \}",
            self.api, flags=re.S,
        ).group(1)
        self.assertIn('"/tenant-support-requests?', list_function)
        self.assertIn('"/tenant-support-requests/"', detail_function)
        self.assertNotIn('"POST"', list_function + detail_function)
        self.assertNotIn('"PATCH"', list_function + detail_function)
        self.assertIn('"invalid_request_id"', detail_function)
        for function_name in (
            "updateTenantSupportRequest",
            "convertTenantSupportRequest",
            "listSupportCaseReplies",
            "createSupportCaseReply",
        ):
            self.assertIn(function_name + ":", self.api)

    def test_audit_event_client_uses_only_approved_filters(self):
        function = re.search(
            r"function listAuditEvents\(options\) \{(.*?)\n    \}",
            self.api,
            flags=re.S,
        ).group(1)
        for key in [
            "limit",
            "offset",
            "action",
            "resource_type",
            "actor_user_id",
            "resource_id",
            "created_after",
            "created_before",
        ]:
            self.assertIn(key, function)
        for forbidden in ["metadata", "search", "sort_by", "export", "download"]:
            self.assertNotIn(forbidden, function)
        self.assertIn('platformFetch("/audit-events?"', function)

    def test_bearer_token_comes_from_existing_authenticated_session_helper(self):
        self.assertIn("authenticatedFetch(API_ROOT + path", self.api)
        self.assertIn('const token = sessionStorage.getItem("token")', self.auth)
        self.assertIn('options.headers["Authorization"] = `Bearer ${token}`', self.auth)
        self.assertNotIn("token=", self.api)

    def test_company_ids_are_validated_before_any_fetch(self):
        validator = re.search(
            r"function requireCompanyId\(companyId\) \{(.*?)\n    \}",
            self.api,
            flags=re.S,
        ).group(1)
        self.assertIn("Number.isSafeInteger(companyId)", validator)
        self.assertIn("companyId <= 0", validator)
        for function_name in [
            "getCompany",
            "suspendCompany",
            "restoreCompany",
            "getCompanySubscription",
            "listCompanySubscriptionHistory",
            "getCompanyAiCreditUsage",
            "listCompanyAiCreditTransactions",
            "listCompanyBillingOrders",
            "listCompanyUsers",
            "listCompanyChatbots",
        ]:
            body = re.search(
                rf"function {function_name}\(companyId, options\) \{{(.*?)\n    \}}",
                self.api,
                flags=re.S,
            ).group(1)
            self.assertLess(body.index("requireCompanyId(companyId)"), body.index("platformFetch("))

    def test_company_lifecycle_controls_are_bounded_and_confirmed(self):
        company = read(PORTAL)
        action = company.split('if (action === "suspend-company"', 1)[1].split('if (action ===', 1)[0]
        self.assertIn("confirmAction(", action)
        self.assertIn("Customer users will lose access", action)
        self.assertIn("api.suspendCompany", action)
        self.assertIn("api.restoreCompany", action)
        for forbidden in (
            "delete company",
            "impersonat",
            "password reset",
            "manual credit",
            "role selector",
            "subscription mutation",
        ):
            self.assertNotIn(forbidden, action.casefold())

    def test_support_case_ids_use_invalid_case_id_validator(self):
        validator = re.search(
            r"function requireCaseId\(caseId\) \{(.*?)\n    \}",
            self.api,
            flags=re.S,
        ).group(1)
        self.assertIn('"invalid_case_id"', validator)
        for function_name in [
            "getSupportCase",
            "addSupportCaseNote",
            "listSupportCaseReplies",
            "createSupportCaseReply",
            "assignSupportCase",
            "updateSupportCaseStatus",
            "updateSupportCasePriority",
        ]:
            body = re.search(
                rf"function {function_name}\(caseId,.*?\) \{{(.*?)\n    \}}",
                self.api,
                flags=re.S,
            ).group(1)
            self.assertLess(body.index("requireCaseId(caseId)"), body.index("platformFetch("))

    def test_fixed_error_categories_cover_required_conditions(self):
        for marker in [
            'status === 400) return "validation"',
            'status === 401) return "unauthenticated"',
            'status === 403) return "access_denied"',
            'status === 404) return "not_found"',
            'status === 503) return "unavailable"',
            'error.name === "AbortError"',
        ]:
            self.assertIn(marker, self.api)

    def test_client_does_not_log_or_return_raw_error_messages(self):
        self.assertNotIn("console.", self.api)
        self.assertNotIn("payload.message", self.api)
        self.assertNotIn("response.text", self.api)


class TestTenantPageIsolation(unittest.TestCase):
    def test_tenant_support_has_bounded_authenticated_submission_form(self):
        page = read(page_source_path("support.html")) + read(SUPPORT_JS)
        self.assertIn("<h1>Support</h1>", page)
        self.assertIn('id="support-request-form"', page)
        self.assertIn('authenticatedFetch("/api/support/requests"', page)
        self.assertIn("Do not include passwords, tokens, cookies, payment details", page)
        # Sidebar and login pins move to page-smoke.spec.js's AppLayout support branch.
        self.assertNotIn("Platform Administration", page)
        self.assertNotIn("PlatformAdminShell", page)
        self.assertNotIn("/api/platform-admin", page)
        payload = page.split("var values = {", 1)[1].split("};", 1)[0]
        for field in ("category", "title", "redacted_description"):
            self.assertIn(field, payload)
        # `priority` was forbidden here until the Help Desk redesign. It is now
        # tenant input: the requester states their own urgency (low/normal/urgent)
        # so staff can triage, and the server enum-validates it. It grants no
        # entitlement and feeds no billing or access decision, which makes it a
        # peer of `category`. `status` is different and stays forbidden - the
        # platform alone owns a request's lifecycle state.
        for forbidden in (
            "company_id", "user_id", "platform_admin", "status",
            "assignment", "audit_metadata", "payment_reference", "token", "cookie",
        ):
            self.assertNotIn(forbidden, payload)
        for forbidden_control in (
            "support-request-inbox",
            "support-request-message", "send message", "email integration",
            "type=\"file\"", "billing-action", "impersonation-control",
            "support-request-export", "support-request-chart",
        ):
            self.assertNotIn(forbidden_control, page.lower())
        self.assertIn("Support History", page)
        self.assertIn('authenticatedFetch("/api/support/requests?limit=25&offset=0"', page)
        self.assertIn('authenticatedFetch("/api/support/requests/" + String(requestId)', page)
        self.assertIn("Tenant-visible replies", page)

    def test_ordinary_tenant_sidebar_has_no_platform_entry(self):
        sidebar = read(SIDEBAR).lower()
        self.assertNotIn("platform-admin", sidebar)
        self.assertNotIn("platform administration", sidebar)


class TestSuperAdminSafetyFlags(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.portal = read(FRONTEND / "assets" / "js" / "superadmin-portal.js")
        cls.api = read(API)
        cls.safety = cls.portal.split("const safetyCategories =", 1)[1].split("async function render()", 1)[0]

    def test_section_uses_existing_super_admin_gate_and_request_lifecycle(self):
        self.assertIn('["safety", "Safety flags", "shield", ""]', self.portal)
        self.assertIn('if (route === "safety") { await safetyFlags(sequence); return; }', self.portal)
        self.assertIn('current?.platform_role !== "super_admin"', self.portal)
        self.assertIn('shell.runRequest("view", signal => api.listSafetyFlags', self.safety)
        self.assertIn('sequence !== viewSequence || !identity', self.safety)

    def test_safety_data_uses_text_nodes_and_hides_child_rule(self):
        self.assertIn('document.createElement(tag)', self.safety)
        self.assertIn('node.textContent = text', self.safety)
        self.assertIn('document.createTextNode', self.safety)
        self.assertNotIn('innerHTML', self.safety)
        self.assertNotIn('insertAdjacentHTML', self.safety)
        self.assertIn('item.category === "child_sexual" ? "Hidden for child safety" : item.rule', self.safety)
        for forbidden in ('item.payload', 'item.message', 'item.customer_phone', 'item.customer_name'):
            self.assertNotIn(forbidden, self.safety)

    def test_filters_tables_and_count_scope_are_accessible(self):
        for marker in ('"safety-days"', '"safety-company"', '"safety-category"', 'labelNode.htmlFor = id',
                       'form.reportValidity()', 'region.tabIndex = 0', 'cell.scope = "col"',
                       'status.setAttribute("aria-live", "polite")', '"warning"', '"pause_requested"',
                       '"Client summary · last 7 days"', '"Category counts · displayed flags"',
                       '"Recent flags · newest first"', 'maximum 200', 'full last 7 days'):
            self.assertIn(marker, self.safety)
        self.assertIn('days.max = "30"', self.safety)
        self.assertIn('Self-harm and log-mode flags do not count.', self.safety)
        self.assertIn('this view never pauses a Client.', self.safety)

    def test_shared_api_forwards_filters_and_abort_signal(self):
        method = self.api.split('function listSafetyFlags(options) {', 1)[1].split('function listAuditEvents', 1)[0]
        for marker in ('params.set("days", String(config.days ?? 7))',
                       'params.set("company_id", String(config.companyId))',
                       'params.set("category", config.category)',
                       'platformFetch("/safety-flags?" + params.toString(), config.signal)'):
            self.assertIn(marker, method)


class TestSuperAdminAiModels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.portal = read(PORTAL)
        cls.admin_portal = read(FRONTEND / "assets" / "js" / "admin-portal.js")
        cls.ai_models = read(FRONTEND / "assets" / "js" / "ai-models-admin.js")
        cls.ai_css = read(FRONTEND / "assets" / "css" / "ai-models-admin.css")
        cls.superadmin_css = read(FRONTEND / "assets" / "css" / "superadmin-portal.css")

    def test_route_and_module_gate_follow_portal_conventions(self):
        self.assertIn('["ai-models", "AI models", "settings", ""]', self.portal)
        self.assertIn('id !== "api-keys" || identity?.platform_role === "super_admin"', self.portal)
        self.assertIn(
            'id !== "ai-models" || identity?.platform_role === "super_admin" || identity?.modules?.ai_models === true',
            self.portal,
        )
        self.assertIn('if (route === "ai-models") {', self.portal)
        self.assertIn('if (!canManageAiModels()) handleAuthorization({ category: "access_denied" });', self.portal)
        self.assertIn(
            'else AiModelsAdmin.mount($("#main"), { toast, onAuthError: kind => handleAuthorization({ category: kind }) });',
            self.portal,
        )
        self.assertIn('if (route !== "ai-models" && window.AiModelsAdmin) AiModelsAdmin.unmount();', self.portal)
        self.assertIn('AiModelsAdmin.isDirty()', self.portal)

    def test_admin_portal_gates_ai_models_by_module_and_mounts_shared_screen(self):
        for marker in (
            "['ai-models','AI models','models','ai_models']",
            "models:'<rect",
            "navItems.filter(item=>!item[3]||can(item[3]))",
            "const module=navItems.find(item=>item[0]===r.page)?.[3];if(module&&!can(module))",
            "'ai-models':aiModelsPage",
            "AiModelsAdmin.mount($('#ai-models-root'),{toast,onAuthError:kind=>blockAccess({category:kind})})",
            "AiModelsAdmin.unmount()",
            "['billing','support','customers','ai_models']",
        ):
            self.assertIn(marker, self.admin_portal)

    def test_both_portal_pages_load_ai_models_assets_before_portal_script(self):
        for page in PAGES:
            html = read(page)
            portal_css = f"assets/css/{page.stem}-portal.css"
            portal_js = f"assets/js/{page.stem}-portal.js"
            self.assertIn("assets/css/ai-models-admin.css", html)
            self.assertIn("assets/js/ai-models-admin.js", html)
            self.assertLess(html.index(portal_css), html.index("assets/css/ai-models-admin.css"))
            self.assertLess(html.index("assets/css/ai-models-admin.css"), html.index("assets/css/app-preferences.css"))
            self.assertLess(html.index("assets/js/auth.js"), html.index("assets/js/ai-models-admin.js"))
            self.assertLess(html.index("assets/js/platform-admin-api.js"), html.index("assets/js/ai-models-admin.js"))
            self.assertLess(html.index("assets/js/ai-models-admin.js"), html.index(portal_js))

    def test_superadmin_portal_no_longer_contains_moved_ai_models_code(self):
        self.assertLessEqual(len(self.portal.splitlines()), 800)
        self.assertLessEqual(len(self.ai_models.splitlines()), 800)
        for moved in (
            "AI_EDITABLE_PLANS",
            "aiModelsApi",
            "aiModelsRequest",
            "aiModelsView",
            "renderAiPlanCard",
            "openAiCatalogDrawer",
            "saveAiPlan",
            "reloadAiPlansAfterSave",
            "renderAiPreviewSummary",
            "aiModelsState",
        ):
            self.assertNotIn(moved, self.portal)
        for moved_css in (".ai-plans-grid", ".ai-plan-card"):
            self.assertNotIn(moved_css, self.superadmin_css)
            self.assertIn(moved_css, self.ai_css)
        for shared_css in (".ai-picker-dialog", ".ai-confirm-dialog", "var(--text,var(--ink))", "var(--raised,var(--canvas))"):
            self.assertIn(shared_css, self.ai_css)
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", self.ai_css))

    def test_uses_all_four_ai_models_endpoints_via_authenticated_fetch(self):
        for marker in (
            'window.AiModelsAdmin = Object.freeze({ mount, unmount, isDirty });',
            'authenticatedFetch(url,',
            '"/api/platform-admin/ai-models/plans"',
            '"/api/platform-admin/ai-models/openrouter-catalog"',
            '`/api/platform-admin/ai-models/plans/${encodeURIComponent(planCode)}/preview`',
            'method: "POST"',
            '`/api/platform-admin/ai-models/plans/${encodeURIComponent(planCode)}`',
            'method: "PUT"',
            'new AbortController()',
        ):
            self.assertIn(marker, self.ai_models)

    def test_team_and_permissions_include_ai_models_module(self):
        for marker in (
            '{ key: "ai_models", label: "AI models", shortLabel: "AI models"',
            'staffModuleKeys.filter(key => item.modules?.[key] === true).map(key => staffModuleNames[key])',
            'STAFF_MODULES.map(({ key, label, description }) =>',
            'const modules = Object.fromEntries(staffModuleKeys.map(key => [key, role === "super_admin" || $(`#module-${key}`).checked]));',
            'if (event.target.id === "staff-role") staffModuleKeys.forEach(',
        ):
            self.assertIn(marker, self.portal)

    def test_screen_escapes_api_strings_uses_native_dialogs_and_has_no_inline_handlers(self):
        for marker in (
            'esc(',
            'document.createElement("dialog")',
            'setAttribute("aria-labelledby"',
            '.showModal()',
            'addEventListener("cancel"',
            'AI_REASON_MIN = 3, AI_REASON_MAX = 500',
            'reason.length < AI_REASON_MIN || reason.length > AI_REASON_MAX',
            'confirm_bot_moves: expectedMoves',
            'error?.status === 409 && error?.code === "bot_moves_changed"',
            'error?.status === 503 || error?.code === "openrouter_catalog_unavailable"',
            '"ai-retry-catalog", "Retry"',
            'AI_MODEL_MIN = 1, AI_MODEL_MAX = 6',
            'per 1M tokens in/out',
        ):
            self.assertIn(marker, self.ai_models)
        self.assertIsNone(re.search(r"\bon(?:click|change|input|submit|keydown)\s*=", self.ai_models, re.I))
        for forbidden in (
            "localStorage",
            "sessionStorage.setItem",
            "console.",
            "PlatformAdminShell",
            "confirmAction(",
            "routeInfo(",
            "details(",
        ):
            self.assertNotIn(forbidden, self.ai_models)

    def test_admin_portal_guards_dirty_ai_models_lists_module_and_blocks_ctrl_k_on_open_dialog(self):
        hashchange = self.admin_portal.split("window.addEventListener('hashchange',", 1)[1].split(
            "window.addEventListener('beforeunload',", 1
        )[0]
        beforeunload = self.admin_portal.split("window.addEventListener('beforeunload',", 1)[1].split(
            "window.addEventListener('pagehide',", 1
        )[0]
        for marker in (
            "window.AiModelsAdmin?.isDirty()",
            "history.replaceState(null,'',state.acceptedHash)",
            "Discard changes and leave?",
            "Your unsaved edits will be lost.",
            "Unsaved AI model changes",
            "Leave page",
            'data-action="leave-page"',
        ):
            self.assertIn(marker, hashchange)
        self.assertIn("case 'leave-page':", self.admin_portal)
        self.assertIn("window.AiModelsAdmin?.isDirty()", beforeunload)
        self.assertIn("event.preventDefault();event.returnValue='';", beforeunload)

        profile = self.admin_portal.split("function profilePage()", 1)[1].split("function toast(", 1)[0]
        self.assertIn("['ai_models','AI models','Paid-plan model lineups and bot move previews.']", profile)
        denied = self.admin_portal.split("function accessDenied()", 1)[1].split("function loading()", 1)[0]
        self.assertIn("Billing, Help Desk, Customer Management, and AI models separately.", denied)

        keydown = self.admin_portal.split("document.addEventListener('keydown',", 1)[1].split(
            "window.addEventListener('hashchange',", 1
        )[0]
        self.assertIn("if(!document.querySelector('dialog[open]'))globalSearch();", keydown)
        self.assertNotIn("!$('#dialog').open", keydown)

    def test_conflict_repreview_invalidates_preview_and_disables_submit_before_await(self):
        handler = self.ai_models.split("function makeSaveConfirmHandler(", 1)[1].split("async function savePlan(", 1)[0]
        self.assertIn("if (!activePreview) return { keepOpen: true };", handler)
        conflict = handler.split('error?.status === 409 && error?.code === "bot_moves_changed"', 1)[1]
        await_preview = 'await runRequest("preview",'
        self.assertLess(conflict.index("activePreview = null;"), conflict.index(await_preview))
        self.assertLess(conflict.index("setConfirmSubmitDisabled(true);"), conflict.index(await_preview))
        self.assertLess(conflict.index(await_preview), conflict.index("activePreview = freshPreview;"))
        self.assertLess(conflict.index("activePreview = freshPreview;"), conflict.index("setConfirmSubmitDisabled(false);"))
        helper = self.ai_models.split("function setConfirmSubmitDisabled(", 1)[1].split("function openConfirmDialog(", 1)[0]
        self.assertIn("submitBtn.disabled = disabled;", helper)
        self.assertIn("submitBtn.dataset.aiWasDisabled = String(disabled);", helper)
        submit = self.ai_models.split("async function onConfirmSubmit(", 1)[1].split("function clearPickerContent(", 1)[0]
        self.assertIn("if (!pendingConfirm || mutating || submitBtn?.disabled) return;", submit)

    def test_auth_errors_delegate_to_on_auth_error_callback_with_inline_fallback(self):
        mount = self.ai_models.split("function mount(", 1)[1]
        self.assertIn('onAuthErrorFn = typeof options?.onAuthError === "function" ? options.onAuthError : null;', mount)
        auth_helpers = self.ai_models.split("function authErrorKind(", 1)[1].split("function errorText(", 1)[0]
        for marker in (
            'error?.status === 401 || error?.category === "unauthenticated") return "unauthenticated"',
            'error?.status === 403 || error?.category === "access_denied") return "access_denied"',
            'if (!kind || typeof callback !== "function") return false;',
            "callback(kind);",
        ):
            self.assertIn(marker, auth_helpers)
        self.assertEqual(self.ai_models.count("if (handleAuthError(error)) return;"), 5)
        for fn_start, fn_end, inline_marker in (
            ("async function loadPlans()", "function renderCatalogRows(", "errorPanelHtml("),
            ("async function openPickerDialog(", "function addCatalogModelToPlan(", "errorPanelHtml("),
            ("async function reloadPlansAfterSave(", "function setConfirmSubmitDisabled(", "paintPlanCard("),
            ("async function savePlan(", "function reorderModel(", "state.errors.set(planCode, message)"),
            ("async function onConfirmSubmit(", "function clearPickerContent(", "if (error?.status === 429) errorNode.textContent ="),
        ):
            body = self.ai_models.split(fn_start, 1)[1].split(fn_end, 1)[0]
            self.assertLess(body.index("if (handleAuthError(error)) return;"), body.index(inline_marker))
