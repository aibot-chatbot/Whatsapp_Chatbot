(function () {
  "use strict";

  const AI_EDITABLE_PLANS = new Set(["essential", "advanced", "pro"]);
  const AI_MODEL_ID_PATTERN = /^(openai|anthropic|google)\/[a-z0-9][a-z0-9._:-]{1,80}$/;
  const AI_MODEL_BRANDS = [["", "All"], ["openai", "OpenAI"], ["anthropic", "Anthropic"], ["google", "Google"]];
  const AI_PLAN_TITLES = { free: "Free trial", essential: "Essential", advanced: "Advanced", pro: "Pro" };
  const AI_MODEL_MIN = 1, AI_MODEL_MAX = 6, AI_LABEL_MAX = 60, AI_REASON_MIN = 3, AI_REASON_MAX = 500;
  const AI_NEW_DAYS_MS = 30 * 86400 * 1000, AI_PREVIEW_MOVES_MAX = 50;
  const ICONS = {
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7h.01"/>',
    x: '<path d="m6 6 12 12M6 18 18 6"/>',
    shield: '<path d="m12 2 9 4v6c0 5-9 10-9 10S3 17 3 12V6Z"/><path d="m8 12 3 3 5-6"/>'
  };

  let container = null, toastFn = () => {}, onAuthErrorFn = null, state = null, mountEpoch = 0, mutating = false;
  let pickerDialog = null, pickerOpener = null, pickerPlanCode = "";
  let confirmDialog = null, confirmOpener = null, confirmPlanCode = "", pendingConfirm = null;
  const controllers = new Map();

  const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
  const count = value => Number.isSafeInteger(value) && value >= 0 ? new Intl.NumberFormat("en-MY").format(value) : "Not available";
  const formatDate = value => value && Number.isFinite(new Date(value).getTime())
    ? new Intl.DateTimeFormat("en-MY", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kuala_Lumpur" }).format(new Date(value))
    : "Not available";
  const titleCase = value => String(value || "Not recorded").replace(/_/g, " ").replace(/\b\w/g, ch => ch.toUpperCase());
  const planDisplayName = planCode => AI_PLAN_TITLES[planCode] || titleCase(planCode);
  const icon = name => `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ICONS.info}</svg>`;
  const noticeHtml = text => `<p class="ai-note">${icon("info")}<span>${esc(text)}</span></p>`;
  const emptyHtml = (title, hint) => `<div class="ai-empty"><h3>${esc(title)}</h3><p>${esc(hint)}</p></div>`;
  const loadingHtml = label => `<div class="ai-loading" role="status" aria-busy="true"><span class="ai-loading-line"></span><p>${esc(label)}</p></div>`;
  const errorPanelHtml = (title, message, action = "", actionLabel = "Retry", extraAttr = "") =>
    `<div class="ai-error-state" role="alert"><h3>${esc(title)}</h3><p>${esc(message)}</p>${action ? `<button type="button" class="button" data-action="${action}" ${extraAttr}>${esc(actionLabel)}</button>` : ""}</div>`;

  function aiModelsError(category, status, code, apiMessage = "") {
    return Object.assign(new Error(category), { name: "AiModelsApiError", category, status, code: code || "ai_models_request_failed", apiMessage });
  }
  function aiModelsCategory(status) {
    if (status === 400) return "validation";
    if (status === 401) return "unauthenticated";
    if (status === 403) return "access_denied";
    if (status === 404) return "not_found";
    if (status === 409) return "conflict";
    if (status === 429) return "rate_limited";
    return "unavailable";
  }
  function authErrorKind(error) {
    if (error?.status === 401 || error?.category === "unauthenticated") return "unauthenticated";
    if (error?.status === 403 || error?.category === "access_denied") return "access_denied";
    return "";
  }
  function handleAuthError(error) {
    const kind = authErrorKind(error), callback = onAuthErrorFn;
    if (!kind || typeof callback !== "function") return false;
    callback(kind);
    return true;
  }
  function errorText(error) {
    if (error?.category === "unauthenticated") return "Your session has expired. Sign in again.";
    if (error?.category === "access_denied") return "Your current permissions do not allow managing AI models.";
    if (error?.status === 429 || error?.category === "rate_limited") return "Too many attempts. Wait a minute before trying again.";
    if (error?.status === 409) return "This record changed. Refresh it before trying again.";
    if (error?.code === "platform_admin_audit_unavailable") return "Activity logging is unavailable. This action could not be confirmed.";
    if (error?.category === "validation") return "The server could not accept these changes. Check the fields and the record's current status.";
    if (error?.category === "not_found") return "This record is no longer available.";
    return "Records could not be loaded or changes confirmed. Check your connection and retry.";
  }
  function requireRows(data, key) {
    if (!data || !Array.isArray(data[key])) throw aiModelsError("unavailable", 0, "malformed_response");
    return data[key];
  }
  function abortKey(key) {
    const previous = controllers.get(key);
    if (previous) { previous.abort(); controllers.delete(key); }
  }
  function abortAll() {
    controllers.forEach(controller => controller.abort());
    controllers.clear();
  }
  async function runRequest(key, factory) {
    abortKey(key);
    const controller = new AbortController(), epoch = mountEpoch;
    controllers.set(key, controller);
    try {
      const result = await factory(controller.signal);
      if (epoch !== mountEpoch) throw aiModelsError("aborted", 0, "request_aborted");
      return result;
    } finally {
      if (controllers.get(key) === controller) controllers.delete(key);
    }
  }

  async function aiModelsRequest(url, { signal, method = "GET", body = null } = {}) {
    let response;
    try {
      response = await authenticatedFetch(url, {
        method,
        signal,
        headers: { Accept: "application/json", ...(body ? { "Content-Type": "application/json" } : {}) },
        ...(body ? { body: JSON.stringify(body) } : {})
      });
    } catch (error) {
      if ((signal && signal.aborted) || error?.name === "AbortError") throw aiModelsError("aborted", 0, "request_aborted");
      throw aiModelsError("unavailable", 0, "platform_admin_data_unavailable");
    }
    let payload = null;
    try { payload = await response.json(); } catch (_) {
      throw aiModelsError(aiModelsCategory(response.status), response.status, "platform_admin_data_unavailable");
    }
    if (!response.ok || !payload || payload.status !== "success") {
      const code = typeof payload?.code === "string" ? payload.code : "ai_models_request_failed";
      const apiMessage = typeof payload?.message === "string" ? payload.message.trim().slice(0, 300) : "";
      throw aiModelsError(aiModelsCategory(response.status), response.status, code, apiMessage);
    }
    if (!("data" in payload)) throw aiModelsError("unavailable", response.status, "platform_admin_data_unavailable");
    return payload.data;
  }

  const aiModelsApi = {
    getPlans(signal) { return aiModelsRequest("/api/platform-admin/ai-models/plans", { signal }); },
    getCatalog(signal) { return aiModelsRequest("/api/platform-admin/ai-models/openrouter-catalog", { signal }); },
    previewPlan(planCode, models, signal) {
      if (!AI_EDITABLE_PLANS.has(planCode)) throw aiModelsError("not_found", 404, "plan_not_editable", "This plan cannot be edited.");
      return aiModelsRequest(`/api/platform-admin/ai-models/plans/${encodeURIComponent(planCode)}/preview`, { signal, method: "POST", body: { models } });
    },
    savePlan(planCode, payload, signal) {
      if (!AI_EDITABLE_PLANS.has(planCode)) throw aiModelsError("not_found", 404, "plan_not_editable", "This plan cannot be edited.");
      return aiModelsRequest(`/api/platform-admin/ai-models/plans/${encodeURIComponent(planCode)}`, { signal, method: "PUT", body: payload });
    }
  };

  function setBusy(node, value) {
    if (!node || (!value && node.getAttribute("aria-busy") !== "true")) return;
    node.setAttribute("aria-busy", String(value));
    node.querySelectorAll("button,input,textarea,select").forEach(control => {
      if (value) { control.dataset.aiWasDisabled = String(control.disabled); control.disabled = true; }
      else { control.disabled = control.dataset.aiWasDisabled === "true"; delete control.dataset.aiWasDisabled; }
    });
  }
  function clonePlanModels(models) {
    return (Array.isArray(models) ? models : []).map(model => ({
      model_id: String(model?.model_id || ""),
      provider: String(model?.provider || String(model?.model_id || "").split("/")[0] || ""),
      label: String(model?.label || model?.model_id || ""),
      tier: String(model?.tier || ""),
      bot_count: Number.isSafeInteger(model?.bot_count) && model.bot_count >= 0 ? model.bot_count : 0
    }));
  }
  function aiModelCreatedMs(created) {
    if (typeof created === "number" && Number.isFinite(created) && created > 0) return created < 1e12 ? created * 1000 : created;
    if (typeof created === "string" && created.trim()) {
      const numeric = Number(created);
      if (Number.isFinite(numeric) && numeric > 0) return numeric < 1e12 ? numeric * 1000 : numeric;
      const parsed = Date.parse(created);
      if (Number.isFinite(parsed)) return parsed;
    }
    return null;
  }
  function formatReleaseDate(created) {
    const ms = aiModelCreatedMs(created);
    return ms === null ? "Date unavailable" : new Intl.DateTimeFormat("en-MY", { dateStyle: "medium", timeZone: "Asia/Kuala_Lumpur" }).format(new Date(ms));
  }
  function isRecentModel(created) {
    const ms = aiModelCreatedMs(created);
    if (ms === null) return false;
    const ageMs = Date.now() - ms;
    return ageMs >= -86400000 && ageMs <= AI_NEW_DAYS_MS;
  }
  const formatContextLength = value => Number.isSafeInteger(value) && value > 0 ? `${count(value)} tokens` : "Context unavailable";
  const formatModelPrice = (promptUsd, completionUsd) => Number.isFinite(promptUsd) && Number.isFinite(completionUsd)
    ? `$${promptUsd.toFixed(2)} / $${completionUsd.toFixed(2)} per 1M tokens in/out`
    : "Price unavailable";

  function findPlanCard(planCode) {
    return container ? Array.from(container.querySelectorAll("[data-ai-plan-card]")).find(node => node.dataset.aiPlanCard === planCode) || null : null;
  }
  function isPlanDirty(planCode) {
    if (!state) return false;
    const original = state.plans.find(plan => plan.plan_code === planCode);
    const draft = state.drafts.get(planCode);
    if (!original || original.editable !== true || !Array.isArray(draft)) return false;
    const origModels = Array.isArray(original.models) ? original.models : [];
    if (draft.length !== origModels.length) return true;
    return draft.some((model, index) => model.model_id !== origModels[index].model_id || String(model.label ?? "").trim() !== String(origModels[index].label ?? "").trim());
  }
  function isDirty() {
    return Boolean(container && state && state.plans.some(plan => plan.editable === true && isPlanDirty(plan.plan_code)));
  }
  function validatePlanDraft(draft) {
    if (!Array.isArray(draft) || draft.length < AI_MODEL_MIN || draft.length > AI_MODEL_MAX) {
      return `Each paid plan must keep between ${AI_MODEL_MIN} and ${AI_MODEL_MAX} models.`;
    }
    const seen = new Set();
    for (const model of draft) {
      if (!AI_MODEL_ID_PATTERN.test(model.model_id)) return `Invalid model ID: ${model.model_id}.`;
      if (seen.has(model.model_id)) return `Duplicate model ID: ${model.model_id}.`;
      seen.add(model.model_id);
      const trimmed = String(model.label ?? "").trim();
      if (!trimmed || trimmed.length > AI_LABEL_MAX || /[<>]/.test(trimmed)) {
        return `Model label for ${model.model_id} must be 1 to ${AI_LABEL_MAX} characters without < or >.`;
      }
    }
    return null;
  }

  function renderModelRow(planCode, editable, model, index, total) {
    const isDefault = index === 0;
    const editing = editable && state?.editing?.planCode === planCode && state?.editing?.modelId === model.model_id;
    const botCount = Number.isSafeInteger(model.bot_count) && model.bot_count >= 0 ? model.bot_count : 0;
    const titlePart = editing
      ? `<div class="ai-label-editor"><input type="text" class="ai-label-input" maxlength="${AI_LABEL_MAX}" value="${esc(model.label)}" data-plan="${esc(planCode)}" data-model-id="${esc(model.model_id)}" aria-label="Edit label for ${esc(model.model_id)}"><button type="button" class="button small primary" data-action="ai-edit-done" data-plan="${esc(planCode)}" data-model-id="${esc(model.model_id)}">Done</button></div>`
      : `<strong>${esc(model.label)}</strong>${isDefault ? '<span class="ai-status accent">Default</span>' : ""}`;
    const actions = editable
      ? `<div class="ai-model-actions"><button type="button" class="button small" data-action="ai-move-up" data-plan="${esc(planCode)}" data-index="${index}" aria-label="Move up: ${esc(model.label)}" ${index === 0 ? "disabled" : ""}>Move up</button><button type="button" class="button small" data-action="ai-move-down" data-plan="${esc(planCode)}" data-index="${index}" aria-label="Move down: ${esc(model.label)}" ${index === total - 1 ? "disabled" : ""}>Move down</button>${editing ? "" : `<button type="button" class="button small" data-action="ai-edit-label" data-plan="${esc(planCode)}" data-model-id="${esc(model.model_id)}" aria-label="Edit label: ${esc(model.label)}">Edit label</button>`}<button type="button" class="button small danger" data-action="ai-remove-model" data-plan="${esc(planCode)}" data-index="${index}" aria-label="Remove: ${esc(model.label)}" ${total <= AI_MODEL_MIN ? "disabled" : ""}>Remove</button></div>`
      : "";
    return `<li class="ai-model-row"><div class="ai-model-main"><div class="ai-model-title">${titlePart}${editing && isDefault ? '<span class="ai-status accent">Default</span>' : ""}</div><div class="ai-model-meta"><span class="ai-code">${esc(model.model_id)}</span><span>${esc(titleCase(model.provider || model.model_id.split("/")[0]))}</span><span class="ai-number">${count(botCount)} ${botCount === 1 ? "bot" : "bots"}</span></div></div>${actions}</li>`;
  }
  function renderPlanStatusBadge(plan, planDirty) {
    if (plan.editable !== true) return '<span class="ai-status">Read-only</span>';
    if (planDirty) return '<span class="ai-status warning">Unsaved changes</span>';
    return `<span class="ai-status">${plan.source === "database" ? "Custom lineup" : "Code default"}</span>`;
  }
  function renderPlanFooterActions(planCode, planDirty) {
    return planDirty
      ? `<button type="button" class="button" data-action="ai-discard-plan" data-plan="${esc(planCode)}">Discard</button><button type="button" class="button primary" data-action="ai-save-plan" data-plan="${esc(planCode)}">Save</button>`
      : "";
  }
  function renderPlanCard(plan) {
    const planCode = String(plan.plan_code || "");
    const editable = plan.editable === true && AI_EDITABLE_PLANS.has(planCode);
    const models = editable ? (state.drafts.get(planCode) || []) : clonePlanModels(plan.models);
    const planDirty = editable && isPlanDirty(planCode);
    const cardError = state.errors.get(planCode) || "";
    const subtitle = editable ? `${count(models.length)} / ${AI_MODEL_MAX} models · ${plan.updated_at ? `Updated ${formatDate(plan.updated_at)}` : "Using code default"}` : "Fixed trial lineup";
    const footer = editable
      ? `<div class="ai-plan-footer"><button type="button" class="button" data-action="ai-add-model" data-plan="${esc(planCode)}" ${models.length >= AI_MODEL_MAX ? "disabled" : ""}>Add model</button><div class="ai-plan-footer-actions" data-plan-footer-actions="${esc(planCode)}">${renderPlanFooterActions(planCode, planDirty)}</div></div>`
      : "";
    return `<section class="ai-plan-card ${planDirty ? "is-dirty" : ""}" data-ai-plan-card="${esc(planCode)}" aria-labelledby="ai-plan-title-${esc(planCode)}"><div class="ai-plan-head"><div><h2 id="ai-plan-title-${esc(planCode)}">${esc(planDisplayName(planCode))}</h2><p class="ai-plan-sub">${esc(subtitle)}</p></div><div class="ai-plan-head-meta" data-plan-status-slot="${esc(planCode)}">${renderPlanStatusBadge(plan, planDirty)}</div></div><div class="ai-plan-body">${editable ? "" : noticeHtml(plan.note || "This plan is read-only.")}${models.length ? `<ol class="ai-model-list">${models.map((model, index) => renderModelRow(planCode, editable, model, index, models.length)).join("")}</ol>` : emptyHtml("No models configured", "Add a model to configure this plan.")}</div><p class="ai-field-error ai-plan-error" id="ai-plan-error-${esc(planCode)}" role="alert">${esc(cardError)}</p>${footer}</section>`;
  }
  function paintPlanCard(planCode) {
    if (!state || !container) return;
    const plan = state.plans.find(item => item.plan_code === planCode);
    if (!plan) return;
    const existing = findPlanCard(planCode);
    if (!existing) { renderPlansGrid(); return; }
    const template = document.createElement("template");
    template.innerHTML = renderPlanCard(plan);
    existing.replaceWith(template.content.firstElementChild);
  }
  function updateCardDirtyChrome(planCode) {
    const plan = state?.plans.find(item => item.plan_code === planCode), card = findPlanCard(planCode);
    if (!plan || !card) return;
    const planDirty = isPlanDirty(planCode);
    card.classList.toggle("is-dirty", planDirty);
    const statusSlot = card.querySelector("[data-plan-status-slot]");
    if (statusSlot) statusSlot.innerHTML = renderPlanStatusBadge(plan, planDirty);
    const footerActions = card.querySelector("[data-plan-footer-actions]");
    if (footerActions) footerActions.innerHTML = renderPlanFooterActions(planCode, planDirty);
    const errorNode = card.querySelector(".ai-plan-error");
    if (errorNode) errorNode.textContent = state.errors.get(planCode) || "";
  }
  function mutatePlanDraft(planCode, updater) {
    if (!state || !AI_EDITABLE_PLANS.has(planCode)) return;
    const current = state.drafts.get(planCode);
    if (!Array.isArray(current)) return;
    const next = updater(current);
    if (!next) return;
    state.drafts.set(planCode, next);
    state.errors.delete(planCode);
    paintPlanCard(planCode);
  }
  function renderPlansGrid() {
    const content = container?.querySelector("#ai-models-content");
    if (!content || !state) return;
    content.innerHTML = state.plans.length
      ? `<div class="ai-plans-grid" id="ai-plans-grid">${state.plans.map(renderPlanCard).join("")}</div>`
      : emptyHtml("No plan lineups returned", "Refresh to check again.");
  }

  async function loadPlans() {
    const content = container?.querySelector("#ai-models-content");
    if (!container) return;
    if (content) content.innerHTML = loadingHtml("Loading plan models…");
    try {
      const data = await runRequest("plans", signal => aiModelsApi.getPlans(signal));
      if (!container) return;
      const plans = requireRows(data, "plans"), drafts = new Map();
      plans.forEach(plan => {
        if (plan.editable === true && AI_EDITABLE_PLANS.has(plan.plan_code)) drafts.set(plan.plan_code, clonePlanModels(plan.models));
      });
      state = { plans, drafts, editing: null, errors: new Map(), catalog: null, catalogFilter: { planCode: "", query: "", brand: "" } };
      renderPlansGrid();
    } catch (error) {
      if (error?.category === "aborted" || !container) return;
      if (handleAuthError(error)) return;
      const target = container.querySelector("#ai-models-content");
      if (target) target.innerHTML = errorPanelHtml("Unable to load AI models", errorText(error), "ai-refresh", "Retry");
    }
  }

  function renderCatalogRows(planCode) {
    if (!state?.catalog) return "";
    const query = state.catalogFilter.query.trim().toLowerCase(), brand = state.catalogFilter.brand;
    const draft = state.drafts.get(planCode) || [], existingIds = new Set(draft.map(model => model.model_id));
    const atMax = draft.length >= AI_MODEL_MAX;
    const filtered = [...state.catalog.models]
      .filter(model => {
        const provider = String(model.provider || String(model.id || "").split("/")[0] || "").toLowerCase();
        if (brand && provider !== brand) return false;
        return !query || String(model.id || "").toLowerCase().includes(query) || String(model.name || "").toLowerCase().includes(query);
      })
      .sort((a, b) => (aiModelCreatedMs(b.created) ?? -1) - (aiModelCreatedMs(a.created) ?? -1));
    const summary = `<p class="muted ai-catalog-summary">${count(filtered.length)} ${filtered.length === 1 ? "model" : "models"} · newest first${state.catalog.fetchedAt ? ` · fetched ${esc(formatDate(state.catalog.fetchedAt))}` : ""}</p>`;
    const capNotice = atMax ? noticeHtml(`This plan already has the maximum ${AI_MODEL_MAX} models. Remove a model to add another.`) : "";
    if (!filtered.length) return summary + capNotice + emptyHtml("No matching models", "Try a different search term or brand filter.");
    const rows = filtered.map(model => {
      const id = String(model.id || ""), alreadyAdded = existingIds.has(id), isNew = isRecentModel(model.created), label = String(model.name || id);
      return `<li class="ai-catalog-row"><div class="ai-catalog-main"><div class="ai-model-title"><strong>${esc(label)}</strong>${isNew ? '<span class="ai-status success">New</span>' : ""}</div><div class="ai-model-meta"><span class="ai-code">${esc(id)}</span><span>${esc(formatReleaseDate(model.created))}</span><span>${esc(formatContextLength(model.context_length))}</span></div><div class="ai-model-meta"><span>${esc(formatModelPrice(model.prompt_usd_per_million, model.completion_usd_per_million))}</span></div></div><div class="ai-catalog-action">${alreadyAdded ? '<span class="ai-status">On plan</span>' : ""}<button type="button" class="button small primary" data-action="ai-pick-model" data-plan="${esc(planCode)}" data-model-id="${esc(id)}" ${alreadyAdded || atMax ? "disabled" : ""}>Add</button></div></li>`;
    }).join("");
    return `${summary}${capNotice}<ul class="ai-catalog-list">${rows}</ul>`;
  }

  async function openPickerDialog(planCode, opener = null) {
    if (!container || !state || !AI_EDITABLE_PLANS.has(planCode)) return;
    ensureDialogs();
    pickerPlanCode = planCode;
    if (!pickerDialog.open) { pickerOpener = opener || document.activeElement; pickerDialog.showModal(); }
    state.catalogFilter = { planCode, query: "", brand: "" };
    pickerDialog.querySelector("#ai-picker-eyebrow").textContent = `${planDisplayName(planCode)} plan`;
    pickerDialog.querySelector("#ai-picker-title").textContent = "Add model";
    pickerDialog.querySelector("#ai-picker-status").textContent = "";
    pickerDialog.querySelector("#ai-picker-body").innerHTML = loadingHtml("Loading OpenRouter model list…");
    pickerDialog.querySelector('[data-action="ai-close-picker"]')?.focus({ preventScroll: true });
    try {
      const data = await runRequest("catalog", signal => aiModelsApi.getCatalog(signal));
      if (!container || !state || !pickerDialog.open) return;
      state.catalog = { fetchedAt: data.fetched_at || null, models: requireRows(data, "models") };
      pickerDialog.querySelector("#ai-picker-body").innerHTML = `<div class="ai-catalog-toolbar"><div class="ai-catalog-search-wrap">${icon("search")}<label class="sr-only" for="ai-catalog-search">Search models by ID or name</label><input id="ai-catalog-search" type="search" maxlength="100" placeholder="Search by model ID or name…" value="" autocomplete="off"></div><label class="sr-only" for="ai-catalog-brand">Filter by brand</label><select id="ai-catalog-brand" class="ai-catalog-brand">${AI_MODEL_BRANDS.map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join("")}</select></div><div id="ai-catalog-results">${renderCatalogRows(planCode)}</div>`;
      pickerDialog.querySelector("#ai-catalog-search")?.focus();
    } catch (error) {
      if (error?.category === "aborted" || !container || !pickerDialog.open) return;
      if (handleAuthError(error)) return;
      pickerDialog.querySelector("#ai-picker-eyebrow").textContent = `${planDisplayName(planCode)} plan · Unavailable`;
      const message = error?.status === 503 || error?.code === "openrouter_catalog_unavailable"
        ? (error.apiMessage || "The OpenRouter model list is unavailable. Try again shortly.")
        : errorText(error);
      pickerDialog.querySelector("#ai-picker-body").innerHTML = errorPanelHtml("Unable to load OpenRouter models", message, "ai-retry-catalog", "Retry", `data-plan="${esc(planCode)}"`);
      pickerDialog.querySelector('[data-action="ai-retry-catalog"]')?.focus();
    }
  }

  function addCatalogModelToPlan(planCode, modelId) {
    if (!state?.catalog || !AI_EDITABLE_PLANS.has(planCode)) return;
    const draft = state.drafts.get(planCode);
    if (!Array.isArray(draft) || draft.length >= AI_MODEL_MAX || draft.some(model => model.model_id === modelId)) return;
    const found = state.catalog.models.find(item => item.id === modelId);
    if (!found) return;
    const cleanLabel = String(found.name || found.id).replace(/[<>]/g, "").trim().slice(0, AI_LABEL_MAX) || String(found.id).slice(0, AI_LABEL_MAX);
    const prior = state.plans.find(plan => plan.plan_code === planCode)?.models?.find(model => model.model_id === found.id);
    const added = {
      model_id: String(found.id),
      provider: String(found.provider || String(found.id).split("/")[0] || ""),
      label: cleanLabel,
      tier: planCode === "pro" ? "premium" : "standard",
      bot_count: Number.isSafeInteger(prior?.bot_count) && prior.bot_count >= 0 ? prior.bot_count : 0
    };
    mutatePlanDraft(planCode, items => [...items, added]);
    const results = pickerDialog?.querySelector("#ai-catalog-results");
    if (results && state.catalogFilter.planCode === planCode) results.innerHTML = renderCatalogRows(planCode);
    const msg = `${cleanLabel} added to ${planDisplayName(planCode)}.`;
    const status = pickerDialog?.querySelector("#ai-picker-status");
    if (status) status.textContent = msg;
    toastFn(msg, "success");
  }

  function renderPreviewSummary(planCode, models, preview, conflictMessage = "") {
    const added = Array.isArray(preview?.added) ? preview.added : [];
    const removed = Array.isArray(preview?.removed) ? preview.removed : [];
    const moves = Array.isArray(preview?.moves) ? preview.moves.slice(0, AI_PREVIEW_MOVES_MAX) : [];
    const botsToMove = Number.isSafeInteger(preview?.bots_to_move) && preview.bots_to_move >= 0 ? preview.bots_to_move : 0;
    const firstModel = models[0];
    const defaultValue = preview?.default_changed ? `${esc(firstModel?.label || "")} <span class="ai-code">${esc(firstModel?.model_id || "")}</span>` : `Unchanged (${esc(firstModel?.label || "")})`;
    const addedHtml = added.length ? added.map(id => `<span class="ai-code">${esc(id)}</span>`).join(", ") : "None";
    const removedHtml = removed.length ? removed.map(id => `<span class="ai-code">${esc(id)}</span>`).join(", ") : "None";
    const movesHtml = moves.length
      ? `<ul class="ai-moves-list" aria-label="Bots that will move">${moves.map(move => `<li><strong>${esc(move.bot_name || `Bot ${move.bot_id}`)}</strong><span class="ai-code">${esc(move.from_model)}</span><span aria-hidden="true">→</span><span class="ai-code">${esc(move.to_model)}</span></li>`).join("")}</ul>` +
        (botsToMove > moves.length ? `<p class="muted">Showing first ${count(moves.length)} of ${count(botsToMove)} moving bots.</p>` : "")
      : "";
    const entries = [
      ["Plan", esc(planDisplayName(planCode))],
      ["Added", addedHtml],
      ["Removed", removedHtml],
      ["New default", defaultValue],
      ["Bot impact", `<strong>${count(botsToMove)} ${botsToMove === 1 ? "bot" : "bots"} will move</strong>`]
    ];
    return `<div class="ai-preview-summary">${conflictMessage ? `<p class="ai-preview-alert" role="alert">${esc(conflictMessage)}</p>` : ""}<dl class="ai-preview-list">${entries.map(([key, value]) => `<dt>${esc(key)}</dt><dd>${value}</dd>`).join("")}</dl>${movesHtml}</div>`;
  }

  async function reloadPlansAfterSave(savedPlanCode, savedPlan) {
    if (!state || !container) return;
    const dirtyOthers = new Set(state.plans.filter(plan => plan.editable === true && plan.plan_code !== savedPlanCode && isPlanDirty(plan.plan_code)).map(plan => plan.plan_code));
    try {
      const data = await runRequest("plans", signal => aiModelsApi.getPlans(signal));
      if (!container || !state) return;
      const freshPlans = requireRows(data, "plans"), nextDrafts = new Map();
      freshPlans.forEach(plan => {
        if (plan.editable !== true || !AI_EDITABLE_PLANS.has(plan.plan_code)) return;
        if (dirtyOthers.has(plan.plan_code) && state.drafts.has(plan.plan_code)) {
          const freshCounts = new Map((plan.models || []).map(model => [model.model_id, model.bot_count]));
          nextDrafts.set(plan.plan_code, state.drafts.get(plan.plan_code).map(model => ({ ...model, bot_count: freshCounts.has(model.model_id) ? freshCounts.get(model.model_id) : model.bot_count })));
        } else {
          nextDrafts.set(plan.plan_code, clonePlanModels(plan.models));
        }
      });
      state.plans = freshPlans; state.drafts = nextDrafts;
      if (state.editing?.planCode === savedPlanCode) state.editing = null;
      state.errors.delete(savedPlanCode);
      renderPlansGrid();
    } catch (error) {
      if (error?.category === "aborted" || !state || !container) return;
      if (handleAuthError(error)) return;
      if (savedPlan && Array.isArray(savedPlan.models)) {
        state.plans = state.plans.map(plan => plan.plan_code === savedPlanCode ? { ...plan, ...savedPlan, plan_code: savedPlanCode, editable: true } : plan);
        state.drafts.set(savedPlanCode, clonePlanModels(savedPlan.models));
      }
      if (state.editing?.planCode === savedPlanCode) state.editing = null;
      state.errors.delete(savedPlanCode);
      paintPlanCard(savedPlanCode);
    }
  }

  function setConfirmSubmitDisabled(disabled) {
    const submitBtn = confirmDialog?.querySelector("#ai-confirm-submit");
    if (!submitBtn) return;
    submitBtn.disabled = disabled;
    if (confirmDialog.querySelector("#ai-confirm-form")?.getAttribute("aria-busy") === "true") {
      submitBtn.dataset.aiWasDisabled = String(disabled);
    }
  }

  function openConfirmDialog({ title, description, summaryHtml, label, danger = false, requireReason = true, planCode = "", opener = null, onConfirm }) {
    if (mutating) return;
    ensureDialogs();
    pendingConfirm = { requireReason, onConfirm };
    confirmPlanCode = planCode;
    confirmOpener = opener || document.activeElement;
    confirmDialog.querySelector("#ai-confirm-title").textContent = title;
    confirmDialog.querySelector("#ai-confirm-description").textContent = description;
    confirmDialog.querySelector("#ai-confirm-summary").innerHTML = summaryHtml;
    const submitBtn = confirmDialog.querySelector("#ai-confirm-submit");
    submitBtn.textContent = label;
    submitBtn.className = `button ${danger ? "danger" : "primary"}`;
    submitBtn.disabled = false;
    delete submitBtn.dataset.aiWasDisabled;
    const reasonInput = confirmDialog.querySelector("#ai-confirm-reason");
    confirmDialog.querySelector("#ai-confirm-reason-field").hidden = !requireReason;
    reasonInput.value = ""; reasonInput.removeAttribute("aria-invalid");
    confirmDialog.querySelector("#ai-confirm-error").textContent = "";
    if (!confirmDialog.open) confirmDialog.showModal();
    confirmDialog.querySelector('[data-action="ai-cancel-confirm"]')?.focus();
  }

  function makeSaveConfirmHandler(planCode, models, initialPreview) {
    let activePreview = initialPreview;
    return async reason => {
      if (!activePreview) return { keepOpen: true };
      const expectedMoves = Number.isSafeInteger(activePreview?.bots_to_move) ? activePreview.bots_to_move : 0;
      try {
        const saved = await runRequest("save", signal => aiModelsApi.savePlan(planCode, { models, reason, confirm_bot_moves: expectedMoves }, signal));
        await reloadPlansAfterSave(planCode, saved);
        if (!container) return { keepOpen: false };
        const moved = Number.isSafeInteger(saved?.bots_moved) ? saved.bots_moved : 0;
        toastFn(`AI models saved. ${count(moved)} ${moved === 1 ? "bot" : "bots"} moved.`, "success");
        return { keepOpen: false };
      } catch (error) {
        if (error?.status === 409 && error?.code === "bot_moves_changed") {
          activePreview = null;
          setConfirmSubmitDisabled(true);
          const conflictMsg = error.apiMessage || "Bots changed since the preview. Review the preview again.";
          const summaryNode = confirmDialog?.querySelector("#ai-confirm-summary");
          if (summaryNode) summaryNode.innerHTML = `<div class="ai-preview-summary"><p class="ai-preview-alert" role="alert">${esc(conflictMsg)}</p></div>`;
          const freshPreview = await runRequest("preview", signal => aiModelsApi.previewPlan(planCode, models, signal));
          if (!container || !confirmDialog?.open) return { keepOpen: false };
          activePreview = freshPreview;
          confirmDialog.querySelector("#ai-confirm-summary").innerHTML = renderPreviewSummary(planCode, models, freshPreview, conflictMsg);
          confirmDialog.querySelector("#ai-confirm-error").textContent = conflictMsg;
          confirmDialog.querySelector("#ai-confirm-submit").className = `button ${Number(freshPreview?.bots_to_move) > 0 ? "danger" : "primary"}`;
          setConfirmSubmitDisabled(false);
          return { keepOpen: true };
        }
        throw error;
      }
    };
  }

  async function savePlan(planCode, opener = null) {
    if (!container || !state || mutating || !AI_EDITABLE_PLANS.has(planCode)) return;
    const draft = state.drafts.get(planCode), validationError = validatePlanDraft(draft);
    if (validationError) { state.errors.set(planCode, validationError); updateCardDirtyChrome(planCode); return; }
    const models = draft.map(model => ({ model_id: model.model_id, label: String(model.label).trim() }));
    const card = findPlanCard(planCode);
    state.errors.delete(planCode); updateCardDirtyChrome(planCode);
    mutating = true; setBusy(card, true);
    let preview = null;
    try {
      preview = await runRequest("preview", signal => aiModelsApi.previewPlan(planCode, models, signal));
    } catch (error) {
      if (error?.category !== "aborted" && state && container) {
        if (handleAuthError(error)) return;
        const message = error?.apiMessage && [400, 404, 429, 503].includes(error.status) ? error.apiMessage : errorText(error);
        state.errors.set(planCode, message);
        const errorNode = card?.querySelector(".ai-plan-error");
        if (errorNode) errorNode.textContent = message;
      }
      return;
    } finally {
      mutating = false; setBusy(card, false);
    }
    if (!container || !state) return;
    const botsToMove = Number.isSafeInteger(preview?.bots_to_move) ? preview.bots_to_move : 0;
    openConfirmDialog({
      title: `Save ${planDisplayName(planCode)} AI models?`,
      description: "Review the lineup changes and affected bots before saving.",
      summaryHtml: renderPreviewSummary(planCode, models, preview),
      label: "Save AI models",
      danger: botsToMove > 0,
      requireReason: true,
      planCode,
      opener,
      onConfirm: makeSaveConfirmHandler(planCode, models, preview)
    });
  }

  function reorderModel(planCode, index, action) {
    const nextIndex = index + (action === "ai-move-up" ? -1 : 1), draft = state?.drafts.get(planCode);
    if (!draft || !Number.isInteger(index) || nextIndex < 0 || nextIndex >= draft.length) return;
    mutatePlanDraft(planCode, items => { const copy = [...items]; [copy[index], copy[nextIndex]] = [copy[nextIndex], copy[index]]; return copy; });
    const card = findPlanCard(planCode);
    const focusBtn = card && Array.from(card.querySelectorAll(`[data-action="${action}"]`)).find(btn => Number(btn.dataset.index) === nextIndex);
    (focusBtn && !focusBtn.disabled ? focusBtn : card?.querySelector("button"))?.focus();
  }
  function removeModel(planCode, index) {
    const draft = state?.drafts.get(planCode);
    if (!draft || draft.length <= AI_MODEL_MIN || !Number.isInteger(index) || index < 0 || index >= draft.length) return;
    if (state.editing?.planCode === planCode && state.editing?.modelId === draft[index].model_id) state.editing = null;
    mutatePlanDraft(planCode, items => items.filter((_, idx) => idx !== index));
    findPlanCard(planCode)?.querySelector("button")?.focus();
  }
  function discardPlan(planCode) {
    const original = state?.plans.find(plan => plan.plan_code === planCode && plan.editable === true);
    if (!original) return;
    state.drafts.set(planCode, clonePlanModels(original.models));
    if (state.editing?.planCode === planCode) state.editing = null;
    state.errors.delete(planCode);
    paintPlanCard(planCode);
    findPlanCard(planCode)?.querySelector("button")?.focus();
    toastFn("Unsaved changes discarded.", "info");
  }
  async function onContainerClick(event) {
    const control = event.target.closest("[data-action]");
    if (!control || control.disabled || mutating || !container) return;
    const { action, plan: planCode, modelId } = control.dataset;
    if (action === "ai-refresh") {
      if (!isDirty()) { await loadPlans(); return; }
      openConfirmDialog({
        title: "Discard unsaved AI model changes?",
        description: "Refreshing reloads the saved plan lineups from the server.",
        summaryHtml: "<p>Unsaved AI model changes will be lost.</p>",
        label: "Discard and refresh",
        danger: true,
        requireReason: false,
        opener: control,
        onConfirm: async () => { await loadPlans(); return { keepOpen: false }; }
      });
      return;
    }
    if (action === "ai-move-up" || action === "ai-move-down") { reorderModel(planCode, Number(control.dataset.index), action); return; }
    if (action === "ai-remove-model") { removeModel(planCode, Number(control.dataset.index)); return; }
    if (action === "ai-edit-label") {
      const model = state?.drafts.get(planCode)?.find(item => item.model_id === modelId);
      if (!model) return;
      state.editing = { planCode, modelId, initialLabel: model.label };
      paintPlanCard(planCode);
      const input = findPlanCard(planCode)?.querySelector(".ai-label-input");
      if (input) { input.focus(); input.select(); }
      return;
    }
    if (action === "ai-edit-done") {
      if (!state) return;
      state.editing = null;
      paintPlanCard(planCode);
      const editBtn = findPlanCard(planCode) && Array.from(findPlanCard(planCode).querySelectorAll('[data-action="ai-edit-label"]')).find(btn => btn.dataset.modelId === modelId);
      editBtn?.focus();
      return;
    }
    if (action === "ai-add-model") { await openPickerDialog(planCode, control); return; }
    if (action === "ai-discard-plan") { discardPlan(planCode); return; }
    if (action === "ai-save-plan") { await savePlan(planCode, control); }
  }

  function onContainerInput(event) {
    if (!event.target.classList?.contains("ai-label-input") || !state) return;
    const { plan: planCode, modelId } = event.target.dataset, draft = state.drafts.get(planCode);
    if (!draft) return;
    state.drafts.set(planCode, draft.map(model => model.model_id === modelId ? { ...model, label: event.target.value } : model));
    state.errors.delete(planCode);
    updateCardDirtyChrome(planCode);
  }
  function onContainerKeydown(event) {
    if (!event.target.classList?.contains("ai-label-input") || !state?.editing) return;
    if (event.key !== "Enter" && event.key !== "Escape") return;
    event.preventDefault();
    const { planCode, modelId, initialLabel } = state.editing;
    if (event.key === "Escape") {
      const draft = state.drafts.get(planCode);
      if (draft) state.drafts.set(planCode, draft.map(model => model.model_id === modelId ? { ...model, label: initialLabel } : model));
    }
    state.editing = null;
    paintPlanCard(planCode);
    const card = findPlanCard(planCode);
    const editBtn = card && Array.from(card.querySelectorAll('[data-action="ai-edit-label"]')).find(btn => btn.dataset.modelId === modelId);
    editBtn?.focus();
  }

  async function onPickerClick(event) {
    const control = event.target.closest("[data-action]");
    if (!control || control.disabled || mutating) return;
    const { action, plan: planCode, modelId } = control.dataset;
    if (action === "ai-close-picker") { pickerDialog?.close(); return; }
    if (action === "ai-retry-catalog") { await openPickerDialog(planCode); return; }
    if (action === "ai-pick-model") { addCatalogModelToPlan(planCode, modelId); }
  }
  function onPickerFilter(event) {
    if (!state?.catalog) return;
    if (event.target.id === "ai-catalog-search") state.catalogFilter.query = event.target.value;
    else if (event.target.id === "ai-catalog-brand") state.catalogFilter.brand = event.target.value;
    else return;
    const results = pickerDialog?.querySelector("#ai-catalog-results");
    if (results) results.innerHTML = renderCatalogRows(state.catalogFilter.planCode);
  }
  function onConfirmClick(event) {
    const control = event.target.closest("[data-action]");
    if (!control || control.disabled || mutating) return;
    if (control.dataset.action === "ai-cancel-confirm") { pendingConfirm = null; confirmDialog?.close(); }
  }
  async function onConfirmSubmit(event) {
    if (event.target.id !== "ai-confirm-form") return;
    event.preventDefault();
    const submitBtn = confirmDialog?.querySelector("#ai-confirm-submit");
    if (!pendingConfirm || mutating || submitBtn?.disabled) return;
    const form = event.target, reasonInput = confirmDialog.querySelector("#ai-confirm-reason");
    const errorNode = confirmDialog.querySelector("#ai-confirm-error"), reason = reasonInput.value.trim();
    if (pendingConfirm.requireReason && (reason.length < AI_REASON_MIN || reason.length > AI_REASON_MAX)) {
      reasonInput.setAttribute("aria-invalid", "true");
      errorNode.textContent = `Add a reason between ${AI_REASON_MIN} and ${AI_REASON_MAX} characters.`;
      reasonInput.focus();
      return;
    }
    reasonInput.removeAttribute("aria-invalid"); errorNode.textContent = "";
    const active = pendingConfirm;
    mutating = true; setBusy(form, true);
    let keepOpen = false, failed = false;
    try {
      const outcome = await active.onConfirm(reason);
      keepOpen = Boolean(outcome?.keepOpen);
    } catch (error) {
      failed = true;
      if (error?.category !== "aborted" && container) {
        if (handleAuthError(error)) return;
        if (confirmDialog?.open) {
          if (error?.status === 429) errorNode.textContent = "Too many attempts. Wait a minute before trying again.";
          else if (error?.apiMessage && [400, 404, 503].includes(error.status)) errorNode.textContent = error.apiMessage;
          else errorNode.textContent = `${errorText(error)} If this action could have been saved, refresh the record before retrying.`;
        }
      }
    } finally {
      mutating = false; setBusy(form, false);
    }
    if (!container || !confirmDialog?.open) return;
    if (failed) {
      if (submitBtn?.disabled) confirmDialog.querySelector('[data-action="ai-cancel-confirm"]')?.focus();
      return;
    }
    if (keepOpen) { submitBtn?.focus(); return; }
    pendingConfirm = null;
    confirmDialog.close();
  }

  function clearPickerContent() {
    if (!pickerDialog) return;
    pickerDialog.querySelector("#ai-picker-body")?.replaceChildren();
    const status = pickerDialog.querySelector("#ai-picker-status");
    if (status) status.textContent = "";
  }
  function clearConfirmContent() {
    if (!confirmDialog) return;
    confirmDialog.querySelector("#ai-confirm-summary")?.replaceChildren();
    const reasonInput = confirmDialog.querySelector("#ai-confirm-reason");
    if (reasonInput) { reasonInput.value = ""; reasonInput.removeAttribute("aria-invalid"); }
    const errorNode = confirmDialog.querySelector("#ai-confirm-error");
    if (errorNode) errorNode.textContent = "";
    const submitBtn = confirmDialog.querySelector("#ai-confirm-submit");
    if (submitBtn) { submitBtn.disabled = false; delete submitBtn.dataset.aiWasDisabled; }
  }

  function restoreDialogFocus(opener, planCode, preferredAction) {
    if (opener?.isConnected && !opener.disabled) { opener.focus(); return; }
    if (!container) return;
    if (planCode) {
      const card = findPlanCard(planCode);
      const target = card?.querySelector(`[data-action="${preferredAction}"]:not(:disabled)`) || card?.querySelector("button:not(:disabled)");
      if (target) { target.focus(); return; }
    }
    const fallback = container.querySelector("button:not(:disabled)") || container.closest("main,[tabindex]");
    fallback?.focus({ preventScroll: true });
  }

  function ensureDialogs() {
    if (!pickerDialog || !pickerDialog.isConnected) {
      pickerDialog = document.createElement("dialog");
      pickerDialog.id = "ai-models-picker-dialog";
      pickerDialog.className = "ai-dialog ai-picker-dialog";
      pickerDialog.setAttribute("aria-labelledby", "ai-picker-title");
      pickerDialog.innerHTML = `<div class="ai-drawer-header"><div><span class="ai-eyebrow" id="ai-picker-eyebrow">Add model</span><h2 id="ai-picker-title">Add model</h2></div><button type="button" class="icon-button" data-action="ai-close-picker" aria-label="Close model picker">${icon("x")}</button></div><p id="ai-picker-status" class="ai-picker-status" role="status" aria-live="polite"></p><div id="ai-picker-body" class="ai-drawer-body"></div>`;
      pickerDialog.addEventListener("click", onPickerClick);
      pickerDialog.addEventListener("input", onPickerFilter);
      pickerDialog.addEventListener("change", onPickerFilter);
      pickerDialog.addEventListener("close", () => {
        abortKey("catalog");
        clearPickerContent();
        const opener = pickerOpener, planCode = pickerPlanCode;
        pickerOpener = null; pickerPlanCode = "";
        restoreDialogFocus(opener, planCode, "ai-add-model");
      });
      document.body.append(pickerDialog);
    }
    if (!confirmDialog || !confirmDialog.isConnected) {
      confirmDialog = document.createElement("dialog");
      confirmDialog.id = "ai-models-confirm-dialog";
      confirmDialog.className = "ai-dialog ai-confirm-dialog";
      confirmDialog.setAttribute("aria-labelledby", "ai-confirm-title");
      confirmDialog.setAttribute("aria-describedby", "ai-confirm-description");
      confirmDialog.innerHTML = `<form id="ai-confirm-form" novalidate><div class="ai-confirm-icon">${icon("shield")}</div><h2 id="ai-confirm-title"></h2><p id="ai-confirm-description" class="ai-confirm-desc"></p><div id="ai-confirm-summary" class="ai-consequence"></div><div class="ai-field" id="ai-confirm-reason-field"><label for="ai-confirm-reason">Reason <span class="ai-required">Required</span></label><textarea id="ai-confirm-reason" rows="4" minlength="${AI_REASON_MIN}" maxlength="${AI_REASON_MAX}" aria-describedby="ai-confirm-error"></textarea></div><p class="ai-field-error" id="ai-confirm-error" role="alert"></p><div class="ai-dialog-actions"><button type="button" class="button" data-action="ai-cancel-confirm">Cancel</button><button type="submit" class="button primary" id="ai-confirm-submit">Confirm</button></div></form>`;
      confirmDialog.addEventListener("click", onConfirmClick);
      confirmDialog.addEventListener("submit", onConfirmSubmit);
      confirmDialog.addEventListener("cancel", event => { if (mutating) event.preventDefault(); else pendingConfirm = null; });
      confirmDialog.addEventListener("close", () => {
        pendingConfirm = null;
        clearConfirmContent();
        const opener = confirmOpener, planCode = confirmPlanCode;
        confirmOpener = null; confirmPlanCode = "";
        restoreDialogFocus(opener, planCode, "ai-save-plan");
      });
      document.body.append(confirmDialog);
    }
  }

  function unmount() {
    mountEpoch += 1;
    abortAll();
    mutating = false; pendingConfirm = null; toastFn = () => {}; onAuthErrorFn = null;
    pickerOpener = null; pickerPlanCode = ""; confirmOpener = null; confirmPlanCode = "";
    if (container) {
      container.removeEventListener("click", onContainerClick);
      container.removeEventListener("input", onContainerInput);
      container.removeEventListener("keydown", onContainerKeydown);
      container = null;
    }
    state = null;
    if (pickerDialog) { if (pickerDialog.open) pickerDialog.close(); clearPickerContent(); }
    if (confirmDialog) { if (confirmDialog.open) confirmDialog.close(); clearConfirmContent(); }
  }

  function mount(targetContainer, options = {}) {
    if (!targetContainer) return;
    unmount();
    container = targetContainer;
    toastFn = typeof options?.toast === "function" ? options.toast : () => {};
    onAuthErrorFn = typeof options?.onAuthError === "function" ? options.onAuthError : null;
    ensureDialogs();
    container.addEventListener("click", onContainerClick);
    container.addEventListener("input", onContainerInput);
    container.addEventListener("keydown", onContainerKeydown);
    container.innerHTML = `<div class="ai-models-screen"><div class="ai-models-header"><div><h1>AI models</h1><p>Choose which OpenRouter models each paid plan offers. The first model on a plan is its default.</p></div><div class="ai-header-actions"><button type="button" class="button" data-action="ai-refresh">Refresh records</button></div></div><div id="ai-models-content">${loadingHtml("Loading plan models…")}</div></div>`;
    return loadPlans();
  }

  window.AiModelsAdmin = Object.freeze({ mount, unmount, isDirty });
})();
