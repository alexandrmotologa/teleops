(() => {
  "use strict";

  const PERSONAS = [
    {
      chat_id: "sim_elena_101",
      customer_id: "tg_elena_101",
      customer_name: "Elena Ionescu",
      customer_handle: "@elena_ionescu",
      label: "Elena Ionescu (@elena_ionescu) - ORD-8042 ($290 Monitor) & ORD-8070 (19d old)",
    },
    {
      chat_id: "sim_marcus_202",
      customer_id: "tg_marcus_202",
      customer_name: "Marcus Vance",
      customer_handle: "@marcus_vance",
      label: "Marcus Vance (@marcus_vance) - ORD-8049 (PACKING) & ORD-8055 ($28 Cable)",
    },
    {
      chat_id: "sim_sofia_303",
      customer_id: "tg_sofia_303",
      customer_name: "Sofia Lindqvist",
      customer_handle: "@sofia_lind",
      label: "Sofia Lindqvist (@sofia_lind) - ORD-8061 (VIP Dock, IN_TRANSIT)",
    },
  ];

  const SESSION_KEY_STORAGE = "teleops_session_key_v1";
  const BYOK_KEY_STORAGE = "teleops_byok_gemini_key_v1";

  function getSessionKey() {
    let key = localStorage.getItem(SESSION_KEY_STORAGE);
    if (!key) {
      key = "sess-" + Math.random().toString(36).slice(2, 10) + "-" + Date.now().toString(36);
      localStorage.setItem(SESSION_KEY_STORAGE, key);
    }
    return key;
  }

  const state = {
    sessionKey: getSessionKey(),
    workspace: null,
    activePersonaId: PERSONAS[0].customer_id,
    selectedHoldId: null,
    activeView: "desk",
    mobilePane: "chat",
    busy: false,
  };

  const els = {
    storageBadge: document.getElementById("storageBadge"),
    tgBotModeLabel: document.getElementById("tgBotModeLabel"),
    tgThreadStateChip: document.getElementById("tgThreadStateChip"),
    personaSelect: document.getElementById("personaSelect"),
    tgMessages: document.getElementById("tgMessages"),
    chatForm: document.getElementById("chatForm"),
    chatInput: document.getElementById("chatInput"),
    sendChatBtn: document.getElementById("sendChatBtn"),
    splitGrid: document.getElementById("splitGrid"),
    mobileTabChat: document.getElementById("mobileTabChat"),
    mobileTabQueue: document.getElementById("mobileTabQueue"),
    mobileHoldCount: document.getElementById("mobileHoldCount"),
    pendingBadge: document.getElementById("pendingBadge"),
    policySummaryChip: document.getElementById("policySummaryChip"),
    holdQueueList: document.getElementById("holdQueueList"),
    orderContextCard: document.getElementById("orderContextCard"),
    holdResolutionPanel: document.getElementById("holdResolutionPanel"),
    orderLedgerBody: document.getElementById("orderLedgerBody"),
    exportCsvLink: document.getElementById("exportCsvLink"),
    auditLogList: document.getElementById("auditLogList"),
    sessionKeyValue: document.getElementById("sessionKeyValue"),
    webhookBotStatus: document.getElementById("webhookBotStatus"),
    webhookGeminiStatus: document.getElementById("webhookGeminiStatus"),
    webhookTestForm: document.getElementById("webhookTestForm"),
    webhookTestInput: document.getElementById("webhookTestInput"),
    sendWebhookTestBtn: document.getElementById("sendWebhookTestBtn"),
    webhookTestOutput: document.getElementById("webhookTestOutput"),
    openPolicyBtn: document.getElementById("openPolicyBtn"),
    resetDemoBtn: document.getElementById("resetDemoBtn"),
    policyModal: document.getElementById("policyModal"),
    closePolicyBtn: document.getElementById("closePolicyBtn"),
    cancelPolicyBtn: document.getElementById("cancelPolicyBtn"),
    policyForm: document.getElementById("policyForm"),
    autoApproveMaxUsd: document.getElementById("autoApproveMaxUsd"),
    returnWindowDays: document.getElementById("returnWindowDays"),
    escalationWebhookUrl: document.getElementById("escalationWebhookUrl"),
    byokGeminiKey: document.getElementById("byokGeminiKey"),
    toastRegion: document.getElementById("toastRegion"),
  };

  function showToast(message, variant = "default") {
    const toast = document.createElement("div");
    toast.className = "toast" + (variant === "error" ? " is-error" : variant === "success" ? " is-success" : "");
    toast.textContent = message;
    els.toastRegion.appendChild(toast);
    window.setTimeout(() => {
      toast.remove();
    }, 3600);
  }

  async function apiFetch(path, options = {}) {
    const headers = Object.assign({}, options.headers || {}, {
      "X-TeleOps-Session": state.sessionKey,
    });
    const byok = localStorage.getItem(BYOK_KEY_STORAGE);
    if (byok) {
      headers["X-Gemini-Api-Key"] = byok;
    }
    const resp = await fetch(path, Object.assign({}, options, { headers }));
    if (!resp.ok) {
      let detail = `Request failed (${resp.status})`;
      try {
        const errData = await resp.json();
        if (errData && errData.detail) {
          detail = typeof errData.detail === "string" ? errData.detail : JSON.stringify(errData.detail);
        }
      } catch (_) {
        // Keep generic status fallback.
      }
      throw new Error(detail);
    }
    return resp.json();
  }

  function formatTime(iso) {
    try {
      return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch (_) {
      return "";
    }
  }

  function getActivePersona() {
    return PERSONAS.find((p) => p.customer_id === state.activePersonaId) || PERSONAS[0];
  }

  function getActiveThread() {
    if (!state.workspace) return null;
    const persona = getActivePersona();
    return (
      state.workspace.threads.find((t) => t.chat_id === persona.chat_id) ||
      state.workspace.threads.find((t) => t.customer_id === persona.customer_id) ||
      null
    );
  }

  function formatCap(val) {
    const num = Number(val);
    return Number.isInteger(num) ? String(num) : num.toFixed(2);
  }

  function getSelectedHold() {
    if (!state.workspace) return null;
    const holds = state.workspace.hold_queue || [];
    const activeThread = getActiveThread();
    if (state.selectedHoldId) {
      const found = holds.find((h) => h.id === state.selectedHoldId);
      if (found) return found;
    }
    if (activeThread) {
      const activePending = holds.find(
        (h) => h.thread_id === activeThread.id && h.status === "PENDING"
      );
      if (activePending) return activePending;
    }
    const anyPending = holds.find((h) => h.status === "PENDING");
    if (anyPending) return anyPending;
    if (activeThread) {
      return holds.find((h) => h.thread_id === activeThread.id) || null;
    }
    return null;
  }

  function renderPersonaDropdown() {
    els.personaSelect.innerHTML = "";
    for (const p of PERSONAS) {
      const opt = document.createElement("option");
      opt.value = p.customer_id;
      opt.textContent = p.label;
      if (p.customer_id === state.activePersonaId) opt.selected = true;
      els.personaSelect.appendChild(opt);
    }
  }

  function renderTelegramMessages() {
    const thread = getActiveThread();
    els.tgMessages.innerHTML = "";

    const fsmState = thread ? thread.fsm_state : "NEW";
    els.tgThreadStateChip.textContent = fsmState;

    const msgs = state.workspace
      ? state.workspace.messages.filter((m) => thread && m.thread_id === thread.id)
      : [];

    if (!msgs.length) {
      const empty = document.createElement("div");
      empty.className = "tg-msg-row is-bot";
      const bubble = document.createElement("div");
      bubble.className = "tg-bubble";
      bubble.textContent =
        "No messages yet for this customer. Send a message below or click one of the scenario pills.";
      empty.appendChild(bubble);
      els.tgMessages.appendChild(empty);
      return;
    }

    for (const msg of msgs) {
      const row = document.createElement("div");
      row.className = `tg-msg-row is-${msg.role}`;

      const bubble = document.createElement("div");
      bubble.className = "tg-bubble";
      bubble.textContent = msg.body;
      row.appendChild(bubble);

      if (Array.isArray(msg.inline_keyboard) && msg.inline_keyboard.length > 0) {
        const kbWrap = document.createElement("div");
        kbWrap.className = "tg-inline-kb";
        for (const kbRow of msg.inline_keyboard) {
          for (const btnSpec of kbRow) {
            const kbBtn = document.createElement("button");
            kbBtn.type = "button";
            kbBtn.className = "tg-kb-btn";
            kbBtn.textContent = btnSpec.text;
            kbBtn.addEventListener("click", () => {
              const orderRef = (btnSpec.callback_data || "").split(":")[1] || "";
              const query =
                orderRef && orderRef !== "latest"
                  ? `Check order status for ${orderRef}`
                  : "Check my latest order status";
              sendCustomerMessage(query);
            });
            kbWrap.appendChild(kbBtn);
          }
        }
        row.appendChild(kbWrap);
      }

      const meta = document.createElement("div");
      meta.className = "tg-msg-meta";
      const roleSpan = document.createElement("span");
      roleSpan.textContent = msg.role.toUpperCase();
      meta.appendChild(roleSpan);

      if (msg.order_id) {
        const ordSpan = document.createElement("span");
        ordSpan.textContent = msg.order_id;
        meta.appendChild(ordSpan);
      }
      if (msg.extraction_source) {
        const srcSpan = document.createElement("span");
        srcSpan.textContent = msg.extraction_source;
        meta.appendChild(srcSpan);
      }
      const timeSpan = document.createElement("span");
      timeSpan.textContent = formatTime(msg.created_at);
      meta.appendChild(timeSpan);

      row.appendChild(meta);
      els.tgMessages.appendChild(row);
    }

    els.tgMessages.scrollTop = els.tgMessages.scrollHeight;
  }

  function renderFsmBar(activeState) {
    const steps = document.querySelectorAll(".fsm-step");
    for (const step of steps) {
      step.className = "fsm-step";
      if (step.dataset.fsm === activeState) {
        if (activeState === "NEEDS_OPERATOR_APPROVAL") {
          step.classList.add("is-hold");
        } else if (activeState === "APPROVED_DISPATCHED" || activeState === "AUTO_RESOLVED") {
          step.classList.add("is-approved");
        } else if (activeState === "REJECTED_CLOSED") {
          step.classList.add("is-rejected");
        } else {
          step.classList.add("is-active");
        }
      }
    }
  }

  function renderHoldQueue() {
    const holds = (state.workspace && state.workspace.hold_queue) || [];
    const pendingCount = holds.filter((h) => h.status === "PENDING").length;

    els.pendingBadge.textContent = `${pendingCount} pending`;
    els.pendingBadge.className = "badge " + (pendingCount > 0 ? "badge-amber" : "badge-neutral");
    els.mobileHoldCount.textContent = String(pendingCount);

    els.holdQueueList.innerHTML = "";
    if (!holds.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      const title = document.createElement("strong");
      title.textContent = "Queue is clear";
      const body = document.createElement("span");
      body.textContent =
        "Requests above the refund cap, outside the return window, on VIP accounts, or for shipped address edits appear here.";
      empty.appendChild(title);
      empty.appendChild(body);
      els.holdQueueList.appendChild(empty);
      return;
    }

    const selected = getSelectedHold();
    for (const item of holds) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "hold-item" + (selected && selected.id === item.id ? " is-selected" : "");

      const top = document.createElement("div");
      top.className = "hold-item-top";

      const ord = document.createElement("span");
      ord.className = "hold-order";
      ord.textContent = item.order_id || "NO-ORDER-ID";
      top.appendChild(ord);

      const statusBadge = document.createElement("span");
      statusBadge.className =
        "badge " +
        (item.status === "PENDING"
          ? "badge-amber"
          : item.status === "APPROVED_DISPATCHED"
            ? "badge-emerald"
            : "badge-danger");
      statusBadge.textContent = item.status;
      top.appendChild(statusBadge);

      const cust = document.createElement("div");
      cust.className = "hold-customer";
      const impact = Number(item.financial_impact_usd || 0).toFixed(2);
      cust.textContent = `${item.customer_name} (${item.customer_handle}) · $${impact}`;

      const reason = document.createElement("div");
      reason.className = "hold-reason";
      reason.textContent = `${item.intent} · ${item.gate_reason}`;

      btn.appendChild(top);
      btn.appendChild(cust);
      btn.appendChild(reason);
      btn.addEventListener("click", () => {
        state.selectedHoldId = item.id;
        const thread = state.workspace.threads.find((t) => t.id === item.thread_id);
        if (thread && PERSONAS.some((p) => p.customer_id === thread.customer_id)) {
          state.activePersonaId = thread.customer_id;
          renderPersonaDropdown();
          renderTelegramMessages();
        }
        renderOperatorDesk();
      });
      els.holdQueueList.appendChild(btn);
    }
  }

  function renderOrderContextCard(selectedHold, activeThread) {
    els.orderContextCard.innerHTML = "";
    const orders = (state.workspace && state.workspace.orders) || [];
    const targetOrderId =
      (selectedHold && selectedHold.order_id) || (activeThread && activeThread.last_order_id);
    const order = orders.find((o) => o.order_id === targetOrderId) || null;

    if (!order) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      const t = document.createElement("strong");
      t.textContent = targetOrderId ? `Order ${targetOrderId} not verified` : "No linked order";
      const b = document.createElement("span");
      b.textContent = "Select a hold ticket or send an order query to inspect verified Postgres fields.";
      empty.appendChild(t);
      empty.appendChild(b);
      els.orderContextCard.appendChild(empty);
      return;
    }

    const head = document.createElement("div");
    head.className = "section-head";
    const title = document.createElement("strong");
    title.className = "mono";
    title.textContent = `${order.order_id} · ${order.sku}`;
    const pill = document.createElement("span");
    pill.className = "badge " + (order.vip_tier ? "badge-amber" : "badge-neutral");
    pill.textContent = order.vip_tier ? `${order.status} · VIP` : order.status;
    head.appendChild(title);
    head.appendChild(pill);
    els.orderContextCard.appendChild(head);

    const grid = document.createElement("dl");
    grid.className = "kv-grid";

    const fields = [
      ["Item", order.item_title],
      ["Order Total", `$${Number(order.total_usd).toFixed(2)}`],
      ["Courier", order.courier],
      ["Tracking", order.tracking_code],
      ["ETA / Delivered", order.eta_date],
      ["Shipping Address", order.shipping_address],
    ];
    for (const [label, val] of fields) {
      const wrap = document.createElement("div");
      wrap.className = "kv-item";
      const dt = document.createElement("dt");
      dt.textContent = label;
      const dd = document.createElement("dd");
      dd.textContent = val;
      wrap.appendChild(dt);
      wrap.appendChild(dd);
      grid.appendChild(wrap);
    }
    els.orderContextCard.appendChild(grid);
  }

  function renderHoldResolutionPanel(selectedHold) {
    els.holdResolutionPanel.innerHTML = "";

    if (!selectedHold) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      const t = document.createElement("strong");
      t.textContent = "No hold ticket selected";
      const b = document.createElement("span");
      b.textContent =
        "Try sending 'Order #ORD-8042 monitor cracked, refund $290 to my card' in the Telegram pane to trigger a Human-in-the-Loop hold.";
      empty.appendChild(t);
      empty.appendChild(b);
      els.holdResolutionPanel.appendChild(empty);
      return;
    }

    const form = document.createElement("form");
    form.className = "resolution-form";

    const replyGroup = document.createElement("div");
    replyGroup.className = "field-group";
    const replyLabel = document.createElement("label");
    replyLabel.setAttribute("for", "holdReplyInput");
    replyLabel.textContent = "Drafted Customer Reply";
    const replyArea = document.createElement("textarea");
    replyArea.id = "holdReplyInput";
    replyArea.rows = 4;
    replyArea.maxLength = 1500;
    replyArea.required = true;
    replyArea.value = selectedHold.final_reply || selectedHold.suggested_reply;
    replyArea.disabled = selectedHold.status !== "PENDING";
    replyGroup.appendChild(replyLabel);
    replyGroup.appendChild(replyArea);

    const noteGroup = document.createElement("div");
    noteGroup.className = "field-group";
    const noteLabel = document.createElement("label");
    noteLabel.setAttribute("for", "holdNoteInput");
    noteLabel.textContent = "Operator Audit Note (optional)";
    const noteInput = document.createElement("input");
    noteInput.id = "holdNoteInput";
    noteInput.type = "text";
    noteInput.maxLength = 500;
    noteInput.value = selectedHold.operator_note || "";
    noteInput.placeholder = "Reason for override or rejection";
    noteInput.disabled = selectedHold.status !== "PENDING";
    noteGroup.appendChild(noteLabel);
    noteGroup.appendChild(noteInput);

    const actions = document.createElement("div");
    actions.className = "action-row";

    if (selectedHold.status === "PENDING") {
      const approveBtn = document.createElement("button");
      approveBtn.type = "button";
      approveBtn.className = "btn btn-primary";
      approveBtn.textContent = "Approve & Send to Telegram";
      approveBtn.addEventListener("click", () =>
        resolveSelectedHold(selectedHold.id, "approve", replyArea.value, noteInput.value, approveBtn, rejectBtn)
      );

      const rejectBtn = document.createElement("button");
      rejectBtn.type = "button";
      rejectBtn.className = "btn btn-danger";
      rejectBtn.textContent = "Reject";
      rejectBtn.addEventListener("click", () => {
        const rejectionText =
          replyArea.value.trim() === selectedHold.suggested_reply.trim()
            ? `Your request for ${selectedHold.order_id || "this order"} could not be approved under our support policy.`
            : replyArea.value;
        resolveSelectedHold(selectedHold.id, "reject", rejectionText, noteInput.value, rejectBtn, approveBtn);
      });

      actions.appendChild(approveBtn);
      actions.appendChild(rejectBtn);
    } else {
      const resolvedNote = document.createElement("span");
      resolvedNote.className =
        "badge " + (selectedHold.status === "APPROVED_DISPATCHED" ? "badge-emerald" : "badge-danger");
      resolvedNote.textContent = `${selectedHold.status} by ${selectedHold.resolved_by || "Operator"}`;
      actions.appendChild(resolvedNote);
    }

    form.appendChild(replyGroup);
    form.appendChild(noteGroup);
    form.appendChild(actions);
    els.holdResolutionPanel.appendChild(form);
  }

  function renderOperatorDesk() {
    if (!state.workspace) return;
    const selectedHold = getSelectedHold();
    const activeThread = getActiveThread();
    const fsmDisplay = selectedHold
      ? selectedHold.status === "PENDING"
        ? "NEEDS_OPERATOR_APPROVAL"
        : selectedHold.status
      : activeThread
        ? activeThread.fsm_state
        : "NEW";
    renderFsmBar(fsmDisplay);

    const p = state.workspace.policy;
    els.policySummaryChip.textContent = `Cap $${formatCap(p.auto_approve_max_usd)} / ${p.within_return_window_days}d`;

    renderHoldQueue();
    renderOrderContextCard(selectedHold, activeThread);
    renderHoldResolutionPanel(selectedHold);
  }

  function renderLedger() {
    if (!state.workspace) return;
    els.exportCsvLink.href = `/api/orders/export.csv?session=${encodeURIComponent(state.sessionKey)}`;
    els.orderLedgerBody.innerHTML = "";
    for (const o of state.workspace.orders) {
      const tr = document.createElement("tr");
      const cells = [
        o.order_id,
        `${o.customer_name} (${o.customer_handle})`,
        `${o.item_title} [${o.sku}]`,
        `$${Number(o.total_usd).toFixed(2)}`,
        o.status,
        `${o.courier} (${o.tracking_code})`,
        o.shipping_address,
        o.vip_tier ? "VIP" : "Standard",
      ];
      for (const val of cells) {
        const td = document.createElement("td");
        td.textContent = val;
        tr.appendChild(td);
      }
      els.orderLedgerBody.appendChild(tr);
    }
  }

  function renderAudit() {
    if (!state.workspace) return;
    if (els.sessionKeyValue) {
      els.sessionKeyValue.textContent = state.sessionKey;
    }
    els.webhookBotStatus.textContent = state.workspace.telegram_bot_configured
      ? "Configured (Live Telegram dispatch active)"
      : "Simulator Mode (set TELEGRAM_BOT_TOKEN for live bot)";
    els.webhookGeminiStatus.textContent = state.workspace.gemini_server_configured
      ? "Server key active"
      : "Deterministic EN/RO fallback active (BYOK supported)";

    els.auditLogList.innerHTML = "";
    for (const entry of state.workspace.audit_log) {
      const row = document.createElement("div");
      row.className = "audit-row";

      const top = document.createElement("div");
      top.className = "audit-row-top";
      const evt = document.createElement("span");
      evt.textContent = `${entry.event_type} · ${entry.actor}`;
      const ts = document.createElement("span");
      ts.textContent = formatTime(entry.created_at);
      top.appendChild(evt);
      top.appendChild(ts);

      const details = document.createElement("div");
      details.className = "mono";
      details.style.fontSize = "12px";
      details.textContent = JSON.stringify(entry.details);

      row.appendChild(top);
      row.appendChild(details);
      els.auditLogList.appendChild(row);
    }
  }

  function renderAll() {
    if (!state.workspace) return;
    els.storageBadge.textContent = `DB: ${state.workspace.storage_mode}`;
    els.tgBotModeLabel.textContent = state.workspace.telegram_bot_configured
      ? "Live Bot + Simulator"
      : "Simulator Mode";
    renderPersonaDropdown();
    renderTelegramMessages();
    renderOperatorDesk();
    renderLedger();
    renderAudit();
  }

  async function refreshWorkspace() {
    state.workspace = await apiFetch("/api/workspace");
    renderAll();
  }

  async function sendCustomerMessage(text) {
    const trimmed = text.trim();
    if (!trimmed || state.busy) return;
    const persona = getActivePersona();
    state.busy = true;
    els.sendChatBtn.disabled = true;
    els.sendChatBtn.textContent = "Sending...";
    try {
      const res = await apiFetch("/api/chat/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chat_id: persona.chat_id,
          customer_id: persona.customer_id,
          customer_name: persona.customer_name,
          customer_handle: persona.customer_handle,
          message: trimmed,
        }),
      });
      els.chatInput.value = "";
      if (res.hold_item && res.hold_item.id) {
        state.selectedHoldId = res.hold_item.id;
      }
      await refreshWorkspace();
      if (res.evaluation && res.evaluation.hold_required) {
        showToast(`Held in Operator Queue: ${res.evaluation.gate_reason}`);
      } else {
        showToast("Reply dispatched to Telegram thread.", "success");
      }
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      state.busy = false;
      els.sendChatBtn.disabled = false;
      els.sendChatBtn.textContent = "Send";
    }
  }

  async function resolveSelectedHold(holdId, action, replyText, operatorNote, primaryBtn, siblingBtn) {
    if (!replyText.trim() || state.busy) {
      showToast("Reply text cannot be blank.", "error");
      return;
    }
    state.busy = true;
    primaryBtn.disabled = true;
    siblingBtn.disabled = true;
    const originalText = primaryBtn.textContent;
    primaryBtn.textContent = action === "approve" ? "Approving..." : "Rejecting...";
    try {
      await apiFetch("/api/hold/resolve", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          hold_id: holdId,
          action,
          reply_text: replyText.trim(),
          operator_note: operatorNote.trim() || null,
          resolved_by: "Operator Console",
        }),
      });
      await refreshWorkspace();
      showToast(
        action === "approve"
          ? "Approved and delivered to customer Telegram chat."
          : "Ticket rejected and closed.",
        "success"
      );
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      state.busy = false;
      primaryBtn.disabled = false;
      siblingBtn.disabled = false;
      primaryBtn.textContent = originalText;
    }
  }

  function switchView(viewName) {
    state.activeView = viewName;
    for (const btn of document.querySelectorAll(".nav-tab")) {
      btn.classList.toggle("is-active", btn.dataset.view === viewName);
    }
    for (const panel of document.querySelectorAll(".view-panel")) {
      const match = panel.id === `view-${viewName}`;
      panel.hidden = !match;
      panel.classList.toggle("is-active", match);
    }
  }

  function switchMobilePane(pane) {
    state.mobilePane = pane;
    els.splitGrid.dataset.mobilePane = pane;
    els.mobileTabChat.classList.toggle("is-active", pane === "chat");
    els.mobileTabQueue.classList.toggle("is-active", pane === "queue");
    els.mobileTabChat.setAttribute("aria-selected", String(pane === "chat"));
    els.mobileTabQueue.setAttribute("aria-selected", String(pane === "queue"));
  }

  function openPolicyModal() {
    if (!state.workspace) return;
    els.autoApproveMaxUsd.value = Number(state.workspace.policy.auto_approve_max_usd).toFixed(2);
    els.returnWindowDays.value = String(state.workspace.policy.within_return_window_days);
    els.escalationWebhookUrl.value = state.workspace.policy.escalation_webhook_url || "";
    els.byokGeminiKey.value = localStorage.getItem(BYOK_KEY_STORAGE) || "";
    els.policyModal.hidden = false;
    els.autoApproveMaxUsd.focus();
  }

  function closePolicyModal() {
    els.policyModal.hidden = true;
    els.openPolicyBtn.focus();
  }

  function bindEvents() {
    els.personaSelect.addEventListener("change", (e) => {
      state.activePersonaId = e.target.value;
      const selected = getSelectedHold();
      if (selected && selected.status !== "PENDING") {
        state.selectedHoldId = null;
      }
      renderTelegramMessages();
      renderOperatorDesk();
    });

    els.chatForm.addEventListener("submit", (e) => {
      e.preventDefault();
      sendCustomerMessage(els.chatInput.value);
    });

    els.chatInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendCustomerMessage(els.chatInput.value);
      }
    });

    for (const chip of document.querySelectorAll(".prompt-chip")) {
      chip.addEventListener("click", () => {
        if (chip.dataset.persona) {
          state.activePersonaId = chip.dataset.persona;
          renderPersonaDropdown();
          renderTelegramMessages();
          renderOperatorDesk();
        }
        if (chip.dataset.text) {
          els.chatInput.value = chip.dataset.text;
          els.chatInput.focus();
        }
      });
    }

    for (const tab of document.querySelectorAll(".nav-tab")) {
      tab.addEventListener("click", () => switchView(tab.dataset.view));
    }

    els.mobileTabChat.addEventListener("click", () => switchMobilePane("chat"));
    els.mobileTabQueue.addEventListener("click", () => switchMobilePane("queue"));

    els.openPolicyBtn.addEventListener("click", openPolicyModal);
    els.closePolicyBtn.addEventListener("click", closePolicyModal);
    els.cancelPolicyBtn.addEventListener("click", closePolicyModal);
    els.policyModal.addEventListener("click", (e) => {
      if (e.target === els.policyModal) closePolicyModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !els.policyModal.hidden) {
        closePolicyModal();
      }
    });

    els.policyForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const webhookRaw = els.escalationWebhookUrl.value.trim();
      const byokVal = els.byokGeminiKey.value.trim();
      if (byokVal) {
        localStorage.setItem(BYOK_KEY_STORAGE, byokVal);
      } else {
        localStorage.removeItem(BYOK_KEY_STORAGE);
      }
      try {
        await apiFetch("/api/policy", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            auto_approve_max_usd: Number(els.autoApproveMaxUsd.value),
            within_return_window_days: Number(els.returnWindowDays.value),
            escalation_webhook_url: webhookRaw || null,
          }),
        });
        await refreshWorkspace();
        closePolicyModal();
        showToast("Policy settings saved.", "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    els.resetDemoBtn.addEventListener("click", async () => {
      if (state.busy) return;
      state.busy = true;
      els.resetDemoBtn.disabled = true;
      try {
        state.selectedHoldId = null;
        state.workspace = await apiFetch("/api/workspace/reset", { method: "POST" });
        if (els.webhookTestOutput) {
          els.webhookTestOutput.hidden = true;
          els.webhookTestOutput.textContent = "";
        }
        renderAll();
        showToast("Workspace reset to initial orders and personas.", "success");
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        state.busy = false;
        els.resetDemoBtn.disabled = false;
      }
    });

    if (els.webhookTestForm) {
      els.webhookTestForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const text = els.webhookTestInput.value.trim();
        if (!text || state.busy) return;
        state.busy = true;
        els.sendWebhookTestBtn.disabled = true;
        els.sendWebhookTestBtn.textContent = "Dispatching...";
        try {
          const res = await apiFetch("/api/telegram/simulate-webhook", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              chat_id: "tg_webhook_sim_901",
              customer_id: "tg_webhook_sim_901",
              customer_name: "Telegram Webhook Tester",
              customer_handle: "@tg_webhook_sim",
              message: text,
            }),
          });
          if (res.result && res.result.hold_item && res.result.hold_item.id) {
            state.selectedHoldId = res.result.hold_item.id;
          }
          await refreshWorkspace();
          els.webhookTestOutput.hidden = false;
          els.webhookTestOutput.textContent = JSON.stringify(res, null, 2);
          showToast("Simulated Telegram Update processed via webhook pipeline.", "success");
        } catch (err) {
          showToast(err.message, "error");
        } finally {
          state.busy = false;
          els.sendWebhookTestBtn.disabled = false;
          els.sendWebhookTestBtn.textContent = "Simulate Telegram Update";
        }
      });
    }
  }

  bindEvents();
  refreshWorkspace().catch((err) => {
    showToast("Failed to load workspace: " + err.message, "error");
  });
})();
