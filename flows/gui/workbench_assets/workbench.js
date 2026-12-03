(() => {
  "use strict";
  const session = new URLSearchParams(location.search).get("session") || "";
  const state = {
    workflows: [], cleanupTargets: [], active: null, page: "home", lastLogId: 0, logCount: 0, timer: 0, toastTimer: 0, config: null,
    personRows: [], lastStartedWorkflowKey: "", fundPoolReport: null, fundPoolCurrency: "", fundPoolTransactionPage: 1,
    fundPoolDailyBalances: [], fundPoolRangeStart: 0, fundPoolRangeEnd: 0,
  };
  const groups = [
    { title: "采集与识别", keys: ["email", "capture", "order_ai", "archive"] },
    { title: "整理与构建", keys: ["email_normalize", "pdf_html_review", "normalize", "ledger"] },
    { title: "资金池分析", keys: ["fund_pool"] },
    { title: "审核与维护", keys: ["review", "self_check"] },
  ];
  const icons = { email: "↓", email_normalize: "⌕", pdf_html_review: "▤", capture: "▣", order_ai: "✳", normalize: "⇄", ledger: "▦", fund_pool: "◉", review: "✓", archive: "↗", self_check: "⚙" };
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  async function api(path, options = {}) {
    const response = await fetch(`${path}${path.includes("?") ? "&" : "?"}session=${encodeURIComponent(session)}`, {
      ...options,
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${session}`, ...(options.headers || {}) },
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.error || `请求失败 (${response.status})`);
    return body;
  }
  const post = (path, body = {}) => api(path, { method: "POST", body: JSON.stringify(body) });

  function toast(message, isError = false) {
    const node = $("#toast");
    node.textContent = message;
    node.classList.toggle("error", isError);
    node.classList.add("show");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => node.classList.remove("show"), 3500);
  }
  function showPage(name) {
    state.page = name;
    if (name !== "workflow") document.body.classList.remove("email-normalize-page");
    $("#home-page").hidden = name !== "home";
    $("#workflow-page").hidden = name !== "workflow";
    $("#fund-pool-page").hidden = name !== "fund_pool";
    $("#config-page").hidden = name !== "config";
    $("#person-funds-page").hidden = name !== "person-funds";
    $("#bank-balances-page").hidden = name !== "bank-balances";
    $$(".nav-button").forEach(button => button.classList.toggle("active", button.dataset.page === (name === "workflow" || name === "fund_pool" ? "home" : name)));
    if (name === "config") loadConfig();
    if (name === "person-funds") renderPersonRows([]);
    $("#main-content").focus({ preventScroll: true });
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
  async function loadBankBalances(event) {
    event.preventDefault();
    const status = $("#bank-balances-status"), button = $("#bank-balances-query");
    const body = $("#bank-balances-rows"), footer = $("#bank-balances-totals");
    body.replaceChildren(); footer.replaceChildren(); button.disabled = true;
    status.textContent = "正在查询…";
    try {
      const result = await api(`/api/bank-balances?date=${encodeURIComponent($("#bank-balances-date").value)}`);
      result.rows.forEach(row => {
        const tr = document.createElement("tr");
        [row.bank, row.account_tail || row.account, row.currency, row.balance === null ? "缺少余额" : formatAmount(row.balance), row.date, formatAmount(row.amount), row.summary].forEach(value => {
          const td = document.createElement("td"); td.textContent = value || "—"; tr.append(td);
        });
        body.append(tr);
      });
      result.totals.forEach(total => {
        const tr = document.createElement("tr"), label = document.createElement("th"), value = document.createElement("th");
        label.colSpan = 3;
        label.textContent = `总余额 · ${total.currency}${total.missing_count ? `（已知余额小计，${total.missing_count} 个账户缺少余额）` : ""}`;
        value.textContent = formatAmount(total.balance);
        const remaining = document.createElement("td"); remaining.colSpan = 3;
        tr.append(label, value, remaining); footer.append(tr);
      });
      status.textContent = `截至 ${result.date} 23:59:59，共 ${result.rows.length} 个账户币种组合${result.rows.length ? "（同一账户按币种分行）。" : "，没有符合条件的银行记录。"}${result.invalid_date_count ? ` ${result.invalid_date_count} 条记录日期无效，未参与查询。` : ""}`;
    } catch (error) { status.textContent = error.message; }
    finally { button.disabled = false; }
  }
  function renderPersonHistory(history, restore = false) {
    for (const [field, id] of [["person", "person-name"], ["exclude", "person-exclude"]]) {
      const list = $(`#${id}-history`);
      list.replaceChildren();
      history[`${field}_history`].forEach(value => {
        const option = document.createElement("option");
        option.value = value;
        list.append(option);
      });
      if (restore) $(`#${id}`).value = history[field];
    }
  }
  async function restorePersonHistory() {
    try { renderPersonHistory(await api("/api/person-funds/history"), true); }
    catch (error) { toast(`读取检索历史失败：${error.message}`, true); }
  }
  async function loadPersonFunds(person = $("#person-name").value, remember = true) {
    const exclude = $("#person-exclude").value.trim();
    if (remember) {
      try { renderPersonHistory(await post("/api/person-funds/history", { person, exclude })); }
      catch (error) { toast(`保存检索历史失败：${error.message}`, true); }
    }
    try {
      const sort = $("#person-sort").value;
      if (!person.trim()) { renderPersonRows([]); return; }
      const result = await api(`/api/person-funds?person=${encodeURIComponent(person || "")}&sort=${sort}&exclude=${encodeURIComponent(exclude)}`);
      state.personRows = result.rows;
      renderPersonRows(result.rows);
      $("#person-count").textContent = `${result.rows.length} 条`;
    } catch (error) { toast(error.message, true); }
  }
  function renderPersonRows(rows) {
      state.personRows = rows;
      $("#person-print").disabled = rows.length === 0;
      $("#person-count").textContent = `${rows.length} 条`;
      const body = $("#person-funds-body"); body.replaceChildren();
      rows.forEach(row => {
        const tr = document.createElement("tr");
        [row.date, row.person].forEach(value => { const td = document.createElement("td"); td.textContent = value || "—"; tr.append(td); });
        const type = document.createElement("td"), direction = row.direction === "outflow" ? "out" : row.direction === "inflow" ? "in" : "unknown";
        type.className = `person-direction ${direction}`;
        type.textContent = direction === "out" ? "← 转出" : direction === "in" ? "转入 →" : "未知";
        tr.append(type);
        [`${formatAmount(row.amount)} ${row.currency || ""}`.trim(), row.summary].forEach(value => { const td = document.createElement("td"); td.textContent = value || "—"; tr.append(td); });
        const accounts = document.createElement("td");
        accounts.append(document.createTextNode(`本方：${row.our_account || "未知"}`));
        const otherAccount = document.createElement("span"); otherAccount.className = "other-account";
        otherAccount.textContent = `对方：${row.counterparty_account || "未记录"}`; accounts.append(otherAccount); tr.append(accounts);
        const location = document.createElement("td");
        row.source_files.forEach(source => {
          const query = `entry=${encodeURIComponent(row.entry_id)}&source=${source.index}&session=${encodeURIComponent(session)}`;
          if (source.is_pdf) {
            const link = document.createElement("button"); link.type = "button"; link.className = "source-link-button";
            link.textContent = `${source.file_name}（第 ${source.page} 页）`; link.addEventListener("click", () => showEvidence(row, source.index, source.page)); location.append(link);
          } else {
            const link = document.createElement("a"); link.className = "source-link-button"; link.target = "_blank"; link.rel = "noopener";
            link.href = `/api/person-funds/file?${query}`;
            link.textContent = `${source.file_name}${source.row ? `（第 ${source.row} 行）` : "（原始文件）"}`; location.append(link);
          }
        });
        if (!row.source_files.length) location.textContent = "无原始文件来源";
        tr.append(location); body.append(tr);
      });
      $("#person-empty").hidden = rows.length > 0;
  }
  function showEvidence(row, sourceIndex, page) {
    const query = `entry=${encodeURIComponent(row.entry_id)}&source=${sourceIndex}&session=${encodeURIComponent(session)}`;
    $("#evidence-title").textContent = `${row.date} · ${row.person} · ${formatAmount(row.amount)} ${row.currency}`;
    $("#evidence-image").src = `/api/person-funds/screenshot?${query}`;
    const pdf = `/api/person-funds/pdf?${query}`;
    $("#evidence-pdf").src = `${pdf}#page=${page}`;
    $("#person-evidence").showModal();
  }
  function personPrintDocument() {
    // Clone the whole result table, including rows outside the scroll viewport.
    const report = document.implementation.createHTMLDocument("人员资金往来");
    report.documentElement.lang = "zh-CN";
    const meta = report.createElement("meta"); meta.setAttribute("charset", "utf-8"); report.head.append(meta);
    const style = report.createElement("style");
    style.textContent = `
      @page { size: A4 landscape; margin: 12mm; }
      body { margin: 0; color: #111; font: 9pt "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif; }
      h1 { font-size: 16pt; margin: 0 0 4mm; }
      p { margin: 0 0 4mm; }
      table { width: 100%; border-collapse: collapse; table-layout: fixed; }
      thead { display: table-header-group; }
      tr { break-inside: avoid; page-break-inside: avoid; }
      th, td { border: 0.2mm solid #999; padding: 2mm; text-align: left; vertical-align: top;
        white-space: pre-wrap; overflow-wrap: anywhere; word-break: break-word; }
      th { background: #eee; font-weight: bold; }
      th:nth-child(1) { width: 11%; } th:nth-child(2) { width: 7%; }
      th:nth-child(3) { width: 6%; } th:nth-child(4) { width: 10%; }
      th:nth-child(5) { width: 19%; } th:nth-child(6) { width: 21%; }
      th:nth-child(7) { width: 26%; }
      .other-account, .source-link-button { display: block; margin-top: 1mm; }
    `;
    report.head.append(style);
    const title = report.createElement("h1"); title.textContent = "人员资金往来";
    const count = report.createElement("p"); count.textContent = `检索结果：${state.personRows.length} 条`;
    const table = $("#person-funds-page .person-table").cloneNode(true);
    // Source locations are plain text in print, without session URLs or controls.
    table.querySelectorAll("button, a").forEach(link => {
      const text = report.createElement("span");
      text.className = "source-link-button"; text.textContent = link.textContent; link.replaceWith(text);
    });
    table.querySelectorAll("[id]").forEach(node => node.removeAttribute("id"));
    report.body.append(title, count, table);
    return `<!DOCTYPE html>${report.documentElement.outerHTML}`;
  }
  async function printPersonFunds() {
    if (!state.personRows.length) { toast("请先检索需要打印的流水。", true); return; }
    const popup = window.open("", "_blank");
    if (!popup) { toast("打印窗口被浏览器拦截，请允许弹出窗口后重试。", true); return; }
    popup.opener = null;
    popup.document.open(); popup.document.write(personPrintDocument()); popup.document.close();
    try {
      await popup.document.fonts.ready;
      if (popup.closed) return;
      popup.focus(); popup.print();
    } catch (error) { toast(`打开打印预览失败：${error.message}`, true); }
  }
  function renderHome(filter = "") {
    const root = $("#workflow-groups");
    root.replaceChildren();
    let visibleCount = 0;
    const query = filter.trim().toLowerCase();
    groups.forEach(group => {
      const workflows = group.keys.map(key => state.workflows.find(item => item.key === key)).filter(Boolean)
        .filter(item => !query || `${item.title} ${item.description}`.toLowerCase().includes(query));
      if (!workflows.length) return;
      visibleCount += workflows.length;
      const section = document.createElement("section");
      section.className = "workflow-group";
      const heading = document.createElement("h3");
      heading.textContent = group.title;
      const cards = document.createElement("div");
      cards.className = "workflow-cards";
      workflows.forEach(workflow => {
        const card = document.createElement("button");
        card.type = "button";
        card.className = "workflow-card";
        card.setAttribute("aria-label", `打开工作流：${workflow.title}`);
        const icon = document.createElement("span");
        icon.className = "icon-tile";
        icon.setAttribute("aria-hidden", "true");
        icon.textContent = icons[workflow.key] || "↗";
        const title = document.createElement("h4");
        title.textContent = workflow.title;
        const description = document.createElement("p");
        description.textContent = workflow.description;
        const arrow = document.createElement("span");
        arrow.className = "card-arrow";
        arrow.setAttribute("aria-hidden", "true");
        arrow.textContent = "↗";
        card.append(icon, title, description, arrow);
        card.addEventListener("click", () => openWorkflow(workflow.key));
        cards.append(card);
      });
      section.append(heading, cards);
      root.append(section);
    });
    const maintenance = state.cleanupTargets.filter(item => !query || `${item.title} ${item.description}`.toLowerCase().includes(query));
    if (maintenance.length) {
      visibleCount += maintenance.length;
      const section = document.createElement("section");
      section.className = "workflow-group";
      const heading = document.createElement("h3");
      heading.textContent = "数据维护";
      const cards = document.createElement("div");
      cards.className = "workflow-cards";
      maintenance.forEach(target => {
        const card = document.createElement("button");
        card.type = "button";
        card.className = "workflow-card cleanup-card";
        card.setAttribute("aria-label", `${target.title}：${target.description}`);
        const icon = document.createElement("span");
        icon.className = "icon-tile";
        icon.setAttribute("aria-hidden", "true");
        icon.textContent = "⌫";
        const title = document.createElement("h4");
        title.textContent = target.title;
        const description = document.createElement("p");
        description.textContent = target.description;
        const arrow = document.createElement("span");
        arrow.className = "card-arrow";
        arrow.setAttribute("aria-hidden", "true");
        arrow.textContent = "↗";
        card.append(icon, title, description, arrow);
        card.addEventListener("click", () => clearData(target));
        cards.append(card);
      });
      section.append(heading, cards);
      root.append(section);
    }
    $("#home-empty").hidden = visibleCount > 0;
  }

  async function clearData(target) {
    const paths = target.paths.map(path => `• ${path}`).join("\n");
    if (!window.confirm(`${target.title}\n\n${target.description}\n\n将永久删除以下目录中的全部内容：\n${paths}\n\n确定继续吗？`)) return;
    try {
      await post("/api/cleanup", { target: target.key });
      toast(`${target.title}已完成`);
    } catch (error) { toast(error.message, true); }
  }

  function openWorkflow(key) {
    const workflow = state.workflows.find(item => item.key === key);
    if (!workflow) return;
    document.body.classList.toggle("email-normalize-page", workflow.key === "email_normalize");
    state.active = workflow;
    $("#show-fund-pool-report").hidden = true;
    $("#workflow-title").textContent = workflow.title;
    $("#workflow-breadcrumb").textContent = workflow.title;
    $("#workflow-description").textContent = workflow.description;
    $("#workflow-icon").textContent = icons[key] || "↗";
    renderFields(workflow);
    renderRelatedActions(workflow.key);
    $("#preview-box").hidden = true;
    $("#unresolved-panel").hidden = workflow.key !== "email_normalize";
    if (workflow.key === "email_normalize") loadUnresolved();
    showPage("workflow");
    renderState(null);
    if (workflow.key === "fund_pool") refreshFundPoolAvailability();
  }
  function renderFields(workflow) {
    const root = $("#workflow-fields");
    root.replaceChildren();
    workflow.fields.forEach(field => {
      const wrap = document.createElement("div");
      wrap.className = `field${field.kind === "bool" ? " check-field" : ""}`;
      const id = `field-${field.key}`;
      if (field.kind === "bool") {
        const input = document.createElement("input");
        input.type = "checkbox";
        input.id = id;
        input.name = field.key;
        input.checked = Boolean(field.default);
        const label = document.createElement("label");
        label.htmlFor = id;
        label.textContent = field.label;
        wrap.append(input, label);
      } else {
        const label = document.createElement("label");
        label.htmlFor = id;
        label.textContent = `${field.label}${field.required ? " *" : ""}`;
        const control = field.kind === "choice" ? document.createElement("select") : document.createElement("input");
        control.id = id;
        control.name = field.key;
        control.required = Boolean(field.required);
        if (field.kind === "choice") {
          (field.choices || []).forEach(value => {
            const option = document.createElement("option");
            option.value = value;
            option.textContent = value;
            option.selected = value === field.default;
            control.append(option);
          });
        } else {
          control.type = field.kind === "int" || field.kind === "float" ? "number" : "text";
          control.value = field.default === undefined ? "" : String(field.default);
          if (field.kind === "int") control.step = "1";
          if (field.kind === "float") control.step = "any";
          if (field.minimum !== null && field.minimum !== undefined) control.min = String(field.minimum);
          if (field.maximum !== null && field.maximum !== undefined) control.max = String(field.maximum);
        }
        if (["file", "save_file", "directory"].includes(field.kind)) {
          const browse = document.createElement("div");
          browse.className = "browse-control";
          browse.append(control);
          const button = document.createElement("button");
          button.type = "button";
          button.className = "button secondary";
          button.textContent = "浏览";
          button.dataset.field = field.key;
          button.addEventListener("click", () => browsePath(field.kind, control, field.label));
          browse.append(button);
          wrap.append(label, browse);
        } else {
          wrap.append(label, control);
        }
        if (field.help_text) {
          const help = document.createElement("small");
          help.textContent = field.help_text;
          wrap.append(help);
        }
      }
      root.append(wrap);
    });
  }
  function renderRelatedActions(key) {
    const root = $("#workflow-actions");
    root.replaceChildren();
    const actions = {
      email: [["icbc_credit_source", "选择工行信用卡 PDF 来源"]],
      email_normalize: [["bank", "打开银行流水审核"], ["payment", "打开支付审核"]],
      pdf_html_review: [["pdf", "打开 PDF 表格审核"]],
      normalize: [["orders", "打开购物审核"]],
    }[key] || [];
    root.hidden = actions.length === 0;
    actions.forEach(([review, label]) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "button quiet";
      button.textContent = label;
      button.addEventListener("click", () => openReview(review));
      root.append(button);
    });
  }
  function collectValues() {
    const result = {};
    $$("#workflow-fields [name]").forEach(control => {
      result[control.name] = control.type === "checkbox" ? control.checked : control.value;
    });
    return result;
  }
  async function browsePath(kind, input, title) {
    try {
      const result = await post("/api/browse", { kind, current: input.value, title: `选择${title}` });
      if (result.path) input.value = result.path;
    } catch (error) { toast(error.message, true); }
  }
  async function previewWorkflow() {
    if (!state.active) return;
    try {
      const result = await post("/api/preview", { workflow: state.active.key, values: collectValues() });
      $("#preview-command").textContent = result.command;
      $("#preview-box").hidden = false;
    } catch (error) { toast(error.message, true); }
  }
  async function startWorkflow(event) {
    event.preventDefault();
    if (!state.active) return;
    const form = $("#workflow-form");
    if (!form.reportValidity()) return;
    try {
      const result = await post("/api/start", { workflow: state.active.key, values: collectValues() });
      state.lastStartedWorkflowKey = result.workflow_key || state.active.key;
      if (state.lastStartedWorkflowKey === "fund_pool") $("#show-fund-pool-report").hidden = true;
      toast(`${result.workflow} 已开始运行`);
      pollState();
    } catch (error) { toast(error.message, true); }
  }
  async function cancelTask() {
    try { await post("/api/cancel"); toast("已请求安全取消"); }
    catch (error) { toast(error.message, true); }
  }
  async function openReview(key) {
    try {
      const result = await post("/api/review", { key });
      toast(result.opened === "true" ? "审核页已在浏览器中打开" : `请手动打开：${result.url}`, result.opened !== "true");
    } catch (error) { toast(error.message, true); }
  }
  async function loadUnresolved() {
    const root = $("#unresolved-list");
    root.replaceChildren();
    try {
      const result = await api("/api/unresolved");
      if (!result.files.length) {
        const empty = document.createElement("p");
        empty.className = "empty-state";
        empty.textContent = "没有待处理的未识别文件。";
        root.append(empty);
        return;
      }
      result.files.forEach(item => {
        const row = document.createElement("div");
        row.className = "unresolved-row";
        [item.bank_name || "—", item.file_type || "—", item.path || item.filename || "—", item.reason || "自动解析未提取到交易"].forEach(value => {
          const cell = document.createElement("span");
          cell.textContent = value;
          row.append(cell);
        });
        root.append(row);
      });
    } catch (error) { toast(error.message, true); }
  }
  async function refreshFundPoolAvailability() {
    try {
      await api("/api/fund-pool");
      $("#show-fund-pool-report").hidden = false;
    } catch (_) {
      $("#show-fund-pool-report").hidden = true;
    }
  }
  async function openFundPoolDashboard() {
    try {
      state.fundPoolReport = await api("/api/fund-pool");
      state.fundPoolCurrency = state.fundPoolReport.currencies?.[0]?.currency || "";
      state.fundPoolTransactionPage = 1;
      renderFundPoolDashboard();
      showPage("fund_pool");
    } catch (error) { toast(error.message, true); }
  }
  function renderFundPoolDashboard() {
    const currencies = state.fundPoolReport?.currencies || [];
    const tabs = $("#fund-pool-currencies");
    tabs.replaceChildren();
    $("#fund-pool-empty").hidden = currencies.length > 0;
    $("#fund-pool-content").hidden = currencies.length === 0;
    currencies.forEach(item => {
      const tab = document.createElement("button");
      tab.type = "button";
      tab.className = `button ${item.currency === state.fundPoolCurrency ? "primary" : "secondary"}`;
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", String(item.currency === state.fundPoolCurrency));
      tab.textContent = item.currency;
      tab.addEventListener("click", () => {
        state.fundPoolCurrency = item.currency;
        state.fundPoolTransactionPage = 1;
        state.fundPoolRangeStart = 0;
        state.fundPoolRangeEnd = (item.daily_balances || []).length - 1;
        $("#fund-pool-month-filter").value = "";
        $("#fund-pool-inclusion-filter").value = "";
        $("#fund-pool-search").value = "";
        renderFundPoolDashboard();
      });
      tabs.append(tab);
    });
    const selected = currencies.find(item => item.currency === state.fundPoolCurrency);
    if (!selected) return;
    renderFundPoolKpis(selected);
    renderFundPoolChart(selected);
    renderFundPoolMonths(selected);
    renderFundPoolAccounts(selected);
    renderFundPoolTransactions(selected);
  }
  function renderFundPoolKpis(currencyData) {
    const months = currencyData.months || [];
    const totals = months.reduce((result, month) => ({
      inflow: result.inflow + Number(month.inflow || 0),
      outflow: result.outflow + Number(month.outflow || 0),
    }), { inflow: 0, outflow: 0 });
    const values = [
      ["初始余额 · 2015-01-01", currencyData.initial_balance],
      ["当前资金池余额", currencyData.closing_balance],
      ["累计流入", totals.inflow],
      ["累计流出", totals.outflow],
    ];
    const root = $("#fund-pool-kpis");
    root.replaceChildren();
    values.forEach(([label, value], index) => {
      const card = document.createElement("article");
      card.className = `fund-pool-kpi${index === 1 ? " current" : ""}`;
      const title = document.createElement("span");
      title.textContent = label;
      const amount = document.createElement("strong");
      amount.textContent = formatPoolAmount(value, currencyData.currency);
      card.append(title, amount);
      root.append(card);
    });
  }
  function renderFundPoolChart(currencyData) {
    const daily = currencyData.daily_balances || [];
    state.fundPoolDailyBalances = daily;
    if (!daily.length) {
      $("#fund-pool-balance-chart").replaceChildren();
      $("#fund-pool-navigator-chart").replaceChildren();
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = "没有每日余额数据，请重新运行个人资金池工作流生成看板数据。";
      $("#fund-pool-chart").append(empty);
      return;
    }
    const maxIndex = daily.length - 1;
    state.fundPoolRangeStart = 0;
    state.fundPoolRangeEnd = maxIndex;
    $("#fund-pool-range-start").max = String(maxIndex);
    $("#fund-pool-range-end").max = String(maxIndex);
    $("#fund-pool-range-start").value = "0";
    $("#fund-pool-range-end").value = String(maxIndex);
    $("#fund-pool-chart-caption").textContent = `${daily[0].date} 至 ${currencyData.as_of_date || daily[maxIndex].date} · 每日余额`;
    renderFundPoolRange();
    renderFundPoolNavigator();
  }
  function renderFundPoolRange() {
    const daily = state.fundPoolDailyBalances;
    if (!daily.length) return;
    const start = Math.max(0, Math.min(state.fundPoolRangeStart, daily.length - 1));
    const end = Math.max(start + 1, Math.min(state.fundPoolRangeEnd, daily.length - 1));
    const points = daily.slice(start, end + 1);
    const svg = $("#fund-pool-balance-chart");
    const svgNS = "http://www.w3.org/2000/svg";
    svg.replaceChildren();
    svg.setAttribute("viewBox", "0 0 1000 330");
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-label", `每日资金池余额，从 ${points[0].date} 到 ${points[points.length - 1].date}`);
    const add = (tag, attrs, label = "") => {
      const element = document.createElementNS(svgNS, tag);
      Object.entries(attrs).forEach(([key, value]) => element.setAttribute(key, String(value)));
      if (label) element.textContent = label;
      svg.append(element);
      return element;
    };
    const plot = { left: 82, right: 984, top: 20, bottom: 270 };
    const values = points.map(point => Number(point.balance || 0));
    let min = Math.min(...values), max = Math.max(...values);
    if (min === max) { const pad = Math.abs(min) * 0.05 || 1; min -= pad; max += pad; }
    else { const pad = (max - min) * 0.08; min -= pad; max += pad; }
    for (let tick = 0; tick <= 4; tick += 1) {
      const y = plot.bottom - tick / 4 * (plot.bottom - plot.top);
      const value = min + tick / 4 * (max - min);
      add("line", { x1: plot.left, y1: y, x2: plot.right, y2: y, class: "fund-pool-chart-grid" });
      add("text", { x: plot.left - 10, y: y + 4, "text-anchor": "end", class: "fund-pool-chart-label" }, formatPoolAmount(value, state.fundPoolCurrency));
    }
    const coords = points.map((point, index) => {
      const x = plot.left + (points.length === 1 ? 0 : index / (points.length - 1)) * (plot.right - plot.left);
      const y = plot.bottom - (Number(point.balance || 0) - min) / (max - min) * (plot.bottom - plot.top);
      return { x, y, point };
    });
    add("polyline", { points: coords.map(point => `${point.x},${point.y}`).join(" "), class: "fund-pool-balance-line" });
    const step = Math.max(1, Math.floor((points.length - 1) / 5));
    const ticks = [0, step, step * 2, step * 3, step * 4, points.length - 1]
      .filter((value, index, all) => value < points.length && all.indexOf(value) === index);
    ticks.forEach(index => {
      const point = coords[index];
      add("line", { x1: point.x, y1: plot.bottom, x2: point.x, y2: plot.bottom + 5, class: "fund-pool-chart-tick" });
      add("text", { x: point.x, y: 310, "text-anchor": index === 0 ? "start" : index === points.length - 1 ? "end" : "middle", class: "fund-pool-chart-label" }, point.point.date);
    });
    const selection = $("#fund-pool-navigator-selection");
    const left = start / Math.max(1, daily.length - 1) * 100;
    const width = (end - start) / Math.max(1, daily.length - 1) * 100;
    selection.style.left = `${left}%`;
    selection.style.width = `${Math.max(width, 0.5)}%`;
    $("#fund-pool-range-start").value = String(start);
    $("#fund-pool-range-end").value = String(end);
    $("#fund-pool-range-label").textContent = `${points[0].date} — ${points[points.length - 1].date}`;
  }
  function renderFundPoolNavigator() {
    const daily = state.fundPoolDailyBalances;
    if (!daily.length) return;
    const svg = $("#fund-pool-navigator-chart");
    const svgNS = "http://www.w3.org/2000/svg";
    svg.replaceChildren();
    svg.setAttribute("viewBox", "0 0 1000 70");
    svg.setAttribute("preserveAspectRatio", "none");
    const values = daily.map(item => Number(item.balance || 0));
    let min = Math.min(...values), max = Math.max(...values);
    if (min === max) max = min + 1;
    const points = values.map((value, index) => {
      const x = index / Math.max(1, values.length - 1) * 1000;
      const y = 64 - (value - min) / (max - min) * 56;
      return `${x},${y}`;
    }).join(" ");
    const line = document.createElementNS(svgNS, "polyline");
    line.setAttribute("points", points);
    line.setAttribute("class", "fund-pool-navigator-line");
    svg.append(line);
  }
  function updateFundPoolRange(event) {
    const last = Math.max(1, state.fundPoolDailyBalances.length - 1);
    let start = Number($("#fund-pool-range-start").value);
    let end = Number($("#fund-pool-range-end").value);
    if (start >= end) {
      if (event?.target?.id === "fund-pool-range-start") start = end - 1;
      else end = start + 1;
    }
    state.fundPoolRangeStart = Math.max(0, Math.min(start, last - 1));
    state.fundPoolRangeEnd = Math.max(state.fundPoolRangeStart + 1, Math.min(end, last));
    renderFundPoolRange();
  }
  function beginFundPoolNavigatorDrag(event) {
    if (!state.fundPoolDailyBalances.length) return;
    event.preventDefault();
    const handle = event.target.closest("[data-handle]")?.dataset.handle || "move";
    state.fundPoolRangeDrag = {
      handle,
      x: event.clientX,
      start: state.fundPoolRangeStart,
      end: state.fundPoolRangeEnd,
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function moveFundPoolNavigatorRange(event) {
    const drag = state.fundPoolRangeDrag;
    if (!drag) return;
    const track = $("#fund-pool-navigator-track").getBoundingClientRect();
    const delta = Math.round((event.clientX - drag.x) / Math.max(1, track.width) * (state.fundPoolDailyBalances.length - 1));
    const last = state.fundPoolDailyBalances.length - 1;
    if (drag.handle === "start") {
      state.fundPoolRangeStart = Math.max(0, Math.min(drag.end - 1, drag.start + delta));
    } else if (drag.handle === "end") {
      state.fundPoolRangeEnd = Math.min(last, Math.max(drag.start + 1, drag.end + delta));
    } else {
      const width = drag.end - drag.start;
      const start = Math.max(0, Math.min(last - width, drag.start + delta));
      state.fundPoolRangeStart = start;
      state.fundPoolRangeEnd = start + width;
    }
    renderFundPoolRange();
  }
  function renderFundPoolMonths(currencyData) {
    const months = currencyData.months || [];
    const body = $("#fund-pool-month-rows");
    body.replaceChildren();
    const monthFilter = $("#fund-pool-month-filter");
    const priorMonth = monthFilter.value;
    monthFilter.replaceChildren(new Option("全部月份", ""));
    months.forEach(month => monthFilter.append(new Option(month.month, month.month)));
    monthFilter.value = months.some(month => month.month === priorMonth) ? priorMonth : "";
    [...months].reverse().forEach(month => {
      const row = document.createElement("tr");
      row.className = monthFilter.value === month.month ? "selected" : "";
      row.tabIndex = 0;
      [month.month, formatPoolAmount(month.opening_balance, currencyData.currency), formatPoolAmount(month.inflow, currencyData.currency),
        formatPoolAmount(month.outflow, currencyData.currency), formatPoolAmount(month.net_flow, currencyData.currency),
        formatPoolAmount(month.closing_balance, currencyData.currency), `${month.included_transactions} / ${month.excluded_transactions}`]
        .forEach(value => { const cell = document.createElement("td"); cell.textContent = value; row.append(cell); });
      row.addEventListener("click", () => selectFundPoolMonth(month.month));
      row.addEventListener("keydown", event => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); selectFundPoolMonth(month.month); }
      });
      body.append(row);
    });
  }
  function renderFundPoolAccounts(currencyData) {
    const root = $("#fund-pool-account-balances");
    root.replaceChildren();
    const accounts = currencyData.start_balance_by_account || [];
    if (!accounts.length) {
      const empty = document.createElement("p"); empty.className = "empty-state"; empty.textContent = "没有账户流水记录。"; root.append(empty); return;
    }
    accounts.forEach(item => {
      const row = document.createElement("div"); row.className = "fund-pool-account-row";
      const name = document.createElement("span"); name.textContent = item.account || item.account_key || "银行账户";
      const balance = document.createElement("strong"); balance.textContent = formatPoolAmount(item.balance, currencyData.currency);
      const status = document.createElement("small");
      status.textContent = item.balance_found_on_start_date ? "基准日余额" : "缺少记录，按 0 计";
      row.append(name, balance, status); root.append(row);
    });
  }
  function renderFundPoolTransactions(currencyData) {
    const allRows = (state.fundPoolReport?.transactions || []).filter(row => row.currency === currencyData.currency);
    const month = $("#fund-pool-month-filter").value;
    const inclusion = $("#fund-pool-inclusion-filter").value;
    const query = $("#fund-pool-search").value.trim().toLocaleLowerCase();
    const filtered = allRows.filter(row => {
      if (month && row.month !== month) return false;
      if (inclusion === "included" && !row.pool_included) return false;
      if (inclusion === "excluded" && row.pool_included) return false;
      return !query || `${row.summary || ""} ${row.account || ""}`.toLocaleLowerCase().includes(query);
    }).sort((left, right) => right.transaction_date.localeCompare(left.transaction_date));
    const pageSize = 50;
    const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize));
    state.fundPoolTransactionPage = Math.min(state.fundPoolTransactionPage, pageCount);
    const start = (state.fundPoolTransactionPage - 1) * pageSize;
    const body = $("#fund-pool-transaction-rows");
    body.replaceChildren();
    filtered.slice(start, start + pageSize).forEach(item => {
      const row = document.createElement("tr");
      const date = document.createElement("td"); date.textContent = item.transaction_date || "—";
      const account = document.createElement("td"); account.textContent = item.account || item.account_key || "—";
      const summary = document.createElement("td"); summary.textContent = item.summary || "—";
      const amount = document.createElement("td"); amount.className = `pool-amount-${item.direction || "unknown"}`;
      const sign = item.direction === "inflow" ? "+" : item.direction === "outflow" ? "−" : "";
      amount.textContent = `${sign}${formatPoolAmount(item.amount, currencyData.currency)}`;
      const treatment = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = `fund-pool-row-status ${item.pool_included ? "included" : "excluded"}`;
      badge.textContent = item.pool_included ? "计入资金池" : "未计入资金池";
      const reason = document.createElement("small"); reason.textContent = item.pool_reason || item.excluded_reason || "—";
      treatment.append(badge, reason);
      row.append(date, account, summary, amount, treatment); body.append(row);
    });
    $("#fund-pool-page-info").textContent = filtered.length
      ? `第 ${state.fundPoolTransactionPage} / ${pageCount} 页 · 共 ${filtered.length} 条`
      : "没有匹配的流水";
    $("#fund-pool-prev").disabled = state.fundPoolTransactionPage <= 1;
    $("#fund-pool-next").disabled = state.fundPoolTransactionPage >= pageCount;
  }
  function selectFundPoolMonth(month) {
    $("#fund-pool-month-filter").value = month;
    state.fundPoolTransactionPage = 1;
    const currency = state.fundPoolReport?.currencies?.find(item => item.currency === state.fundPoolCurrency);
    if (currency) renderFundPoolTransactions(currency);
    $$("#fund-pool-month-rows tr").forEach(row => row.classList.toggle("selected", row.cells[0]?.textContent === month));
  }
  function formatAmount(value) {
    if (value === null || value === undefined || String(value).trim() === "") return "—";
    const amount = Number(String(value).replace(/,/g, ""));
    return Number.isFinite(amount)
      ? new Intl.NumberFormat("en-US", { useGrouping: true, minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(amount)
      : String(value);
  }
  function formatPoolAmount(value, currency) {
    const amount = Number(String(value ?? "").replace(/,/g, ""));
    const formatted = Number.isFinite(amount)
      ? formatAmount(amount)
      : "0.00";
    return `${formatted} ${currency || ""}`.trim();
  }
  async function loadConfig() {
    try {
      state.config = await api("/api/config");
      $("#config-path").value = state.config.config_path;
      renderConfig(state.config);
      $("#config-feedback").textContent = "";
    } catch (error) { toast(error.message, true); }
  }
  function renderConfig(config) {
    const root = $("#config-details");
    root.replaceChildren();
    const values = [
      ["项目根目录", config.project_root], ["本地环境文件", config.common_env_path], ["日志目录", config.logs_dir],
      ["CloudStation 根目录", config.cloudstation_root], ["Python", config.python_version],
      ["本地 AI 配置", config.ai_config], ["本地 AI 连接", config.ai_state],
    ];
    values.forEach(([label, value]) => {
      const item = document.createElement("div");
      item.className = "config-item";
      const title = document.createElement("span");
      title.textContent = label;
      const content = document.createElement("strong");
      content.textContent = value || "—";
      item.append(title, content);
      root.append(item);
    });
    $("#footer-ai").textContent = "本地 AI：按需连接 · 配置见 AI.env";
  }
  async function reloadConfig() {
    try {
      const config = await post("/api/config/reload", { path: $("#config-path").value.trim() });
      state.config = config;
      renderConfig(config);
      $("#config-feedback").textContent = "配置检查成功，工作台已重新加载安全默认值。";
      toast("配置已重新加载");
    } catch (error) {
      $("#config-feedback").textContent = error.message;
      toast(error.message, true);
    }
  }
  function renderState(current) {
    if (!current) return;
    const badge = $("#status-badge");
    badge.textContent = current.status;
    badge.classList.toggle("running", current.running);
    badge.classList.toggle("failed", current.status === "失败");
    $("#active-workflow").textContent = current.active_workflow || "尚未运行";
    $("#current-object").textContent = current.current_object || "—";
    $("#elapsed-time").textContent = formatElapsed(current.elapsed_seconds);
    $("#cancel-button").disabled = !current.running;
    $("#start-button").disabled = current.running;
    $$("#workflow-fields input, #workflow-fields select, #workflow-fields button").forEach(control => { control.disabled = current.running; });
    if (state.lastStartedWorkflowKey === "fund_pool" && !current.running) {
      if (current.status === "完成") $("#show-fund-pool-report").hidden = false;
      state.lastStartedWorkflowKey = "";
    }
    const bar = $("#progress-bar");
    if (current.running && !current.progress) {
      bar.classList.add("indeterminate");
      $("#progress-label").textContent = "处理中";
    } else if (current.progress) {
      bar.classList.remove("indeterminate");
      bar.style.width = `${Math.round(current.progress.current / current.progress.total * 100)}%`;
      $("#progress-label").textContent = `${current.progress.current} / ${current.progress.total}`;
    } else {
      bar.classList.remove("indeterminate");
      bar.style.width = current.status === "完成" ? "100%" : "0%";
      $("#progress-label").textContent = current.status === "完成" ? "已完成" : "等待开始";
    }
    current.logs.forEach(addLog);
    state.lastLogId = Math.max(state.lastLogId, current.last_log_id || 0);
  }
  function addLog(entry) {
    const root = $("#log-body");
    const line = document.createElement("div");
    line.className = `log-line ${entry.tag || "info"}`;
    line.textContent = `${entry.time}  ${entry.message}`;
    root.append(line);
    while (root.childElementCount > 30000) root.firstElementChild.remove();
    root.scrollTop = root.scrollHeight;
    state.logCount += 1;
    $("#log-count").textContent = String(state.logCount);
  }
  async function pollState() {
    try { renderState(await api(`/api/state?after=${state.lastLogId}`)); }
    catch (error) { if (!document.hidden) toast(error.message, true); }
  }
  function formatElapsed(value) {
    const total = Math.max(0, Math.floor(Number(value) || 0));
    const hours = String(Math.floor(total / 3600)).padStart(2, "0");
    const minutes = String(Math.floor(total % 3600 / 60)).padStart(2, "0");
    const seconds = String(total % 60).padStart(2, "0");
    return `${hours}:${minutes}:${seconds}`;
  }

  function bind() {
    const today = new Date();
    $("#bank-balances-date").value = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
    $("#bank-balances-form").addEventListener("submit", loadBankBalances);
    $$("[data-page]").forEach(button => button.addEventListener("click", () => showPage(button.dataset.page)));
    $("#browse-workflows").addEventListener("click", () => $("#workflow-section").scrollIntoView({ behavior: "smooth" }));
    $("#workflow-search").addEventListener("input", event => renderHome(event.target.value));
    $("#workflow-form").addEventListener("submit", startWorkflow);
    $("#preview-button").addEventListener("click", previewWorkflow);
    $("#cancel-button").addEventListener("click", cancelTask);
    $("#show-fund-pool-report").addEventListener("click", openFundPoolDashboard);
    $("#fund-pool-month-filter").addEventListener("change", () => {
      state.fundPoolTransactionPage = 1;
      $$("#fund-pool-month-rows tr").forEach(row => row.classList.toggle("selected", row.cells[0]?.textContent === $("#fund-pool-month-filter").value));
      const currency = state.fundPoolReport?.currencies?.find(item => item.currency === state.fundPoolCurrency);
      if (currency) renderFundPoolTransactions(currency);
    });
    $("#fund-pool-range-start").addEventListener("input", updateFundPoolRange);
    $("#fund-pool-range-end").addEventListener("input", updateFundPoolRange);
    const navigatorSelection = $("#fund-pool-navigator-selection");
    navigatorSelection.addEventListener("pointerdown", beginFundPoolNavigatorDrag);
    navigatorSelection.addEventListener("pointermove", moveFundPoolNavigatorRange);
    ["pointerup", "pointercancel", "lostpointercapture"].forEach(type => navigatorSelection.addEventListener(type, () => { state.fundPoolRangeDrag = null; }));
    $("#fund-pool-inclusion-filter").addEventListener("change", () => {
      state.fundPoolTransactionPage = 1;
      const currency = state.fundPoolReport?.currencies?.find(item => item.currency === state.fundPoolCurrency);
      if (currency) renderFundPoolTransactions(currency);
    });
    $("#fund-pool-search").addEventListener("input", () => {
      state.fundPoolTransactionPage = 1;
      const currency = state.fundPoolReport?.currencies?.find(item => item.currency === state.fundPoolCurrency);
      if (currency) renderFundPoolTransactions(currency);
    });
    $("#fund-pool-prev").addEventListener("click", () => {
      state.fundPoolTransactionPage = Math.max(1, state.fundPoolTransactionPage - 1);
      const currency = state.fundPoolReport?.currencies?.find(item => item.currency === state.fundPoolCurrency);
      if (currency) renderFundPoolTransactions(currency);
    });
    $("#fund-pool-next").addEventListener("click", () => {
      state.fundPoolTransactionPage += 1;
      const currency = state.fundPoolReport?.currencies?.find(item => item.currency === state.fundPoolCurrency);
      if (currency) renderFundPoolTransactions(currency);
    });
    $("#close-preview").addEventListener("click", () => { $("#preview-box").hidden = true; });
    $$('[data-review]').forEach(button => button.addEventListener("click", () => openReview(button.dataset.review)));
    $("#browse-config").addEventListener("click", async () => {
      const input = $("#config-path");
      try {
        const result = await post("/api/browse", { kind: "file", current: input.value, title: "选择主配置文件" });
        if (result.path) input.value = result.path;
      } catch (error) { toast(error.message, true); }
    });
    $("#reload-config").addEventListener("click", reloadConfig);
    $("#person-search").addEventListener("click", () => loadPersonFunds());
    $("#person-print").addEventListener("click", printPersonFunds);
    $("#person-name").addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); loadPersonFunds(); } });
    $("#person-sort").addEventListener("change", () => { if ($("#person-name").value.trim()) loadPersonFunds($("#person-name").value, false); });
    $("#person-exclude").addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); loadPersonFunds(); } });
    $("#close-evidence").addEventListener("click", () => { $("#person-evidence").close(); $("#evidence-image").removeAttribute("src"); $("#evidence-pdf").removeAttribute("src"); });
    $("#clear-log").addEventListener("click", async () => {
      try {
        await post("/api/logs/clear");
        $("#log-body").replaceChildren();
        state.logCount = 0;
        $("#log-count").textContent = "0";
        await pollState();
      } catch (error) { toast(error.message, true); }
    });
    $("#toggle-log").addEventListener("click", event => {
      const collapsed = $("#log-body").classList.toggle("collapsed");
      event.currentTarget.textContent = collapsed ? "+" : "−";
      event.currentTarget.setAttribute("aria-label", collapsed ? "展开日志" : "折叠日志");
    });
  }
  async function init() {
    if (!session) { toast("本地工作台会话无效，请从桌面控制窗重新启动。", true); return; }
    bind();
    await restorePersonHistory();
    try {
      const result = await api("/api/workflows");
      state.workflows = result.workflows;
      const cleanup = await api("/api/cleanup/targets");
      state.cleanupTargets = cleanup.targets;
      renderHome();
      await loadConfig();
      await pollState();
      state.timer = window.setInterval(pollState, 450);
    } catch (error) { toast(error.message, true); }
  }
  document.addEventListener("DOMContentLoaded", init);
})();
