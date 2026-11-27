(() => {
  const $ = (id) => document.getElementById(id);
  const STATE_LABELS = {
    active: "работает",
    inactive: "остановлен",
    failed: "ошибка",
    activating: "запускается",
    deactivating: "останавливается",
    unknown: "неизвестно",
  };
  const UNIT_LABELS = {
    enabled: "включён",
    disabled: "отключён",
    static: "статический",
    masked: "замаскирован",
    generated: "сгенерирован",
    indirect: "косвенный",
  };

  // --- тосты и диалоги -------------------------------------------------

  function showToast(message, kind = "info") {
    const wrap = $("toasts");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.textContent = message;
    wrap.append(el);
    setTimeout(() => el.classList.add("out"), 4500);
    setTimeout(() => el.remove(), 5000);
  }

  let dialogOkHandler = null;
  let dialogCancelHandler = null;
  let dialogPrevFocus = null;

  function openDialog(onOk, onCancel, focusTarget) {
    if (dialogCancelHandler) {
      const prevCancel = dialogCancelHandler;
      dialogOkHandler = null;
      dialogCancelHandler = null;
      prevCancel();
    }
    dialogOkHandler = onOk;
    dialogCancelHandler = onCancel;
    dialogPrevFocus = document.activeElement;
    $("dialog-overlay").classList.remove("hidden");
    if (focusTarget) focusTarget.focus();
    else $("dialog-ok").focus();
  }

  function closeDialog() {
    $("dialog-overlay").classList.add("hidden");
    dialogOkHandler = null;
    dialogCancelHandler = null;
    if (dialogPrevFocus && document.contains(dialogPrevFocus)) {
      dialogPrevFocus.focus();
    }
    dialogPrevFocus = null;
  }

  function resolveDialog(result) {
    const handler = result ? dialogOkHandler : dialogCancelHandler;
    if (handler) handler();
  }

  function confirmDialog(message, opts = {}) {
    return new Promise((resolve) => {
      $("dialog-title").textContent = opts.title || "Подтверждение";
      $("dialog-message").textContent = message;
      $("dialog-input-wrap").classList.add("hidden");
      $("dialog-ok").textContent = opts.okLabel || "Да";
      $("dialog-ok").className = "btn " + (opts.danger ? "stop" : "apply");
      openDialog(
        () => {
          closeDialog();
          resolve(true);
        },
        () => {
          closeDialog();
          resolve(false);
        }
      );
    });
  }

  function promptDialog(message, opts = {}) {
    return new Promise((resolve) => {
      $("dialog-title").textContent = opts.title || "Ввод";
      $("dialog-message").textContent = message;
      const input = $("dialog-input");
      input.value = opts.defaultValue || "";
      input.placeholder = opts.placeholder || "";
      $("dialog-input-wrap").classList.remove("hidden");
      $("dialog-ok").textContent = opts.okLabel || "ОК";
      $("dialog-ok").className = "btn apply";
      openDialog(
        () => {
          const value = input.value;
          if (opts.expected && value !== opts.expected) {
            showToast("Нужно ввести «" + opts.expected + "»", "err");
            return;
          }
          closeDialog();
          resolve(value);
        },
        () => {
          closeDialog();
          resolve(null);
        },
        input
      );
    });
  }

  $("dialog-ok").addEventListener("click", () => resolveDialog(true));
  $("dialog-cancel").addEventListener("click", () => resolveDialog(false));
  $("dialog-overlay").addEventListener("click", (event) => {
    if (event.target === $("dialog-overlay")) resolveDialog(false);
  });
  $("dialog-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") resolveDialog(true);
  });

  const INLINE_VIEWS = [
    "schema-view",
    "strategy-view",
    "preset-view",
    "list-view",
    "backup-view",
  ];

  // The former view cards are rendered inline in the Settings panel.
  const inlineHost = $("inline-views");
  for (const id of INLINE_VIEWS) {
    const view = $(id);
    if (view && inlineHost) inlineHost.append(view);
  }

  // Move the raw config editor into the Parameters view.
  const rawEditor = $("raw-editor-block");
  const rawHost = $("schema-raw");
  if (rawEditor && rawHost) {
    const summary = rawEditor.querySelector("summary");
    if (summary) summary.remove();
    rawEditor.open = true;
    rawHost.append(rawEditor);
  }

  function showInlineView(id) {
    for (const view of INLINE_VIEWS) {
      const element = $(view);
      if (element) element.classList.toggle("hidden", view !== id);
    }
  }

  async function canSwitchInlineView(target) {
    const current = INLINE_VIEWS.find(
      (id) => $(id) && !$(id).classList.contains("hidden")
    );
    if (!current) return true;
    let dirty = false;
    if (current === "schema-view") {
      dirty =
        Object.keys(changesFromDraft()).length > 0 ||
        (configLoaded && $("config-text").value !== loadedContent);
    } else if (current === "strategy-view") {
      dirty = strategyDirty() || strategyEditFormChanged();
    } else if (current === "preset-view") {
      dirty = presetEditDirty();
    } else if (current === "list-view") {
      dirty = listEditDirty();
    }
    if (!dirty) return true;
    return await confirmDialog("Продолжить без сохранения изменений?", {
      title: "Несохранённые изменения",
      danger: true,
    });
  }

  let busy = false;
  let lastState = null;
  let logsTimer = null;
  let logsLoading = false;
  let logsPending = false;
  let configLoaded = false;
  let loadedContent = "";
  let versionData = {};

  function log(message, kind = "info") {
    const box = $("log");
    const empty = box.querySelector(".log-empty");
    if (empty) empty.remove();
    const line = document.createElement("div");
    line.className = "log-line " + kind;
    const time = document.createElement("span");
    time.className = "time";
    time.textContent = new Date().toLocaleTimeString("ru-RU");
    const msg = document.createElement("span");
    msg.className = "msg";
    msg.textContent = message;
    line.append(time, msg);
    box.prepend(line);
    while (box.children.length > 60) box.lastElementChild.remove();
  }

  function fmtSince(raw) {
    if (!raw) return "—";
    const match = raw.match(/(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})/);
    return match ? `${match[1]} ${match[2]}` : raw;
  }

  function fmtMtime(raw) {
    return raw ? raw.replace("T", " ") : "";
  }

  function applyButtons(state) {
    $("btn-start").disabled = busy || state === "active" || state === "activating";
    $("btn-stop").disabled = busy || state === "inactive" || state === "unknown";
    $("btn-restart").disabled = busy;
  }

  function renderStatus(status) {
    const state = status.state || "unknown";
    lastState = state;
    const serviceLabel = status.service
      ? status.service + " · systemd"
      : "systemd-сервис";
    $("state-badge").title = serviceLabel;
    $("state-badge").className = "badge " + state;
    $("state-text").textContent = STATE_LABELS[state] || state;
    $("unit-file").textContent = UNIT_LABELS[status.unit_file_state] || status.unit_file_state || "—";
    $("active-since").textContent = fmtSince(status.active_since);
    $("active-since").title = status.active_since || "";
    $("mode").textContent = status.mode || "—";
    applyButtons(state);
  }

  let authOverride = null;
  try {
    authOverride = sessionStorage.getItem("z2w_auth");
  } catch (error) {
    authOverride = null;
  }

  function encodeBasicAuth(user, password) {
    const bytes = new TextEncoder().encode(user + ":" + password);
    let binary = "";
    for (const b of bytes) binary += String.fromCharCode(b);
    return "Basic " + btoa(binary);
  }

  function clearAuthOverride() {
    authOverride = null;
    try {
      sessionStorage.removeItem("z2w_auth");
    } catch (error) {
      // sessionStorage может быть недоступен в приватном режиме.
    }
  }

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (authOverride && !headers.Authorization) {
      headers.Authorization = authOverride;
    }
    const response = await fetch(path, {
      cache: "no-store",
      ...options,
      headers,
    });
    if (response.status === 401 && authOverride) {
      clearAuthOverride();
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data.detail;
      let message = "HTTP " + response.status;
      if (typeof detail === "string") {
        message = detail;
      } else if (detail && typeof detail === "object") {
        message = detail.message || JSON.stringify(detail);
      }
      const err = new Error(message);
      err.status = response.status;
      throw err;
    }
    return data;
  }

  async function waitForUpdate() {
    const deadline = Date.now() + 15 * 60 * 1000;
    let consecutiveErrors = 0;
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      let state;
      try {
        state = await api("/api/update/status");
        consecutiveErrors = 0;
      } catch (error) {
        if (error.status === 401) throw error;
        consecutiveErrors += 1;
        if (consecutiveErrors >= 8) throw error;
        showUpdateInfo("ожидание ответа сервера… (" + consecutiveErrors + "/8)");
        continue;
      }
      if (state.running) {
        const last = (state.log || []).slice(-1)[0];
        if (last) showUpdateInfo(last);
        continue;
      }
      if (state.error) throw new Error(state.error);
      return state.result || {};
    }
    throw new Error("обновление не завершилось за 15 минут; смотрите журнал");
  }

  let offline = false;
  let authFailed = false;
  let refreshInFlight = false;
  let refreshSeq = 0;

  function setOffline(value) {
    offline = value;
    if (value) {
      $("state-badge").className = "badge failed";
      $("state-text").textContent = "нет связи";
      applyButtons("unknown");
    }
  }

  async function refresh() {
    if (busy || refreshInFlight) return;
    refreshInFlight = true;
    const seq = ++refreshSeq;
    try {
      const status = await api("/api/status");
      if (seq !== refreshSeq || busy) return;
      renderStatus(status);
      authFailed = false;
      if (offline) {
        offline = false;
        showToast("Соединение восстановлено", "ok");
      }
    } catch (error) {
      if (seq !== refreshSeq || busy) return;
      if (error.status === 401) {
        if (!authFailed) {
          authFailed = true;
          $("state-badge").className = "badge failed";
          $("state-text").textContent = "нужен вход";
          applyButtons("unknown");
          showToast(
            "Требуется повторная авторизация — обновите страницу",
            "err"
          );
        }
        return;
      }
      if (!offline) {
        setOffline(true);
        showToast("Нет связи с сервером", "err");
      }
    } finally {
      refreshInFlight = false;
    }
  }

  const SERVICE_ACTIONS = {
    start: {
      request: "Запрос на запуск сервиса zapret2",
      success: "Запуск сервиса zapret2 выполнен успешно.",
      failure: "Запуск сервиса zapret2 неудачен.",
    },
    stop: {
      confirm: "Остановить сервис zapret2?",
      request: "Запрос на остановку сервиса zapret2",
      success: "Остановка сервиса zapret2 выполнена успешно.",
      failure: "Остановка сервиса zapret2 неудачна.",
    },
    restart: {
      confirm: "Перезапустить сервис zapret2?",
      request: "Запрос на перезапуск сервиса zapret2",
      success: "Перезапуск сервиса zapret2 выполнен успешно.",
      failure: "Перезапуск сервиса zapret2 неудачен.",
    },
  };

  async function act(action) {
    const info = SERVICE_ACTIONS[action];
    if (!info || busy) return;
    if (info.confirm && !(await confirmDialog(info.confirm))) return;
    if (busy) return;
    refreshSeq++;
    busy = true;
    applyButtons(lastState);
    log(info.request + "…", "pending");
    try {
      const status = await api("/api/service/" + action, { method: "POST" });
      renderStatus(status);
      log(info.success, "ok");
      showToast(info.success, "ok");
    } catch (error) {
      log(info.failure + " " + error.message, "err");
      showToast(info.failure, "err");
    } finally {
      busy = false;
      applyButtons(lastState);
      refresh();
    }
  }

  // --- вкладки ---------------------------------------------------------

  function activeTab() {
    const tab = document.querySelector(".tab.active");
    return tab ? tab.dataset.panel : "control";
  }

  function updateLogTimer() {
    const enabled = activeTab() === "logs" && $("log-auto").checked;
    if (logsTimer) {
      clearInterval(logsTimer);
      logsTimer = null;
    }
    if (enabled) logsTimer = setInterval(loadLogs, 5000);
  }

  function showTab(name) {
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.classList.toggle("active", tab.dataset.panel === name);
    });
    document.querySelectorAll(".panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === "panel-" + name);
    });
    if (name === "logs") loadLogs();
    if (name === "config" && !configLoaded) loadConfig();
    updateLogTimer();
  }

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => showTab(tab.dataset.panel));
  });

  // --- логи ------------------------------------------------------------

  async function loadLogs() {
    if (logsLoading) {
      logsPending = true;
      return;
    }
    logsLoading = true;
    $("log-status").textContent = "обновление…";
    try {
      const data = await api("/api/logs?lines=" + encodeURIComponent($("log-lines").value));
      const box = $("service-log");
      // Держим позицию чтения: автопрокрутка только если пользователь внизу.
      const nearBottom =
        box.scrollHeight - box.scrollTop - box.clientHeight < 24;
      box.textContent = data.lines.length ? data.lines.join("\n") : "(пусто)";
      if (nearBottom) box.scrollTop = box.scrollHeight;
      $("log-status").textContent =
        "обновлено " + new Date().toLocaleTimeString("ru-RU");
    } catch (error) {
      $("log-status").textContent = "ошибка: " + error.message;
    } finally {
      logsLoading = false;
      if (logsPending) {
        logsPending = false;
        loadLogs();
      }
    }
  }

  $("btn-log-refresh").addEventListener("click", loadLogs);
  $("log-lines").addEventListener("change", loadLogs);
  $("log-auto").addEventListener("change", updateLogTimer);

  // --- конфиг ----------------------------------------------------------

  function setConfigDirty() {
    const dirty = configLoaded && $("config-text").value !== loadedContent;
    $("btn-config-save").disabled = busy || !dirty;
    $("btn-config-save-restart").disabled = busy || !dirty;
  }

  async function loadConfig() {
    $("config-status").textContent = "загрузка…";
    try {
      const data = await api("/api/config");
      loadedContent = data.content;
      configLoaded = true;
      $("config-text").value = data.content;
      $("config-text").disabled = false;
      $("config-path").textContent = data.path;
      $("config-meta").textContent = data.size + " Б · изменён " + fmtMtime(data.mtime);
      $("config-status").textContent = "";
      setConfigDirty();
    } catch (error) {
      $("config-status").textContent = "ошибка: " + error.message;
    }
  }

  async function saveConfig(restart) {
    if (busy || !configLoaded) return;
    busy = true;
    setConfigDirty();
    applyButtons(lastState);
    $("config-status").textContent = "сохранение…";
    try {
      const data = await api("/api/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: $("config-text").value }),
      });
      loadedContent = data.content;
      $("config-meta").textContent = data.size + " Б · изменён " + fmtMtime(data.mtime);
      $("config-status").textContent = "сохранено, бэкап создан";
      log("Конфиг сохранён", "ok");
      if (schemaData) await loadSchema(true);
      if (restart) {
        $("config-status").textContent = "перезапуск…";
        const status = await api("/api/service/restart", { method: "POST" });
        renderStatus(status);
        $("config-status").textContent = "сохранено и перезапущено";
        log("Сервис перезапущен с новым конфигом", "ok");
      }
    } catch (error) {
      $("config-status").textContent = "ошибка: " + error.message;
      log("Конфиг: " + error.message, "err");
    } finally {
      busy = false;
      setConfigDirty();
      applyButtons(lastState);
    }
  }

  $("config-text").addEventListener("input", setConfigDirty);
  $("btn-config-save").addEventListener("click", () => saveConfig(false));
  $("btn-config-save-restart").addEventListener("click", () => saveConfig(true));
  $("btn-config-reload").addEventListener("click", loadConfig);

  // --- параметры конфига -----------------------------------------------

  let schemaData = null;
  let schemaDraft = new Map();
  let schemaGroup = null;
  let schemaRaw = false;
  let schemaBusy = false;

  function schemaEnabled(param) {
    return param.required ? true : param.active;
  }

  function changesFromDraft() {
    const updates = {};
    if (!schemaData) return updates;
    for (const param of schemaData.params) {
      const draft = schemaDraft.get(param.name);
      if (!draft) continue;
      if (draft.value !== param.value || draft.enabled !== schemaEnabled(param)) {
        updates[param.name] = { value: draft.value, enabled: draft.enabled };
      }
    }
    return updates;
  }

  function updateSchemaStatus(extra) {
    const count = Object.keys(changesFromDraft()).length;
    $("schema-status").textContent =
      extra || (count ? "изменено параметров: " + count : "изменений нет");
    $("btn-schema-save").disabled = schemaBusy || count === 0;
    $("btn-schema-apply").disabled = schemaBusy || count === 0;
  }

  function schemaGroups() {
    if (!schemaData) return [];
    return schemaData.groups.filter(
      (group) =>
        group.id !== "strategy" &&
        schemaData.params.some((param) => param.group === group.id)
    );
  }

  function updateSchemaView() {
    $("schema-raw").classList.toggle("hidden", !schemaRaw);
    $("schema-body").classList.toggle("hidden", schemaRaw);
    $("schema-actions").classList.toggle("hidden", schemaRaw);
    renderSchemaTabs();
    if (!schemaRaw) renderSchemaBody();
  }

  function setSchemaRaw(value) {
    schemaRaw = value;
    if (value && !configLoaded) loadConfig();
    updateSchemaView();
  }

  function renderSchemaTabs() {
    const tabs = $("schema-tabs");
    tabs.innerHTML = "";
    for (const group of schemaGroups()) {
      const button = document.createElement("button");
      button.className =
        "view-tab" + (!schemaRaw && group.id === schemaGroup ? " active" : "");
      button.textContent = group.title;
      button.addEventListener("click", () => {
        schemaRaw = false;
        schemaGroup = group.id;
        updateSchemaView();
      });
      tabs.append(button);
    }
    const rawTab = document.createElement("button");
    rawTab.className =
      "view-tab raw-tab" + (schemaRaw ? " active" : "");
    rawTab.textContent = "raw редактор";
    rawTab.addEventListener("click", () => setSchemaRaw(true));
    tabs.append(rawTab);
  }

  function makeOption(select, value, label) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.append(option);
  }

  function renderSchemaParam(param) {
    const draft = schemaDraft.get(param.name);
    if (!draft) return document.createElement("div");

    const wrap = document.createElement("div");
    wrap.className = "param";

    const head = document.createElement("div");
    head.className = "param-head";

    const title = document.createElement("div");
    title.className = "param-title";
    const label = document.createElement("span");
    label.className = "param-label";
    label.textContent = param.label;
    const name = document.createElement("span");
    name.className = "param-name";
    name.textContent = param.name;
    title.append(label, name);
    head.append(title);

    const controlWrap = document.createElement("div");
    controlWrap.className = "param-control";
    let control;

    if (param.type === "bool") {
      control = document.createElement("select");
      makeOption(control, "1", "включено");
      makeOption(control, "0", "выключено");
      control.value = draft.value === "1" ? "1" : "0";
    } else if (param.type === "enum") {
      control = document.createElement("select");
      for (const option of param.options || []) {
        makeOption(control, option, option === "" ? "(пусто)" : option);
      }
      control.value = draft.value;
      if (control.value !== draft.value) {
        makeOption(control, draft.value, draft.value);
        control.value = draft.value;
      }
    } else if (param.type === "int") {
      control = document.createElement("input");
      control.type = "number";
      if (param.min != null) control.min = String(param.min);
      if (param.max != null) control.max = String(param.max);
      control.value = draft.value;
    } else if (param.type === "textarea") {
      control = document.createElement("textarea");
      control.className = "param-textarea";
      control.spellcheck = false;
      control.value = draft.value;
    } else {
      control = document.createElement("input");
      control.type = "text";
      control.value = draft.value;
      if (param.type === "ports") control.placeholder = "80,443,8000-8100";
      if (param.type === "hex") control.placeholder = "0x40000000";
      if (param.type === "raw") control.className = "param-input-mono";
    }

    control.disabled = !draft.enabled;
    control.id = "param-" + param.name;
    control.setAttribute("aria-label", param.label + " (" + param.name + ")");
    const onEdit = () => {
      draft.value = control.value;
      updateSchemaStatus();
    };
    control.addEventListener("input", onEdit);
    control.addEventListener("change", onEdit);
    controlWrap.append(control);
    wrap.append(head, controlWrap);

    if (param.can_disable && !param.required) {
      const toggle = document.createElement("label");
      toggle.className = "switch";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.id = "enable-" + param.name;
      checkbox.checked = draft.enabled;
      checkbox.addEventListener("change", () => {
        draft.enabled = checkbox.checked;
        if (
          draft.enabled &&
          param.type === "bool" &&
          draft.value !== "1" &&
          draft.value !== "0"
        ) {
          draft.value = control.value;
        }
        control.disabled = !draft.enabled;
        updateSchemaStatus();
      });
      toggle.append(checkbox, document.createTextNode("включён"));
      head.append(toggle);
    }

    if (param.hint) {
      const hint = document.createElement("div");
      hint.className = "param-hint";
      hint.textContent = param.hint;
      wrap.append(hint);
    }

    if (param.doc && param.doc.length) {
      const details = document.createElement("details");
      details.className = "param-doc";
      const summary = document.createElement("summary");
      summary.textContent = "Описание из config";
      const text = document.createElement("div");
      text.textContent = param.doc.join("\n");
      details.append(summary, text);
      wrap.append(details);
    }

    return wrap;
  }

  function renderSchemaBody() {
    const body = $("schema-body");
    body.innerHTML = "";
    if (!schemaData) return;
    const params = schemaData.params.filter((param) => param.group === schemaGroup);
    if (!params.length) {
      body.textContent = "Нет параметров в этой группе";
      return;
    }
    for (const param of params) body.append(renderSchemaParam(param));
  }

  async function loadSchema(keepGroup = false) {
    const previous = schemaGroup;
    const data = await api("/api/config/schema");
    schemaData = data;
    schemaDraft = new Map();
    for (const param of data.params) {
      schemaDraft.set(param.name, {
        value: param.value,
        enabled: schemaEnabled(param),
      });
    }
    const groups = schemaGroups();
    schemaGroup =
      keepGroup && groups.some((group) => group.id === previous)
        ? previous
        : groups.length
          ? groups[0].id
          : null;
    $("schema-path").textContent = data.path || "";
    renderSchemaTabs();
    renderSchemaBody();
    updateSchemaStatus();
  }

  async function openSchemaModal() {
    if (!(await canSwitchInlineView("schema-view"))) return;
    showInlineView("schema-view");
    schemaRaw = false;
    updateSchemaView();
    $("schema-body").textContent = "загрузка…";
    $("schema-status").textContent = "";
    try {
      await loadSchema();
    } catch (error) {
      $("schema-body").textContent = "ошибка: " + error.message;
    }
  }

  async function closeSchemaModal() {
    if (
      configLoaded &&
      $("config-text").value !== loadedContent &&
      !(await confirmDialog("Закрыть без сохранения изменений в config?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    if (
      Object.keys(changesFromDraft()).length &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    $("schema-view").classList.add("hidden");
  }

  async function saveSchema(restart) {
    if (schemaBusy || (restart && busy)) return;
    const updates = changesFromDraft();
    if (!Object.keys(updates).length) return;
    schemaBusy = true;
    if (restart) {
      refreshSeq++;
      busy = true;
      applyButtons(lastState);
    }
    $("schema-status").textContent = "сохранение…";
    $("btn-schema-save").disabled = true;
    $("btn-schema-apply").disabled = true;
    let statusMessage = restart ? "применено" : "сохранено";
    try {
      const data = await api("/api/config/values", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ updates }),
      });
      log("Параметры сохранены: " + data.applied.length + " шт.", "ok");
      if (restart) {
        $("schema-status").textContent = "перезапуск…";
        const status = await api("/api/service/restart", { method: "POST" });
        renderStatus(status);
        log("Сервис перезапущен с новым конфигом", "ok");
      }
      await loadSchema(true);
      await loadConfig();
    } catch (error) {
      statusMessage = "ошибка: " + error.message;
      log("Параметры: " + error.message, "err");
    } finally {
      schemaBusy = false;
      if (restart) {
        busy = false;
        applyButtons(lastState);
      }
      updateSchemaStatus(statusMessage);
    }
  }

  $("btn-open-schema").addEventListener("click", openSchemaModal);
  $("btn-schema-close").addEventListener("click", closeSchemaModal);
  $("btn-schema-reset").addEventListener("click", () => {
    if (!schemaData) return;
    schemaDraft = new Map();
    for (const param of schemaData.params) {
      schemaDraft.set(param.name, {
        value: param.value,
        enabled: schemaEnabled(param),
      });
    }
    renderSchemaBody();
    updateSchemaStatus("изменения сброшены");
  });
  $("btn-schema-save").addEventListener("click", () => saveSchema(false));
  $("btn-schema-apply").addEventListener("click", () => saveSchema(true));
  $("schema-view").addEventListener("click", (event) => {
    if (event.target === $("schema-view")) closeSchemaModal();
  });

  // --- стратегии -------------------------------------------------------

  let strategyData = null;
  let strategyDraft = [];
  let strategyGlobals = [];
  let strategyPorts = null;
  let strategyBaseline = "";
  let strategyView = "list";
  let strategyEditIndex = -1;
  let strategyFilter = "";
  let strategyBusy = false;
  let strategyImportPreview = null;

  function strategySnapshot() {
    return JSON.stringify({
      g: strategyGlobals,
      s: strategyDraft.map((item) => ({ name: item.name, lines: item.lines })),
      p: strategyPorts,
    });
  }

  function strategyDirty() {
    return strategySnapshot() !== strategyBaseline;
  }

  function setStrategyStatus(text) {
    $("strategy-status").textContent = text;
  }

  function updateStrategyFooter() {
    const dirty = strategyDirty();
    const valid = strategyDraft.length > 0;
    $("btn-strategy-save").disabled = strategyBusy || !dirty || !valid;
    $("btn-strategy-apply").disabled = strategyBusy || !dirty || !valid;
    $("btn-strategy-reload").disabled = strategyBusy || !dirty;
    if (strategyData) {
      $("strategy-subtitle").textContent =
        (strategyData.path || "") +
        " · " +
        strategyDraft.length +
        " стратегий" +
        (strategyData.validation_available
          ? " · dry-run доступен"
          : " · dry-run недоступен");
    }
    $("strategy-count-badge").textContent = strategyDraft.length
      ? "(" + strategyDraft.length + ")"
      : "";
  }

  function markStrategyDirty() {
    updateStrategyFooter();
    setStrategyStatus(
      strategyDirty() ? "есть несохранённые изменения" : "изменений нет"
    );
  }

  function summarizeLines(lines) {
    const summary = {
      filters: [],
      hostlists: 0,
      ipsets: 0,
      desync: 0,
      out_range: null,
      payload: null,
    };
    for (const line of lines) {
      const value = line.trim();
      if (!value) continue;
      if (value.startsWith("--filter-")) summary.filters.push(value);
      else if (value.startsWith("--hostlist")) summary.hostlists += 1;
      else if (value.startsWith("--ipset")) summary.ipsets += 1;
      else if (value.startsWith("--lua-desync=")) summary.desync += 1;
      else if (value.startsWith("--out-range="))
        summary.out_range = value.slice("--out-range=".length);
      else if (value.startsWith("--payload="))
        summary.payload = value.slice("--payload=".length);
    }
    return summary;
  }

  function badgeRow(lines) {
    const summary = summarizeLines(lines);
    const row = document.createElement("div");
    row.className = "strategy-badges";
    const add = (text, cls) => {
      const span = document.createElement("span");
      span.className = "pill" + (cls ? " " + cls : "");
      span.textContent = text;
      row.append(span);
    };
    for (const filter of summary.filters) {
      const parts = filter.replace("--filter-", "").split("=");
      add(parts[0].toUpperCase() + (parts[1] ? " " + parts[1] : ""));
    }
    if (summary.hostlists) add("hostlist×" + summary.hostlists, "green");
    if (summary.ipsets) add("ipset×" + summary.ipsets, "green");
    if (summary.desync) add("desync×" + summary.desync, "amber");
    if (summary.payload) add("payload " + summary.payload, "amber");
    if (summary.out_range) add("out " + summary.out_range);
    return row;
  }

  function iconButton(label, title, handler, disabled) {
    const button = document.createElement("button");
    button.className = "icon-btn mini";
    button.textContent = label;
    button.title = title;
    button.setAttribute("aria-label", title);
    button.disabled = Boolean(disabled);
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      handler();
    });
    return button;
  }

  function renderStrategyList() {
    const body = $("strategy-body");
    body.innerHTML = "";
    if (!strategyDraft.length) {
      const empty = document.createElement("div");
      empty.className = "strategy-empty";
      empty.textContent = "Нет стратегий";
      body.append(empty);
      return;
    }

    const query = strategyFilter.trim().toLowerCase();
    const visible = [];
    strategyDraft.forEach((item, index) => {
      const haystack = (item.name + "\n" + item.lines.join("\n")).toLowerCase();
      if (!query || haystack.includes(query)) visible.push({ item, index });
    });

    if (!visible.length) {
      const empty = document.createElement("div");
      empty.className = "strategy-empty";
      empty.textContent = "Ничего не найдено";
      body.append(empty);
      return;
    }

    const list = document.createElement("div");
    list.className = "strategy-list";
    for (const { item, index } of visible) {
      const row = document.createElement("div");
      row.className = "strategy-row";

      const indexEl = document.createElement("div");
      indexEl.className = "strategy-index";
      indexEl.textContent = String(index + 1);

      const main = document.createElement("div");
      main.className = "strategy-main";
      main.title = "Изменить стратегию";
      const name = document.createElement("div");
      name.className = "strategy-name";
      name.textContent = item.name || "(без имени)";
      main.append(name, badgeRow(item.lines));
      main.addEventListener("click", () => {
        strategyEditIndex = index;
        strategyView = "edit";
        renderStrategy();
      });

      const actions = document.createElement("div");
      actions.className = "strategy-actions";
      actions.append(
        iconButton("↑", "Выше", () => moveStrategy(index, -1), index === 0),
        iconButton(
          "↓",
          "Ниже",
          () => moveStrategy(index, 1),
          index === strategyDraft.length - 1
        ),
        iconButton("✎", "Изменить", () => {
          strategyEditIndex = index;
          strategyView = "edit";
          renderStrategy();
        }),
        iconButton("⧉", "Копировать", () => copyStrategy(index)),
        iconButton("✕", "Удалить", () => deleteStrategy(index))
      );

      row.append(indexEl, main, actions);
      list.append(row);
    }
    body.append(list);
  }

  function moveStrategy(index, delta) {
    const target = index + delta;
    if (target < 0 || target >= strategyDraft.length) return;
    [strategyDraft[index], strategyDraft[target]] = [
      strategyDraft[target],
      strategyDraft[index],
    ];
    markStrategyDirty();
    renderStrategyList();
  }

  function copyStrategy(index) {
    const source = strategyDraft[index];
    let name = source.name + " (копия)";
    let counter = 2;
    while (strategyDraft.some((item) => item.name === name)) {
      name = source.name + " (копия " + counter + ")";
      counter += 1;
    }
    strategyDraft.splice(index + 1, 0, {
      name,
      lines: source.lines.slice(),
    });
    strategyEditIndex = index + 1;
    strategyView = "edit";
    markStrategyDirty();
    renderStrategy();
  }

  async function deleteStrategy(index) {
    if (strategyDraft.length <= 1) {
      showToast("Нужна хотя бы одна стратегия", "err");
      return;
    }
    const item = strategyDraft[index];
    if (
      !(await confirmDialog(
        "Удалить стратегию «" + (item.name || "без имени") + "»?",
        { danger: true }
      ))
    ) {
      return;
    }
    strategyDraft.splice(index, 1);
    markStrategyDirty();
    renderStrategyList();
  }

  function createStrategy() {
    strategyDraft.push({
      name: "Новая стратегия",
      lines: [
        "--filter-tcp=443",
        "--out-range=-d8",
        "--lua-desync=fake:blob=tls_google:repeats=6",
        "--lua-desync=multidisorder:pos=1,host+2,sld+2,sld+5,sniext+1,sniext+2,endhost-2:seqovl=1",
      ],
    });
    strategyEditIndex = strategyDraft.length - 1;
    strategyView = "edit";
    markStrategyDirty();
    renderStrategy();
  }

  function strategyLinesWithoutName(lines) {
    return lines.filter((line) => !line.trim().startsWith("--name="));
  }

  function getStrategyEditValue() {
    const nameInput = document.getElementById("strategy-name");
    const textarea = document.getElementById("strategy-lines");
    return {
      name: nameInput ? nameInput.value.trim() : "",
      lines: (textarea ? textarea.value : "")
        .split("\n")
        .map((line) => line.trimEnd())
        .filter((line) => line.trim() && !line.trim().startsWith("--name=")),
    };
  }

  function validateStrategyEdit(name, lines) {
    if (!name) return "Укажите имя стратегии";
    if (!lines.length) return "Стратегия пуста";
    for (const line of lines) {
      const value = line.trim();
      if (value.startsWith("--new")) {
        return "Внутри стратегии не должно быть --new: блоки разделяются автоматически";
      }
      if (!value.startsWith("--")) {
        return "Строка должна начинаться с --: " + value.slice(0, 100);
      }
      if (value.includes("$(") || value.includes("`")) {
        return "Подстановка команд ($(...) или обратные кавычки) недопустима";
      }
    }
    return null;
  }

  function setStrategyCheckStatus(text) {
    const element = $("strategy-check-status");
    if (element) element.textContent = text;
  }

  function applyStrategyEdit() {
    const { name, lines } = getStrategyEditValue();
    const error = validateStrategyEdit(name, lines);
    if (error) {
      setStrategyCheckStatus(error);
      return;
    }
    const item = strategyDraft[strategyEditIndex];
    if (!item) return;
    item.name = name;
    item.lines = lines;
    strategyView = "list";
    markStrategyDirty();
    renderStrategy();
  }

  async function checkStrategyEdit() {
    const { name, lines } = getStrategyEditValue();
    const error = validateStrategyEdit(name, lines);
    if (error) {
      setStrategyCheckStatus(error);
      return;
    }
    const candidate = strategyDraft.map((item, index) =>
      index === strategyEditIndex
        ? { name, lines }
        : { name: item.name, lines: item.lines }
    );
    setStrategyCheckStatus("проверка…");
    try {
      const data = await api("/api/strategies/validate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          global_lines: strategyGlobals,
          strategies: candidate,
        }),
      });
      setStrategyCheckStatus(
        data.skipped
          ? "dry-run недоступен в этом режиме"
          : "проверено: nfqws2 --dry-run OK"
      );
    } catch (checkError) {
      setStrategyCheckStatus("ошибка: " + checkError.message);
    }
  }

  function renderStrategyEdit() {
    const body = $("strategy-body");
    body.innerHTML = "";
    const item = strategyDraft[strategyEditIndex];
    if (!item) {
      strategyView = "list";
      renderStrategy();
      return;
    }

    const wrap = document.createElement("div");
    wrap.className = "strategy-edit";

    const back = document.createElement("button");
    back.className = "btn small";
    back.textContent = "← К списку";
    back.addEventListener("click", async () => {
      if (
        strategyEditFormChanged() &&
        !(await confirmDialog("Отменить несохранённые изменения стратегии?", {
          title: "Несохранённые изменения",
          danger: true,
        }))
      ) {
        return;
      }
      strategyView = "list";
      renderStrategy();
    });

    const nameLabel = document.createElement("label");
    nameLabel.textContent = "Имя стратегии";
    nameLabel.htmlFor = "strategy-name";

    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.id = "strategy-name";
    nameInput.value = item.name;
    nameInput.placeholder = "Например: YouTube · видео";

    const linesLabel = document.createElement("label");
    linesLabel.textContent = "Опции стратегии (без --name=)";
    linesLabel.htmlFor = "strategy-lines";

    const textarea = document.createElement("textarea");
    textarea.id = "strategy-lines";
    textarea.spellcheck = false;
    textarea.value = strategyLinesWithoutName(item.lines).join("\n");

    const hint = document.createElement("div");
    hint.className = "param-hint";
    hint.textContent =
      "Одна опция на строку. Блоки разделяются автоматически через --new. " +
      "Имя добавляется в --name= при сохранении.";

    const checkStatus = document.createElement("div");
    checkStatus.className = "param-hint strategy-check";
    checkStatus.id = "strategy-check-status";

    const actions = document.createElement("div");
    actions.className = "row";
    const checkButton = document.createElement("button");
    checkButton.className = "btn small";
    checkButton.textContent = "Проверить";
    checkButton.addEventListener("click", checkStrategyEdit);
    const doneButton = document.createElement("button");
    doneButton.className = "btn small start";
    doneButton.textContent = "Готово";
    doneButton.addEventListener("click", applyStrategyEdit);
    actions.append(checkButton, doneButton);

    wrap.append(
      back,
      nameLabel,
      nameInput,
      linesLabel,
      textarea,
      hint,
      checkStatus,
      actions
    );
    body.append(wrap);
  }

  function renderStrategyImport() {
    const body = $("strategy-body");
    body.innerHTML = "";
    const preview = strategyImportPreview;
    if (!preview) {
      strategyView = "list";
      renderStrategy();
      return;
    }

    const wrap = document.createElement("div");
    wrap.className = "strategy-preview";

    const title = document.createElement("div");
    title.className = "strategy-name";
    title.textContent = "Пресет: " + preview.filename;
    const info = document.createElement("div");
    info.className = "param-hint";
    info.textContent =
      preview.strategies.length +
      " стратегий · TCP: " +
      (preview.ports.tcp || "—") +
      " · UDP: " +
      (preview.ports.udp || "—");

    const names = document.createElement("ul");
    preview.strategies.forEach((item, index) => {
      const li = document.createElement("li");
      li.textContent = index + 1 + ". " + item.name;
      names.append(li);
    });

    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.className = "param-hint";
    summary.textContent = "Отчёт конвертера";
    const report = document.createElement("pre");
    report.textContent = preview.report || "(пусто)";
    details.append(summary, report);

    const note = document.createElement("div");
    note.className = "param-hint";
    note.textContent =
      "Будут заменены все текущие стратегии. Глобальные --lua-init/--blob " +
      "возьмутся из пресета, порты объединятся с текущими.";

    const actions = document.createElement("div");
    actions.className = "row";
    const cancel = document.createElement("button");
    cancel.className = "btn small";
    cancel.textContent = "← К списку";
    cancel.addEventListener("click", () => {
      strategyImportPreview = null;
      strategyView = "list";
      renderStrategy();
    });
    const apply = document.createElement("button");
    apply.className = "btn small apply";
    apply.textContent = "Заменить все стратегии";
    apply.addEventListener("click", () => {
      strategyGlobals = preview.global_lines.slice();
      strategyDraft = preview.strategies.map((item) => ({
        name: item.name,
        lines: item.lines.slice(),
      }));
      strategyPorts = preview.ports || null;
      strategyImportPreview = null;
      strategyView = "list";
      markStrategyDirty();
      renderStrategy();
      setStrategyStatus("пресет загружен — проверьте и нажмите «Применить»");
    });
    actions.append(cancel, apply);

    wrap.append(title, info, names, note, details, actions);
    body.append(wrap);
  }

  function renderStrategy() {
    $("strategy-toolbar").style.display =
      strategyView === "edit" ? "none" : "";
    if (strategyView === "edit") renderStrategyEdit();
    else if (strategyView === "import") renderStrategyImport();
    else renderStrategyList();
    updateStrategyFooter();
  }

  async function loadStrategies() {
    strategyBusy = true;
    $("strategy-body").textContent = "загрузка…";
    $("strategy-toolbar-status").textContent = "";
    try {
      const data = await api("/api/strategies");
      strategyData = data;
      strategyGlobals = data.global_lines.slice();
      strategyDraft = data.strategies.map((item) => ({
        name: item.name,
        lines: item.lines.slice(),
      }));
      strategyPorts = null;
      strategyBaseline = strategySnapshot();
      strategyView = "list";
      strategyEditIndex = -1;
      strategyImportPreview = null;
      strategyFilter = "";
      $("strategy-search").value = "";
      renderStrategy();
      setStrategyStatus("изменений нет");
    } catch (error) {
      $("strategy-body").textContent = "ошибка: " + error.message;
    } finally {
      strategyBusy = false;
      updateStrategyFooter();
    }
  }

  async function openStrategyModal() {
    if (!(await canSwitchInlineView("strategy-view"))) return;
    showInlineView("strategy-view");
    $("strategy-body").textContent = "загрузка…";
    await loadStrategies();
  }

  function strategyEditFormChanged() {
    if (strategyView !== "edit") return false;
    const item = strategyDraft[strategyEditIndex];
    if (!item) return false;
    const { name, lines } = getStrategyEditValue();
    const baseLines = strategyLinesWithoutName(item.lines);
    return (
      name !== item.name || JSON.stringify(lines) !== JSON.stringify(baseLines)
    );
  }

  async function closeStrategyModal() {
    if (
      (strategyDirty() || strategyEditFormChanged()) &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    $("strategy-view").classList.add("hidden");
  }

  async function reloadStrategies() {
    if (
      (strategyDirty() || strategyEditFormChanged()) &&
      !(await confirmDialog("Отменить несохранённые изменения?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    await loadStrategies();
  }

  async function saveStrategies(restart) {
    if (strategyBusy || !strategyDirty() || !strategyDraft.length || (restart && busy)) return;
    if (
      restart &&
      !(await confirmDialog(
        "Применить стратегии и перезапустить zapret2?",
        { okLabel: "Применить" }
      ))
    ) {
      return;
    }
    if (strategyBusy || (restart && busy)) return;

    strategyBusy = true;
    if (restart) {
      refreshSeq++;
      busy = true;
      applyButtons(lastState);
    }
    updateStrategyFooter();
    setStrategyStatus(
      restart ? "проверка и применение…" : "проверка и сохранение…"
    );
    try {
      const payload = {
        global_lines: strategyGlobals,
        strategies: strategyDraft.map((item) => ({
          name: item.name,
          lines: item.lines,
        })),
        validate: true,
        restart,
      };
      if (strategyPorts) {
        payload.ports = strategyPorts;
        payload.merge_ports = true;
      }
      const data = await api("/api/strategies", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      strategyData = {
        ...strategyData,
        path: data.path,
        validation_available: data.validation
          ? !data.validation.skipped
          : strategyData.validation_available,
      };
      strategyGlobals = data.global_lines.slice();
      strategyDraft = data.strategies.map((item) => ({
        name: item.name,
        lines: item.lines.slice(),
      }));
      strategyPorts = null;
      strategyBaseline = strategySnapshot();
      strategyView = "list";
      if (data.status) renderStatus(data.status);
      renderStrategy();
      const suffix =
        data.validation && data.validation.skipped
          ? " (dry-run недоступен)"
          : "";
      if (data.changed === false) {
        setStrategyStatus("изменений в конфиге нет (перезапуск не требовался)");
      } else {
        setStrategyStatus((restart ? "применено" : "сохранено") + suffix);
      }
      log("Стратегии сохранены: " + strategyDraft.length + " шт.", "ok");
      if (data.restart_error) {
        setStrategyStatus("сохранено, но перезапуск: " + data.restart_error);
        log("Перезапуск: " + data.restart_error, "err");
      }
      await loadConfig();
      if (schemaData) await loadSchema(true);
    } catch (error) {
      setStrategyStatus("ошибка: " + error.message);
      log("Стратегии: " + error.message, "err");
    } finally {
      strategyBusy = false;
      if (restart) {
        busy = false;
        applyButtons(lastState);
      }
      updateStrategyFooter();
    }
  }

  async function uploadStrategyPreset(file) {
    strategyBusy = true;
    updateStrategyFooter();
    $("strategy-toolbar-status").textContent = "конвертация…";
    try {
      const form = new FormData();
      form.append("file", file);
      const data = await api("/api/presets/convert", {
        method: "POST",
        body: form,
      });
      strategyImportPreview = data;
      strategyView = "import";
      renderStrategy();
      $("strategy-toolbar-status").textContent = "";
    } catch (error) {
      $("strategy-toolbar-status").textContent = "ошибка: " + error.message;
    } finally {
      strategyBusy = false;
      updateStrategyFooter();
      $("strategy-file").value = "";
    }
  }

  $("btn-open-strategies").addEventListener("click", openStrategyModal);
  $("btn-strategy-close").addEventListener("click", closeStrategyModal);
  $("btn-strategy-reload").addEventListener("click", reloadStrategies);
  $("btn-strategy-save").addEventListener("click", () => saveStrategies(false));
  $("btn-strategy-apply").addEventListener("click", () => saveStrategies(true));
  $("btn-strategy-create").addEventListener("click", createStrategy);
  $("btn-strategy-import").addEventListener("click", () => {
    $("strategy-file").click();
  });
  $("strategy-file").addEventListener("change", (event) => {
    const file = event.target.files && event.target.files[0];
    if (file) uploadStrategyPreset(file);
  });
  $("strategy-search").addEventListener("input", (event) => {
    strategyFilter = event.target.value;
    if (strategyView === "list") renderStrategyList();
  });
  $("strategy-view").addEventListener("click", (event) => {
    if (event.target === $("strategy-view")) closeStrategyModal();
  });

  function setupStrategyDrop(element) {
    element.addEventListener("dragover", (event) => {
      event.preventDefault();
      element.classList.add("drag");
    });
    element.addEventListener("dragleave", () => {
      element.classList.remove("drag");
    });
    element.addEventListener("drop", (event) => {
      event.preventDefault();
      element.classList.remove("drag");
      const file = event.dataTransfer && event.dataTransfer.files[0];
      if (file) uploadStrategyPreset(file);
    });
  }
  setupStrategyDrop($("btn-strategy-import"));
  setupStrategyDrop($("strategy-body"));

  // --- пресеты ---------------------------------------------------------

  let presetData = { presets: [], sets: [], active: null, data_root: "" };
  let presetView = "list";
  let presetFilter = "";
  let presetSetFilter = null;
  let presetBusy = false;
  let presetPreview = null;
  let presetEditName = null;
  let presetEditSet = "local";
  let presetEditOriginal = "";

  function setPresetStatus(text) {
    $("preset-status").textContent = text;
  }

  function setPresetToolbarStatus(text) {
    $("preset-toolbar-status").textContent = text;
  }

  function setOfPreset(preset) {
    return preset.set || "local";
  }

  function setTitleOf(setId) {
    const found = (presetData.sets || []).find((item) => item.id === setId);
    if (found) return found.title;
    return setId === "local" ? "Локальные" : setId;
  }

  function updatePresetHeader() {
    const count = presetData.presets.length;
    $("preset-subtitle").textContent =
      (presetData.data_root || "") +
      " · " +
      count +
      " пресетов" +
      (presetData.active ? " · активный: " + presetData.active : "");
    $("preset-count-badge").textContent = count ? "(" + count + ")" : "";
  }

  function renderPresetTabs() {
    const host = $("preset-tabs");
    if (!host) return;
    host.innerHTML = "";
    const sets = (presetData.sets || []);
    if (!sets.length) {
      host.classList.add("hidden");
      return;
    }
    host.classList.remove("hidden");

    const addTab = (id, title, count) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "preset-tab" + (presetSetFilter === id ? " active" : "");
      button.setAttribute("role", "tab");
      button.setAttribute("aria-selected", presetSetFilter === id ? "true" : "false");
      const label = document.createElement("span");
      label.textContent = title;
      const badge = document.createElement("span");
      badge.className = "count";
      badge.textContent = String(count);
      button.append(label, badge);
      button.addEventListener("click", () => {
        presetSetFilter = id;
        presetView = "list";
        presetPreview = null;
        presetEditName = null;
        renderPresetModal();
      });
      host.append(button);
    };

    addTab(null, "Все", presetData.presets.length);
    for (const item of sets) addTab(item.id, item.title, item.count);
  }

  function presetEditDirty() {
    if (presetView !== "edit") return false;
    const textarea = $("preset-content");
    return Boolean(textarea && textarea.value !== presetEditOriginal);
  }

  function renderPresetList() {
    const body = $("preset-body");
    body.innerHTML = "";
    const query = presetFilter.trim().toLowerCase();
    const visible = presetData.presets.filter(
      (preset) =>
        (!presetSetFilter || setOfPreset(preset) === presetSetFilter) &&
        (!query || preset.name.toLowerCase().includes(query))
    );
    if (!visible.length) {
      const empty = document.createElement("div");
      empty.className = "strategy-empty";
      if (presetSetFilter) {
        const title = setTitleOf(presetSetFilter);
        empty.textContent = `В наборе «${title}» пока нет пресетов.`;
        if (presetSetFilter !== "local") {
          const update = document.createElement("button");
          update.className = "btn small apply";
          update.textContent = `⟳ Обновить «${title}»`;
          update.addEventListener("click", openNetDialog);
          empty.append(document.createElement("br"), update);
        } else {
          const hint = document.createElement("div");
          hint.className = "param-hint";
          hint.textContent =
            "Сюда попадают пресеты из ZIP-импорта «Обновление пресетов».";
          empty.append(hint);
        }
      } else {
        empty.textContent = query ? "Ничего не найдено" : "Пресетов пока нет";
      }
      body.append(empty);
      return;
    }

    const list = document.createElement("div");
    list.className = "strategy-list";
    for (const preset of visible) {
      const row = document.createElement("div");
      row.className = "strategy-row";

      const main = document.createElement("div");
      main.className = "strategy-main";
      main.title = "Просмотр и применение";
      const name = document.createElement("div");
      name.className = "strategy-name";
      name.textContent = preset.name;
      const badges = document.createElement("div");
      badges.className = "strategy-badges";
      const add = (text, cls) => {
        const span = document.createElement("span");
        span.className = "pill" + (cls ? " " + cls : "");
        span.textContent = text;
        badges.append(span);
      };
      if (!presetSetFilter) add(setOfPreset(preset), "blue");
      add(preset.strategies + " стратегий");
      if (preset.active) add("активен", "green");
      if (preset.missing.length) add("нет " + preset.missing.length + " файлов", "red");
      else add("ассеты OK", "green");
      if (preset.mtime) add(preset.mtime.replace("T", " "));
      main.append(name, badges);
      main.addEventListener("click", () =>
        previewPreset(preset.name, setOfPreset(preset))
      );

      const actions = document.createElement("div");
      actions.className = "strategy-actions";
      actions.append(
        iconButton("▸", "Просмотр", () =>
          previewPreset(preset.name, setOfPreset(preset))
        ),
        iconButton("✓", "Применить с перезапуском", () =>
          applyPreset(preset.name, true, setOfPreset(preset))
        ),
        iconButton("✎", "Редактировать", () =>
          editPreset(preset.name, setOfPreset(preset))
        ),
        iconButton("⧉", "Копировать", () =>
          copyPreset(preset.name, setOfPreset(preset))
        ),
        iconButton("✕", "Удалить", () =>
          deletePreset(preset.name, setOfPreset(preset))
        )
      );

      row.append(main, actions);
      list.append(row);
    }
    body.append(list);
  }

  function renderPresetPreview() {
    const body = $("preset-body");
    body.innerHTML = "";
    if (!presetPreview) {
      presetView = "list";
      renderPresetModal();
      return;
    }
    const { name, set, data } = presetPreview;

    const wrap = document.createElement("div");
    wrap.className = "strategy-preview";

    const title = document.createElement("div");
    title.className = "strategy-name";
    title.textContent =
      name +
      " · " +
      setTitleOf(set) +
      (data.filename ? " · " + data.filename : "");

    const info = document.createElement("div");
    info.className = "param-hint";
    const dry = data.validation && !data.validation.skipped ? "dry-run OK" : "dry-run н/д";
    const lua =
      data.validation_lua && !data.validation_lua.skipped
        ? "Lua init OK"
        : "Lua init н/д";
    info.textContent =
      data.strategies.length +
      " стратегий · TCP: " +
      (data.ports.tcp || "—") +
      " · UDP: " +
      (data.ports.udp || "—") +
      " · " +
      dry +
      " · " +
      lua;

    const names = document.createElement("ul");
    data.strategies.forEach((item, index) => {
      const li = document.createElement("li");
      li.textContent = index + 1 + ". " + item.name;
      names.append(li);
    });

    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.className = "param-hint";
    summary.textContent = "Отчёт конвертера";
    const report = document.createElement("pre");
    report.textContent = data.report || "(пусто)";
    details.append(summary, report);

    const actions = document.createElement("div");
    actions.className = "row";
    const back = document.createElement("button");
    back.className = "btn small";
    back.textContent = "← К списку";
    back.addEventListener("click", () => {
      presetPreview = null;
      presetView = "list";
      renderPresetModal();
    });
    const applyRestart = document.createElement("button");
    applyRestart.className = "btn small apply";
    applyRestart.textContent = "Применить";
    applyRestart.addEventListener("click", () => applyPreset(name, true, set));
    const applyOnly = document.createElement("button");
    applyOnly.className = "btn small";
    applyOnly.textContent = "Без перезапуска";
    applyOnly.addEventListener("click", () => applyPreset(name, false, set));
    actions.append(back, applyRestart, applyOnly);

    wrap.append(title, info, names, details, actions);
    body.append(wrap);
  }

  function renderPresetEdit() {
    const body = $("preset-body");
    body.innerHTML = "";
    if (!presetEditName) {
      presetView = "list";
      renderPresetModal();
      return;
    }

    const wrap = document.createElement("div");
    wrap.className = "strategy-edit";

    const back = document.createElement("button");
    back.className = "btn small";
    back.textContent = "← К списку";
    back.addEventListener("click", async () => {
      if (
        presetEditDirty() &&
        !(await confirmDialog("Отменить несохранённые изменения?", {
          title: "Несохранённые изменения",
          danger: true,
        }))
      ) {
        return;
      }
      presetView = "list";
      renderPresetModal();
    });

    const label = document.createElement("label");
    label.textContent =
      "Файл пресета " + presetEditSet + "/" + presetEditName + ".txt";
    label.htmlFor = "preset-content";

    const textarea = document.createElement("textarea");
    textarea.id = "preset-content";
    textarea.spellcheck = false;
    textarea.value = presetEditOriginal;

    const hint = document.createElement("div");
    hint.className = "param-hint";
    hint.textContent =
      "Пути к lua/bin/lists уже нормализованы под /var/lib/zapret2. " +
      "После сохранения пресет можно проверить и применить.";

    const actions = document.createElement("div");
    actions.className = "row";
    const save = document.createElement("button");
    save.className = "btn small apply";
    save.textContent = "Сохранить";
    save.addEventListener("click", savePresetEdit);
    actions.append(save);

    wrap.append(back, label, textarea, hint, actions);
    body.append(wrap);
  }

  function renderPresetModal() {
    $("preset-toolbar").style.display =
      presetView === "edit" ? "none" : "";
    const tabs = $("preset-tabs");
    if (tabs) {
      tabs.style.display = presetView === "edit" ? "none" : "";
    }
    if (presetView !== "edit") renderPresetTabs();
    const updateButton = $("btn-net-update");
    if (updateButton) {
      const setTitle =
        presetSetFilter && presetSetFilter !== "local"
          ? setTitleOf(presetSetFilter)
          : "";
      updateButton.textContent = setTitle
        ? "⟳ Обновить «" + setTitle + "»"
        : "⟳ Обновление пресетов";
      updateButton.title = setTitle
        ? "Обновить только набор «" + setTitle + "»"
        : "Импорт пресетов из ZIP или с GitHub";
    }
    if (presetView === "preview") renderPresetPreview();
    else if (presetView === "edit") renderPresetEdit();
    else renderPresetList();
    updatePresetHeader();
  }

  async function loadPresets(nested = false) {
    if (!nested && presetBusy) return;
    if (!nested) presetBusy = true;
    $("preset-body").textContent = "загрузка…";
    setPresetToolbarStatus("");
    try {
      const data = await api("/api/presets");
      presetData = data;
      if (
        presetSetFilter &&
        !(data.sets || []).some((item) => item.id === presetSetFilter)
      ) {
        presetSetFilter = null;
      }
      if (Array.isArray(data.sources) && data.sources.length) {
        renderNetSources();
      }
      presetView = "list";
      presetPreview = null;
      presetEditName = null;
      presetFilter = "";
      $("preset-search").value = "";
      renderPresetModal();
      setPresetStatus("готово");
    } catch (error) {
      $("preset-body").textContent = "ошибка: " + error.message;
      setPresetStatus("ошибка: " + error.message);
    } finally {
      if (!nested) presetBusy = false;
    }
  }

  async function openPresetModal() {
    if (!(await canSwitchInlineView("preset-view"))) return;
    showInlineView("preset-view");
    $("preset-body").textContent = "загрузка…";
    await loadPresets();
  }

  async function closePresetModal() {
    if (
      presetEditDirty() &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    $("preset-view").classList.add("hidden");
  }

  async function previewPreset(name, set = "local") {
    if (presetBusy) return;
    presetBusy = true;
    setPresetStatus("конвертация и проверка…");
    try {
      const data = await api("/api/presets/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, set }),
      });
      presetPreview = { name, set, data };
      presetView = "preview";
      renderPresetModal();
      setPresetStatus("проверено");
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  async function applyPreset(name, restart, set = "local") {
    if (presetBusy || (restart && busy)) return;
    if (
      restart &&
      !(await confirmDialog(
        "Применить пресет «" + name + "» и перезапустить zapret2?",
        { okLabel: "Применить" }
      ))
    ) {
      return;
    }
    if (presetBusy || (restart && busy)) return;
    presetBusy = true;
    if (restart) {
      refreshSeq++;
      busy = true;
      applyButtons(lastState);
    }
    setPresetStatus("применение…");
    try {
      const data = await api("/api/presets/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, set, restart }),
      });
      if (data.status) renderStatus(data.status);
      log(
        "Пресет «" + name + "» " + (restart ? "применён" : "сохранён"),
        "ok"
      );
      await loadPresets(true);
      if (configLoaded) await loadConfig();
      if (schemaData) await loadSchema(true);
      setPresetStatus(
        data.restart_error
          ? "сохранено, но перезапуск: " + data.restart_error
          : data.changed === false
            ? "изменений в конфиге нет (перезапуск не требовался)"
            : restart
              ? "применено"
              : "сохранено без перезапуска"
      );
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
      log("Пресет: " + error.message, "err");
    } finally {
      presetBusy = false;
      if (restart) {
        busy = false;
        applyButtons(lastState);
      }
    }
  }

  async function editPreset(name, set = "local") {
    if (presetBusy) return;
    presetBusy = true;
    setPresetStatus("загрузка…");
    try {
      const data = await api(
        "/api/presets/" + encodeURIComponent(name) + "?set=" + encodeURIComponent(set)
      );
      presetEditName = name;
      presetEditSet = set;
      presetEditOriginal = data.content;
      presetView = "edit";
      renderPresetModal();
      setPresetStatus(
        data.missing.length
          ? "не хватает файлов: " + data.missing.slice(0, 3).join(", ")
          : ""
      );
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  async function savePresetEdit() {
    if (!presetEditName || presetBusy) return;
    const content = $("preset-content").value;
    if (!content.trim()) {
      setPresetStatus("Пресет пуст");
      return;
    }
    presetBusy = true;
    setPresetStatus("сохранение…");
    try {
      const data = await api(
        "/api/presets/" +
          encodeURIComponent(presetEditName) +
          "?set=" +
          encodeURIComponent(presetEditSet),
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content }),
        }
      );
      presetEditOriginal = data.content;
      const note = data.missing.length
        ? "сохранено, не хватает: " + data.missing.slice(0, 3).join(", ")
        : "сохранено";
      await loadPresets(true);
      setPresetStatus(note);
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  async function copyPreset(name, set = "local") {
    const newName = await promptDialog("Новое имя пресета", {
      title: "Копия пресета",
      defaultValue: name + " (копия)",
      okLabel: "Копировать",
    });
    if (!newName) return;
    if (presetBusy) return;
    presetBusy = true;
    try {
      await api("/api/presets/copy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, set, new_name: newName }),
      });
      await loadPresets(true);
      setPresetStatus("скопировано: " + newName);
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  async function deletePreset(name, set = "local") {
    if (presetBusy) return;
    if (
      !(await confirmDialog("Удалить пресет «" + name + "»?", { danger: true }))
    ) {
      return;
    }
    if (presetBusy) return;
    presetBusy = true;
    try {
      await api(
        "/api/presets/" + encodeURIComponent(name) + "?set=" + encodeURIComponent(set),
        {
          method: "DELETE",
        }
      );
      await loadPresets(true);
      setPresetStatus("в корзину: " + name);
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  function applyPresetImportResult(data, label) {
    const updatedCount = data.imported.filter((item) => !item.unchanged).length;
    const unchangedCount = data.imported.length - updatedCount;
    const importedLabel = unchangedCount
      ? `${updatedCount} (без изменений: ${unchangedCount})`
      : String(data.imported.length);
    const summary =
      "импортировано " +
      importedLabel +
      ", пропущено " +
      data.skipped.length +
      ", ошибок " +
      data.errors.length +
      ", ассетов: " +
      (data.assets_used ?? data.assets_copied) +
      " (записано " +
      data.assets_copied +
      ")";
    setPresetToolbarStatus(summary);
    showToast(label + ": " + summary, data.errors.length ? "pending" : "ok");
    if (data.errors.length) {
      const first = data.errors
        .slice(0, 3)
        .map((item) => item.preset + ": " + item.error)
        .join(" | ");
      setPresetStatus(
        "ошибок: " + data.errors.length + " — подробности в журнале"
      );
      log(label + ": " + first, "err");
    } else {
      log(label + ": " + summary, "ok");
    }
  }

  // --- обновление пресетов из сети -----------------------------------

  let netRunning = false;
  const netSelected = new Set();

  function resetNetProgress() {
    $("progress-bar").style.width = "0%";
    $("progress-bar").classList.remove("indeterminate");
    $("progress-track").setAttribute("aria-valuenow", "0");
    $("progress-meta").textContent = "готово к работе";
    $("progress-steps").innerHTML = "";
  }

  function setProgress(percent, label) {
    const bar = $("progress-bar");
    const track = $("progress-track");
    if (percent === null || percent === undefined) {
      bar.classList.add("indeterminate");
      bar.style.width = "35%";
      track.removeAttribute("aria-valuenow");
    } else {
      const value = Math.max(0, Math.min(100, Math.round(percent)));
      bar.classList.remove("indeterminate");
      bar.style.width = value + "%";
      track.setAttribute("aria-valuenow", String(value));
    }
    if (label) $("progress-meta").textContent = label;
  }

  function progressLog(message, kind = "info") {
    const box = $("progress-steps");
    const empty = box.querySelector(".empty");
    if (empty) empty.remove();
    const line = document.createElement("div");
    line.className = "step " + kind;
    const time = document.createElement("span");
    time.className = "t";
    time.textContent = new Date().toLocaleTimeString("ru-RU");
    const msg = document.createElement("span");
    msg.className = "m";
    msg.textContent = message;
    line.append(time, msg);
    box.append(line);
    box.scrollTop = box.scrollHeight;
  }

  function setNetRunning(value) {
    netRunning = value;
    $("progress-close").disabled = value;
    $("net-zip-import").disabled = value;
    $("net-github-import").disabled = value;
    $("net-overwrite").disabled = value;
    document
      .querySelectorAll("#net-sources input[type=checkbox]")
      .forEach((box) => {
        box.disabled = value;
      });
  }

  function updateNetOverwriteHint() {
    const box = $("net-overwrite");
    const hint = $("net-overwrite-hint");
    if (!box || !hint) return;
    const enabled = box.checked;
    hint.classList.toggle("on", enabled);
    hint.textContent = enabled
      ? "обновляются только более новые версии внутри каждого набора"
      : "существующие пресеты в наборе пропускаются, добавляются только новые";
  }

  function renderNetSources() {
    const host = $("net-sources");
    if (!host) return;
    const sources = presetData.sources || [];
    host.innerHTML = "";
    if (!sources.length) {
      host.textContent = "источники не загружены";
      return;
    }
    for (const source of sources) {
      const label = document.createElement("label");
      label.className = "check net-source";
      label.title = source.description || source.repo;
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = source.id;
      box.checked = netSelected.has(source.id);
      box.addEventListener("change", () => {
        if (box.checked) netSelected.add(source.id);
        else netSelected.delete(source.id);
      });
      const text = document.createElement("span");
      text.textContent = source.name;
      label.append(box, text);
      host.append(label);
    }
  }

  function openNetDialog() {
    if (presetSetFilter && presetSetFilter !== "local") {
      netSelected.clear();
      netSelected.add(presetSetFilter);
    }
    renderNetSources();
    setNetRunning(false);
    updateNetOverwriteHint();
    $("net-update-overlay").classList.remove("hidden");
    $("net-zip-import").focus();
  }

  function closeNetDialog() {
    if (netRunning) return;
    $("net-update-overlay").classList.add("hidden");
  }

  async function streamPresetTask(path, body, onProgress) {
    const headers = {};
    if (authOverride) headers.Authorization = authOverride;
    const isForm = body instanceof FormData;
    if (!isForm) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
      method: "POST",
      cache: "no-store",
      headers,
      body: isForm ? body : JSON.stringify(body),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || "HTTP " + response.status);
    }
    if (!response.body) throw new Error("Потоковый ответ недоступен");

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let result = null;
    let failure = null;

    const handleLine = (line) => {
      const text = line.trim();
      if (!text) return;
      const event = JSON.parse(text);
      if (event.type === "progress") onProgress(event);
      else if (event.type === "result") result = event.data;
      else if (event.type === "error") failure = event.message;
    };

    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index;
      while ((index = buffer.indexOf("\n")) >= 0) {
        handleLine(buffer.slice(0, index));
        buffer = buffer.slice(index + 1);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) handleLine(buffer);
    if (failure) throw new Error(failure);
    if (!result) throw new Error("Задача завершилась без результата");
    return result;
  }

  async function importNetZip(file) {
    if (netRunning) return;
    const overwrite = $("net-overwrite").checked;
    const modeNote = overwrite
      ? "Изменённые пресеты будут обновлены."
      : "Существующие пресеты будут пропущены.";
    if (
      !(await confirmDialog(
        `Импортировать ZIP «${file.name}»?\n\n` +
          "Нужны папки presets/, lua/, bin/, lists/.\n" +
          modeNote,
        { title: "Импорт ZIP", okLabel: "Импортировать" }
      ))
    ) {
      $("net-zip-file").value = "";
      return;
    }

    resetNetProgress();
    setNetRunning(true);
    setProgress(undefined, `ZIP: ${file.name}`);
    progressLog(`ZIP: импорт ${file.name}…`, "run");
    try {
      const form = new FormData();
      form.append("file", file);
      form.append("overwrite", overwrite ? "true" : "false");
      form.append("set", "local");
      const data = await streamPresetTask(
        "/api/presets/import/stream",
        form,
        (event) => {
          if (event.stage === "import") {
            if (typeof event.fraction === "number") {
              setProgress(
                event.fraction * 100,
                `ZIP: ${event.message || "импорт…"}`
              );
            }
            return;
          }
          if (event.message) {
            progressLog(
              `ZIP: ${event.message}`,
              event.stage === "done"
                ? "ok"
                : event.stage === "error"
                  ? "err"
                  : event.stage === "skipped"
                    ? "pending"
                    : "ok"
            );
          }
          if (typeof event.fraction === "number") {
            setProgress(
              event.fraction * 100,
              `ZIP: ${event.message || "импорт…"}`
            );
          }
        }
      );
      await loadPresets(true);
      presetSetFilter = "local";
      renderPresetModal();
      applyPresetImportResult(data, `Импорт ZIP (${file.name})`);
      setProgress(100, "импорт завершён");
    } catch (error) {
      setPresetToolbarStatus("ошибка: " + error.message);
      progressLog(`ZIP: ошибка — ${error.message}`, "err");
      showToast("Ошибка импорта ZIP: " + error.message, "err");
    } finally {
      setNetRunning(false);
      $("net-zip-file").value = "";
    }
  }

  async function importNetGithub() {
    if (netRunning) return;
    const sources = (presetData.sources || []).filter((source) =>
      netSelected.has(source.id)
    );
    if (!sources.length) {
      showToast("Выберите хотя бы один источник", "err");
      return;
    }
    const overwrite = $("net-overwrite").checked;
    const modeNote = overwrite
      ? "Изменённые пресеты будут обновлены, неизменённые пропущены."
      : "Существующие пресеты будут пропущены, добавятся только новые.";
    if (
      !(await confirmDialog(
        `Импортировать пресеты из выбранных источников (${sources.length})?\n\n` +
          sources.map((source) => "• " + source.repo).join("\n") +
          "\n\n" +
          modeNote,
        { title: "Импорт с GitHub", okLabel: "Импортировать" }
      ))
    ) {
      return;
    }

    resetNetProgress();
    setNetRunning(true);
    progressLog(`Источников выбрано: ${sources.length}`);
    let updated = 0;
    let unchanged = 0;
    let skipped = 0;
    let errors = 0;
    try {
      for (let index = 0; index < sources.length; index += 1) {
        const source = sources[index];
        const prefix = `${index + 1}/${sources.length}`;
        progressLog(`${prefix} ${source.repo}`, "run");
        setProgress(
          (index / sources.length) * 100,
          `импорт ${prefix}: ${source.repo}`
        );
        try {
          const data = await streamPresetTask(
            "/api/presets/sync/stream",
            {
              source: source.id,
              overwrite,
            },
            (event) => {
              if (event.stage === "import") {
                if (typeof event.fraction === "number") {
                  setProgress(
                    ((index + event.fraction) / sources.length) * 100,
                    `${source.repo}: ${event.message || "импорт…"}`
                  );
                }
                return;
              }
              if (event.message) {
                progressLog(
                  `${prefix} ${event.message}`,
                  event.stage === "done"
                    ? "ok"
                    : event.stage === "error"
                      ? "err"
                      : event.stage === "skipped"
                        ? "pending"
                        : "ok"
                );
              }
              if (typeof event.fraction === "number") {
                setProgress(
                  ((index + event.fraction) / sources.length) * 100,
                  `${source.repo}: ${event.message || "импорт…"}`
                );
              }
            }
          );
          updated += data.updated;
          unchanged += data.unchanged;
          skipped += data.skipped.length;
          errors += data.errors.length;
        } catch (error) {
          errors += 1;
          progressLog(
            `${prefix} ${source.repo}: ошибка — ${error.message}`,
            "err"
          );
        }
      }
      await loadPresets(true);
      if (sources.length === 1) {
        presetSetFilter = sources[0].id;
        renderPresetModal();
      }
      setProgress(100, "импорт завершён");
      progressLog(
        `Итог: обновлено ${updated}, без изменений ${unchanged}, пропущено ${skipped}, ошибок ${errors}`,
        errors ? "pending" : "ok"
      );
      showToast(
        `Обновление: обновлено ${updated}, без изменений ${unchanged}, ошибок ${errors}`,
        errors ? "pending" : "ok"
      );
      setPresetToolbarStatus(
        `обновление: обновлено ${updated}, без изменений ${unchanged}, ` +
          `пропущено ${skipped}, ошибок ${errors}`
      );
    } finally {
      setNetRunning(false);
    }
  }

  $("btn-open-presets").addEventListener("click", openPresetModal);
  $("btn-preset-close").addEventListener("click", closePresetModal);
  $("btn-preset-close-foot").addEventListener("click", closePresetModal);
  $("btn-preset-reload").addEventListener("click", async () => {
    if (presetBusy) return;
    if (
      presetEditDirty() &&
      !(await confirmDialog("Обновить список без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    await loadPresets();
  });
  $("btn-net-update").addEventListener("click", openNetDialog);
  $("progress-close").addEventListener("click", closeNetDialog);
  $("net-update-overlay").addEventListener("click", (event) => {
    if (event.target === $("net-update-overlay")) closeNetDialog();
  });
  document.addEventListener("keydown", (event) => {
    if (
      event.key === "Escape" &&
      !$("net-update-overlay").classList.contains("hidden")
    ) {
      event.stopImmediatePropagation();
      closeNetDialog();
    }
  });
  $("net-overwrite").addEventListener("change", updateNetOverwriteHint);
  $("net-zip-import").addEventListener("click", () => {
    $("net-zip-file").click();
  });
  $("net-zip-file").addEventListener("change", (event) => {
    const file = event.target.files && event.target.files[0];
    if (file) importNetZip(file);
  });
  $("net-github-import").addEventListener("click", importNetGithub);
  updateNetOverwriteHint();

  $("preset-search").addEventListener("input", (event) => {
    presetFilter = event.target.value;
    if (presetView === "list") renderPresetList();
  });
  $("preset-view").addEventListener("click", (event) => {
    if (event.target === $("preset-view")) closePresetModal();
  });

  // --- списки ----------------------------------------------------------

  let listData = { lists: [], data_root: "" };
  let listView = "list";
  let listFilter = "";
  let listBusy = false;
  let listEditName = null;
  let listEditOriginal = "";
  let listEditMeta = null;
  let listValidation = null;

  function setListStatus(text) {
    $("list-status").textContent = text;
  }

  function setListToolbarStatus(text) {
    $("list-toolbar-status").textContent = text;
  }

  function formatListSize(bytes) {
    if (bytes < 1024) return bytes + " Б";
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + " КБ";
    return (bytes / 1048576).toFixed(1) + " МБ";
  }

  function listTypeLabel(type) {
    return (
      {
        hostlist: "домены",
        ipset: "IP/CIDR",
        mixed: "смешанный",
        empty: "пустой",
      }[type] || type || "—"
    );
  }

  function updateListHeader() {
    const count = listData.lists.length;
    $("list-subtitle").textContent =
      (listData.data_root || "") + " · " + count + " списков";
    $("list-count-badge").textContent = count ? "(" + count + ")" : "";
  }

  function listEditDirty() {
    if (listView !== "edit") return false;
    const textarea = $("list-content");
    return Boolean(textarea && textarea.value !== listEditOriginal);
  }

  function renderListValidation(validation) {
    const box = $("list-validation");
    if (!box || !validation) return;
    const counts = validation.counts || {};
    const summary =
      "строк " +
      (counts.lines || 0) +
      ", доменов " +
      (counts.domains || 0) +
      ", IP/CIDR " +
      (counts.ips || 0) +
      ", комментариев " +
      (counts.comments || 0);
    if (validation.ok) {
      box.className = "param-hint";
      box.textContent = "проверено: " + summary;
    } else {
      box.className = "param-hint strategy-check";
      const errors = validation.errors
        .slice(0, 20)
        .map(
          (item) =>
            "строка " + item.line + ": " + item.reason + " — " + item.text
        )
        .join("\n");
      box.textContent =
        "ошибки: " + validation.error_count + "\n" + errors;
    }
    const forceLabel = $("list-force-label");
    if (forceLabel) {
      forceLabel.style.display =
        validation.ok ? "none" : "inline-flex";
    }
  }

  function renderListList() {
    const body = $("list-body");
    body.innerHTML = "";
    const query = listFilter.trim().toLowerCase();
    const visible = listData.lists.filter(
      (item) => !query || item.name.toLowerCase().includes(query)
    );
    if (!visible.length) {
      const empty = document.createElement("div");
      empty.className = "strategy-empty";
      empty.textContent = "Ничего не найдено";
      body.append(empty);
      return;
    }

    const list = document.createElement("div");
    list.className = "strategy-list";
    for (const item of visible) {
      const row = document.createElement("div");
      row.className = "strategy-row";

      const main = document.createElement("div");
      main.className = "strategy-main";
      main.title = "Редактировать список";
      const name = document.createElement("div");
      name.className = "strategy-name";
      name.textContent = item.name;
      const badges = document.createElement("div");
      badges.className = "strategy-badges";
      const add = (text, cls) => {
        const span = document.createElement("span");
        span.className = "pill" + (cls ? " " + cls : "");
        span.textContent = text;
        badges.append(span);
      };
      add(listTypeLabel(item.type), "green");
      add(item.lines + " строк");
      add(formatListSize(item.size));
      if (item.mtime) add(item.mtime.replace("T", " "));
      main.append(name, badges);
      main.addEventListener("click", () => openListEdit(item.name));

      const actions = document.createElement("div");
      actions.className = "strategy-actions";
      actions.append(
        iconButton("✎", "Редактировать", () => openListEdit(item.name)),
        iconButton("⧉", "Копировать", () => copyList(item.name)),
        iconButton("✕", "Удалить", () => deleteList(item.name))
      );

      row.append(main, actions);
      list.append(row);
    }
    body.append(list);
  }

  function renderListEdit() {
    const body = $("list-body");
    body.innerHTML = "";
    if (!listEditName) {
      listView = "list";
      renderListModal();
      return;
    }

    const wrap = document.createElement("div");
    wrap.className = "strategy-edit";

    const back = document.createElement("button");
    back.className = "btn small";
    back.textContent = "← К списку";
    back.addEventListener("click", async () => {
      if (
        listEditDirty() &&
        !(await confirmDialog("Отменить несохранённые изменения?", {
          title: "Несохранённые изменения",
          danger: true,
        }))
      ) {
        return;
      }
      listView = "list";
      renderListModal();
    });

    const title = document.createElement("div");
    title.className = "strategy-name";
    title.textContent = listEditName;

    const meta = document.createElement("div");
    meta.className = "param-hint";
    meta.id = "list-edit-meta";
    if (listEditMeta) {
      meta.textContent =
        "тип: " +
        listTypeLabel(listEditMeta.type) +
        " · " +
        listEditMeta.lines +
        " строк · " +
        formatListSize(listEditMeta.size) +
        " · изменён " +
        String(listEditMeta.mtime || "").replace("T", " ");
    }

    const textarea = document.createElement("textarea");
    textarea.id = "list-content";
    textarea.className = "param-textarea";
    textarea.spellcheck = false;
    textarea.style.height = "420px";
    textarea.value = listEditOriginal;

    const hint = document.createElement("div");
    hint.className = "param-hint";
    hint.textContent =
      "Одна запись на строку: домен, IP или CIDR. Строки, начинающиеся с # или ;, — комментарии.";

    const validation = document.createElement("div");
    validation.className = "param-hint strategy-check";
    validation.id = "list-validation";

    const forceLabel = document.createElement("label");
    forceLabel.className = "check";
    forceLabel.id = "list-force-label";
    forceLabel.style.display = "none";
    const force = document.createElement("input");
    force.type = "checkbox";
    force.id = "list-force";
    forceLabel.append(force, document.createTextNode(" сохранить несмотря на ошибки"));

    const actions = document.createElement("div");
    actions.className = "row";
    const check = document.createElement("button");
    check.className = "btn small";
    check.textContent = "Проверить";
    check.addEventListener("click", validateListEdit);
    const save = document.createElement("button");
    save.className = "btn small";
    save.textContent = "Сохранить";
    save.addEventListener("click", () => saveListEdit(false));
    const apply = document.createElement("button");
    apply.className = "btn small apply";
    apply.textContent = "Применить";
    apply.title = "Сохранить список и перезапустить zapret2";
    apply.addEventListener("click", () => saveListEdit(true));
    actions.append(check, save, apply);

    wrap.append(
      back,
      title,
      meta,
      textarea,
      hint,
      validation,
      forceLabel,
      actions
    );
    body.append(wrap);
    renderListValidation(listValidation);
  }

  function renderListModal() {
    $("list-toolbar").style.display = listView === "edit" ? "none" : "";
    if (listView === "edit") renderListEdit();
    else renderListList();
    updateListHeader();
  }

  async function loadLists(nested = false) {
    if (!nested && listBusy) return;
    if (!nested) listBusy = true;
    $("list-body").textContent = "загрузка…";
    setListToolbarStatus("");
    try {
      const data = await api("/api/lists");
      listData = data;
      listView = "list";
      listEditName = null;
      listFilter = "";
      $("list-search").value = "";
      renderListModal();
      setListStatus("готово");
    } catch (error) {
      $("list-body").textContent = "ошибка: " + error.message;
      setListStatus("ошибка: " + error.message);
    } finally {
      if (!nested) listBusy = false;
    }
  }

  async function openListModal() {
    if (!(await canSwitchInlineView("list-view"))) return;
    showInlineView("list-view");
    $("list-body").textContent = "загрузка…";
    await loadLists();
  }

  async function closeListModal() {
    if (
      listEditDirty() &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    $("list-view").classList.add("hidden");
  }

  async function openListEdit(name, nested = false) {
    if (!nested && listBusy) return;
    if (!nested) listBusy = true;
    setListStatus("загрузка…");
    try {
      const data = await api("/api/lists/" + encodeURIComponent(name));
      listEditName = data.name;
      listEditOriginal = data.content;
      listEditMeta = data;
      listValidation = data.validation;
      listView = "edit";
      renderListModal();
      setListStatus("готово");
    } catch (error) {
      setListStatus("ошибка: " + error.message);
    } finally {
      if (!nested) listBusy = false;
    }
  }

  async function validateListEdit(preserveStatus = false) {
    const textarea = $("list-content");
    if (!textarea) return;
    if (!preserveStatus) setListStatus("проверка…");
    try {
      const validation = await api("/api/lists/validate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: textarea.value }),
      });
      listValidation = validation;
      renderListValidation(validation);
      if (!preserveStatus) {
        setListStatus(
          validation.ok
            ? "проверено"
            : "ошибки: " + validation.error_count
        );
      }
    } catch (error) {
      if (!preserveStatus) setListStatus("ошибка: " + error.message);
    }
  }

  async function saveListEdit(restart) {
    if (listBusy || !listEditName || (restart && busy)) return;
    if (
      restart &&
      !(await confirmDialog("Сохранить список и перезапустить zapret2?", {
        okLabel: "Применить",
      }))
    ) {
      return;
    }
    if (listBusy || !listEditName || (restart && busy)) return;
    const textarea = $("list-content");
    if (!textarea) return;
    const savedName = listEditName;
    listBusy = true;
    if (restart) {
      refreshSeq++;
      busy = true;
      applyButtons(lastState);
    }
    setListStatus(restart ? "применение…" : "сохранение…");
    try {
      const data = await api(
        "/api/lists/" + encodeURIComponent(savedName),
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            content: textarea.value,
            force: $("list-force").checked,
          }),
        }
      );
      listEditOriginal = data.content;
      listEditMeta = data;
      listValidation = data.validation;
      let note = data.changed
        ? "сохранено" + (data.backup ? " (бэкап " + data.backup + ")" : "")
        : "без изменений";
      if (restart) {
        const status = await api("/api/service/restart", {
          method: "POST",
        });
        renderStatus(status);
        note += ", zapret2 перезапущен";
      }
      await loadLists(true);
      setListStatus(note);
      log("Список " + savedName + ": " + note, "ok");
    } catch (error) {
      const errMsg = "ошибка: " + error.message;
      setListStatus(errMsg);
      log("Список " + savedName + ": " + error.message, "err");
      await validateListEdit(true);
    } finally {
      listBusy = false;
      if (restart) {
        busy = false;
        applyButtons(lastState);
      }
    }
  }

  async function createList() {
    const raw = await promptDialog("Имя нового списка", {
      title: "Новый список",
      defaultValue: "new-list.txt",
      okLabel: "Создать",
    });
    if (!raw) return;
    if (listBusy) return;
    listBusy = true;
    try {
      const data = await api("/api/lists", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: raw, content: "" }),
      });
      await loadLists(true);
      await openListEdit(data.name, true);
    } catch (error) {
      setListStatus("ошибка: " + error.message);
    } finally {
      listBusy = false;
    }
  }

  async function copyList(name) {
    const raw = await promptDialog("Новое имя списка", {
      title: "Копия списка",
      defaultValue: name,
      okLabel: "Копировать",
    });
    if (!raw) return;
    if (listBusy) return;
    listBusy = true;
    try {
      const data = await api("/api/lists/copy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, new_name: raw }),
      });
      await loadLists(true);
      setListToolbarStatus("скопировано: " + data.name);
    } catch (error) {
      setListStatus("ошибка: " + error.message);
    } finally {
      listBusy = false;
    }
  }

  async function deleteList(name) {
    if (listBusy) return;
    if (
      !(await confirmDialog(
        "Удалить список «" +
          name +
          "»? Он может использоваться пресетами или стратегиями. Файл уйдёт в .trash.",
        { danger: true }
      ))
    ) {
      return;
    }
    if (listBusy) return;
    listBusy = true;
    try {
      await api("/api/lists/" + encodeURIComponent(name), {
        method: "DELETE",
      });
      await loadLists(true);
      setListToolbarStatus("в корзину: " + name);
    } catch (error) {
      setListStatus("ошибка: " + error.message);
    } finally {
      listBusy = false;
    }
  }

  $("btn-open-lists").addEventListener("click", openListModal);
  $("btn-list-close").addEventListener("click", closeListModal);
  $("btn-list-close-foot").addEventListener("click", closeListModal);
  $("btn-list-reload").addEventListener("click", async () => {
    if (listBusy) return;
    if (
      listEditDirty() &&
      !(await confirmDialog("Обновить список без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    await loadLists();
  });
  $("btn-list-create").addEventListener("click", createList);
  $("list-search").addEventListener("input", (event) => {
    listFilter = event.target.value;
    if (listView === "list") renderListList();
  });
  $("list-view").addEventListener("click", (event) => {
    if (event.target === $("list-view")) closeListModal();
  });

  // --- бэкапы ----------------------------------------------------------

  const BACKUP_TABS = [
    { id: "config", title: "Конфиг" },
    { id: "presets", title: "Пресеты" },
    { id: "lists", title: "Списки" },
    { id: "archives", title: "Архивы" },
  ];

  let backupData = null;
  let backupTab = "config";
  let backupBusy = false;

  function setBackupStatus(text) {
    $("backup-status").textContent = text;
  }

  function backupCount(id, data) {
    if (!data) return 0;
    if (id === "config") return (data.config || []).length;
    if (id === "presets") return (data.preset_trash || []).length;
    if (id === "lists")
      return (data.list_backups || []).length + (data.list_trash || []).length;
    return (data.data || []).length + (data.config_archives || []).length;
  }

  function updateBackupHeader() {
    const total = BACKUP_TABS.reduce(
      (sum, tab) => sum + backupCount(tab.id, backupData || {}),
      0
    );
    $("backup-count-badge").textContent = total ? "(" + total + ")" : "";
    $("backup-subtitle").textContent = backupData
      ? (backupData.backup_root || "") + " · " + total + " бэкапов"
      : "—";
  }

  function emptyBlock(text) {
    const div = document.createElement("div");
    div.className = "strategy-empty";
    div.textContent = text;
    return div;
  }

  function backupSection(title) {
    const heading = document.createElement("div");
    heading.className = "hint backup-section-title";
    heading.textContent = title;
    return heading;
  }

  function backupRow(title, badges, actionTitle, action) {
    const row = document.createElement("div");
    row.className = "strategy-row";
    const main = document.createElement("div");
    main.className = "strategy-main";
    const name = document.createElement("div");
    name.className = "strategy-name";
    name.textContent = title;
    const badgeRow = document.createElement("div");
    badgeRow.className = "strategy-badges";
    for (const text of badges) {
      const span = document.createElement("span");
      span.className = "pill";
      span.textContent = text;
      badgeRow.append(span);
    }
    main.append(name, badgeRow);
    const actions = document.createElement("div");
    actions.className = "strategy-actions";
    actions.append(iconButton("↺", actionTitle, action));
    row.append(main, actions);
    return row;
  }

  function backupActionButton(label, handler) {
    const button = document.createElement("button");
    button.className = "btn small";
    button.textContent = label;
    button.addEventListener("click", handler);
    return button;
  }

  function renderBackupTabs() {
    const tabs = $("backup-tabs");
    tabs.innerHTML = "";
    for (const tab of BACKUP_TABS) {
      const button = document.createElement("button");
      button.className = "view-tab" + (tab.id === backupTab ? " active" : "");
      const count = backupCount(tab.id, backupData || {});
      button.textContent = tab.title + (count ? " (" + count + ")" : "");
      button.addEventListener("click", () => {
        backupTab = tab.id;
        renderBackupTabs();
        renderBackupBody();
      });
      tabs.append(button);
    }
  }

  function renderBackupBody() {
    const body = $("backup-body");
    body.innerHTML = "";
    if (!backupData) {
      body.textContent = "загрузка…";
      return;
    }

    if (backupTab === "config") {
      body.append(
        backupActionButton("＋ Создать бэкап", createConfigBackup)
      );
      if (!backupData.config.length) {
        body.append(emptyBlock("Нет бэкапов конфига"));
        return;
      }
      for (const item of backupData.config) {
        body.append(
          backupRow(
            item.name,
            [formatListSize(item.size), item.mtime.replace("T", " ")],
            "Восстановить конфиг",
            () => restoreConfig(item.name, false)
          )
        );
      }
    } else if (backupTab === "presets") {
      if (!backupData.preset_trash.length) {
        body.append(emptyBlock("Корзина пресетов пуста"));
        return;
      }
      for (const item of backupData.preset_trash) {
        body.append(
          backupRow(
            item.target || item.name,
            [
              "корзина",
              formatListSize(item.size),
              item.mtime.replace("T", " "),
            ],
            "Восстановить пресет",
            () => restorePresetFromTrash(item.name)
          )
        );
      }
    } else if (backupTab === "lists") {
      body.append(backupSection("Бэкапы списков"));
      if (!backupData.list_backups.length) {
        body.append(emptyBlock("Нет бэкапов списков"));
      }
      for (const item of backupData.list_backups) {
        body.append(
          backupRow(
            item.target || item.name,
            [
              "бэкап",
              formatListSize(item.size),
              item.mtime.replace("T", " "),
            ],
            "Восстановить список",
            () => restoreListFromBackup("backup", item.name)
          )
        );
      }
      body.append(backupSection("Корзина списков"));
      if (!backupData.list_trash.length) {
        body.append(emptyBlock("Корзина списков пуста"));
      }
      for (const item of backupData.list_trash) {
        body.append(
          backupRow(
            item.target || item.name,
            [
              "корзина",
              formatListSize(item.size),
              item.mtime.replace("T", " "),
            ],
            "Восстановить список",
            () => restoreListFromBackup("trash", item.name)
          )
        );
      }
    } else {
      body.append(
        backupActionButton("＋ Создать архив данных", createDataArchive)
      );
      body.append(backupSection("Архивы данных"));
      if (!backupData.data.length) {
        body.append(emptyBlock("Нет архивов данных"));
      }
      for (const item of backupData.data) {
        body.append(
          backupRow(
            item.name,
            [formatListSize(item.size), item.mtime.replace("T", " ")],
            "Восстановить данные",
            () => restoreDataArchive(item.name)
          )
        );
      }
      body.append(backupSection("Копии конфига в архивах"));
      if (!backupData.config_archives.length) {
        body.append(emptyBlock("Нет копий конфига"));
      }
      for (const item of backupData.config_archives) {
        body.append(
          backupRow(
            item.name,
            [formatListSize(item.size), item.mtime.replace("T", " ")],
            "Восстановить конфиг",
            () => restoreConfig(item.name, true)
          )
        );
      }
    }
  }

  async function loadBackups(nested = false) {
    if (!nested && backupBusy) return;
    if (!nested) backupBusy = true;
    try {
      backupData = await api("/api/backups");
      updateBackupHeader();
      renderBackupTabs();
      renderBackupBody();
      setBackupStatus("готово");
    } catch (error) {
      $("backup-body").textContent = "ошибка: " + error.message;
      setBackupStatus("ошибка: " + error.message);
    } finally {
      if (!nested) backupBusy = false;
    }
  }

  async function openBackupModal() {
    if (!(await canSwitchInlineView("backup-view"))) return;
    showInlineView("backup-view");
    $("backup-body").textContent = "загрузка…";
    await loadBackups();
  }

  function closeBackupModal() {
    $("backup-view").classList.add("hidden");
  }

  async function createConfigBackup() {
    if (backupBusy) return;
    backupBusy = true;
    setBackupStatus("создание бэкапа…");
    try {
      const data = await api("/api/backups/config", { method: "POST" });
      await loadBackups(true);
      setBackupStatus("создан бэкап: " + data.name);
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
    } finally {
      backupBusy = false;
    }
  }

  async function restoreConfig(name, archive) {
    if (backupBusy || busy) return;
    if (
      !(await confirmDialog(
        "Восстановить " +
          (archive ? "архив конфига" : "бэкап конфига") +
          " «" +
          name +
          "» и перезапустить zapret2?",
        { okLabel: "Восстановить" }
      ))
    ) {
      return;
    }
    if (backupBusy || busy) return;
    backupBusy = true;
    refreshSeq++;
    busy = true;
    applyButtons(lastState);
    setBackupStatus("восстановление конфига…");
    try {
      const url = archive
        ? "/api/backups/config-archive/restore"
        : "/api/backups/config/restore";
      const data = await api(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, restart: true }),
      });
      if (data.status) renderStatus(data.status);
      await loadBackups(true);
      if (configLoaded) await loadConfig();
      if (schemaData) await loadSchema(true);
      setBackupStatus(
        data.restart_error
          ? "восстановлено, но перезапуск: " + data.restart_error
          : "конфиг восстановлен"
      );
      log("Конфиг восстановлен: " + name, "ok");
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
      log("Восстановление конфига: " + error.message, "err");
    } finally {
      backupBusy = false;
      busy = false;
      applyButtons(lastState);
    }
  }

  async function restorePresetFromTrash(filename) {
    if (backupBusy) return;
    if (
      !(await confirmDialog("Восстановить пресет из корзины: " + filename + "?", {
        okLabel: "Восстановить",
      }))
    ) {
      return;
    }
    if (backupBusy) return;
    backupBusy = true;
    try {
      const data = await api("/api/backups/preset/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename }),
      });
      await loadBackups(true);
      setBackupStatus("пресет восстановлен: " + data.restored);
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
    } finally {
      backupBusy = false;
    }
  }

  async function restoreListFromBackup(kind, filename) {
    if (backupBusy) return;
    if (
      !(await confirmDialog("Восстановить список: " + filename + "?", {
        okLabel: "Восстановить",
      }))
    ) {
      return;
    }
    if (backupBusy) return;
    backupBusy = true;
    try {
      const data = await api("/api/backups/list/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind, filename }),
      });
      await loadBackups(true);
      setBackupStatus("список восстановлен: " + data.restored);
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
    } finally {
      backupBusy = false;
    }
  }

  async function createDataArchive() {
    if (backupBusy) return;
    backupBusy = true;
    setBackupStatus("создание архива…");
    try {
      const data = await api("/api/backups/data", { method: "POST" });
      await loadBackups(true);
      setBackupStatus("создан архив: " + data.data);
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
    } finally {
      backupBusy = false;
    }
  }

  async function restoreDataArchive(filename) {
    if (backupBusy || busy) return;
    if (
      !(await confirmDialog(
        "Восстановить данные из " +
          filename +
          "? Будут заменены пресеты, ассеты и списки. Конфиг не меняется. " +
          "Перед восстановлением создаётся страховочный архив.",
        { okLabel: "Далее", danger: true }
      ))
    ) {
      return;
    }
    const answer = await promptDialog(
      "Введите RESTORE для подтверждения восстановления данных",
      { title: "Подтверждение", expected: "RESTORE", placeholder: "RESTORE" }
    );
    if (answer !== "RESTORE") {
      setBackupStatus("восстановление отменено");
      return;
    }
    if (backupBusy || busy) return;
    backupBusy = true;
    refreshSeq++;
    busy = true;
    applyButtons(lastState);
    setBackupStatus("восстановление данных…");
    try {
      const data = await api("/api/backups/data/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename, confirm: "RESTORE" }),
      });
      if (data.status) renderStatus(data.status);
      await loadBackups(true);
      setBackupStatus(
        "данные восстановлены; safety: " +
          ((data.safety && data.safety.data) || "—")
      );
      log("Данные восстановлены: " + filename, "ok");
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
      log("Восстановление данных: " + error.message, "err");
    } finally {
      backupBusy = false;
      busy = false;
      applyButtons(lastState);
    }
  }

  $("btn-open-backups").addEventListener("click", openBackupModal);
  $("btn-backup-close").addEventListener("click", closeBackupModal);
  $("btn-backup-close-foot").addEventListener("click", closeBackupModal);
  $("btn-backup-reload").addEventListener("click", () => loadBackups());
  $("backup-view").addEventListener("click", (event) => {
    if (event.target === $("backup-view")) closeBackupModal();
  });

  // --- версия и обновление ---------------------------------------------

  let updateCheck = null;

  function setUpdateBusy(busy) {
    for (const id of ["btn-update-check", "btn-update", "btn-reinstall"]) {
      const button = $(id);
      if (button) button.disabled = busy;
    }
  }

  function showUpdateInfo(text) {
    $("update-info").textContent = text || "";
  }

  async function loadVersion() {
    try {
      const data = await api("/api/version");
      versionData = data;
      const zapretVersion = data.version || "недоступно";
      $("zapret-version").textContent = zapretVersion;
      $("web-version").textContent = data.web_version
        ? "zapret2-web v" + data.web_version
        : "zapret2-web —";
      $("footer-version").textContent = data.web_version
        ? "v" + data.web_version
        : "";
      if (data.user && $("password-user")) {
        $("password-user").textContent = data.user;
      }
      const canChangePassword = data.auth_enabled !== false;
      for (const id of ["btn-header-password", "btn-open-password"]) {
        const button = $(id);
        if (button) button.hidden = !canChangePassword;
      }
    } catch (error) {
      $("zapret-version").textContent = "недоступно";
      $("web-version").textContent = "zapret2-web —";
    }
  }

  $("btn-update-check").addEventListener("click", async () => {
    setUpdateBusy(true);
    $("btn-update").hidden = true;
    $("btn-reinstall").hidden = true;
    showUpdateInfo("проверка GitHub…");
    try {
      const data = await api("/api/update/check");
      updateCheck = data;
      $("update-info").title = data.url || "";
      if (data.update_available) {
        const parts = [
          "Доступно обновление: " + data.latest +
            " (сейчас " + data.current + ")",
        ];
        if (data.published_at) {
          parts.push("опубликовано " + data.published_at.slice(0, 10));
        }
        if (data.asset_size) parts.push(formatListSize(data.asset_size));
        if (data.sha256) parts.push("sha256 " + data.sha256.slice(0, 12) + "…");
        showUpdateInfo(parts.join(" · "));
        $("btn-update").hidden = false;
        $("btn-update").textContent = "Обновить до " + data.latest;
      } else {
        showUpdateInfo(
          "Установлена последняя версия: " +
            (data.current || data.latest) +
            ". Обновление не требуется."
        );
        $("btn-reinstall").hidden = false;
        $("btn-reinstall").textContent = "Переустановить " + data.latest;
      }
    } catch (error) {
      showUpdateInfo("ошибка: " + error.message);
      log("Проверка обновлений: " + error.message, "err");
    } finally {
      setUpdateBusy(false);
    }
  });

  async function runUpdate(force) {
    if (!updateCheck) return;
    const target = updateCheck.latest;
    const action = force ? "переустановить" : "обновить";
    const answer = await promptDialog(
      "Введите UPDATE, чтобы " +
        action +
        " zapret2 до " +
        target +
        ".\n\n" +
        "Будет создан бэкап /opt/zapret2, сервис остановится на несколько секунд. " +
        "Конфиг, списки и custom-скрипты сохранятся.",
      {
        title: force ? "Переустановка zapret2" : "Обновление zapret2",
        expected: "UPDATE",
        placeholder: "UPDATE",
        okLabel: "Запустить",
      }
    );
    if (answer !== "UPDATE") {
      showUpdateInfo("обновление отменено");
      return;
    }

    setUpdateBusy(true);
    $("btn-update").hidden = true;
    $("btn-reinstall").hidden = true;
    showUpdateInfo(
      (force ? "Переустановка " : "Обновление до ") +
        target +
        "… это может занять до минуты"
    );
    log(
      (force ? "Переустановка " : "Обновление ") + target + "…",
      "info"
    );
    try {
      await api("/api/update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tag: target, force, confirm: "UPDATE" }),
      });
      const data = await waitForUpdate();
      const bits = [
        "Готово: " + (data.from || "?") + " → " + data.to,
        "бэкап: " + (data.backup || "—"),
      ];
      if (data.duration != null) bits.push(data.duration + " с");
      if (data.validation && data.validation.dry_run) {
        const dry = data.validation.dry_run.ok ? "ok" : "—";
        const lua =
          data.validation.lua && data.validation.lua.ok ? "ok" : "—";
        bits.push("dry-run: " + dry + ", lua: " + lua);
      }
      if (data.units_updated && data.units_updated.length) {
        bits.push("units: " + data.units_updated.join(", "));
      }
      showUpdateInfo(bits.join(" · "));
      log(
        "Обновление: " + (data.from || "?") + " → " + data.to,
        "ok"
      );
      if (data.backup) log("Бэкап: " + data.backup, "info");
      if (data.log && data.log.length) {
        log(data.log.slice(-3).join(" | "), "info");
      }
      updateCheck = null;
      await loadVersion();
      await refresh();
    } catch (error) {
      showUpdateInfo("ошибка: " + error.message);
      log("Обновление: " + error.message, "err");
    } finally {
      setUpdateBusy(false);
    }
  }

  $("btn-update").addEventListener("click", () => runUpdate(false));
  $("btn-reinstall").addEventListener("click", () => runUpdate(true));

  // --- смена пароля ----------------------------------------------------

  let passwordPrevFocus = null;

  function setPasswordError(message) {
    const box = $("pw-error");
    if (!box) return;
    box.textContent = message || "";
    box.classList.toggle("hidden", !message);
  }

  function setPasswordVisibility(visible) {
    const type = visible ? "text" : "password";
    for (const id of ["pw-current", "pw-new", "pw-confirm"]) {
      const input = $(id);
      if (input) input.type = type;
    }
  }

  function openPasswordModal() {
    passwordPrevFocus = document.activeElement;
    $("pw-current").value = "";
    $("pw-new").value = "";
    $("pw-confirm").value = "";
    $("pw-show").checked = false;
    setPasswordVisibility(false);
    setPasswordError("");
    $("password-overlay").classList.remove("hidden");
    $("pw-current").focus();
  }

  function closePasswordModal() {
    $("password-overlay").classList.add("hidden");
    setPasswordVisibility(false);
    if (passwordPrevFocus && document.contains(passwordPrevFocus)) {
      passwordPrevFocus.focus();
    }
    passwordPrevFocus = null;
  }

  async function submitPasswordChange(event) {
    event.preventDefault();
    const currentPassword = $("pw-current").value;
    const newPassword = $("pw-new").value;
    const confirmPassword = $("pw-confirm").value;

    if (!currentPassword) {
      setPasswordError("Введите текущий пароль");
      $("pw-current").focus();
      return;
    }
    if (newPassword.length < 5 || newPassword.length > 12) {
      setPasswordError("Новый пароль должен быть от 5 до 12 символов");
      $("pw-new").focus();
      return;
    }
    if (newPassword !== confirmPassword) {
      setPasswordError("Новый пароль и повтор не совпадают");
      $("pw-confirm").focus();
      return;
    }

    $("pw-submit").disabled = true;
    setPasswordError("");
    try {
      const data = await api("/api/auth/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });
      const user = data.user || versionData.user || "admin";
      authOverride = encodeBasicAuth(user, newPassword);
      try {
        sessionStorage.setItem("z2w_auth", authOverride);
      } catch (error) {
        // sessionStorage может быть недоступен в приватном режиме.
      }
      fetch("/", {
        cache: "no-store",
        headers: { Authorization: authOverride },
      }).catch(() => {});
      closePasswordModal();
      log("Пароль пользователя " + user + " изменён.", "ok");
      showToast("Пароль успешно изменён", "ok");
    } catch (error) {
      setPasswordError(error.message);
    } finally {
      $("pw-submit").disabled = false;
    }
  }

  $("btn-open-password").addEventListener("click", openPasswordModal);
  $("btn-header-password").addEventListener("click", openPasswordModal);
  $("pw-cancel").addEventListener("click", closePasswordModal);
  $("pw-show").addEventListener("change", (event) => {
    setPasswordVisibility(event.target.checked);
  });
  $("password-form").addEventListener("submit", submitPasswordChange);
  $("password-overlay").addEventListener("click", (event) => {
    if (event.target === $("password-overlay")) closePasswordModal();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("dialog-overlay").classList.contains("hidden")) {
      resolveDialog(false);
      return;
    }
    if (!$("password-overlay").classList.contains("hidden")) {
      closePasswordModal();
      return;
    }
    if (activeTab() !== "config") return;
    if (!$("schema-view").classList.contains("hidden")) {
      closeSchemaModal();
    } else if (!$("strategy-view").classList.contains("hidden")) {
      closeStrategyModal();
    } else if (!$("preset-view").classList.contains("hidden")) {
      closePresetModal();
    } else if (!$("list-view").classList.contains("hidden")) {
      closeListModal();
    } else if (!$("backup-view").classList.contains("hidden")) {
      closeBackupModal();
    }
  });

  // --- запуск ----------------------------------------------------------

  $("btn-start").addEventListener("click", () => act("start"));
  $("btn-stop").addEventListener("click", () => act("stop"));
  $("btn-restart").addEventListener("click", () => act("restart"));
  $("btn-clear").addEventListener("click", () => {
    $("log").innerHTML = '<div class="log-empty">пока пусто</div>';
  });

  async function resumeUpdateIfNeeded() {
    try {
      const state = await api("/api/update/status");
      if (state.running) {
        setUpdateBusy(true);
        showUpdateInfo("обновление выполняется…");
        try {
          const result = await waitForUpdate();
          await loadVersion();
          await refresh();
          showUpdateInfo(
            "Обновлено до " + (result.to || "новой версии")
          );
          showToast("Обновление zapret2 завершено", "ok");
        } catch (error) {
          showUpdateInfo("ошибка: " + error.message);
          log("Обновление: " + error.message, "err");
        } finally {
          setUpdateBusy(false);
        }
      } else if (state.interrupted) {
        showUpdateInfo(
          "Предыдущее обновление прервалось — проверьте маркер lock"
        );
      }
    } catch (error) {
      // Игнорируем на старте (например, до авторизации).
    }
  }

  applyButtons(null);
  refresh();
  loadVersion();
  resumeUpdateIfNeeded();
  setInterval(refresh, 3000);
})();