/* ilearn · 原生 JS，无 CDN、无构建步骤。
   三件事：SSE 活动流、全局证据抽屉、各页面的取数与渲染。 */

(function () {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const page = document.body.dataset.page || "";

  // 开源仓库地址：限流弹窗与额度横幅里的「查看开源项目 / 自行部署」入口。
  const SELF_HOST_REPO = "https://github.com/creategithubcc/ilearn";
  const RATE_LIMIT_COOLDOWN_MS = 10 * 60 * 1000;
  const looksRateLimited = (s) =>
    /429|too many requests|rate[\s_-]?limit|concurrency|限流|并发上限/i.test(
      String(s || "")
    );

  // ---------------------------------------------------------------- 工具

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      ...opts,
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    });
    const ct = res.headers.get("content-type") || "";
    const isJson = ct.includes("application/json");
    const data = isJson ? await res.json().catch(() => ({})) : await res.text();
    // 额度 / 累计字符预算耗尽：无论 HTTP 状态，统一弹横幅并禁用输入框
    if (
      data &&
      typeof data === "object" &&
      (data.quota_exhausted || data.budget_exceeded)
    ) {
      showQuotaBanner(data);
    }
    // 网关限流（429）：弹窗说明原因，并提示可自行部署
    if (data && typeof data === "object" && data.rate_limited) {
      showRateLimitPopup(data.error);
    }
    if (!res.ok) {
      const msg = (data && data.error) || `${path} → HTTP ${res.status}`;
      if (!(data && data.rate_limited) && looksRateLimited(msg)) {
        showRateLimitPopup(msg);
      }
      throw new Error(msg);
    }
    return data;
  }

  // 额度耗尽横幅：提示已切到只读模式（数据仍可查看/导出），并禁用发送按钮
  function showQuotaBanner(d) {
    const msg =
      (d && d.error) ||
      "体验额度已用完，当前为只读模式：已有对话、报告、图谱和练习记录仍可查看、复制和导出；如需继续生成内容请自行部署（本项目已开源）。";
    let b = document.getElementById("quotaBanner");
    if (!b) {
      b = document.createElement("div");
      b.id = "quotaBanner";
      b.style.cssText =
        "position:fixed;left:50%;top:14px;transform:translateX(-50%);z-index:9999;" +
        "max-width:92vw;background:#7c2d12;color:#fff;padding:12px 16px;border-radius:10px;" +
        "box-shadow:0 6px 24px rgba(0,0,0,.35);font-size:14px;line-height:1.5;text-align:center;";
      document.body.appendChild(b);
    }
    b.textContent = "⚠️ " + msg;
    // 附带开源仓库入口：额度用完后用户最可能的下一步就是自行部署
    if (SELF_HOST_REPO && !b.querySelector("a")) {
      b.appendChild(document.createTextNode(" "));
      const a = document.createElement("a");
      a.href = SELF_HOST_REPO;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = "查看开源项目 / 部署方式";
      a.style.cssText = "color:#fff;text-decoration:underline;white-space:nowrap;";
      b.appendChild(a);
    }
    // 只禁用「输入 + 发送/提交」这一组：额度是按功能算的，一个功能用完
    // 不该把页面上的主按钮全锁死（其它功能还有额度），刷新也能恢复。
    const root = document.querySelector("main") || document.body;
    root
      .querySelectorAll(
        "textarea, button[type=submit], button.send, .btn-send, [data-send]"
      )
      .forEach((el) => (el.disabled = true));
  }

  // 网关限流弹窗：后台任务轮询/重试很频繁，10 分钟内只弹一次，避免刷屏。
  // 内容说清楚三件事：为什么慢/失败、系统会自动重试、可以自行部署绕开共享限制。
  function showRateLimitPopup(detail) {
    if (document.getElementById("rateLimitModal")) return;
    try {
      const at = Number(localStorage.getItem("ilearn.rateLimitAt") || 0);
      if (Date.now() - at < RATE_LIMIT_COOLDOWN_MS) return;
      localStorage.setItem("ilearn.rateLimitAt", String(Date.now()));
    } catch (_) {}

    const mask = document.createElement("div");
    mask.id = "rateLimitModal";
    mask.style.cssText =
      "position:fixed;inset:0;z-index:10000;background:rgba(0,0,0,.55);" +
      "display:flex;align-items:center;justify-content:center;padding:16px;";

    const card = document.createElement("div");
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-modal", "true");
    card.setAttribute("aria-label", "模型服务繁忙");
    card.style.cssText =
      "max-width:480px;width:100%;background:var(--card,#fff);color:var(--text,#111);" +
      "border:1px solid var(--border,rgba(0,0,0,.12));border-radius:14px;" +
      "box-shadow:0 24px 70px rgba(0,0,0,.35);padding:22px;line-height:1.65;font-size:14px;";

    const title = document.createElement("div");
    title.textContent = "⚠️ 模型服务繁忙（429 限流）";
    title.style.cssText = "font-size:17px;font-weight:700;margin-bottom:10px;";

    const body = document.createElement("div");
    body.textContent =
      "当前模型账号的并发或调用频率达到网关上限，部分功能会暂时变慢或失败。" +
      "后台任务已经改为排队重试，通常会自己恢复，稍等一会儿再试即可。";
    body.style.cssText = "margin-bottom:10px;";

    const tip = document.createElement("div");
    tip.textContent =
      "这是共享体验账号的限制。本项目已开源，你可以自行部署并使用自己的模型 Key，" +
      "不受共享额度与并发限制。";
    tip.style.cssText = "margin-bottom:14px;color:var(--muted,#666);";

    card.append(title, body, tip);

    if (detail) {
      const d = document.createElement("div");
      d.textContent = String(detail).slice(0, 180);
      d.style.cssText =
        "margin-bottom:14px;padding:8px 10px;border-radius:8px;background:var(--panel,#f5f6f8);" +
        "color:var(--muted,#666);font-size:12px;word-break:break-all;";
      card.appendChild(d);
    }

    const actions = document.createElement("div");
    actions.style.cssText = "display:flex;gap:10px;justify-content:flex-end;align-items:center;";
    if (SELF_HOST_REPO) {
      const a = document.createElement("a");
      a.href = SELF_HOST_REPO;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = "查看开源项目 / 部署方式";
      a.style.cssText = "color:var(--accent,#5b5bd6);text-decoration:none;margin-right:auto;";
      actions.appendChild(a);
    }
    function close() {
      mask.remove();
      document.removeEventListener("keydown", onEsc);
    }
    function onEsc(e) {
      if (e.key === "Escape") close();
    }
    const ok = document.createElement("button");
    ok.type = "button";
    ok.textContent = "知道了";
    ok.style.cssText =
      "padding:8px 18px;border-radius:8px;border:1px solid var(--border,rgba(0,0,0,.14));" +
      "background:var(--panel-2,#eef0f3);color:inherit;cursor:pointer;font-size:14px;";
    ok.addEventListener("click", close);
    actions.appendChild(ok);
    card.appendChild(actions);

    mask.addEventListener("click", (e) => {
      if (e.target === mask) close();
    });
    document.addEventListener("keydown", onEsc);
    mask.appendChild(card);
    document.body.appendChild(mask);
  }

  const post = (path, body) =>
    api(path, { method: "POST", body: JSON.stringify(body || {}) });
  const patch = (path, body) =>
    api(path, { method: "PATCH", body: JSON.stringify(body || {}) });

  // ---------------------------------------------------------------- 我的模型
  /* 用户自己的 base_url / api_key 只放浏览器 localStorage，后端不保存。
     每次请求用 X-Ilearn-LLM 头临时带过去（base64url(JSON)，兼容中文与特殊字符）；
     不走 URL/query —— Nginx 默认日志会记录完整请求行，密钥放那里会落盘。 */
  const USER_LLM_KEY = "ilearn.userLlm.v1";

  function readUserLlm() {
    try {
      const v = JSON.parse(localStorage.getItem(USER_LLM_KEY) || "null");
      return v && typeof v === "object" ? v : null;
    } catch (_) {
      return null;
    }
  }

  function userLlmHeader() {
    const v = readUserLlm();
    if (!v || !v.enabled || !v.base_url || !v.api_key) return null;
    try {
      const json = JSON.stringify({
        base_url: v.base_url,
        model: v.model || "",
        api_key: v.api_key,
      });
      const bytes = new TextEncoder().encode(json);
      let bin = "";
      for (const b of bytes) bin += String.fromCharCode(b);
      return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    } catch (_) {
      return null;
    }
  }

  // ---------------------------------------------------------------- 登录拦截
  /* 后端未登录时放行页面、拦截后台 /api（返回 401）。
     这里包一层全局 fetch 统一捕获 —— 不用改 api()，是因为还有几处直接调 fetch
     （流式回答、上传文件），只改 api() 会漏掉它们。
     策略：不自动弹窗（否则一进页面就被挡住，违背"允许看前端"），
     只提示一次 + 把顶栏登录按钮标出来，用户准备好了再点。 */
  const nativeFetch = window.fetch.bind(window);
  // 认证弹窗等少数请求走原始 fetch，也必须带同源凭据：
  // 后端对所有写请求强制校验 X-Ilearn-Requested（登录/注册/登出不能漏）。
  const rawFetch = (input, init = {}) => {
    const h = new Headers(init.headers || {});
    h.set("X-Ilearn-Requested", "1");
    return nativeFetch(input, { ...init, headers: h });
  };
  let authMode = "login";   // login | setup | register
  let authOpen = false;
  let authNotified = false;
  // 注册前必须在风险告知弹窗里明确确认；未确认时不允许进入注册表单或提交
  let riskAcknowledged = false;

  function openRiskNotice() {
    const m = $("#riskModal");
    if (!m) {
      // 理论上不会缺，兜底也要放行，避免按钮彻底失效
      riskAcknowledged = true;
      openAuth("register", "");
      return;
    }
    const auth = $("#authModal");
    if (auth) auth.hidden = true;
    riskAcknowledged = false;
    authOpen = true;
    m.hidden = false;
  }

  function closeRiskNotice() {
    const m = $("#riskModal");
    if (m) m.hidden = true;
  }

  function openAuth(mode, hint) {
    const m = $("#authModal");
    if (!m) return;
    authMode = mode || "login";
    // 注册入口必须先过风险告知；任何直接调用都绕不过
    if (authMode === "register" && !riskAcknowledged) {
      openRiskNotice();
      return;
    }
    const regMode = authMode === "register";
    $("#authForm").hidden = regMode;
    $("#regForm").hidden = !regMode;
    if (regMode) {
      $("#regRemain").textContent = "正在查询今日剩余名额…";
      $("#regHint").textContent = "";
      $("#regUser").value = "";
      $("#regPass").value = "";
      rawFetch("/api/auth/status")
        .then((r) => r.json())
        .then((d) => {
          if (d && d.registration_open) {
            $("#regRemain").textContent =
              `今日剩余注册名额：${d.register_remaining} / ${d.daily_register_limit}`;
          } else {
            $("#regRemain").textContent = "注册通道已关闭，请联系管理员。";
          }
        })
        .catch(() => ($("#regRemain").textContent = ""));
      authOpen = true;
      m.hidden = false;
      setTimeout(() => $("#regUser").focus(), 30);
      return;
    }
    $("#authTitle").textContent = authMode === "setup" ? "设置管理员密码" : "需要登录";
    $("#authDesc").textContent =
      authMode === "setup"
        ? "首次使用：请设置账号与密码（至少 8 位），设置后自动登录。"
        : "页面可以浏览，但调用后台功能需要登录。";
    $("#authSubmit").textContent = authMode === "setup" ? "设置并登录" : "登录";
    $("#authHint").textContent = hint || "";
    $("#authPass").value = "";
    // 远程部署时首个管理员需要初始化令牌；本机访问可以留空
    const tokenField = $("#initTokenField");
    if (tokenField) tokenField.hidden = authMode !== "setup";
    const tokenInput = $("#initToken");
    if (tokenInput) tokenInput.value = "";
    authOpen = true;
    m.hidden = false;
    setTimeout(() => $("#authPass").focus(), 30);
  }

  function closeAuth() {
    authOpen = false;
    riskAcknowledged = false;
    closeRiskNotice();
    const m = $("#authModal");
    if (m) m.hidden = true;
  }

  async function submitAuth() {
    const user = ($("#authUser") || {}).value || "";
    const pass = ($("#authPass") || {}).value || "";
    if (!pass) {
      $("#authHint").textContent = "请填密码";
      return;
    }
    const url = authMode === "setup" ? "/api/auth/init" : "/api/auth/login";
    const body =
      authMode === "setup"
        ? {
            username: user.trim(),
            password: pass,
            init_token: (($("#initToken") || {}).value || "").trim(),
          }
        : { username: user.trim(), password: pass };
    try {
      const res = await rawFetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok || !d.ok) {
        $("#authHint").textContent = d.error || `失败（HTTP ${res.status}）`;
        return;
      }
      closeAuth();
      location.reload();
    } catch (e) {
      $("#authHint").textContent = "请求失败：" + e.message;
    }
  }

  async function submitRegister() {
    const user = ($("#regUser") || {}).value || "";
    const pass = ($("#regPass") || {}).value || "";
    if (!riskAcknowledged) {
      openRiskNotice();
      return;
    }
    if (!user.trim() || !pass) {
      $("#regHint").textContent = "请填写账号和密码";
      return;
    }
    try {
      const res = await rawFetch("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: user.trim(),
          password: pass,
          risk_ack: true,
        }),
      });
      const d = await res.json().catch(() => ({}));
      if (d.quota_exhausted) return; // 已弹横幅
      if (!res.ok || !d.ok) {
        $("#regHint").textContent = d.error || `注册失败（HTTP ${res.status}）`;
        return;
      }
      closeAuth();
      location.reload();
    } catch (e) {
      $("#regHint").textContent = "请求失败：" + e.message;
    }
  }

  async function authModeFromStatus() {
    try {
      const r = await rawFetch("/api/auth/status");
      const d = await r.json();
      if (r.ok && d && d.initialized === false) return "setup";
    } catch (_) {}
    return "login";
  }

  /* 换账号 = 换人。上一段里留在浏览器本地的历史（面试记录、没做完的卷子、
     自己填的 API key、主题偏好）绝不能跟着下一个登录的人走 —— 之前就是这样
     蹿到一起的：同一台电脑换号登录，A 的面试复盘出现在 B 的页面上。
     这里记住"上次是谁"，一变就把 ilearn.* 清干净（外观偏好留着）。 */
  const LAST_USER = "ilearn.__lastUser";
  function wipeAccountStorage() {
    try {
      const keep = new Set(["ilearn.theme", "ilearn.sidebar", LAST_USER]);
      [localStorage, sessionStorage].forEach((st) => {
        Object.keys(st).forEach((k) => {
          if (k.startsWith("ilearn.") && !keep.has(k)) st.removeItem(k);
        });
      });
      document.cookie = "ilearn.topic=; path=/; max-age=0; samesite=lax";
    } catch (_) {}
  }
  function rememberUser(who) {
    try {
      const prev = localStorage.getItem(LAST_USER) || "";
      const cur = who || "";
      // prev 为空 = 还没有记录过是谁（第一次启用这个机制或新浏览器）：
      // 不能误清掉当前这场还没做完的面试，只记录下来。
      if (prev && prev !== cur) wipeAccountStorage();
      if (prev !== cur) localStorage.setItem(LAST_USER, cur);
    } catch (_) {}
  }

  async function refreshAuthButton() {
    const btn = $("#btnAuth");
    if (!btn) return;
    const acct = $("#accountInfo");
    let authed = false;
    let who = "";
    let known = false; // 请求成功才知道"现在是谁"；失败时不能当成"没人登录"去清数据
    let me = null;
    try {
      const r = await rawFetch("/api/auth/me");
      if (r.ok) {
        const d = await r.json();
        authed = !!d.authenticated;
        who = d.username || "";
        known = true;
        me = d;
      }
    } catch (_) {}
    if (known) rememberUser(authed ? who : "");
    btn.dataset.logged = authed ? "1" : "0";
    btn.textContent = authed ? "退出" : "登录";
    btn.title = authed
      ? `已登录：${who}，点击退出`
      : "未登录：可以浏览页面，但后台功能不可用";
    // 顶栏账号名 + 累计模型字符预算：让用户一眼看清「我是谁」「还剩多少额度」。
    // 之前只显示「退出」，用户根本不知道自己登录的是 alice 还是 bob。
    if (acct) {
      if (!authed || !me) {
        acct.hidden = true;
        return;
      }
      const exempt = !!me.quota_exempt;
      const budget = Number(me.char_budget) || 0;
      const used = Number(me.char_used) || 0;
      if (exempt || budget <= 0) {
        acct.hidden = false;
        acct.textContent = who;
        acct.title = `账号 ${who}：免额度账号，用量不受限制`;
      } else {
        const pct = Math.max(0, Math.min(100, Math.round(((budget - used) / budget) * 100)));
        acct.hidden = false;
        acct.textContent = pct > 0 ? `${who} · 剩 ${pct}%` : `${who} · 额度已用完`;
        acct.title =
          `账号 ${who}：累计已用 ${fmtChars(used)} / ${fmtChars(budget)} 字符` +
          `（≈ ${fmtChars(Math.round((budget - used) * 0.7))} token），剩余 ${pct}%`;
      }
    }
  }

  function bindAuthControls() {
    const btn = $("#btnAuth");
    const form = $("#authForm");
    const regForm = $("#regForm");
    const toggle = $("#authToggle");
    const regToggle = $("#regToggle");
    const riskAccept = $("#riskAccept");
    const riskCancel = $("#riskCancel");
    if (btn) {
      btn.addEventListener("click", async () => {
        if (btn.dataset.logged === "1") {
          try { await rawFetch("/api/auth/logout", { method: "POST" }); } catch (_) {}
          wipeAccountStorage(); // 退出即清本地历史，别留给下一个登录的人
          location.reload();
          return;
        }
        openAuth(await authModeFromStatus(), "");
      });
    }
    if (form) form.addEventListener("submit", (ev) => { ev.preventDefault(); submitAuth(); });
    if (regForm) regForm.addEventListener("submit", (ev) => { ev.preventDefault(); submitRegister(); });
    if (toggle) toggle.addEventListener("click", (ev) => { ev.preventDefault(); openRiskNotice(); });
    if (regToggle) regToggle.addEventListener("click", (ev) => { ev.preventDefault(); riskAcknowledged = false; openAuth("login", ""); });
    if (riskAccept) {
      riskAccept.addEventListener("click", (ev) => {
        ev.preventDefault();
        riskAcknowledged = true;
        closeRiskNotice();
        openAuth("register", "");
      });
    }
    if (riskCancel) {
      riskCancel.addEventListener("click", (ev) => {
        ev.preventDefault();
        riskAcknowledged = false;
        closeRiskNotice();
        openAuth("login", "");
      });
    }
  }

  window.fetch = async function (input, init) {
    const url = typeof input === "string" ? input : (input && input.url) || "";
    // 所有请求（含 api()、两处 SSE 流式、FormData 上传）统一带自定义头：
    // X-Ilearn-Requested 是 CSRF 同源凭据（跨站简单请求带不上自定义头），
    // X-Ilearn-LLM 只在用户启用了自己的模型时才出现。
    const h = new Headers((init && init.headers) || {});
    h.set("X-Ilearn-Requested", "1");
    const hdr = userLlmHeader();
    if (hdr) h.set("X-Ilearn-LLM", hdr);
    init = { ...(init || {}), headers: h };
    const res = await rawFetch(input, init);
    if (res.status === 401 && !authOpen) {
      const p = String(url).split("?")[0];
      if (!p.startsWith("/api/auth/")) {
        if (!authNotified) {
          authNotified = true;
          refreshAuthButton();
          if (typeof toast === "function") {
            toast("未登录：可以浏览页面，但后台功能不可用 —— 点右上角「登录」", "warn", 5200);
          }
        }
      }
    }
    return res;
  };

  bindAuthControls();
  const authReady = refreshAuthButton();

  /* 浏览器前进/后退会把整个页面从 bfcache 原样"解冻"回来：DOM 还在，
     但页面里在飞的 fetch/SSE 早就断了 —— 典型表现是回到面试页永远停在
     "思考中…"。任务状态现在都在服务端，直接重载一次拿到真实状态即可。 */
  window.addEventListener("pageshow", (ev) => {
    if (ev.persisted) location.reload();
  });

  // ---- 极简 Markdown 渲染 ----
  // 模型回答里带 ## / ** / - 这类标记，原来直接 esc() 显示，就变成"源码"糊在屏幕上。
  // 这里先转义再套格式（顺序不能反，否则模型输出的 HTML 会被当成标签执行）。
  // ---- KaTeX 异步加载 ----
  /* 公式渲染库必须异步、可失败、可换源：
     jsDelivr 在国内不少网络下会挂住几十秒甚至直接不通。只要它是同步 <script>，
     浏览器就会把后面的 app.js 一起卡住 —— 页面能画出来，但所有交互都没反应
     （正是"学习舱点了没回应"那种表现）。这里让它在后台加载，加载不到就算了，
     texToHtml 会退化成等宽原文，功能不受影响。 */
  const KATEX_SOURCES = [
    "https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.js",
    "https://unpkg.com/katex@0.16.9/dist/katex.min.js",
    "https://cdnjs.cloudflare.com/ajax/libs/KaTeX/0.16.9/katex.min.js",
  ];
  // 三个源发布的是同一份 katex@0.16.9 产物，SRI（sha384）相同：任一源被劫持
  // 换成别的脚本时，浏览器会因 integrity 不匹配直接拒绝执行，而不是以本站同源身份跑。
  const KATEX_SRI = "sha384-XjKyOOlGwcjNTAIQHIpgOno0Hl1YQqzUOEleOLALmuqehneUG+vnGctmUb0ZY0l8";
  function loadKatex(idx) {
    const i = idx || 0;
    if (window.katex || i >= KATEX_SOURCES.length) return;
    const s = document.createElement("script");
    s.src = KATEX_SOURCES[i];
    s.async = true;
    s.crossOrigin = "anonymous";
    s.integrity = KATEX_SRI;
    s.onload = () => {
      if (window.katex) {
        // 已渲染过的公式是等宽原文，不能自动替换；刷新一次就能拿到排版效果
        window.dispatchEvent(new CustomEvent("ilearn:katex-ready"));
      } else {
        loadKatex(i + 1);
      }
    };
    s.onerror = () => loadKatex(i + 1);
    document.head.appendChild(s);
  }
  loadKatex(0);

  // KaTeX 渲染成 HTML 字符串；CDN 没加载成功时退回等宽原文，至少能读。
  // 去掉输出里的换行：段落分支会把 \n 换成 <br>，插进公式的 <annotation>
  // 里就会把 TeX 源码打断。
  function texToHtml(tex, display) {
    const src = String(tex == null ? "" : tex).trim();
    if (!src) return "";
    if (window.katex && typeof window.katex.renderToString === "function") {
      try {
        const html = window.katex.renderToString(src, {
          displayMode: !!display,
          throwOnError: false,
          strict: false,
          trust: false,
        });
        return String(html).replace(/\n/g, "");
      } catch (_) { /* 落到下面的退化分支 */ }
    }
    return `<code class="math-raw">${esc(src)}</code>`;
  }

  // 公式占位符：先把 $...$ / $$...$$ 抽出来换成占位符，转义和 Markdown 规则
  // 跑完再塞回去。否则 LaTeX 里的 * _ \ 会被 Markdown 语法吃掉。
  const MATH_SLOT = "\u0000";

  function mdInline(s) {
    const slots = [];
    const withSlots = String(s == null ? "" : s)
      .replace(/\$\$([^$]+?)\$\$|\\\[([\s\S]+?)\\\]|\$([^$\n]+?)\$|\\\(([\s\S]+?)\\\)/g,
        (m, d1, d2, i1, i2) => {
          const display = d1 !== undefined || d2 !== undefined;
          const tex = [d1, d2, i1, i2].find((v) => v !== undefined) || "";
          // 行内 $...$ 两头带空格多半是货币写法（"$5 和 $10"），不当作公式
          if (!display && (/^\s/.test(tex) || /\s$/.test(tex))) return m;
          const html = texToHtml(tex, display);
          if (!html) return m;
          slots.push(html);
          return `${MATH_SLOT}M${slots.length - 1}${MATH_SLOT}`;
        });
    const html = esc(withSlots)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
    return html.replace(
      new RegExp(`${MATH_SLOT}M(\\d+)${MATH_SLOT}`, "g"),
      (_m, n) => slots[Number(n)] || ""
    );
  }

  function mdToHtml(text) {
    const lines = (text || "").replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      // 代码块：整段原样保留，内部不做行内解析
      if (/^\s*```/.test(line)) {
        const buf = [];
        i++;
        while (i < lines.length && !/^\s*```/.test(lines[i])) { buf.push(lines[i]); i++; }
        i++;
        out.push(`<pre class="md-pre"><code>${esc(buf.join("\n"))}</code></pre>`);
        continue;
      }
      // 独立成段的公式：$$...$$ 或 \[...\]，允许跨行。整块交给 KaTeX（display 模式），
      // 否则换行会被 <br> 打散，下划线和反斜杠也会被行内规则吃掉。
      const mt = line.trim();
      if (/^\$\$/.test(mt) || /^\\\[/.test(mt)) {
        const dollar = /^\$\$/.test(mt);
        const openRe = dollar ? /^\$\$/ : /^\\\[/;
        const closeRe = dollar ? /\$\$$/ : /\\\]$/;
        const start = i;
        let body = mt.replace(openRe, "");
        let closed = false;
        if (closeRe.test(body.trim())) {
          body = body.trim().replace(closeRe, "");
          closed = true;
        } else {
          i++;
          // 最多向下找 200 行：模型偶尔漏个收尾，别把后面整篇回答都吞进来
          let guard = 0;
          while (i < lines.length && guard++ < 200) {
            if (closeRe.test(lines[i].trim())) {
              body += "\n" + lines[i].trim().replace(closeRe, "");
              i++;
              closed = true;
              break;
            }
            body += "\n" + lines[i];
            i++;
          }
        }
        if (closed) {
          const html = texToHtml(body, true);
          if (html) out.push(`<div class="math-block">${html}</div>`);
          continue;
        }
        i = start; // 没有收尾符，按普通文本处理，别吞段落
      }

      const h = line.match(/^\s*(#{1,4})\s+(.*)$/);
      if (h) {
        const lvl = Math.min(4, h[1].length) + 2; // h3~h6，压住页面既有标题层级
        out.push(`<h${lvl} class="md-h">${mdInline(h[2])}</h${lvl}>`);
        i++;
        continue;
      }
      if (/^\s*[-*]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
          items.push(`<li>${mdInline(lines[i].replace(/^\s*[-*]\s+/, ""))}</li>`);
          i++;
        }
        out.push(`<ul class="md-ul">${items.join("")}</ul>`);
        continue;
      }
      if (/^\s*\d+[.)]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
          items.push(`<li>${mdInline(lines[i].replace(/^\s*\d+[.)]\s+/, ""))}</li>`);
          i++;
        }
        out.push(`<ol class="md-ol">${items.join("")}</ol>`);
        continue;
      }
      if (!line.trim()) { i++; continue; }
      const buf = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^\s*(```|#{1,4}\s|[-*]\s|\d+[.)]\s)/.test(lines[i])
      ) {
        buf.push(lines[i]);
        i++;
      }
      out.push(`<p class="md-p">${mdInline(buf.join("\n")).replace(/\n/g, "<br>")}</p>`);
    }
    return out.join("");
  }

  let toastTimer = null;
  /* kind: "" | ok | warn | err —— 用左侧圆点表意，不靠整块变色 */
  function toast(msg, kind = "", ms = 2600) {
    const el = $("#toast");
    if (!el) return;
    const slot = $("#toastMsg");
    if (slot) slot.textContent = msg;
    else el.textContent = msg;
    el.className = "toast" + (kind ? " " + kind : "");
    el.hidden = false;
    requestAnimationFrame(() => el.classList.add("is-on"));
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.classList.remove("is-on");
      setTimeout(() => (el.hidden = true), 200);
    }, ms);
  }

  const esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
    );

  // 数字 → 中文可读（预算/字符数展示用）：大数折成 万 / 亿
  const fmtChars = (n) => {
    n = Number(n) || 0;
    if (n >= 1e8) return (n / 1e8).toFixed(1) + "亿";
    if (n >= 1e4) return (n / 1e4).toFixed(1) + "万";
    return String(Math.round(n));
  };

  // ---------------------------------------------------------------- 主题选择

  const TOPIC_KEY = "ilearn.topic";      // localStorage 备用
  const TOPIC_COOKIE = "ilearn.topic";   // cookie：服务端渲染时据此选中，换页面不丢

  function currentTopic() {
    const sel = $("#topicSelect");
    if (sel) return sel.value || "";
    const c = document.cookie.split("; ").reduce((a, s) => {
      const p = s.split("=");
      a[p[0]] = p[1];
      return a;
    }, {});
    return c[TOPIC_COOKIE] || localStorage.getItem(TOPIC_KEY) || "";
  }

  /* 主题记忆写两份：cookie 给服务端（首屏就选中 + 跨页面一致），localStorage 兜底 */
  function setTopicPref(id) {
    document.cookie = `${TOPIC_COOKIE}=${id || ""}; path=/; max-age=31536000; samesite=lax`;
    try {
      if (id) localStorage.setItem(TOPIC_KEY, id);
      else localStorage.removeItem(TOPIC_KEY);
    } catch (_) {}
  }

  function adoptTopic(t) {
    if (!t || !t.topic_id) return;
    const sel = $("#topicSelect");
    if (sel) {
      if (![...sel.options].some((o) => o.value === t.topic_id)) {
        const op = document.createElement("option");
        op.value = t.topic_id;
        op.textContent = t.name;
        sel.appendChild(op);
      }
      sel.value = t.topic_id;
    }
    setTopicPref(t.topic_id);
  }

  function initTopicSelect() {
    const sel = $("#topicSelect");
    if (!sel) return;
    sel.addEventListener("change", () => {
      setTopicPref(sel.value);
      if (typeof window.__onTopicChange === "function") window.__onTopicChange(sel.value);
    });
    // 新建主题后要能看到 → 每次进入页面刷新一次列表（保留当前选中）
    api("/api/topics")
      .then((d) => {
        const topics = d.topics || [];
        const keep = sel.value || currentTopic();
        sel.innerHTML =
          '<option value="">（未选择）</option>' +
          topics.map((t) => `<option value="${esc(t.id)}">${esc(t.name)}</option>`).join("");
        if (keep) {
          sel.value = keep;
        } else if (topics.length === 1) {
          // 只有一个主题却没选中过（比如换了访问地址导致本地偏好丢失）→ 自动选中，避免整页空白
          sel.value = topics[0].id;
          setTopicPref(topics[0].id);
          if (typeof window.__onTopicChange === "function") window.__onTopicChange(topics[0].id);
        } else {
          sel.value = "";
        }
      })
      .catch(() => {});
  }

  // ---------------------------------------------------------------- SSE 活动流
  // （顶栏已去掉「后台任务」显示，SSE 不再连接；事件仍落库，/api/events 可查）

  // ---------------------------------------------------------------- 引擎状态
  // （同上：状态显示已按需求移除，引擎照常在后台工作）

  // ---------------------------------------------------------------- 页面：今日

  // 今日计划由总览页 initDashboard 渲染；原 initToday 从未被调用，已移除。

  // ---------------------------------------------------------------- 页面：学习舱

  function initStudy() {
    const log = $("#chatLog");
    if (!log) return;
    let mode = "deep";

    // 学习舱不是自由聊天：没有主题就不许开口。
    // 想随便问点什么请去「对话」页 —— 那边才是通用聊天（多会话 + 长记忆）。
    const formEl = $("#chatForm");
    const sendBtn = formEl ? formEl.querySelector("button[type=submit]") : null;
    function syncTopicGate() {
      const has = !!currentTopic();
      if (sendBtn) sendBtn.disabled = !has;
      const inp = $("#chatInput");
      if (inp) {
        inp.placeholder = has
          ? "围绕当前主题追问（更自由的聊天请去「对话」页）"
          : "学习舱需要一个主题：先在顶部选一个，或去「学新主题」新建";
      }
    }
    syncTopicGate();

    $$(".seg-btn[data-mode]").forEach((b) =>
      b.addEventListener("click", () => {
        $$(".seg-btn[data-mode]").forEach((x) => x.classList.remove("is-on"));
        b.classList.add("is-on");
        mode = b.dataset.mode;
        const inp = $("#chatInput");
        if (inp)
          inp.placeholder =
            mode === "quick"
              ? "快问：3 句 120 字内直接给结论，不铺垫"
              : "深讲：结论 → 机制 → 证据 → 边界，完整讲透";
      })
    );

    function push(role, html) {
      const div = document.createElement("div");
      div.className = "msg";
      div.innerHTML =
        role === "user"
          ? `<div class="msg-user">你：${html}</div>`
          : `<div class="msg-answer"><div class="answer-body">${html}</div></div>`;
      log.appendChild(div);
      log.scrollTop = log.scrollHeight;
      return div;
    }

    // 始终把正文渲染进 .answer-body（不是覆盖整个 .msg）：
    // 否则 .msg-answer / .answer-body 的排版样式会失效，长文本就变成一条往右延伸。
    function renderInto(msgEl, html) {
      const box = msgEl.querySelector(".answer-body") || msgEl;
      box.innerHTML = html;
      return box;
    }

    // ---- 系统性学习：按队列逐个讲术语 → 用户追问 → 点「下一个」讲下一个 ----
    // 队列来自 planner（按地图优先级排的未掌握概念）。
    // 讲一个词时开启多轮上下文：用户的追问（"那 K 和 V 的关系是？"）会带上前文一起问，
    // 模型顺着当前这个词往下讲；用户没问题了点「下一个」，这个词出队、上下文清空、开讲下一个。
    // lessonQueue = 还没讲的（不含正在讲的 curTerm）——“下一个”永远取队首，
    // 不会再出现「点下一个又讲回同一个词 / 点了没反应」。
    let lessonQueue = [];
    let lessonDone = [];
    let curTerm = ""; // 当前讲的术语
    let history = []; // 当前术语内的多轮上下文
    let planInfo = null; // 课程计划（第几天 / 共几天 / 题量 / 100 分制得分）
    const termMeta = {}; // 术语名 → 一句话说明（当前词已出队，开讲标题要靠它）
    let queueExpanded = false; // 术语队列是否展开（默认折叠，只露附近几个）
    let queueError = ""; // 拉课程计划失败的原因（显示在空白区，不再静默吞掉）
    // 四档自报对应的讲法（后端 tutor.study_messages 按同一套档位换提示词）
    const STATE_STYLE = {
      0: "补丁短讲（你说没听过）",
      1: "90 秒 primer（听过但讲不清）",
      2: "机制与边界（你说能讲清）",
      3: "直接给案例检验（你说能应用）",
    };

    // 队列取自「课程计划」：今天的概念排在最前，后面几天的接在后面。
    // 只用"今天"的话，10 分钟预算下一天只有 1 个概念，点"下一个"立刻就没了。
    async function loadQueue() {
      queueError = "";
      try {
        const d = await api(`/api/plan?topic_id=${currentTopic()}`);
        planInfo = d;
        const days = d.days || [];
        const all = [];
        // 今天所在的那天排前面，其余按天序接上
        const todayIdx = (d.today || {}).day || 1;
        const ordered = days
          .slice(todayIdx - 1)
          .concat(days.slice(0, todayIdx - 1));
        ordered.forEach((day) =>
          (day.concepts || []).forEach((c) => {
            if (!c.done && !all.some((x) => x.name === c.name)) all.push(c);
          })
        );
        all.forEach((c) => {
          termMeta[c.name] = c.one_line || "";
        });
        // 讲过的（含正在讲的）不再排在队列里
        lessonQueue = all.filter(
          (c) => !lessonDone.includes(c.name) && c.name !== curTerm
        );
      } catch (e) {
        planInfo = null;
        lessonQueue = [];
        // 以前这里静默吞掉：主题不属于当前账号 / 接口 500 时页面只是空白，
        // 用户看到的就是"学习舱一直没反应"。把原因留在界面上。
        queueError = (e && e.message) || "读取学习计划失败";
      }
      renderQueue();
    }

    function renderQueue() {
      const card = $("#nextLessonCard");
      if (!card) return;
      const nxt = lessonQueue[0]; // 真正的下一个（curTerm 不在队列里）
      if (!curTerm && !nxt && !lessonDone.length) {
        card.hidden = true;
        return;
      }
      card.hidden = false;
      const p = planInfo || {};
      const total = lessonQueue.length + lessonDone.length + (curTerm ? 1 : 0);
      $("#lessonProgress").textContent = p.total_days
        ? `第 ${(p.today || {}).day || 1}/${p.total_days} 天（还剩 ${p.remaining_days || 0} 天）· 今天 ${total} 个术语 · ${p.daily_questions || 0} 道题 · 专业度 ${p.score || 0}/100`
        : `今日待学 ${lessonQueue.length}/${total} 个术语`;
      $("#nextLessonName").textContent = curTerm
        ? `正在讲：${curTerm}`
        : nxt
          ? `下一个：${nxt.name}`
          : "今天的概念都讲完了";
      // 自报档位决定讲法：把这件事写在界面上，否则用户永远不知道那四个按钮有什么用
      const styleHint =
        nxt && nxt.self_state != null ? STATE_STYLE[nxt.self_state] || "" : "";
      $("#nextLessonLine").textContent =
        (nxt
          ? nxt.one_line || ""
          : curTerm
            ? "还有疑问就继续问，没问题了点「下一个」"
            : "去「练习」把今天这几道题做掉，掌握度上去后天数会减少") +
        (styleHint ? `　·　讲法：${styleHint}` : "");

      const btn = $("#btnLearnNext");
      if (btn) {
        btn.textContent = nxt
          ? `下一个：${nxt.name} →`
          : curTerm
            ? "讲完了 ✓"
            : "下一个 →";
        btn.disabled = !nxt && !curTerm;
      }

      const box = $("#lessonQueue");
      if (!box) return;
      // 已讲过的：随时可以点回去接着问，不影响队列顺序
      const doneChips = lessonDone.map(
        (n) =>
          `<span class="lesson-chip is-done${n === curTerm ? " is-cur" : ""}" data-review="${esc(n)}" title="回到「${esc(n)}」接着问">✓ ${esc(n)}</span>`
      );
      const curChip =
        curTerm && !lessonDone.includes(curTerm)
          ? `<span class="lesson-chip is-cur" data-review="${esc(curTerm)}" title="正在讲">● ${esc(curTerm)}</span>`
          : "";
      // 还没轮到的：锁住 —— 只能一个个学，学完点「下一个」才解锁下一个
      const lockChips = lessonQueue.map(
        (l) =>
          `<span class="lesson-chip is-locked" data-locked="${esc(l.name)}" title="按顺序学：学完前面的点「下一个」才到它">○ ${esc(l.name)}</span>`
      );

      // 几十个术语全铺开会把页面撑爆：默认只露最近讲过的 3 个 + 紧接着的 2 个
      const VIS_DONE = 3;
      const VIS_NEXT = 2;
      const headDone = doneChips.slice(-VIS_DONE); // 最近讲过的
      const headNext = lockChips.slice(0, VIS_NEXT);
      const hiddenCount =
        doneChips.length -
        headDone.length +
        Math.max(0, lockChips.length - headNext.length);
      const chips = queueExpanded
        ? [...doneChips, ...(curChip ? [curChip] : []), ...lockChips]
        : [...headDone, ...(curChip ? [curChip] : []), ...headNext];
      box.innerHTML =
        chips.join("") +
        (hiddenCount > 0 || queueExpanded
          ? `<span class="lesson-chip lesson-toggle" data-toggle-queue>${
              queueExpanded ? "收起 ▴" : `展开全部（还有 ${hiddenCount} 个）▾`
            }</span>`
          : "");
      const tg = box.querySelector("[data-toggle-queue]");
      if (tg)
        tg.addEventListener("click", () => {
          queueExpanded = !queueExpanded;
          renderQueue();
        });
      $$("[data-review]", box).forEach((c) =>
        c.addEventListener("click", () => reviewTerm(c.dataset.review))
      );
      $$("[data-locked]", box).forEach((c) =>
        c.addEventListener("click", () =>
          toast(
            `按顺序学：先学完「${curTerm || "当前术语"}」再点「下一个」，才轮到「${c.dataset.locked}」`,
            "warn",
            3400
          )
        )
      );
    }

    const isOpening = (t) =>
      /^(讲一下术语「|接着往下讲术语「|用 3 句话（不超过 120 字）讲清术语「)/.test(
        (t || "").trim()
      );

    // 每个术语一个对话窗口：只渲染「当前术语」的消息，切词 = 换窗口
    function renderLog() {
      const msgs = history.filter((h) => (h.term || "") === curTerm);
      log.innerHTML = "";
      if (curTerm) {
        const head = document.createElement("div");
        head.className = "msg";
        head.innerHTML = `<div class="msg-lesson"><svg class="icon"><use href="#i-study"/></svg> 术语 ${
          lessonDone.indexOf(curTerm) >= 0
            ? lessonDone.indexOf(curTerm) + 1
            : lessonDone.length + 1
        } · ${esc(curTerm)}：${esc(termMeta[curTerm] || "开始讲")}</div>`;
        log.appendChild(head);
      }
      msgs.forEach((m) => {
        const div = document.createElement("div");
        div.className = "msg";
        if (m.role === "assistant") {
          const note = m.truncated
            ? '<div class="muted small">（切换页面时生成中断，以上为已保留的内容）</div>'
            : m.stopped
              ? '<div class="muted small">（已停止生成）</div>'
              : "";
          div.innerHTML = `<div class="msg-answer"><div class="answer-body">${mdToHtml(
            m.content
          )}${note}</div></div>`;
        } else if (isOpening(m.content)) {
          // 开讲话术不显示成"你：…"，标题已经在上面了
          return;
        } else {
          div.innerHTML = `<div class="msg-user">你：${esc(m.content)}</div>`;
        }
        log.appendChild(div);
      });
      if (!msgs.length) {
        const tip = document.createElement("div");
        tip.className = "msg";
        let why;
        if (queueError) {
          why = `读取学习计划失败：${esc(queueError)}（先确认右上角已登录，且顶部选中的主题是自己的）`;
        } else if (!currentTopic()) {
          why = "还没有选中主题：在顶部「主题」里选一个，或先去「学新主题」建一个。";
        } else if (curTerm) {
          why = "还没开始讲，稍等一下或直接在下面提问。";
        } else if (!lessonDone.length && !lessonQueue.length) {
          why = "这个主题还没有可讲的概念：等建图完成，或去「学新主题」重新生成一张地图。";
        } else {
          why = "选一个术语开始学。";
        }
        tip.innerHTML = `<div class="muted small">${why}</div>`;
        log.appendChild(tip);
      }
      log.scrollTop = log.scrollHeight;
    }

    // 回到已经讲过的术语接着问：切回它的窗口，不动队列顺序
    // （"下一个"依然指向下一个没讲过的术语，不会跳步）
    function reviewTerm(name) {
      if (!name || name === curTerm) return;
      // 讲过的就算学过：切走之前先把当前术语记进已讲，
      // 否则切回来它会变回"未学习"（还留在待讲队列里）
      if (curTerm && !lessonDone.includes(curTerm)) lessonDone.push(curTerm);
      curTerm = name;
      saveProgress();
      renderQueue();
      renderLog(); // 换窗口：只剩这个术语的问答
      const nxt = lessonQueue[0];
      toast(
        `已切到「${name}」的对话（${history.filter((h) => h.term === name).length} 条历史），可以直接追问；点「下一个」${
          nxt ? `开「${nxt.name}」的新对话` : "收尾"
        }`,
        "ok",
        3200
      );
    }

    // 每个术语一条独立上下文：只带「这个术语」的多轮问答，不带别的词的内容。
    // 只额外加一行学习路线（术语名），让模型知道讲到哪了、能和前面的词建立联系，
    // 但不把别人的对话混进来 —— 换词就是换上下文。
    function buildStudyHistory() {
      const out = [];
      const prior = lessonDone.filter((t) => t !== curTerm);
      if (prior.length) {
        out.push({
          role: "user",
          content: `我们在按顺序学习，前面已经讲过：${prior.join("、")}。现在只围绕「${curTerm}」这一个问题回答。`,
        });
        out.push({ role: "assistant", content: "好的，我只围绕当前这个术语讲。" });
      }
      history
        .filter((h) => (h.term || "") === curTerm)
        // 开讲/续讲话术只是指令，不是用户真正的追问，别塞进模型上下文
        .filter((h) => !(h.role === "user" && isOpening(h.content)))
        .slice(-8)
        .forEach((h) => out.push({ role: h.role, content: h.content }));
      return out;
    }

    function startTerm(name, oneLine) {
      curTerm = name;
      // 不清 history：每个词的多轮按 term 过滤，前情摘要也要靠前面那些词的消息
      lessonQueue = lessonQueue.filter((l) => l.name !== name);
      saveProgress(); // 当前术语落库：刷新/切页面回来还在讲这个词
      renderQueue();
      renderLog(); // 开新窗口：聊天区只剩这个术语
      // 开讲的问法也要跟着模式走：快问模式就别发"按五个结构讲"这种长要求，
      // 否则模型的系统约束被用户提示盖过去，快问照样输出一大堆。
      const done = lessonDone.filter((t) => t !== name);
      const link = done.length
        ? `我们已经讲过 ${done.slice(-4).join("、")}；开头先用一两句说清它和这些已讲内容的先后/依赖关系，再展开。`
        : "";
      const q =
        mode === "quick"
          ? `用 3 句话（不超过 120 字）讲清术语「${name}」：它是什么、一个例子、一条边界。${link}`
          : oneLine
            ? `接着往下讲术语「${name}」（${oneLine}）。${link}用 Markdown 排版，按小节讲：一句话结论 → 机制 → 关键证据或数字 → 边界与反例 → 一个能检验理解的问题。`
            : `接着往下讲术语「${name}」。${link}用 Markdown 排版，按小节讲：一句话结论 → 机制 → 关键证据或数字 → 边界与反例 → 一个能检验理解的问题。`;
      $("#chatInput").value = q;
      $("#chatForm").requestSubmit();
    }

    // 点「下一个」：当前词讲完了 → 记进已讲 → 讲队列里的下一个。
    // 队列空了会重新拉一次（练习后掌握度上去，队列会变），仍空才提示收尾。
    async function nextTerm() {
      if (curTerm && !lessonDone.includes(curTerm)) lessonDone.push(curTerm);
      const prev = curTerm;
      curTerm = "";
      lessonQueue = lessonQueue.filter((l) => l.name !== prev);
      await saveProgress();
      if (!lessonQueue.length) await loadQueue();
      const nxt = lessonQueue[0];
      renderQueue();
      if (nxt) {
        startTerm(nxt.name, nxt.one_line);
        return;
      }
      toast(
        lessonDone.length
          ? "这个主题的概念都讲完了，去「练习」做题验证掌握度"
          : "还没有可讲的概念：先去「学新主题」建一张地图",
        "ok"
      );
    }

    const btnLearn = $("#btnLearnNext");
    if (btnLearn) btnLearn.addEventListener("click", () => nextTerm());

    // ---- 停止生成 ----
    // 光 abort 本地 fetch 不够：服务端还在跑，token 照样烧。
    // 所以配上 POST /api/stop，服务端流式循环查到就收手。
    let stopCtl = null; // { rid, ac }
    const btnStop = $("#btnStopStudy");
    const setStopping = (on) => {
      if (btnStop) btnStop.hidden = !on;
      const sb = $("#chatForm button[type=submit]");
      // 停完不能把"没主题时禁用的发送按钮"顺手放开
      if (sb) sb.disabled = !!on || !currentTopic();
    };
    if (btnStop)
      btnStop.addEventListener("click", () => {
        if (!stopCtl) return;
        post("/api/stop", { request_id: stopCtl.rid }).catch(() => {});
        stopCtl.ac.abort();
      });

    window.__onTopicChange = async () => {
      booted = true; // 接管初始化：下面的定时 init 不要再跑一遍
      syncTopicGate(); // 换/清空主题后，输入框能不能用跟着变
      // 换主题先把上一场还在跑的流停掉：否则旧主题的 SSE 还在往已被清空的聊天区
      // 写数据，快速连点几次切换就叠成好几个并发流，页面卡死、消息串味。
      if (stopCtl) {
        post("/api/stop", { request_id: stopCtl.rid }).catch(() => {});
        stopCtl.ac.abort();
        stopCtl = null;
        setStopping(false);
      }
      curTerm = "";
      history = [];
      lessonDone = [];
      log.innerHTML = "";
      const had = await loadHistory(); // 后端恢复：消息 + 学到哪个词 + 讲过哪些
      await loadQueue();
      if (needsResume()) {
        resumeTerm(); // 上次讲一半被切走：回来自动接着讲完
        return;
      }
      renderQueue();
      renderLog();
      if (had === 0 && lessonQueue[0]) {
        startTerm(lessonQueue[0].name, lessonQueue[0].one_line);
      }
    };

    // ---- 学习记录留存：每个主题一个学习舱会话，刷新/切页回来接着学 ----
    let studyConvId = null;

    // 页面只初始化一次：主题下拉的"自动选中"会触发 __onTopicChange 完整初始化，
    // 400ms 的定时初始化必须让位，否则会重复开讲、消息重复入队（浪费 dialogue 额度）
    let booted = false;

    // 已讲过的术语本地兜底一份（真正以库里的进度为准）
    const DONE_KEY = "ilearn.study.done.";
    const loadDone = () => {
      try {
        const raw = localStorage.getItem(DONE_KEY + currentTopic());
        lessonDone = raw ? JSON.parse(raw) : [];
      } catch (_) {
        lessonDone = [];
      }
    };

    async function loadHistory() {
      const topic = currentTopic();
      if (!topic) return 0;
      try {
        const d = await post("/api/study/session", { topic_id: topic });
        studyConvId = d.conversation_id;
        // 进度从库里恢复：正在讲哪个词、讲过哪些 —— 切页面回来接着学
        curTerm = d.cur_term || "";
        lessonDone = Array.isArray(d.done_terms) ? d.done_terms.slice() : [];
        if (!lessonDone.length) loadDone(); // 老数据兜底（此前存在 localStorage）
        const msgs = d.messages || [];
        // 只把消息拉进 history（每个词一段，带 term）；渲染交给 renderLog，
        // 它只画当前术语那一段 —— 每个词一个独立窗口
        msgs.forEach((m) =>
          history.push({
            role: m.role,
            content: m.content,
            term: m.term || "",
            truncated: !!m.truncated,
            stopped: !!m.stopped,
          })
        );
        return msgs.length;
      } catch (_) {
        return 0;
      }
    }

    // 会话 id 没拿到（首次请求失败等）时补一次，保证服务端能落库
    async function ensureConv() {
      if (studyConvId || !currentTopic()) return;
      try {
        const d = await post("/api/study/session", { topic_id: currentTopic() });
        studyConvId = d.conversation_id;
      } catch (_) {}
    }

    // 当前术语讲完了吗：没有一条「完整」的 assistant 回答就算没讲完。
    // 切页面会掐断流式输出，服务端把已生成的部分标成 truncated 存下来；
    // 回来靠这个判断自动续讲，而不是卡在「有进度但没内容、也不再开讲」。
    function needsResume() {
      if (!curTerm) return false;
      return !history.some(
        (h) => (h.term || "") === curTerm && h.role === "assistant" && !h.truncated
      );
    }

    function resumeTerm() {
      const partial = history.some(
        (h) => (h.term || "") === curTerm && h.role === "assistant" && h.truncated
      );
      const q = partial
        ? `接着往下讲术语「${curTerm}」：刚才讲到一半被打断了，从中断处接着讲完，不要重复已经讲过的内容，也不要重新开头。`
        : `接着往下讲术语「${curTerm}」：用 Markdown 排版，按小节讲：一句话结论 → 机制 → 关键证据或数字 → 边界与反例 → 一个能检验理解的问题。`;
      renderQueue();
      renderLog();
      $("#chatInput").value = q;
      $("#chatForm").requestSubmit();
    }

    // 进度落库（localStorage 只作离线兜底）
    async function saveProgress() {
      try {
        localStorage.setItem(DONE_KEY + currentTopic(), JSON.stringify(lessonDone));
      } catch (_) {}
      const topic = currentTopic();
      if (!topic) return;
      try {
        await post("/api/study/progress", {
          topic_id: topic,
          cur_term: curTerm,
          done_terms: lessonDone,
          replace_done: true,
          conversation_id: studyConvId || undefined,
        });
      } catch (_) {}
    }

    // 问答改由 /api/chat/stream 在服务端成对落库（含切页面中断时的残段）。
    // 前端不再单独 persist：切页面时 JS 会被直接销毁，写了也来不及。

    // 导出本主题的问答为 Markdown（按术语分段 + 学习进度）
    const btnExport = $("#btnExportStudy");
    if (btnExport)
      btnExport.addEventListener("click", async () => {
        const topic = currentTopic();
        if (!topic) return toast("先选一个主题", "warn");
        try {
          const res = await fetch(
            `/api/study/export?topic_id=${encodeURIComponent(topic)}`
          );
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const md = await res.text();
          const sel = $("#topicSelect");
          const tname =
            (sel && sel.selectedOptions && sel.selectedOptions[0]
              ? sel.selectedOptions[0].textContent
              : "") || "学习记录";
          const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = `学习舱问答-${tname}.md`;
          document.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 2000);
          toast("已导出 Markdown", "ok");
        } catch (e) {
          toast("导出失败：" + e.message, "err");
        }
      });

    const btnClear = $("#btnClearStudy");
    if (btnClear)
      btnClear.addEventListener("click", async () => {
        const topic = currentTopic();
        if (!topic) return toast("先选一个主题");
        if (!confirm("清空本主题在学习舱的全部问答记录？此操作不可撤销。")) return;
        try {
          await api(`/api/study/session?topic_id=${encodeURIComponent(topic)}`, {
            method: "DELETE",
            body: JSON.stringify({ topic_id: topic }),
          });
          lessonDone = [];
          curTerm = "";
          history = [];
          toast("已清空，可以重新开始了", "ok");
          await saveProgress();
          await loadQueue();
          renderLog();
          if (lessonQueue[0]) startTerm(lessonQueue[0].name, lessonQueue[0].one_line);
        } catch (e) {
          toast("清空失败：" + e.message, "err");
        }
      });

    // 进页初始化：先恢复历史（消息 + 学到哪个词）→ 中断的自动续讲；URL 带术语则优先讲它
    const autoConcept = new URLSearchParams(location.search);
    const autoName = autoConcept.get("concept_name");
    const autoLine = autoConcept.get("one_line") || "";
    setTimeout(async () => {
      if (booted) {
        // 主题自动选中已经完整初始化过：这里只补 URL 指定的术语（若有），
        // 绝不能再 loadHistory / startTerm 一遍（会重复开讲、消息重复入队）
        if (autoName && autoName !== "") startTerm(autoName, autoLine);
        return;
      }
      booted = true;
      const had = await loadHistory();
      await loadQueue();
      syncTopicGate(); // 主题可能刚被自动选中 → 放开输入框
      if (autoName && autoName !== "") {
        startTerm(autoName, autoLine);
        return;
      }
      if (needsResume()) {
        resumeTerm(); // 上次讲一半切走：回来自动接着讲完
        return;
      }
      // 全新主题才从头开讲；已有完整记录就停在上次那个术语的窗口
      if (!curTerm && had === 0 && lessonQueue[0]) {
        startTerm(lessonQueue[0].name, lessonQueue[0].one_line);
      } else {
        renderQueue();
        renderLog();
      }
    }, 400);

    $("#chatForm").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      // 没有主题就拦下来：学习舱只讲「当前主题」，不是通用聊天
      if (!currentTopic()) {
        toast(
          "学习舱只在主题里讲：先去「学新主题」建一个，或在上方选一个主题；随便聊请用「对话」页",
          "warn",
          4600
        );
        return;
      }
      const input = $("#chatInput");
      const text = input.value.trim();
      if (!text) return;
      input.value = "";
      // 开讲 / 续讲话术不显示成"你：…"，窗口标题由 renderLog 画在最上面
      const isLessonStart =
        !history.some((h) => (h.term || "") === curTerm) && isOpening(text);
      if (isOpening(text)) {
        if (isLessonStart) renderLog(); // 确保这个窗口只属于当前术语
      } else push("user", esc(text));
      await ensureConv(); // 服务端要靠会话 id 落库（切页面也能保住回答）
      const pending = push("bot", '<span class="muted">思考中…</span>');
      // 首个字迟迟不来时给个交代：模型偶发排队/变慢，界面不能一直干等"思考中…"
      let started = false;
      const slowTimer = setTimeout(() => {
        if (!started) {
          renderInto(
            pending,
            '<span class="muted">模型响应较慢，仍在生成…（等不及可以点「停止」）</span>'
          );
        }
      }, 20000);
      // 上下文 = 前情要点（已讲过术语的摘要）+ 当前术语的多轮追问。
      // 少了前情，每个词就成了互不相干的独立会话；全塞进去又会串味、撑爆窗口。
      const sentHistory = buildStudyHistory();
      let finalAnswer = "";
      // 停止生成：abort 本地 fetch + 通知服务端收手（否则服务端还在烧 token）
      const rid = "s" + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
      const ac = new AbortController();
      stopCtl = { rid, ac };
      setStopping(true);
      try {
        // 流式输出：fetch + ReadableStream（EventSource 只支持 GET）
        const resp = await fetch("/api/chat/stream", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: ac.signal,
          body: JSON.stringify({
            message: text,
            topic_id: currentTopic(),
            mode,
            history: sentHistory,
            request_id: rid,
            conversation_id: studyConvId || undefined,
            term: curTerm || "",
          }),
        });
        if (!resp.ok) {
          const qd = await resp.json().catch(() => null);
          if (qd && qd.quota_exhausted) { showQuotaBanner(qd); return; }
          if (qd && qd.rate_limited) showRateLimitPopup(qd.error);
          // 服务端的中文原因比 "HTTP 400" 有用得多（例如"学习舱需要一个主题"）
          throw new Error((qd && qd.error) || `HTTP ${resp.status}`);
        }
        if (!resp.body) throw new Error(`HTTP ${resp.status}`);
        const reader = resp.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        let acc = "";
        let followUps = [];
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let idx;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const chunk = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            const evLine = chunk.split("\n").find((l) => l.startsWith("event:"));
            const dataLine = chunk.split("\n").find((l) => l.startsWith("data:"));
            if (!dataLine) continue;
            let payload = {};
            try {
              payload = JSON.parse(dataLine.slice(5).trim());
            } catch (_) {}
            const isMeta = (evLine || "").includes("meta") || payload.meta !== undefined;
            if (evLine && evLine.includes("done")) {
              finalAnswer = payload.answer || acc;
              followUps = payload.follow_ups || [];
              if (payload.rate_limited) showRateLimitPopup(payload.error);
            } else if (isMeta) {
              // 首帧只有 mode / topic_name，不是正文：显式消费，别被当成回答或丢失
            } else if (payload.delta !== undefined) {
              if (!started) {
                renderInto(pending, "");
                started = true;
              }
              acc += payload.delta;
              // 流式过程中直接按 Markdown 渲染，边出边有版式（纵向往下长）
              renderInto(pending, mdToHtml(acc) + '<span class="cursor"></span>');
              log.scrollTop = log.scrollHeight;
            }
          }
        }
        const answerText = finalAnswer || acc;
        renderInto(
          pending,
          answerText ? mdToHtml(answerText) : '<span class="muted">（空回复）</span>'
        );

        // 记进当前术语的上下文：下一轮追问能接着讲（带 term，换词不串味）
        history.push({ role: "user", content: text, term: curTerm });
        history.push({ role: "assistant", content: answerText, term: curTerm });
        // 落库由服务端 /api/chat/stream 完成（含中途断开的残段），前端不再重复写

        // 接着问：固定 4 个，整整齐齐放在下面一个框里
        if (followUps.length) {
          const fu = document.createElement("div");
          fu.className = "followups";
          fu.innerHTML =
            '<div class="followups-title">接着问</div><ul class="followups-list">' +
            followUps
              .map((q) => `<li><button class="fu-btn" data-ask="${esc(q)}">${esc(q)}</button></li>`)
              .join("") +
            "</ul>";
          (pending.querySelector('.answer-body') || pending).appendChild(fu);
          $$("[data-ask]", fu).forEach((b) =>
            b.addEventListener("click", () => {
              $("#chatInput").value = b.dataset.ask;
              $("#chatForm").requestSubmit();
            })
          );
        }

      } catch (e) {
        if (e && e.name === "AbortError") {
          // 手动停止：已生成的部分留下，标一句，别浪费掉
          const partial = acc.trim();
          renderInto(
            pending,
            (partial ? mdToHtml(partial) : "") +
              '<span class="muted">（已停止生成）</span>'
          );
          if (partial) {
            history.push({ role: "user", content: text, term: curTerm });
            history.push({
              role: "assistant",
              content: partial + "\n\n（已停止生成）",
              term: curTerm,
            });
            // 服务端会把已生成的部分落库（手动停止不算中断，回来不自动续讲）
          }
          toast("已停止生成", "ok");
        } else {
          renderInto(pending, `<span class="muted">请求失败：${esc(e.message)}</span>`);
        }
      } finally {
        clearTimeout(slowTimer);
        stopCtl = null;
        setStopping(false);
        // 生成结束（含手动停止）后不要留闪烁的光标
        $$(".cursor", log).forEach((el) => el.remove());
      }
    });
  }

  // ---------------------------------------------------------------- 页面：地图

  /* 地图状态：概念列表 + 题库覆盖 + 到期集合（详情卡回查用） */
  const mapState = { concepts: [], bank: {}, due: new Set() };

  function showConcept(cid, all) {
    const c = (all || mapState.concepts || []).find((x) => x.id === cid);
    const box = $("#conceptDetail");
    if (!c || !box) return;
    const pct = Math.round((c.mastery || 0) * 100);
    const state = pct >= 80 ? "已掌握" : pct > 0 ? "学习中" : "未开始";
    const chip = pct >= 80 ? "ok" : pct > 0 ? "warn" : "";
    const labels = ["没听过", "听过", "能讲清", "能应用"];
    const bank = (mapState.bank || {})[cid];
    const due = (mapState.due || new Set()).has(cid);
    box.hidden = false;
    box.innerHTML = `
      <div class="card-head">
        <h3>${esc(c.name)}</h3>
        <span class="chip ${chip}">${state} ${pct}%</span>
      </div>
      <div>${esc(c.one_line || "（这个概念还没有一句话说明）")}</div>
      ${c.why_it_matters ? `<div class="muted small" style="margin-top:6px">为什么重要：${esc(c.why_it_matters)}</div>` : ""}
      ${
        c.verification_question
          ? `<div class="muted small" style="margin-top:4px">验证问题：${esc(c.verification_question)}</div>`
          : ""
      }
      <div class="muted small" style="margin-top:8px">
        题库 ${bank ? bank.total : 0} 道题${due ? ' · <b style="color:var(--warn)">今天到期，该复验了</b>' : " · 未到期"}
      </div>
      <div class="row" style="margin-top:10px">
        <span class="label">自报</span>
        ${labels
          .map(
            (t, s) =>
              `<button class="sr-btn${c.self_state === s ? " is-on" : ""}" data-state="${s}">${t}</button>`
          )
          .join("")}
        <button class="btn-primary btn-sm" data-practice="${esc(c.id)}">练这个 →</button>
      </div>
      `;

    $$(".sr-btn", box).forEach((b) =>
      b.addEventListener("click", async () => {
        try {
          const d = await post("/api/diagnose", {
            items: [{ concept_id: cid, self_state: parseInt(b.dataset.state, 10) }],
          });
          const cal = ((d && d.calibrate) || []).find((x) => x.concept_id === cid);
          if (cal) {
            toast("自报「能讲清/能应用」要过一道验证题，答不上来会降一档", "warn", 3600);
            showCalibInDetail(cal);
          } else {
            toast("已记录");
            showConcept(cid, mapState.concepts);
          }
        } catch (e) {
          toast("保存失败：" + e.message);
        }
      })
    );

    $$("[data-practice]", box).forEach((b) =>
      b.addEventListener("click", () => {
        if (typeof onPickPractice === "function") onPickPractice(b.dataset.practice);
      })
    );
  }

  // 概念详情里的 30 秒校准：自报 2/3 档后必须答一道题，答不上来降一档。
  // 不做的后果是「能应用」变成免费免修，掌握度体系从第一次自报起就是自欺欺人。
  function showCalibInDetail(cal) {
    const box = $("#conceptDetail");
    if (!box) return;
    const lbl = { 0: "没听过", 1: "听过讲不清", 2: "能讲清", 3: "能应用" };
    const old = box.querySelector(".calib-block");
    if (old) old.remove();
    const div = document.createElement("div");
    div.className = "calib-block";
    div.style.marginTop = "10px";
    div.innerHTML = `
      <div class="muted small">30 秒验证：${esc(cal.question)}</div>
      <textarea class="calib-answer" rows="2" style="width:100%;margin-top:6px"
        placeholder="用自己的话答一句；答不上来就留空提交"></textarea>
      <div class="row" style="margin-top:6px">
        <button class="btn-primary btn-sm" data-calib-submit>提交验证</button>
        <button class="btn-ghost btn-sm" data-calib-skip>先跳过</button>
      </div>`;
    box.appendChild(div);
    const ta = div.querySelector(".calib-answer");
    div.querySelector("[data-calib-skip]").addEventListener("click", () => div.remove());
    div.querySelector("[data-calib-submit]").addEventListener("click", async () => {
      try {
        const r = await post("/api/diagnose/verify", {
          items: [
            {
              concept_id: cal.concept_id,
              self_state: cal.self_state,
              question: cal.question,
              answer: (ta.value || "").trim(),
            },
          ],
        });
        const it = (r.items || [])[0] || {};
        if (it.demoted) {
          toast(`没通过验证，已从「${lbl[cal.self_state]}」降到「${lbl[it.self_state]}」`, "warn", 4600);
        } else if (it.passed) {
          toast("验证通过，按你的自报算", "ok", 2800);
        } else {
          toast(it.feedback || "本次没能校准，按自报算", "warn", 3800);
        }
        div.remove();
        showConcept(cal.concept_id, mapState.concepts);
      } catch (e) {
        toast("验证失败：" + (e.message || "请稍后再试"));
      }
    });
  }

  // showConcept 里的「练这个 →」要能展开练习区：由 initPractice 注册
  let onPickPractice = null;

  // 地图已并入「练习」页：这里只负责画概念掌握度面板，由 initPractice 调用。
  // onPick：点了某个概念（外面据此展开练习区并聚焦这个概念）
  function initMapPanel(onPick) {
    const tree = $("#conceptTree");
    if (!tree) return () => {};
    const pick = (...args) => {
      if (typeof onPick === "function") onPick(...args);
    };

    async function load() {
      const topic = currentTopic();
      if (!topic) {
        tree.innerHTML = '<p class="muted">先在左上角选一个主题。</p>';
        return;
      }
      try {
        const d = await api(`/api/map?topic_id=${topic}`);
        mapState.concepts = d.concepts || [];
        // 无地图兜底卡：学新主题时已自动建图，这里只处理建图失败的情况
        const noMap = $("#noMapCard");
        const hasConcepts = (d.concepts || []).length > 0;
        if (noMap) noMap.hidden = !!(d.topic.has_map || d.pending_map || hasConcepts);
        if (d.pending_map) {
          $("#mapMeta").textContent = "正在生成地图，几秒后自动刷新…";
          setTimeout(load, 5000);
        } else {
          $("#mapMeta").textContent = hasConcepts
            ? `${d.topic.name} · ${hasConcepts} 个概念（证据等级 ${d.topic.map_evidence_level}）`
            : "还没有地图。";
        }

        $("#routes").innerHTML = (d.routes || [])
          .map(
            (r) =>
              `<div class="route-card"><div class="name">${esc(r.name)}</div>
               <div class="claim">${esc(r.core_claim)}</div></div>`
          )
          .join("");

        const groups = {};
        (d.concepts || []).forEach((c) => {
          groups[c.layer || 0] = groups[c.layer || 0] || [];
          groups[c.layer || 0].push(c);
        });
        tree.innerHTML = Object.keys(groups)
          .sort()
          .map((layer) => {
            const nodes = groups[layer]
              .map((c) => {
                const pct = Math.round((c.mastery || 0) * 100);
                const cls = pct >= 80 ? "ok" : pct >= 40 ? "warn" : "";
                const state =
                  pct >= 80
                    ? "已掌握 · 免修"
                    : pct > 0
                    ? "学习中"
                    : c.goal_relevance === "not_now"
                    ? "暂时不用学"
                    : "需补";
                return `<div class="node" data-concept="${esc(c.id)}" data-name="${esc(c.name)}">
                  <span class="node-name">${esc(c.name)}</span>
                  <span class="mastery-bar"><span class="mastery-fill ${cls}" style="width:${pct}%"></span></span>
                  <span class="node-state">${state} ${pct}%</span>
                  <span class="self-report">
                    <button class="sr-btn${c.self_state === 0 ? " is-on" : ""}" data-state="0">没听过</button>
                    <button class="sr-btn${c.self_state === 1 ? " is-on" : ""}" data-state="1">听过</button>
                    <button class="sr-btn${c.self_state === 2 ? " is-on" : ""}" data-state="2">能讲清</button>
                    <button class="sr-btn${c.self_state === 3 ? " is-on" : ""}" data-state="3">能应用</button>
                  </span>
                </div>`;
              })
              .join("");
            return `<div class="tree-group"><div class="tree-group-title">第 ${Number(layer) || 0} 层</div>${nodes}</div>`;
          })
          .join("") || '<p class="muted">（没有概念）</p>';

        $$(".node", tree).forEach((n) =>
          n.addEventListener("click", () => {
            // 点概念 → 详情 + 展开练习区并聚焦这个概念（判分写回它）
            showConcept(n.dataset.concept, mapState.concepts);
            pick(n.dataset.concept, n.dataset.name);
          })
        );

        // 四档自报：决定"不教什么"，所以点完立刻重排
        $$(".sr-btn", tree).forEach((b) =>
          b.addEventListener("click", async (ev) => {
            ev.stopPropagation();
            const cid = b.closest(".node").dataset.concept;
            try {
              const d = await post("/api/diagnose", {
                items: [{ concept_id: cid, self_state: parseInt(b.dataset.state, 10) }],
              });
              // 自报「能讲清 / 能应用」会返回一道验证题：不答就等于白送掌握度
              const cal = ((d && d.calibrate) || []).find((x) => x.concept_id === cid);
              if (cal) {
                toast("自报「能讲清/能应用」要过一道验证题，答不上来会降一档", "warn", 3600);
                showCalibInDetail(cal);
              } else {
                toast("已记录");
              }
              load();
            } catch (e) {
              toast("保存失败：" + e.message);
            }
          })
        );
        // 题库覆盖 + 到期集合：概念详情里要显示"有几道题 / 是否到期"，
        // 这是地图和练习之间的桥 —— 在地图上就知道练什么、该不该练
        try {
          const b = await api(`/api/bank/status?topic_id=${topic}`);
          const m = {};
          (b.per_concept || []).forEach((p) => (m[p.concept_id] = p));
          mapState.bank = m;
        } catch (_) {
          mapState.bank = {};
        }
        try {
          const t = await api(`/api/today?topic_id=${topic}`);
          mapState.due = new Set(((t.plan || {}).reviews || []).map((r) => r.concept_id));
        } catch (_) {
          mapState.due = new Set();
        }
      } catch (e) {
        tree.innerHTML = `<p class="muted">加载失败：${esc(e.message)}</p>`;
      }
    }

    const btnBuild = $("#btnBuildMap");
    if (btnBuild)
      btnBuild.addEventListener("click", async () => {
        const topic = currentTopic();
        if (!topic) return toast("先选一个主题");
        try {
          await post(`/api/topics/${topic}/map`, {});
          toast("已开始生成，约 30-90 秒，本页会自动刷新");
          setTimeout(load, 3000);
        } catch (e) {
          toast("生成失败：" + e.message);
        }
      });
    return load;
  }

  // ---------------------------------------------------------------- 页面：练习

  function initPractice() {
    const tree = $("#conceptTree");
    if (!tree) return;

    let run = null; // { scope, qs, i, answers }

    // 中途切走页面不该丢卷子：进行中的测验存进 sessionStorage，
    // 刷新 / 切页回来原样还原到当前题（判分在最后统一提交，中途没有服务端状态）。
    const RUN_KEY = "ilearn.practice.run";
    function saveRun() {
      try {
        if (run) {
          sessionStorage.setItem(
            RUN_KEY,
            JSON.stringify({ topic_id: currentTopic(), run })
          );
        } else {
          sessionStorage.removeItem(RUN_KEY);
        }
      } catch (_) {}
    }
    function clearRun() {
      try {
        sessionStorage.removeItem(RUN_KEY);
      } catch (_) {}
      run = null;
      $("#mixedCard").hidden = true;
      $("#mixedSummary").hidden = true;
    }

    // ---- 入口信息：题库覆盖情况（每日随机小测的题源）----
    async function loadEntries() {
      const tid = currentTopic();
      const info = $("#entryInfo");
      if (!tid) {
        info.textContent = "先在左上角选一个主题。";
        return;
      }
      let qs = 0, ready = 0, concepts = 0, pending = 0;
      try {
        const b = await api(`/api/bank/status?topic_id=${tid}`);
        qs = b.questions || 0;
        ready = b.ready_concepts || 0;
        concepts = b.concepts || 0;
        pending = b.pending_quiz || 0;
      } catch (_) {}
      info.textContent =
        `题库 ${qs} 题（覆盖 ${ready}/${concepts} 概念）` +
        (pending ? ` · 造题中（${pending} 个任务）` : "");
    }

    // ---- 到期复验 / 主题综合测验：共用一套卷流程 ----
    function renderQ() {
      if (!run) return;
      saveRun();
      const q = run.qs[run.i];
      $("#mixedProgress").textContent =
        `第 ${run.i + 1}/${run.qs.length} 题 · ${q.type_label || QTYPE_LABEL[q.type] || q.type}` +
        ((q.concept_names || []).length ? ` · ${q.concept_names.join("、")}` : "");
      $("#mStem").textContent = q.stem;
      const opts = $("#mOptions");
      const input = $("#mAnswer");
      if (q.type === "mcq" && (q.options || []).length) {
        opts.innerHTML = (q.options || [])
          .map(
            (o) =>
              `<button class="btn-ghost opt" data-opt="${esc(o)}" style="margin:4px 6px 0 0">${esc(o)}</button>`
          )
          .join("");
        $$(".opt", opts).forEach((b) =>
          b.addEventListener("click", () => {
            $$(".opt", opts).forEach((x) => (x.style.borderColor = ""));
            b.style.borderColor = "var(--accent)";
            input.value = b.dataset.opt;
          })
        );
      } else {
        opts.innerHTML = "";
      }
      input.hidden = false;
      input.value = "";
      input.placeholder = q.type === "mcq" ? "理由（可选）" : "用自己的话作答";
    }

    let starting = false;
    async function startRun(scope, size) {
      // 出题常常要现场调模型（十几秒），没有反馈就像"点了没用"，也别让重复点击叠成一堆请求
      if (starting) return;
      starting = true;
      const ddStart = $("#btnDailyQuiz");
      const bdStart = $("#btnDueQuiz");
      const bmStart = $("#btnMixedQuiz");
      const hitBtn = scope === "daily" ? ddStart : scope === "due" ? bdStart : bmStart;
      const oldText = hitBtn ? hitBtn.textContent : "";
      if (hitBtn) hitBtn.textContent = scope === "daily" ? "抽题中…" : "出题中…";
      [ddStart, bdStart, bmStart].forEach((b) => b && (b.disabled = true));
      try {
        const d = await post("/api/quiz/start", {
          topic_id: currentTopic(),
          scope,
          size,
        });
        if (!d.questions || !d.questions.length) {
          toast(d.reason || "没取到题：先生成题库，或去学习舱学一个概念。", "warn", 3600);
          return;
        }
        run = { scope, qs: d.questions, i: 0, answers: [] };
        saveRun();
        $("#mixedCard").hidden = false;
        $("#mixedSummary").hidden = true;
        renderQ();
        $("#mixedCard").scrollIntoView({ behavior: "smooth", block: "nearest" });
        if (d.need_bank) {
          toast(
            `题库只有 ${d.questions.length} 题，先点「整主题造题库」补齐；造完后取题秒开`,
            "warn",
            4200
          );
        }
      } catch (e) {
        toast("取题失败：" + e.message, "err");
      } finally {
        starting = false;
        [ddStart, bdStart, bmStart].forEach((b) => b && (b.disabled = false));
        if (hitBtn && oldText) hitBtn.textContent = oldText;
        loadEntries(); // 顺手刷新题库统计
      }
    }

    let submitting = false;
    async function answerOne() {
      if (!run || submitting) return;
      // 判分失败后 run.i 已经到末尾：再点「提交本题」只重发，不能重复记答案
      if (run.i < run.qs.length) {
        const q = run.qs[run.i];
        const conf = $('input[name="mconf"]:checked');
        run.answers.push({
          question_id: q.id,
          answer: $("#mAnswer").value,
          confidence: conf ? parseFloat(conf.value) : 0.5,
          review_item_id: q.review_item_id || undefined,
        });
        run.i += 1;
        if (run.i < run.qs.length) {
          renderQ();
          return;
        }
      }
      submitting = true;
      $("#mixedProgress").textContent = "判分中…";
      const msBtn = $("#mSubmit");
      if (msBtn) msBtn.disabled = true;
      try {
        const d = await post("/api/quiz/submit", {
          topic_id: currentTopic(),
          scope: run.scope,
          answers: run.answers,
        });
        showSummary(d);
      } catch (e) {
        // 之前这里只弹 toast，卡片永远停在「判分中…」，用户只能刷新
        $("#mixedProgress").textContent = "判分失败，点「提交本题」重试";
        toast("判分失败：" + e.message, "err");
      } finally {
        submitting = false;
        if (msBtn) msBtn.disabled = false;
      }
    }

    function showSummary(d) {
      $("#mixedCard").hidden = true;
      const card = $("#mixedSummary");
      card.hidden = false;
      const before = Math.round((d.mastery_before || 0) * 100);
      const after = Math.round((d.mastery_after || 0) * 100);
      const items = (d.per_question || [])
        .map((p, i) => {
          const tail = [
            (p.missed || []).length ? `漏：${esc(p.missed.join("、"))}` : "",
            (p.wrong || []).length ? `错：${esc(p.wrong.join("、"))}` : "",
          ]
            .filter(Boolean)
            .join(" · ");
          return `<li>第 ${i + 1} 题 <b>${Math.round((p.score || 0) * 100)} 分</b>${
            tail ? ` · ${tail}` : ""
          }</li>`;
        })
        .join("");
      $("#mixedSummaryBody").innerHTML =
        `<div>平均得分：<b>${Math.round((d.score_avg || 0) * 100)}</b> / 100</div>` +
        `<div class="mastery-bar is-wide" style="margin:8px 0"><span class="mastery-fill ${
          after >= 80 ? "ok" : after > 0 ? "warn" : ""
        }" style="width:${after}%"></span></div>` +
        `<div class="muted small">${
          d.scope === "mixed" ? "主题掌握度" : "掌握度"
        } ${before}% → <b>${after}%</b></div>` +
        `<div class="muted small" style="margin-top:6px">集中出错：${
          (d.gaps || []).map(esc).join("、") || "—"
        }</div>` +
        `<div style="margin-top:6px">${esc(d.advice || "")}</div>` +
        (items ? `<ul class="md-ul" style="margin-top:8px">${items}</ul>` : "") +
        (d.artifact_id
          ? `<div class="muted small" style="margin-top:8px">已存成报告：<a href="/report/${esc(d.artifact_id)}">查看</a></div>`
          : "");
      card.scrollIntoView({ behavior: "smooth", block: "nearest" });
      run = null;
      try {
        sessionStorage.removeItem(RUN_KEY);
      } catch (_) {}
      reloadMap();
      loadEntries();
    }

    // ---- 每日随机小测：题数可选并记住；当天固定一套由后端种子保证 ----
    const DAILY_SIZE_KEY = "ilearn.practice.dailySize";
    let dailySize = parseInt(localStorage.getItem(DAILY_SIZE_KEY) || "8", 10) || 8;
    const sizeSeg = $("#dailySizeSeg");
    const syncSizeSeg = () => {
      if (!sizeSeg) return;
      $$(".seg-btn[data-size]", sizeSeg).forEach((b) =>
        b.classList.toggle("is-on", parseInt(b.dataset.size, 10) === dailySize)
      );
    };
    syncSizeSeg();
    if (sizeSeg)
      sizeSeg.addEventListener("click", (e) => {
        const b = e.target.closest(".seg-btn[data-size]");
        if (!b) return;
        dailySize = parseInt(b.dataset.size, 10) || dailySize;
        localStorage.setItem(DAILY_SIZE_KEY, String(dailySize));
        syncSizeSeg();
      });
    const bdaily = $("#btnDailyQuiz");
    if (bdaily) bdaily.addEventListener("click", () => startRun("daily", dailySize));
    // 这两个入口以前只在 startRun 里出现过、页面上没有按钮，等于功能不可达
    const bdue = $("#btnDueQuiz");
    if (bdue) bdue.addEventListener("click", () => startRun("due", 8));
    const bmix = $("#btnMixedQuiz");
    if (bmix) bmix.addEventListener("click", () => startRun("mixed", 8));
    const ba = $("#mMixedAgain");
    if (ba) ba.addEventListener("click", () => startRun("daily", dailySize));
    const bdone = $("#mMixedDone");
    if (bdone)
      bdone.addEventListener("click", () => {
        $("#mixedSummary").hidden = true;
        reloadMap();
      });
    const ms = $("#mSubmit");
    if (ms)
      ms.addEventListener("click", () => {
        if (run) answerOne();
      });
    const mq = $("#mQuit");
    if (mq) mq.addEventListener("click", () => clearRun());

    // 整主题批量造题库（概念页里可以只给单个概念造）
    // 造题是后台队列任务：切走页面它照跑，回来要能看到「还在造」而不是一个
    // 又能点的按钮 —— 否则用户以为没生效，会反复点出 N 个重复任务。
    const btnBank = $("#btnBuildBank");
    let bankTimer = null;
    let bankAfter = null;

    const setBankBusy = (n) => {
      const tip = $("#bankPending");
      if (tip) tip.textContent = n ? `造题中（${n} 个任务）…` : "";
      if (!btnBank) return;
      btnBank.disabled = n > 0;
      btnBank.textContent = n > 0 ? "造题中…" : "整主题造题库";
    };

    function watchBank(tid, after) {
      bankAfter = after || bankAfter;
      clearInterval(bankTimer);
      const tick = async () => {
        try {
          const b = await api(`/api/bank/status?topic_id=${encodeURIComponent(tid)}`);
          const n = b.pending_quiz || 0;
          setBankBusy(n);
          if (!n) {
            clearInterval(bankTimer);
            bankTimer = null;
            const cb = bankAfter;
            bankAfter = null;
            if (cb) cb();
          }
        } catch (_) {
          clearInterval(bankTimer);
          bankTimer = null;
          setBankBusy(0);
        }
      };
      tick();
      bankTimer = setInterval(tick, 3000);
    }

    if (btnBank)
      btnBank.addEventListener("click", async () => {
        const tid = currentTopic();
        if (!tid) return toast("先选一个主题");
        btnBank.disabled = true;
        try {
          const r = await post("/api/bank/generate", {
            topic_id: tid,
            per_concept: parseInt($("#bankPerConcept").value, 10) || 3,
          });
          if (r.queued) {
            setBankBusy(1); // 立刻占位，别等第一次轮询
            toast("已开始造题：任务在后台运行，可在右上角「后台任务」查看进度", "ok", 4200);
            if (window.ilearnJobsRefresh) window.ilearnJobsRefresh();
            watchBank(tid, () => {
              toast("造题完成，题库已更新", "ok", 3600);
              loadEntries();
              reloadMap();
            });
          } else {
            toast(`完成：入库 ${r.generated} 题`, "ok");
            setTimeout(loadEntries, 1500);
          }
        } catch (e) {
          toast("造题失败：" + e.message, "err");
          setBankBusy(0);
        }
      });

    // 从别的页面转回来时，如果后台还在造题，按钮应该是「造题中…」而不是又可点
    (async () => {
      const tid = currentTopic();
      if (!tid || !btnBank) return;
      try {
        const b = await api(`/api/bank/status?topic_id=${encodeURIComponent(tid)}`);
        if (b.pending_quiz) {
          setBankBusy(b.pending_quiz);
          watchBank(tid, () => {
            toast("造题完成，题库已更新", "ok", 3600);
            loadEntries();
            reloadMap();
          });
        }
      } catch (_) {}
    })();

    // 返回列表时回到原来滚动的位置
    function rememberScroll() {
      try {
        sessionStorage.setItem("ilearn.practice.scroll", String(window.scrollY || 0));
      } catch (_) {}
    }
    function restoreScroll() {
      try {
        const y = parseInt(sessionStorage.getItem("ilearn.practice.scroll") || "0", 10);
        if (y > 0) setTimeout(() => window.scrollTo(0, y), 80);
      } catch (_) {}
    }

    // 概念地图：点概念 → 进它的测验子页（独立 URL，可刷新/后退）
    const gotoConcept = (cid, name) => {
      rememberScroll();
      location.href = `/practice/${encodeURIComponent(name || cid)}`;
    };
    // 概念详情卡里的「练这个 →」走同一条路
    onPickPractice = gotoConcept;
    const reloadMap = initMapPanel(gotoConcept);
    window.__onTopicChange = () => {
      clearRun();
      reloadMap();
      loadEntries();
    };

    // 切题/刷新回来：把进行中的卷子摆回当前题
    (function restoreRun() {
      let saved = null;
      try {
        saved = JSON.parse(sessionStorage.getItem(RUN_KEY) || "null");
      } catch (_) {}
      if (!saved || !saved.run || !Array.isArray(saved.run.qs) || !saved.run.qs.length) return;
      if (saved.topic_id !== currentTopic()) {
        clearRun();
        return;
      }
      run = saved.run;
      if (run.i >= run.qs.length) run.i = run.qs.length - 1;
      // answers 必须与「已答完的题数」对齐：否则最后一题可能被重复计入判分
      run.answers = (run.answers || []).slice(0, run.i);
      $("#mixedCard").hidden = false;
      $("#mixedSummary").hidden = true;
      renderQ();
      toast("已恢复上次没做完的测验", "ok", 2800);
    })();

    reloadMap();
    loadEntries();
    restoreScroll();
  }

  // ------------------------------------------------- 页面：概念测验（/practice/<cid>）

  const QTYPE_LABEL = {
    mcq: "单选",
    cloze: "填空",
    judge: "判断",
    open: "简答",
    spot_error: "改错",
    case: "案例",
    teachback: "复述",
  };

  function initConceptQuiz() {
    const box = $("#quizCard");
    if (!box) return;
    const _rc = document.getElementById("realCid");
    const cid = (_rc && _rc.value) ? _rc.value : (location.pathname.split("/").filter(Boolean).pop() || "");
    let topicId = "";
    let concept = null;
    let quiz = null; // { qs, i, answers, before }
    let pollTimer = null;

    // 中途切页不该丢卷子：当前概念与当前题存 sessionStorage，回来接着答
    const QUIZ_KEY = "ilearn.quiz.run";
    function saveQuiz() {
      try {
        if (quiz) {
          sessionStorage.setItem(
            QUIZ_KEY,
            JSON.stringify({ topic_id: topicId, cid, quiz })
          );
        } else {
          sessionStorage.removeItem(QUIZ_KEY);
        }
      } catch (_) {}
    }

    async function loadConcept() {
      try {
        const d = await api(`/api/concepts/${encodeURIComponent(cid)}`);
        concept = d.concept;
        topicId = concept.topic_id || currentTopic();
        renderConcept();
      } catch (e) {
        toast("概念加载失败：" + e.message, "err");
      }
    }

    function renderConcept() {
      if (!concept) return;
      const pct = Math.round((concept.mastery || 0) * 100);
      $("#masteryNow").textContent = `${pct}%`;
      $("#masteryState").textContent =
        pct >= 80 ? "已掌握" : pct > 0 ? "学习中" : "未开始";
      const fill = $("#masteryFill");
      if (fill) {
        fill.style.width = pct + "%";
        fill.className = "mastery-fill " + (pct >= 80 ? "ok" : pct >= 40 ? "warn" : "");
      }
      $("#nextReview").textContent = concept.next_review
        ? `下次复验：${concept.next_review.slice(0, 10)}`
        : "";
      const la = concept.last_attempt;
      $("#lastScore").textContent = la ? `${Math.round((la.score || 0) * 100)} 分` : "—";
      $("#lastAt").textContent =
        la && la.created_at ? la.created_at.slice(0, 16).replace("T", " ") : "还没测过";
      $$(".sr-btn").forEach((b) =>
        b.classList.toggle("is-on", String(concept.self_state) === b.dataset.state)
      );
      const bk = (concept.bank || {});
      const types = Object.entries(bk.by_type || {})
        .map(([k, v]) => `${QTYPE_LABEL[k] || k} ${v}`)
        .join(" · ");
      $("#bankLine").textContent = bk.total
        ? `这个概念有 ${bk.total} 道题${types ? `（${types}）` : ""}`
        : "还没有题库。";
    }

    async function loadHistory() {
      try {
        const d = await api(
          `/api/attempts?concept_id=${encodeURIComponent(cid)}&topic_id=${encodeURIComponent(
            topicId
          )}&limit=20`
        );
        const rows = d.attempts || [];
        $("#historyList").innerHTML = rows.length
          ? '<ul class="md-ul">' +
            rows
              .map((a) => {
                const when = a.created_at ? a.created_at.slice(0, 16).replace("T", " ") : "";
                const miss = (a.missed || []).length ? ` · 漏：${esc(a.missed.join("、"))}` : "";
                const wrong = (a.wrong || []).length ? ` · 错：${esc(a.wrong.join("、"))}` : "";
                // qtype 来自服务端（用户出题时可指定），落进 innerHTML 前必须转义
                const qlabel = esc(QTYPE_LABEL[a.qtype] || a.qtype || "题");
                return `<li>${when} · <b>${Math.round((a.score || 0) * 100)} 分</b> · ${qlabel}${miss}${wrong}</li>`;
              })
              .join("") +
            "</ul>"
          : '<span class="muted">还没有作答记录。</span>';
      } catch (_) {
        $("#historyList").textContent = "（读取失败）";
      }
    }

    function renderQuestion() {
      if (!quiz) return;
      saveQuiz();
      const q = quiz.qs[quiz.i];
      $("#quizProgress").textContent = `第 ${quiz.i + 1}/${quiz.qs.length} 题 · ${
        q.type_label || QTYPE_LABEL[q.type] || q.type
      }`;
      $("#qStem").textContent = q.stem;
      const opts = $("#qOptions");
      const input = $("#qAnswer");
      if (q.type === "mcq" && (q.options || []).length) {
        opts.innerHTML = (q.options || [])
          .map(
            (o) =>
              `<button class="btn-ghost opt" data-opt="${esc(o)}" style="margin:4px 6px 0 0">${esc(o)}</button>`
          )
          .join("");
        $$(".opt", opts).forEach((b) =>
          b.addEventListener("click", () => {
            $$(".opt", opts).forEach((x) => (x.style.borderColor = ""));
            b.style.borderColor = "var(--accent)";
            input.value = b.dataset.opt;
          })
        );
        input.hidden = false;
        input.value = "";
        input.placeholder = "理由（可选）";
      } else {
        opts.innerHTML = "";
        input.hidden = false;
        input.value = "";
        input.placeholder = "用自己的话作答";
      }
    }

    async function startQuiz(size) {
      const hint = $("#quizHint");
      hint.textContent = "取题中…";
      try {
        const d = await post("/api/quiz/start", {
          topic_id: topicId,
          concept_id: cid,
          scope: "single",
          size,
        });
        if (!d.questions || !d.questions.length) {
          hint.textContent = d.reason || "没取到题，先生成题库或换个概念。";
          if (d.need_bank) toast(d.reason, "warn", 5000);
          return;
        }
        hint.textContent = "";
        quiz = { qs: d.questions, i: 0, answers: [], before: d.mastery_before };
        saveQuiz();
        $("#quizIntro").hidden = true;
        $("#quizRun").hidden = false;
        $("#summaryCard").hidden = true;
        renderQuestion();
      } catch (e) {
        hint.textContent = "取题失败：" + e.message;
      }
    }

    async function answerOne() {
      const q = quiz.qs[quiz.i];
      const conf = $('input[name="qconf"]:checked');
      quiz.answers.push({
        question_id: q.id,
        answer: $("#qAnswer").value,
        confidence: conf ? parseFloat(conf.value) : 0.5,
        review_item_id: q.review_item_id || undefined,
      });
      quiz.i += 1;
      if (quiz.i < quiz.qs.length) {
        renderQuestion();
        return;
      }
      $("#quizProgress").textContent = "判分中…";
      try {
        const d = await post("/api/quiz/submit", {
          topic_id: topicId,
          concept_id: cid,
          scope: "single",
          answers: quiz.answers,
        });
        showSummary(d);
      } catch (e) {
        toast("判分失败：" + e.message, "err");
        $("#quizRun").hidden = true;
        $("#quizIntro").hidden = false;
      }
    }

    function showSummary(d) {
      $("#quizRun").hidden = true;
      $("#quizIntro").hidden = false;
      const card = $("#summaryCard");
      card.hidden = false;
      const before = Math.round((d.mastery_before || 0) * 100);
      const after = Math.round((d.mastery_after || 0) * 100);
      const items = (d.per_question || [])
        .map((p, i) => {
          const miss = (p.missed || []).length ? `漏：${esc(p.missed.join("、"))}` : "";
          const wrong = (p.wrong || []).length ? `错：${esc(p.wrong.join("、"))}` : "";
          const tail = [miss, wrong].filter(Boolean).join(" · ");
          return `<li>第 ${i + 1} 题 <b>${Math.round((p.score || 0) * 100)} 分</b>${
            tail ? ` · ${tail}` : ""
          }</li>`;
        })
        .join("");
      $("#summaryBody").innerHTML =
        `<div>平均得分：<b>${Math.round((d.score_avg || 0) * 100)}</b> / 100</div>` +
        `<div class="mastery-bar is-wide" style="margin:8px 0"><span class="mastery-fill ${
          after >= 80 ? "ok" : after > 0 ? "warn" : ""
        }" style="width:${after}%"></span></div>` +
        `<div class="muted small">掌握度 ${before}% → <b>${after}%</b>${
          d.next_review_in_days ? ` · ${Number(d.next_review_in_days) || 0} 天后再复验` : ""
        }</div>` +
        `<div class="muted small" style="margin-top:6px">集中出错：${
          (d.gaps || []).map(esc).join("、") || "—"
        }</div>` +
        `<div style="margin-top:6px">${esc(d.advice || "")}</div>` +
        (items ? `<ul class="md-ul" style="margin-top:8px">${items}</ul>` : "");
      card.scrollIntoView({ behavior: "smooth", block: "nearest" });
      quiz = null;
      try {
        sessionStorage.removeItem(QUIZ_KEY);
      } catch (_) {}
      loadConcept();
      loadHistory();
    }

    // ---- 事件 ----
    $("#btnStartQuiz").addEventListener("click", () =>
      startQuiz(parseInt($("#quizSizeInput").value, 10) || 4)
    );
    $("#btnAgain").addEventListener("click", () =>
      startQuiz(parseInt($("#quizSizeInput").value, 10) || 4)
    );
    $("#btnDrill").addEventListener("click", () => startQuiz(1));
    $("#btnAnswer").addEventListener("click", () => {
      if (quiz) answerOne();
    });
    $("#btnQuitQuiz").addEventListener("click", () => {
      quiz = null;
      $("#quizRun").hidden = true;
      $("#quizIntro").hidden = false;
    });

    $$(".sr-btn").forEach((b) =>
      b.addEventListener("click", async () => {
        try {
          await post("/api/diagnose", {
            items: [{ concept_id: cid, self_state: parseInt(b.dataset.state, 10) }],
          });
          toast("已记录");
          loadConcept();
        } catch (e) {
          toast("保存失败：" + e.message, "err");
        }
      })
    );

    // 造题是后台队列任务：按钮在任务结束前一直保持「造题中…」，
    // 离开再回来也要恢复这个状态，避免以为没跑而重复点。
    $("#btnBuildBank").addEventListener("click", async () => {
      const btn = $("#btnBuildBank");
      btn.disabled = true;
      try {
        const r = await post("/api/bank/generate", {
          topic_id: topicId,
          concept_ids: [cid],
          per_concept: parseInt($("#perConcept").value, 10) || 3,
        });
        if (r.queued) {
          toast("已开始造题：后台运行中，可在右上角「后台任务」查看进度", "ok", 4200);
          if (window.ilearnJobsRefresh) window.ilearnJobsRefresh();
          btn.textContent = "造题中…";
          pollBank();
        } else {
          toast(`完成：入库 ${r.generated} 题 · 丢弃 ${r.rejected}`, "ok");
          loadConcept();
        }
      } catch (e) {
        toast("造题失败：" + e.message, "err");
        btn.disabled = false;
      }
    });

    function pollBank() {
      const btn = $("#btnBuildBank");
      clearInterval(pollTimer);
      let n = 0;
      const tick = async () => {
        try {
          const b = await api(`/api/bank/status?topic_id=${encodeURIComponent(topicId)}`);
          const pending = b.pending_quiz || 0;
          const tip = $("#bankPending");
          if (tip) tip.textContent = pending ? `题库生成中（${pending} 个任务）…` : "";
          if (pending && btn) {
            btn.disabled = true;
            btn.textContent = "造题中…";
          }
          if (!pending || ++n > 40) {
            clearInterval(pollTimer);
            if (btn) {
              btn.disabled = false;
              btn.textContent = "只给这个概念生成题库";
            }
            if (tip) tip.textContent = "";
            if (!pending) toast("造题完成，题库已更新", "ok", 3600);
            loadConcept();
          }
        } catch (_) {
          clearInterval(pollTimer);
          if (btn) btn.disabled = false;
        }
      };
      tick();
      pollTimer = setInterval(tick, 3000);
    }

    // 进入本页时如果后台还在造题，直接进入「造题中」状态
    (async () => {
      try {
        const b = await api(`/api/bank/status?topic_id=${encodeURIComponent(topicId)}`);
        if (b.pending_quiz) pollBank();
      } catch (_) {}
    })();

    // 切页/刷新回来：同一个概念如果还有没做完的卷子，直接摆回当前题
    (function restoreQuiz() {
      let saved = null;
      try {
        saved = JSON.parse(sessionStorage.getItem(QUIZ_KEY) || "null");
      } catch (_) {}
      if (!saved || !saved.quiz || !Array.isArray(saved.quiz.qs) || !saved.quiz.qs.length) return;
      if (saved.cid !== cid) {
        try {
          sessionStorage.removeItem(QUIZ_KEY);
        } catch (_) {}
        return;
      }
      // 这条 IIFE 跑在 topicId 赋值之前：必须自己拿当前全局主题比对，
      // 否则切了主题后会把上一个主题的旧卷子摆回来。
      const curTopic = currentTopic();
      if (saved.topic_id && curTopic && saved.topic_id !== curTopic) {
        try {
          sessionStorage.removeItem(QUIZ_KEY);
        } catch (_) {}
        return;
      }
      quiz = saved.quiz;
      if (quiz.i >= quiz.qs.length) quiz.i = quiz.qs.length - 1;
      quiz.answers = (quiz.answers || []).slice(0, quiz.i);
      if (saved.topic_id) topicId = saved.topic_id;
      $("#quizIntro").hidden = true;
      $("#quizRun").hidden = false;
      $("#summaryCard").hidden = true;
      renderQuestion();
      toast("已恢复上次没做完的测验", "ok", 2800);
    })();

    loadConcept();
    loadHistory();
  }

  // ---------------------------------------------------------------- 页面：面试

  function initInterview() {
    const setup = $("#interviewSetup");
    if (!setup) return;
    let history = [];
    let started = 0;
    let ended = false;
    let ticket = ""; // 开场凭据：追问要带上，后端才知道这是同一场面试
    let sessionId = ""; // 服务端面试会话：历史以它为准，切页回来照它恢复
    let timerId = null;
    // 同一时刻只允许一个提问在飞：模型慢的时候用户会反复按回车 / 点「不知道」，
    // 每次都是一次完整模型调用，后发的全排在前面后面，越点越慢（日志里成片的
    // 499 就是被放弃的请求）。锁住期间忽略重复提交。
    let asking = false;

    const log = $("#interviewLog");
    const form = $("#interviewForm");
    const report = $("#interviewReport");

    // 模拟面试和学习舱一样要绑定主题：没有主题不许开口，否则追问没有资料依据，
    // 退化成「不看自己学的材料瞎聊」。切换/清空主题时输入框和开始按钮跟着禁用。
    const startBtn = $("#btnStartInterview");
    function syncTopicGate() {
      const has = !!currentTopic();
      if (startBtn) startBtn.disabled = !has;
      const inp = $("#interviewInput");
      if (inp) {
        inp.placeholder = has
          ? "你的回答（结论 + 理由 + 边界）…"
          : "模拟面试需要一个主题：先在左上角选一个，或去「学新主题」新建";
      }
    }
    syncTopicGate();
    window.__onTopicChange = () => syncTopicGate();

    // ---- 断点续面：刷新不丢进度（对话历史 + 计时 + 复盘）----
    const IV_KEY = "ilearn.interview.active";
    const fmtTime = (base) => {
      const s = Math.floor((Date.now() - (base || Date.now())) / 1000);
      return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
    };
    const renderSec = (sec) =>
      `<h4 style="margin:10px 0 4px">${esc(sec.title)}</h4>` +
      `<div class="markdown">${esc(sec.body).replace(/\n/g, "<br>")}</div>`;
    function persist(extra) {
      try {
        localStorage.setItem(
          IV_KEY,
          JSON.stringify(
            Object.assign(
              {
                topic_id: currentTopic(),
                scene: $("#scene").value,
                difficulty: $("#difficulty").value,
                pressure: $("#pressure") ? $("#pressure").value : "",
                started,
                ended,
                history,
                ticket,
                session_id: sessionId,
              },
              extra || {}
            )
          )
        );
      } catch (_) {}
    }
    function clearIV() {
      try { localStorage.removeItem(IV_KEY); } catch (_) {}
    }
    function readIV() {
      try {
        const o = JSON.parse(localStorage.getItem(IV_KEY) || "null");
        if (!o || !o.topic_id || !Array.isArray(o.history)) return null;
        return o;
      } catch (_) {
        return null;
      }
    }

    // ---- 语音输入：用浏览器原生识别（Chromium 系有，且要联网）。
    // 不支持的浏览器里这颗按钮干脆不出现，免得点了没反应还以为坏了。
    const micBtn = $("#btnMic");
    const input = $("#interviewInput");
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    let rec = null;         // 语音识别实例（不支持时保持 null）
    let wantListen = false; // 用户是否希望保持录音（区分主动停止 / 静音被动中断）
    const setOn = (on) => {
      if (!micBtn) return;
      micBtn.classList.toggle("is-on", on);
      micBtn.title = on ? "停止录音" : "语音输入（说完再点一次停止）";
    };
    const stopMic = () => {
      wantListen = false;
      setOn(false);
      if (rec) { try { rec.stop(); } catch (_) {} }
    };
    if (micBtn) {
      if (!SR) {
        // 别默默消失 —— 否则用户以为这功能压根没做。置灰并说明原因（Firefox 至今只有语音合成，没有语音识别）
        micBtn.hidden = false;
        micBtn.disabled = true;
        micBtn.title = "当前浏览器不支持语音识别（Firefox 不支持），请用 Chrome / Edge 打开";
      } else {
        rec = new SR();
        rec.lang = "zh-CN";
        rec.continuous = true;
        rec.interimResults = true;
        let base = "";
        rec.onstart = () => {
          base = input.value ? input.value + " " : ""; // 接着已输入的文字往下说
          setOn(true);
        };
        rec.onresult = (ev) => {
          let tail = "";
          for (let i = ev.resultIndex; i < ev.results.length; i++) {
            tail += ev.results[i][0].transcript;
          }
          input.value = (base + tail).trim();
        };
        rec.onerror = (ev) => {
          // no-speech / aborted 是正常的中断流程，不弹错误、也不动 UI
          if (ev.error && ev.error !== "no-speech" && ev.error !== "aborted") {
            toast(
              "语音识别失败：" + ev.error + "（需要联网，且仅 Chrome / Edge 支持）",
              "warn",
              4200
            );
          }
        };
        rec.onend = () => {
          setOn(false);
          // Chrome 的 continuous 模式在静音/出错后会触发 onend，但不会自动重启；
          // 若用户没点停止（wantListen 仍为真）说明是被动中断，手动续上保持连续听写；
          // 一旦用户点过停止，wantListen 为假，这里什么都不做，彻底停下。
          if (wantListen) {
            try { rec.start(); } catch (_) {}
          }
        };
        micBtn.hidden = false;
        const originNote = () => {
          // 浏览器只在 https 或 localhost 下开放麦克风识别；用局域网 IP 访问会被直接拒绝
          const host = location.hostname;
          const ok = window.isSecureContext && (host === "localhost" || host === "127.0.0.1" || location.protocol === "https:");
          return ok ? "" : "（当前地址不是 https/localhost，浏览器会直接禁用语音识别）";
        };
        micBtn.addEventListener("click", () => {
          if (wantListen || micBtn.classList.contains("is-on")) {
            // 停止：先立刻更新 UI，避免 rec.stop() 异常时卡在“录音中”
            stopMic();
            return;
          }
          const note = originNote();
          if (note) {
            toast("无法开始录音：" + note + "，请改用 http://localhost:8787 访问", "warn", 5000);
            return;
          }
          wantListen = true;
          try { rec.start(); } catch (_) {}
        });
      }
    }

    function push(role, text) {
      const div = document.createElement("div");
      div.className = "msg";
      div.innerHTML =
        role === "user"
          ? `<div class="msg-user">你：${esc(text)}</div>`
          : `<div class="msg-answer">面试官：${esc(text)}</div>`;
      log.appendChild(div);
      log.scrollTop = log.scrollHeight;
      return div;
    }

    function stopTimer() {
      clearInterval(timerId);
      timerId = null;
    }

    // 结束：生成复盘（无论面试官判停还是用户主动结束）
    async function finish(reason) {
      if (ended) return;
      ended = true;
      stopTimer();
      stopMic();
      form.hidden = true;
      push("bot", reason || "面试结束。正在生成复盘报告…");
      try {
        const d = await post("/api/interview/report", {
          history,
          session_id: sessionId,
          scene: $("#scene").value,
          difficulty: $("#difficulty").value,
          pressure: $("#pressure") ? $("#pressure").value : "",
          topic_id: currentTopic(),
        });
        report.hidden = false;
        report.scrollIntoView({ behavior: "smooth", block: "nearest" });
        $("#reportBody").innerHTML = (d.sections || []).map(renderSec).join("");
        persist({ ended: true, artifact_id: d.artifact_id, sections: d.sections || [] });
      } catch (e) {
        $("#reportBody").innerHTML = `<p class="muted">复盘生成失败：${esc(e.message)}</p>`;
        report.hidden = false;
        persist({ ended: true });
      }
    }

    // 面试官每一问都是一次真实模型调用，通常 10–30 秒。以前只显示一个「…」，
    // 用户以为页面卡死就反复点。这里改成秒表，把等待明确说出来。
    async function ask() {
      if (asking) return; // 上一个问题还没回来，重复提交只会把模型队列堆得更长
      if (!currentTopic()) {
        toast("模拟面试需要一个主题：先在左上角选一个，或去「学新主题」新建", "warn", 4200);
        syncTopicGate();
        return;
      }
      asking = true;
      const inputEl = $("#interviewInput");
      const btnUnknownEl = $("#btnUnknown");
      const submitBtn = form.querySelector('button[type="submit"], button:not([type])');
      if (inputEl) inputEl.disabled = true;
      if (btnUnknownEl) btnUnknownEl.disabled = true;
      if (submitBtn) submitBtn.disabled = true;
      const t0 = Date.now();
      const pending = push("bot", "");
      // 首字未到之前才显示计时；一旦开始出字就换成问题正文，别让人盯着"思考中"干等。
      // 注意：setInterval 返回的是计时器 id（数字），不能再当函数调用。
      const updateTick = () => {
        const s = Math.round((Date.now() - t0) / 1000);
        pending.innerHTML = `<div class="msg-answer muted">面试官思考中… ${s}s</div>`;
      };
      let tick = setInterval(updateTick, 1000);
      updateTick();
      const stopTick = () => { if (tick) { clearInterval(tick); tick = null; } };
      let acc = "";
      try {
        // 流式提问：fetch + ReadableStream（EventSource 只支持 GET，这里要 POST）
        const resp = await fetch("/api/interview/turn/stream", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            history,
            ticket,
            session_id: sessionId,
            scene: $("#scene").value,
            difficulty: $("#difficulty").value,
            pressure: $("#pressure") ? $("#pressure").value : "",
            topic_id: currentTopic(),
          }),
        });
        if (!resp.ok) {
          const d = await resp.json().catch(() => null);
          if (d && d.rate_limited) showRateLimitPopup(d.error);
          throw new Error((d && d.error) || `HTTP ${resp.status}`);
        }
        if (!resp.body) throw new Error(`HTTP ${resp.status}`);
        const reader = resp.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        let done = null;
        for (;;) {
          const r = await reader.read();
          if (r.done) break;
          buf += dec.decode(r.value, { stream: true });
          let idx;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const chunk = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            const evLine = chunk.split("\n").find((l) => l.startsWith("event:"));
            const dataLine = chunk.split("\n").find((l) => l.startsWith("data:"));
            if (!dataLine) continue;
            let payload = {};
            try { payload = JSON.parse(dataLine.slice(5).trim()); } catch (_) {}
            if (evLine && evLine.includes("done")) { done = payload; }
            else if (payload.delta !== undefined) {
              acc += payload.delta;
              // 模型可能直接输 {"action":"end"}：那是内部指令，别把 JSON 糊给用户看
              if (!acc.trimStart().startsWith("{")) {
                stopTick();
                pending.innerHTML =
                  `<div class="msg-answer">面试官：${esc(acc)}<span class="cursor"></span></div>`;
                log.scrollTop = log.scrollHeight;
              }
            }
          }
        }
        stopTick();
        if (!done) throw new Error("连接中断");
        if (done.rate_limited) showRateLimitPopup(done.error);
        if (done.ok === false) throw new Error(done.error || "模型调用失败");
        if (done.action === "end") {
          pending.remove();
          await finish(done.reason || "");
          return;
        }
        pending.innerHTML = `<div class="msg-answer">面试官：${esc(done.question || acc)}</div>`;
        history.push({ role: "assistant", content: done.question || acc });
        persist();
      } catch (e) {
        stopTick();
        pending.innerHTML = `<div class="msg-answer muted">追问失败：${esc(e.message)}（可在「设置」页检查模型配置）</div>`;
      } finally {
        stopTick();
        asking = false;
        if (!ended) {
          if (inputEl) {
            inputEl.disabled = false;
            inputEl.focus();
          }
          if (btnUnknownEl) btnUnknownEl.disabled = false;
          if (submitBtn) submitBtn.disabled = false;
        }
      }
    }

    $("#btnStartInterview").addEventListener("click", async () => {
      const topic = currentTopic();
      if (!topic) return toast("先在左上角选一个主题。");
      try {
        const st = await post("/api/interview/start", {
          scene: $("#scene").value,
          topic_id: topic,
        });
        ticket = st.ticket || "";
        sessionId = st.session_id || "";
        setup.hidden = true;
        log.hidden = false;
        log.innerHTML = "";
        form.hidden = false;
        report.hidden = true;
        history = [];
        ended = false;
        started = Date.now();
        persist();
        $("#interviewTimer").textContent = "00:00";
        stopTimer();
        timerId = setInterval(() => {
          const s = Math.floor((Date.now() - started) / 1000);
          $("#interviewTimer").textContent = `${String(Math.floor(s / 60)).padStart(
            2,
            "0"
          )}:${String(s % 60).padStart(2, "0")}`;
        }, 1000);
        await ask();
      } catch (e) {
        toast("开始失败：" + e.message);
      }
    });

    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!currentTopic()) {
        toast("模拟面试需要一个主题：先在左上角选一个，或去「学新主题」新建", "warn", 4200);
        syncTopicGate();
        return;
      }
      const input = $("#interviewInput");
      const text = input.value.trim();
      if (!text) return;
      input.value = "";
      push("user", text);
      history.push({ role: "user", content: text });
      persist();
      await ask();
    });

    $("#btnUnknown").addEventListener("click", async () => {
      push("user", "不知道");
      history.push({ role: "user", content: "不知道" });
      persist();
      await ask();
    });

    $("#btnEndInterview").addEventListener("click", () => finish("你选择了结束面试。"));

    // ---- 刷新/切页回来后续面（在页面初始化末尾执行）----
    (async function resume() {
      const iv = readIV();
      if (!iv) return;
      if (iv.topic_id !== currentTopic()) {
        // 主题对不上（刷新前切了主题），不强行续，清掉重来
        clearIV();
        return;
      }
      if (iv.scene) $("#scene").value = iv.scene;
      if (iv.difficulty) $("#difficulty").value = iv.difficulty;
      if (iv.pressure && $("#pressure")) $("#pressure").value = iv.pressure;
      // 历史以服务端会话为准：切走时那一问可能已经在服务端补生成完了，
      // localStorage 反而停在「只有你的回答」。取不到再退回本地记录。
      let hist = iv.history || [];
      let serverStatus = iv.ended ? "ended" : "active";
      sessionId = iv.session_id || "";
      ticket = iv.ticket || "";
      if (sessionId) {
        try {
          const d = await api("/api/interview/session/" + encodeURIComponent(sessionId));
          if (d.ok && d.session) {
            hist = d.session.history || [];
            serverStatus = d.session.status === "ended" ? "ended" : "active";
          }
        } catch (_) { /* 服务端不可用时退回本地记录 */ }
      }
      if (serverStatus === "ended" || iv.ended) {
        // 已经结束：把复盘直接摆出来
        setup.hidden = true;
        log.hidden = true;
        form.hidden = true;
        report.hidden = false;
        $("#reportBody").innerHTML = iv.sections && iv.sections.length
          ? iv.sections.map(renderSec).join("")
          : '<p class="muted">上次面试已结束，但复盘内容未能恢复，可去「报告」页查看。</p>';
        return;
      }
      // 中途刷新：把对话原样还原，继续作答即可
      setup.hidden = true;
      log.hidden = false;
      log.innerHTML = "";
      form.hidden = false;
      report.hidden = true;
      ended = false;
      started = iv.started || Date.now();
      history = hist;
      history.forEach((h) => push(h.role === "user" ? "user" : "bot", h.content || ""));
      $("#interviewTimer").textContent = fmtTime(started);
      stopTimer();
      timerId = setInterval(() => {
        $("#interviewTimer").textContent = fmtTime(started);
      }, 1000);
      // 只有「最后一轮是你的回答、面试官的问题没落下来」才需要补问；
      // 如果服务端已经补生成完（最后一条是 assistant），直接显示，不重复烧 token。
      const last = history[history.length - 1];
      if (!history.length || (last && last.role === "user")) ask();
      toast("已恢复上次的模拟面试，继续作答即可", "ok", 3200);
    })();
  }

  // ---------------------------------------------------------------- 页面：资料库

  function initLibrary() {
    if (!$("#sourceList")) return;

    // 展开/收起某份资料的段落：资料库不止列表，还要能看见系统到底读了什么
    async function togglePassages(srcId, btn) {
      const holder = document.getElementById("psg-" + srcId);
      if (holder && !holder.hidden) {
        holder.hidden = true;
        btn.textContent = "查看段落";
        return;
      }
      if (!holder) return;
      if (!holder.dataset.loaded) {
        try {
          const d = await api(`/api/sources/${srcId}/passages`);
          holder.innerHTML = (d.passages || []).length
            ? d.passages
                .map(
                  (p) =>
                    `<div class="passage-item"><span class="tag">${esc(p.locator)}</span>${esc(
                      (p.text || "").slice(0, 220)
                    )}${(p.text || "").length > 220 ? "…" : ""}</div>`
                )
                .join("")
            : '<div class="muted small">（还没有段落）</div>';
          holder.dataset.loaded = "1";
        } catch (e) {
          holder.innerHTML = `<div class="muted small">加载失败：${esc(e.message)}</div>`;
        }
      }
      holder.hidden = false;
      btn.textContent = "收起段落";
    }

    async function loadSources() {
      try {
        const d = await api(`/api/sources?topic_id=${currentTopic()}`);
        const ul = $("#sourceList");
        ul.innerHTML =
          (d.sources || [])
            .map((s) => {
              const tag =
                s.full_text_status === "full"
                  ? "ok"
                  : s.full_text_status === "failed"
                  ? "err"
                  : "warn";
              return `<li class="list-item src-item" data-id="${esc(s.id)}">
                <div class="row" style="flex:1">
                  <span><b>${esc(s.title)}</b></span>
                  <span class="tag ${tag}">${esc(s.full_text_status)}</span>
                  <span class="tag">${esc(s.evidence_level)}</span>
                  ${s.parse_error ? `<span class="muted small">${esc(s.parse_error)}</span>` : ""}
                </div>
                <div class="row">
                  <button class="btn-ghost small" data-psg="${esc(s.id)}">查看段落</button>
                  <button class="btn-ghost small" data-rerun="${esc(s.id)}">重新处理</button>
                </div>
                <div id="psg-${esc(s.id)}" class="passages" hidden></div>
              </li>`;
            })
            .join("") ||
          '<li class="muted">（还没有资料）</li>';

        $$("[data-rerun]").forEach((b) =>
          b.addEventListener("click", async () => {
            try {
              await post(`/api/sources/${b.dataset.rerun}/rerun`, {});
              toast("已重新排队：会重跑解析→归纳→出题");
              startWatching(b.dataset.rerun);
            } catch (e) {
              toast("排队失败：" + e.message);
            }
          })
        );

        $$("[data-psg]").forEach((b) =>
          b.addEventListener("click", () => togglePassages(b.dataset.psg, b))
        );
      } catch (e) {
        toast("资料列表加载失败：" + e.message);
      }
    }

    async function loadCoverage() {
      try {
        const d = await api("/api/library/coverage");
        const c = d.coverage || {};
        const total = Object.values(c).reduce((a, b) => a + b, 0);
        $("#coverage").textContent = total
          ? `全文 ${c.full || 0} · 仅摘要 ${c.abstract || 0} · 失败 ${c.failed || 0} · 待解析 ${
              c.unknown || 0
            }（共 ${total} 份）`
          : "（无资料）";
      } catch (_) {}
    }

    // ---- 六阶段进度：解析 → 抽结论 → 归纳概念 → 更新地图 → 造题库 → 面试素材 ----
    const STEPS = [
      ["parse", "解析文件"],
      ["extract", "抽取结论"],
      ["concepts", "归纳概念"],
      ["map", "更新地图"],
      ["quiz", "造题库"],
      ["interview", "生成面试素材"],
    ];
    let watchId = null;
    let watchTimer = null;

    function renderPipeline(p) {
      const card = $("#pipelineCard");
      if (!card) return;
      card.hidden = false;
      // 把当前 source id 记在卡片上：失败/刷新后 watchId 会被清空，重跑按钮改从这里读
      if (p && p.source_id) card.dataset.sid = p.source_id;
      const total = p.phase_total || STEPS.length;
      const doneSet = new Set(p.done_phases || []);
      const failSet = new Set(p.failed_phases || []);
      const running = p.state === "running" ? p.phase : null;
      $("#pipelineTitle").textContent =
        p.state === "done"
          ? "处理完成"
          : p.state === "failed"
          ? "处理中断：" + (p.error || "未知原因")
          : p.state === "open"
          ? "排队中…"
          : "正在处理…";
      $("#pipelineSteps").innerHTML = STEPS.slice(0, total)
        .map(([k, label], i) => {
          const cls = failSet.has(k) ? "is-fail" : doneSet.has(k) ? "is-done" : running === k ? "is-run" : "";
          const mark = failSet.has(k) ? "!" : doneSet.has(k) ? "✓" : running === k ? "…" : String(i + 1);
          const note = running === k && p.phase_note ? ` · ${esc(p.phase_note)}` : "";
          return `<li class="step-item ${cls}"><span class="step-dot">${mark}</span>${esc(
            label
          )}${note}</li>`;
        })
        .join("");
      const st = p.stats || {};
      $("#pipelineStats").textContent =
        `段落 ${st.passages || 0} · 结论 ${st.claims || 0}` +
        (st.concepts ? ` · 新概念 ${st.concepts}` : "") +
        (st.questions ? ` · 新题 ${st.questions}` : "") +
        (st.interview ? ` · 面试题 ${st.interview}` : "");
      const acts = $("#pipelineActions");
      if (acts) acts.hidden = p.state === "open" || p.state === "running" || !failSet.size;
    }

    async function pollOnce(id) {
      const p = await api(`/api/sources/${id}/progress`);
      renderPipeline(p);
      if (p.state === "done" || p.state === "failed") {
        stopWatching();
        loadSources();
        loadCoverage();
        if (p.state === "done") toast("这份资料处理完成：概念、题库、面试素材都更新了", "ok", 4000);
      }
      return p;
    }

    function startWatching(id) {
      watchId = id;
      stopWatching(true);
      watchId = id;
      renderPipeline({ state: "open", phase_total: STEPS.length, stats: {} });
      pollOnce(id).catch(() => {});
      watchTimer = setInterval(() => {
        if (watchId) pollOnce(watchId).catch(() => {});
      }, 4000);
    }

    function stopWatching(keepId) {
      if (watchTimer) {
        clearInterval(watchTimer);
        watchTimer = null;
      }
      if (!keepId) watchId = null;
    }

    $("#btnRerunFailed")?.addEventListener("click", async () => {
      const card = $("#pipelineCard");
      const sid = (card && card.dataset.sid) || watchId;
      if (!sid) return;
      try {
        const p = await api(`/api/sources/${sid}/progress`);
        const failed = (p.failed_phases || [])[0];
        const label = (STEPS.find((s) => s[0] === failed) || [])[1] || failed;
        await post(`/api/sources/${sid}/rerun`, failed ? { resume_from: failed } : {});
        toast(failed ? `已从「${label}」阶段重跑` : "已重新排队", "ok");
        startWatching(sid);
      } catch (e) {
        toast("重跑失败：" + e.message, "err");
      }
    });

    // ---- 上传：拖拽或点击选择 ----
    const dropZone = $("#dropZone");
    const fileInput = $("#uploadFile");
    const ALLOWED_EXT = /\.(txt|md|markdown)$/i;

    async function doUpload(file) {
      if (!file) return;
      if (!ALLOWED_EXT.test(file.name)) {
        return toast(`只支持 txt / md 纯文本（收到：${file.name}）`, "warn", 3600);
      }
      const hint = $("#uploadHint");
      if (hint) hint.textContent = "上传中…";
      const fd = new FormData();
      fd.append("file", file);
      // 不再附带当前主题：每份资料都由后端新建一个自己的主题，
      // 否则一份不相干的文件会污染当前主题的讲解、题库和面试。
      try {
        const res = await fetch("/api/sources", {
          method: "POST",
          headers: { "X-Ilearn-Requested": "1" },
          body: fd,
        });
        const d = await res.json();
        if (!d.ok) throw new Error(d.error || "上传失败");
        if (hint) hint.textContent = "";
        if (d.reused) {
          if (d.topic_id) adoptTopic({ topic_id: d.topic_id, name: d.topic_name || file.name });
          toast(
            `这份资料之前传过，直接复用${d.topic_name ? `（主题「${d.topic_name}」）` : ""}，不会再重复切分和造题`,
            "ok",
            3600
          );
          loadSources();
          return;
        }
        // 切到新建的主题：资料落地后直接就能进学习舱学，不必再去主题下拉里找
        if (d.topic_id) adoptTopic({ topic_id: d.topic_id, name: d.topic_name || file.name });
        toast(
          `已建好主题「${d.topic_name || file.name}」，后台开始读资料、提炼知识点、出题`,
          "ok",
          4200
        );
        loadSources();
        loadCoverage();
        startWatching(d.source_id);
      } catch (e) {
        if (hint) hint.textContent = "";
        toast("上传失败：" + e.message, "err");
      }
    }

    if (dropZone && fileInput) {
      dropZone.addEventListener("click", () => fileInput.click());
      dropZone.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          fileInput.click();
        }
      });
      ["dragenter", "dragover"].forEach((ev) =>
        dropZone.addEventListener(ev, (e) => {
          e.preventDefault();
          dropZone.classList.add("is-over");
        })
      );
      ["dragleave", "dragend"].forEach((ev) =>
        dropZone.addEventListener(ev, () => dropZone.classList.remove("is-over"))
      );
      dropZone.addEventListener("drop", (e) => {
        e.preventDefault();
        dropZone.classList.remove("is-over");
        doUpload(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]);
      });
      fileInput.addEventListener("change", () => {
        doUpload(fileInput.files[0]);
        fileInput.value = "";
      });
    }

    // 刷新后把管道接回去：进度来自后台（work_item），不依赖前端内存。
    // 还在跑 → 继续轮询；最近一份已结束 → 也把结果摆出来，让人知道跑完了。
    async function resumePipelines() {
      if (!currentTopic()) return;
      try {
        const d = await api(`/api/sources?topic_id=${currentTopic()}`);
        for (const s of (d.sources || []).slice(0, 5)) {
          const p = await api(`/api/sources/${s.id}/progress`);
          if (p.state === "open" || p.state === "running") {
            startWatching(s.id);
            return;
          }
          if (p.state === "done" || p.state === "failed") {
            renderPipeline(p);
            return;
          }
        }
      } catch (_) {}
    }

    window.__onTopicChange = loadSources;
    loadSources();
    loadCoverage();
    resumePipelines();
  }

  // ---------------------------------------------------------------- 页面：设置（含模型配置 + 用量账本）

  function initSettings() {
    const form = $("#llmForm");
    let days = 14;

    // 只取运行状态，不在公开前端展示端点 / 模型名 / 档位
    api("/api/status")
      .then((d) => {
        const l = d.llm || {};
        const state = $("#llmState");
        if (state) state.textContent = l.custom ? "我的模型" : l.api_key_set ? "已就绪" : "未配置";
        const dotEl = $("#llmDot");
        if (dotEl) dotEl.className = "dot " + (l.api_key_set ? "dot-ok" : "dot-warn");
      })
      .catch(() => {});

    // ---- 账号：修改密码 ----
    // 后端 /api/auth/change-password 一直有，前端此前没有入口 —— 用户只能找管理员。
    const pwdForm = $("#pwdForm");
    if (pwdForm) {
      pwdForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const out = $("#pwdResult");
        const oldPwd = $("#pwdOld").value;
        const newPwd = $("#pwdNew").value;
        const newPwd2 = $("#pwdNew2").value;
        if (!oldPwd || !newPwd) {
          out.textContent = "请填写当前密码和新密码";
          out.style.color = "var(--err)";
          return;
        }
        if (newPwd !== newPwd2) {
          out.textContent = "两次输入的新密码不一致";
          out.style.color = "var(--err)";
          return;
        }
        out.textContent = "保存中…";
        out.style.color = "";
        try {
          await post("/api/auth/change-password", {
            old_password: oldPwd,
            new_password: newPwd,
          });
          pwdForm.reset();
          out.textContent = "已修改，当前登录已换成新凭证";
          out.style.color = "var(--ok)";
          toast("密码已修改");
        } catch (e) {
          out.textContent = "修改失败：" + e.message;
          out.style.color = "var(--err)";
        }
      });
    }

    // ---- 系统默认配置：仅管理员可见可改，页面不再接收任何 key ----
    if (form) {
      api("/api/settings")
        .then((d) => {
          const l = d.llm || {};
          $("#adminLlmCard").hidden = false;
          $("#engineCard").hidden = false;
          $("#llmProvider").value = l.provider || "echo";
          $("#llmBaseUrl").value = l.base_url || "";
          $("#llmModel").value = l.model || "";
          $("#llmTemperature").value = l.temperature ?? 0.2;
          const eff = $("#llmEffort");
          if (eff) eff.value = l.reasoning_effort || "low";
          $("#sysKeyState").textContent =
            `主配置 ${l.api_key_set ? "已设" : "未设"} · 注册用户档 ${(d.llm_guest || {}).api_key_set ? "已设" : "未设"}`;
          $("#engineEnabled").checked = d.engine.enabled;
          $("#engineHeartbeat").value = d.engine.heartbeat_seconds;
          $("#engineWorkers").value = d.engine.workers;
        })
        .catch(() => {});

      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const payload = {
          llm: {
            provider: $("#llmProvider").value,
            base_url: $("#llmBaseUrl").value,
            model: $("#llmModel").value,
            temperature: parseFloat($("#llmTemperature").value) || 0.2,
            reasoning_effort: ($("#llmEffort") || {}).value || "low",
          },
          engine: {
            enabled: $("#engineEnabled").checked,
            heartbeat_seconds: parseInt($("#engineHeartbeat").value, 10) || 600,
            workers: parseInt($("#engineWorkers").value, 10) || 3,
          },
        };
        try {
          await post("/api/settings", payload);
          toast("已保存并生效");
          $("#llmTestResult").textContent = "—";
        } catch (e) {
          toast("保存失败：" + e.message);
        }
      });

      $("#btnLlmTest").addEventListener("click", async () => {
        const out = $("#llmTestResult");
        out.textContent = "测试中…";
        out.style.color = "";
        try {
          const d = await post("/api/llm/test", {
            profile: $("#sysTestProfile").value,
            llm: {
              provider: $("#llmProvider").value,
              base_url: $("#llmBaseUrl").value,
              model: $("#llmModel").value,
            },
          });
          out.textContent = d.ok
            ? `已连接 ${d.model} · ${d.latency_ms}ms · JSON ${d.json_mode ? "支持" : "不支持"}`
            : `连不上：${d.error || "未知错误"}`;
          out.style.color = d.ok ? "var(--ok)" : "var(--err)";
        } catch (e) {
          out.textContent = "连不上：" + e.message;
          out.style.color = "var(--err)";
        }
      });

      $("#engineForm").addEventListener("submit", (ev) => {
        ev.preventDefault();
        form.requestSubmit();
      });
    }

    // ---- 模型用量账本 ----
    async function loadUsage() {
      const kp = $("#usageKpis");
      if (!kp) return;
      try {
        const d = await api(`/api/llm/usage?days=${days}`);
        if (d.scope === "self") {
          // 普通账号看自己的调用账本（额度只剩账号字符预算，见右上角）
          const sm = d.summary || {};
          const cards = [
            `<div class="kpi" style="--i:0"><div class="kpi-label">我的模型调用</div>
             <div class="kpi-value">${Number(sm.calls) || 0}</div><div class="kpi-note">近 ${days} 天</div></div>`,
          ];
          kp.innerHTML = cards.join("");
          countUpNums(kp);
          const chart = $("#usageChart");
          if (chart) {
            chart.innerHTML = `<div class="empty"><p>累计模型调用 ${Number(sm.calls) || 0} 次（含出题、判分、报告与后台任务）</p></div>`;
          }
          const rec = $("#usageRecent");
          if (rec) {
            rec.innerHTML = (d.recent || []).length
              ? (d.recent || [])
                  .map(
                    (r) =>
                      `<li>${esc(r.kind || "chat")} · ${esc(r.model || "")} · ${r.ok ? "成功" : "失败"}</li>`
                  )
                  .join("")
              : '<li class="muted">暂无调用记录</li>';
          }
          return;
        }
        const s = d.summary || {};
        kp.innerHTML = [
          ["调用次数", s.calls ?? 0, "区间内"],
          ["平均耗时", s.avg_latency_ms ?? 0, "毫秒"],
          ["失败", s.fail ?? 0, "连接/格式错误"],
        ]
          .map(
            ([label, val, note], idx) =>
              `<div class="kpi" style="--i:${idx}"><div class="kpi-label">${label}</div>
               <div class="kpi-value">${val}</div><div class="kpi-note">${note}</div></div>`
          )
          .join("");
        countUpNums(kp);
        const chart = $("#usageChart");
        const trend = d.trend || [];
        if (chart) {
          if (!trend.some((r) => r.calls)) {
            chart.innerHTML = '<div class="empty"><p>还没有调用记录。</p></div>';
          } else {
            renderBars(chart, trend, "calls");
          }
        }
        const rec = $("#usageRecent");
        if (rec) {
          rec.innerHTML = (d.recent || []).length
            ? d.recent
                .map(
                  (r) => `<div class="feed-item">
                    <span class="feed-dot ${r.ok ? "lv-info" : "lv-error"}"></span>
                    <div class="feed-body">
                      <div class="feed-msg">${esc(r.kind)} · ${esc(r.model || "—")}</div>
                      <div class="feed-meta">${r.latency_ms}ms · ${fmtRel(r.created_at)}</div>
                    </div>
                  </div>`
                )
                .join("")
            : '<div class="empty small"><p>暂无记录</p></div>';
        }
      } catch (e) {
        toast("用量加载失败：" + e.message);
      }
    }

    $$(".seg-btn[data-days]").forEach((b) =>
      b.addEventListener("click", () => {
        $$(".seg-btn[data-days]").forEach((x) => x.classList.remove("is-on"));
        b.classList.add("is-on");
        days = parseInt(b.dataset.days, 10) || 14;
        loadUsage();
      })
    );

    loadUsage();
  }

  // ---------------------------------------------------------------- 页面：报告

  function initReport() {
    const btn = $("#btnGenReport");
    if (!btn) return;
    btn.addEventListener("click", async () => {
      const topic = currentTopic();
      if (!topic) return toast("先选一个主题");
      try {
        await post("/api/reports/generate", { topic_id: topic, type: "report" });
        toast("已生成");
        setTimeout(() => location.reload(), 800);
      } catch (e) {
        toast("生成失败：" + e.message);
      }
    });
  }

  // ---------------------------------------------------------------- 外观偏好

  /* 偏好写 cookie：<head> 的 boot 脚本会在渲染前读它，切主题不闪屏 */
  function setPref(k, v) {
    document.cookie = `${k}=${v}; path=/; max-age=31536000; samesite=lax`;
  }

  function initTheme() {
    const btn = $("#btnTheme");
    if (!btn) return;
    const glyph = $("#themeIcon");
    const sync = () => {
      const dark = document.documentElement.dataset.themeMode === "dark";
      if (glyph) glyph.setAttribute("href", dark ? "#i-sun" : "#i-moon");
      btn.title = dark ? "切到浅色" : "切到深色";
    };
    sync();
    btn.addEventListener("click", () => {
      const dark = document.documentElement.dataset.themeMode === "dark";
      const next = dark ? "light" : "dark";
      document.documentElement.dataset.themeMode = next;
      setPref("ilearn.theme", next);
      sync();
    });
  }

  function initSidebar() {
    const sb = $("#sidebar");
    if (!sb) return;
    if (document.documentElement.dataset.sidebar === "collapsed") sb.classList.add("is-collapsed");

    const toggle = () => {
      const collapsed = sb.classList.toggle("is-collapsed");
      document.documentElement.dataset.sidebar = collapsed ? "collapsed" : "expanded";
      setPref("ilearn.sidebar", collapsed ? "collapsed" : "expanded");
    };
    const collapseBtn = $("#btnSidebar");
    if (collapseBtn) collapseBtn.addEventListener("click", toggle);

    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && (e.key === "b" || e.key === "B")) {
        e.preventDefault();
        toggle();
      }
    });

    // 窄屏导航：之前 .is-open 从来没人加过，手机上是完全没有入口的死路
    const menuBtn = $("#btnMenu");
    const backdrop = $("#sidebarBackdrop");
    const setOpen = (open) => {
      sb.classList.toggle("is-open", open);
      if (menuBtn) menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
      if (backdrop) backdrop.hidden = !open;
    };
    if (menuBtn) {
      menuBtn.addEventListener("click", () => setOpen(!sb.classList.contains("is-open")));
    }
    if (backdrop) backdrop.addEventListener("click", () => setOpen(false));
    sb.querySelectorAll(".nav-item").forEach((a) => {
      a.addEventListener("click", () => setOpen(false));
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") setOpen(false);
    });
    window.addEventListener("resize", () => {
      if (window.innerWidth > 900) setOpen(false);
    });
  }

  // ---------------------------------------------------------------- 页面：对话

  function initChat() {
    const form = $("#convForm");
    if (!form) return;
    const listEl = $("#convList");
    const bodyEl = $("#convBody");
    const input = $("#convInput");
    let convId = null;
    let mode = "deep";

    // ---- 停止生成：abort 本地 + POST /api/stop 让服务端也收手 ----
    let stopCtl = null; // { rid, ac }
    const btnStop = $("#btnStopConv");
    if (btnStop)
      btnStop.addEventListener("click", () => {
        if (!stopCtl) return;
        post("/api/stop", { request_id: stopCtl.rid }).catch(() => {});
        stopCtl.ac.abort();
      });

    function emptyState() {
      bodyEl.innerHTML = `<div class="empty conv-empty">
        <div class="empty-icon"><svg class="icon"><use href="#i-chat"/></svg></div>
        <p>开始一段对话</p>
      </div>`;
    }

    function pushMsg(role, html) {
      const div = document.createElement("div");
      div.className = `msg msg-${role}`;
      div.innerHTML = `<div class="msg-bubble">${html}</div>`;
      bodyEl.appendChild(div);
      bodyEl.scrollTop = bodyEl.scrollHeight;
      return div;
    }

    async function loadConvs() {
      try {
        const d = await api("/api/conversations");
        const rows = d.conversations || [];
        if (!rows.length) {
          listEl.innerHTML = '<div class="empty small"><p>还没有对话</p></div>';
          return;
        }
        listEl.innerHTML = rows
          .map(
            (c, idx) => `<div class="conv-item ${c.id === convId ? "is-on" : ""}" style="--i:${idx}">
              <div class="conv-item-main" data-id="${esc(c.id)}">
                <span class="conv-title">${esc(c.title)}</span>
                <span class="conv-sub muted small">${esc(c.preview || "（空）")}</span>
                <span class="conv-time muted small">${fmtRel(c.updated_at)}</span>
              </div>
              <button class="btn-icon conv-dots" data-id="${esc(c.id)}" aria-label="更多">
                <svg class="icon"><use href="#i-more"/></svg>
              </button>
            </div>`
          )
          .join("");
        $$(".conv-item-main", listEl).forEach((b) =>
          b.addEventListener("click", () => openConv(b.dataset.id))
        );
        $$(".conv-dots", listEl).forEach((b) =>
          b.addEventListener("click", (e) => {
            e.stopPropagation();
            if (menuTarget === b.dataset.id && !menuEl.hidden) closeMenu();
            else openMenu(b);
          })
        );
      } catch (e) {
        listEl.innerHTML = `<div class="empty small"><p>${esc(e.message)}</p></div>`;
      }
    }

    async function delConv(id) {
      if (!confirm("确定删除这段对话？删除后无法恢复。")) return;
      try {
        await api(`/api/conversations/${id}`, { method: "DELETE" });
        if (convId === id) {
          convId = null;
          $("#convTitle").textContent = "对话";
          $("#convMeta").textContent = "选一个会话，或新建";
          bodyEl.innerHTML = "";
          emptyState();
        }
        loadConvs();
        toast("已删除对话");
      } catch (e) {
        toast("删除失败：" + e.message, "err");
      }
    }

    async function openConv(id) {
      convId = id;
      try {
        const d = await api(`/api/conversations/${id}/messages`);
        const c = d.conversation || {};
        $("#convTitle").textContent = c.title || "对话";
        $("#convMeta").textContent = `${(d.messages || []).length} 条消息`;
        if (c.mode) {
          mode = c.mode;
          $$(".seg-btn[data-mode]").forEach((b) => b.classList.toggle("is-on", b.dataset.mode === mode));
        }
        bodyEl.innerHTML = "";
        const msgs = d.messages || [];
        msgs.forEach((m, idx) => {
          const el = pushMsg(
            m.role,
            m.role === "assistant" ? mdToHtml(m.content) : esc(m.content)
          );
          // 流式回答被打断（切页/刷新/手动停止）：留下明确标记，
          // 否则用户会以为模型就答了这么半截。服务端已把已生成部分落库。
          if (m.role === "assistant" && m.meta && m.meta.interrupted) {
            const note = document.createElement("div");
            note.className = "muted small";
            note.style.marginTop = "4px";
            note.textContent = m.meta.stopped ? "（已手动停止生成）" : "（回答被中断）";
            // 只有最新一条能续写；更早的回答后面已经有新对话了
            if (idx === msgs.length - 1) {
              const btn = document.createElement("button");
              btn.className = "btn-ghost small";
              btn.type = "button";
              btn.textContent = "继续生成";
              btn.style.marginLeft = "8px";
              btn.addEventListener("click", () =>
                resumeMessage(m.id, m.content || "", el, btn, note)
              );
              note.appendChild(btn);
            }
            el.appendChild(note);
          }
        });
        if (!(d.messages || []).length) emptyState();
        loadConvs();
      } catch (e) {
        toast("打开会话失败：" + e.message);
      }
    }

    // 一键续写被打断的回答：服务器带着已写内容继续生成，原地更新这条消息
    async function resumeMessage(mid, partial, el, btn, note) {
      const bubble = el.querySelector(".msg-bubble");
      btn.disabled = true;
      btn.textContent = "继续生成中…";
      let acc = "";
      try {
        const resp = await fetch(
          `/api/conversations/${encodeURIComponent(convId)}/messages/${encodeURIComponent(mid)}/resume`,
          { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }
        );
        if (!resp.ok) {
          const d = await resp.json().catch(() => null);
          if (d && d.rate_limited) showRateLimitPopup(d.error);
          throw new Error((d && d.error) || `HTTP ${resp.status}`);
        }
        if (!resp.body) throw new Error(`HTTP ${resp.status}`);
        const reader = resp.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        let done = null;
        for (;;) {
          const r = await reader.read();
          if (r.done) break;
          buf += dec.decode(r.value, { stream: true });
          let idx;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const chunk = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            const evLine = chunk.split("\n").find((l) => l.startsWith("event:"));
            const dataLine = chunk.split("\n").find((l) => l.startsWith("data:"));
            if (!dataLine) continue;
            let payload = {};
            try { payload = JSON.parse(dataLine.slice(5).trim()); } catch (_) {}
            if (evLine && evLine.includes("done")) { done = payload; }
            else if (payload.delta !== undefined) {
              acc += payload.delta;
              bubble.innerHTML = mdToHtml(partial + acc) + '<span class="cursor"></span>';
              bodyEl.scrollTop = bodyEl.scrollHeight;
            }
          }
        }
        if (!done) throw new Error("连接中断");
        if (done.rate_limited) showRateLimitPopup(done.error);
        if (done.ok === false) throw new Error(done.error || "续写失败");
        bubble.innerHTML = mdToHtml(done.content || (partial + acc));
        note.remove();
      } catch (e) {
        note.textContent = `续写失败：${e.message}`;
        note.appendChild(btn);
        btn.disabled = false;
        btn.textContent = "重试继续";
      } finally {
        $$(".cursor", bodyEl).forEach((n) => n.remove());
      }
    }

    async function send() {
      const text = input.value.trim();
      if (!text) return;
      input.value = "";
      input.style.height = "";
      if (!convId) {
        try {
          const c = await post("/api/conversations", { mode, topic_id: currentTopic() || null });
          convId = c.conversation.id;
          bodyEl.innerHTML = "";
        } catch (e) {
          toast("新建会话失败：" + e.message);
          return;
        }
      }
      pushMsg("user", esc(text));
      const pending = pushMsg("assistant", '<span class="muted">思考中…</span>');
      const bubble = pending.querySelector(".msg-bubble");
      let acc = "";
      let started = false;
      // 停止生成：abort 本地 + 通知服务端收手（否则服务端继续烧 token）
      const rid = "c" + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
      const ac = new AbortController();
      stopCtl = { rid, ac };
      if (btnStop) btnStop.hidden = false;
      try {
        // 流式：fetch + ReadableStream（EventSource 只支持 GET，这里要 POST）
        const resp = await fetch(`/api/conversations/${convId}/stream`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: ac.signal,
          body: JSON.stringify({ message: text, mode, request_id: rid }),
        });
        if (!resp.ok) {
          const qd = await resp.json().catch(() => null);
          if (qd && qd.quota_exhausted) { showQuotaBanner(qd); return; }
          if (qd && qd.rate_limited) showRateLimitPopup(qd.error);
          // 服务端的中文原因比 "HTTP 400" 有用得多（例如"学习舱需要一个主题"）
          throw new Error((qd && qd.error) || `HTTP ${resp.status}`);
        }
        if (!resp.body) throw new Error(`HTTP ${resp.status}`);
        const reader = resp.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        let route = mode;
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let idx;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const chunk = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            const evLine = chunk.split("\n").find((l) => l.startsWith("event:"));
            const dataLine = chunk.split("\n").find((l) => l.startsWith("data:"));
            if (!dataLine) continue;
            let payload = {};
            try {
              payload = JSON.parse(dataLine.slice(5).trim());
            } catch (_) {}
            if (evLine && evLine.includes("meta")) {
              route = payload.route || mode;
            } else if (evLine && evLine.includes("done")) {
              bubble.innerHTML = mdToHtml(payload.answer || acc || "（空回复）");
              $("#convMeta").textContent = `${route} · ${payload.latency_ms}ms`;
              if (payload.rate_limited) showRateLimitPopup(payload.error);
            } else if (payload.delta !== undefined) {
              if (!started) {
                bubble.innerHTML = "";
                started = true;
              }
              acc += payload.delta;
              bubble.innerHTML = mdToHtml(acc) + '<span class="cursor"></span>';
              bodyEl.scrollTop = bodyEl.scrollHeight;
            }
          }
        }
        if (!started && !acc) bubble.innerHTML = '<span class="muted">（空回复）</span>';
      } catch (e) {
        if (e && e.name === "AbortError") {
          // 手动停止：已经出来的部分留在对话里（服务端也会落库半截）
          bubble.innerHTML =
            (acc ? mdToHtml(acc) : "") + '<span class="muted">（已停止生成）</span>';
          toast("已停止生成", "ok");
        } else {
          bubble.innerHTML = `<span class="muted">失败：${esc(e.message)}</span>`;
        }
      } finally {
        stopCtl = null;
        if (btnStop) btnStop.hidden = true;
        $$(".cursor", bodyEl).forEach((el) => el.remove()); // 停止后别再闪
      }
      bodyEl.scrollTop = bodyEl.scrollHeight;
      loadConvs();
    }

    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      send();
    });

    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && !ev.shiftKey) {
        ev.preventDefault();
        send();
      }
    });

    input.addEventListener("input", () => {
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 160) + "px";
    });

    $("#btnNewConv").addEventListener("click", () => {
      convId = null;
      $("#convTitle").textContent = "对话";
      $("#convMeta").textContent = "选一个会话，或新建";
      emptyState();
      loadConvs();
      input.focus();
    });

    // ---- 会话三点菜单：全页共用一个，直接挂到 body ----
    // 不能挂在列表项里：.conv-item 的入场动画带 transform，会让 fixed 失去视口基准；
    // .conv-list 又 overflow 滚动，会把它裁掉。挂 body 最稳。
    const menuEl = document.createElement("div");
    menuEl.className = "conv-menu";
    menuEl.hidden = true;
    menuEl.setAttribute("role", "menu");
    menuEl.innerHTML = '<button class="conv-menu-item" data-act="delete">删除</button>';
    document.body.appendChild(menuEl);

    let menuTarget = null;
    const closeMenu = () => { menuEl.hidden = true; menuTarget = null; };
    const openMenu = (btn) => {
      menuTarget = btn.dataset.id;
      menuEl.hidden = false;
      const r = btn.getBoundingClientRect();
      const w = menuEl.offsetWidth;
      const h = menuEl.offsetHeight;
      // 默认贴按钮下沿、右对齐；快到视口底部就向上翻
      let top = r.bottom + 6;
      if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 6);
      menuEl.style.top = top + "px";
      menuEl.style.left = Math.max(8, r.right - w) + "px";
    };

    menuEl.addEventListener("click", (e) => {
      const it = e.target.closest(".conv-menu-item");
      if (!it) return;
      e.stopPropagation();
      const id = menuTarget;
      closeMenu();
      if (it.dataset.act === "delete") delConv(id);
    });

    document.addEventListener("click", (e) => {
      if (!menuEl.hidden && !e.target.closest(".conv-dots") && !menuEl.contains(e.target)) {
        closeMenu();
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !menuEl.hidden) closeMenu();
    });

    $$(".seg-btn[data-mode]").forEach((b) =>
      b.addEventListener("click", () => {
        $$(".seg-btn[data-mode]").forEach((x) => x.classList.remove("is-on"));
        b.classList.add("is-on");
        mode = b.dataset.mode;
        input.placeholder = mode === "quick" ? "快问：输入消息…" : "深讲：输入消息…";
        // 后端只有 PATCH /conversations/<id>；用 POST 会 405 且被 catch 吞掉
        if (convId) patch(`/api/conversations/${convId}`, { mode }).catch(() => {});
      })
    );

    // 对话不再导出成资料：资料库只收用户自己上传的长文（见 library 页），
    // 混进对话会让主题的知识来源变得说不清 —— 这条入口已下线。

    emptyState();
    loadConvs();
  }

  // ---------------------------------------------------------------- 页面：首次引导

  function initStart() {
    const step0 = $("#step0");
    if (!step0) return;
    const steps = [$("#step0"), $("#step1"), $("#step2"), $("#step3"), $("#step4"), $("#step5")];
    let topicId = null;
    let diagAnswers = {};
    let conceptTarget = 20; // 本次地图生成的知识点数（默认 20，三选一）

    // 引导进度临时存一下：刷新/误关后能按后台真实状态接着走，而不是被扔回第一屏。
    // 只认最近 2 小时的进度 —— 否则很久以后再进这页会被旧主题劫持。
    const START_KEY = "ilearn.start.pending";
    const savePending = (o) => { try { localStorage.setItem(START_KEY, JSON.stringify(o)); } catch (_) {} };
    const clearPending = () => { try { localStorage.removeItem(START_KEY); } catch (_) {} };
    function readPending() {
      try {
        const o = JSON.parse(localStorage.getItem(START_KEY) || "null");
        if (!o || !o.topic_id) return null;
        if (Date.now() - (o.at || 0) > 2 * 3600 * 1000) return null;
        return o;
      } catch (_) {
        return null;
      }
    }

    // 知识点数量：10 / 20 / 30 三个按钮决定这次地图生成多少个知识点
    const countBtns = $$("#countSeg .seg-btn");
    countBtns.forEach((b) =>
      b.addEventListener("click", () => {
        countBtns.forEach((x) => x.classList.remove("is-on"));
        b.classList.add("is-on");
        conceptTarget = parseInt(b.dataset.count, 10) || 20;
      })
    );

    function go(i) {
      steps.forEach((s, j) => (s.hidden = j !== i));
      if (i === 0) $("#startInput").focus();
    }

    $$("[data-step]").forEach((b) =>
      b.addEventListener("click", () => go(parseInt(b.dataset.step, 10) || 0))
    );

    // 「新建另一个主题」：清掉本次引导进度回到第一步，别再被 resumeIfAny 拉回旧主题。
    // 之前引导走到「还没有概念」这步就没有任何出口，用户既看不到概念、也建不了新主题。
    const btnNewTopic = $("#btnNewTopic");
    if (btnNewTopic)
      btnNewTopic.addEventListener("click", () => {
        clearPending();
        topicId = null;
        diagAnswers = {};
        $("#startInput").value = "";
        go(0);
      });

    // 0 → 1：从用户的一句话里粗抽主题名
    function toStep1() {
      const v = $("#startInput").value.trim();
      if (!v) return toast("先说想学什么");
      const name =
        v
          .replace(/^我想(要)?(搞懂|了解|学习|学会|掌握|入门)?/, "")
          .replace(/的?(知识|知识。)?[。？!！]?$/, "")
          .trim() || v;
      $("#topicName").value = name.slice(0, 40);
      go(1);
    }
    $("#btnStartGo").addEventListener("click", toStep1);
    $("#startInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") toStep1();
    });

    // 1 → 2：建主题（目标 + 知识点数量）+ 触发后台建图
    $("#btnTopicOk").addEventListener("click", async () => {
      const name = $("#topicName").value.trim();
      if (!name) return toast("主题名不能为空");
      try {
        const t = await post("/api/topics", {
          name,
          goal_type: $("#goalType").value,
          concept_target: conceptTarget,
        });
        topicId = t.topic_id;
        // 立刻把全局主题切到新主题：否则建完去学习舱看到的还是上一个主题
        adoptTopic({ topic_id: topicId, name });
        savePending({ topic_id: topicId, name, at: Date.now() });
        await post(`/api/topics/${topicId}/map`, {});
        go(2);
        pollMap();
      } catch (e) {
        toast("创建失败：" + e.message);
      }
    });

    // 2：轮询建图进度
    let mapTimer = null;
    async function pollMap() {
      let waited = 0;
      const tick = async () => {
        try {
          const d = await api(`/api/map?topic_id=${topicId}`);
          const pending = d.pending_map || 0;
          const has = !!d.topic.has_map;
          // 进度条：诚实的"已等待"估算（建图是多次大模型调用，无法精确到百分比）
          $("#mapBar").style.width = has ? "100%" : Math.min(90, 8 + waited * 0.6) + "%";
          $("#mapStatus").textContent = has
            ? "地图已生成"
            : pending
              ? `正在构建知识地图…已等待约 ${Math.round(waited)} 秒`
              : "建图任务已完成，正在整理…";
          if (has || (!pending && waited >= 5)) {
            clearInterval(mapTimer);
            setTimeout(() => {
              loadConcepts();
              go(3);
            }, 400);
            return;
          }
        } catch (e) {
          /* 轮询失败先等 */
        }
        waited += 2.5;
        if (waited > 240) {
          clearInterval(mapTimer);
          toast("地图还在后台跑，先用已有概念摸底");
          loadConcepts();
          go(3);
        }
      };
      await tick();
      mapTimer = setInterval(tick, 2500);
    }

    // 3：摸底自报
    async function loadConcepts() {
      const d = await api(`/api/map?topic_id=${topicId}`);
      const all = d.concepts || [];
      const must = all.filter((c) => c.goal_relevance === "must");
      const pool = (must.length ? must : all).slice(0, 8);
      const list = $("#diagList");
      if (!pool.length) {
        // 地图没生成出来（建图失败 / 主题被删）：别只甩一句「还没有概念」把用户困死，
        // 给一个重试出口，也保留「换主题」的顶部入口。
        list.innerHTML =
          '<div class="empty"><p>还没有概念：地图可能还没生成或生成失败。</p>' +
          '<div class="row" style="margin-top:10px; justify-content:center">' +
          '<button class="btn-primary btn-sm" id="btnRetryMap">重新生成地图</button></div></div>';
        const rb = $("#btnRetryMap");
        if (rb)
          rb.addEventListener("click", async () => {
            rb.disabled = true;
            rb.textContent = "生成中…";
            try {
              await post(`/api/topics/${topicId}/map`, { force: true });
              go(2);
              pollMap();
            } catch (e) {
              toast("重试失败：" + e.message, "err");
              rb.disabled = false;
              rb.textContent = "重新生成地图";
            }
          });
        return;
      }
      list.innerHTML = pool
        .map(
          (c) => `<div class="diag-row" data-id="${esc(c.id)}">
            <div class="diag-name">
              <span class="diag-title">${esc(c.name)}</span>
              ${c.one_line ? `<span class="muted small">${esc(c.one_line)}</span>` : ""}
            </div>
            <div class="seg diag-seg">
              ${["没听过", "听过讲不清", "能讲清", "能应用"]
                .map((t, i) => `<button class="seg-btn diag-btn" data-state="${i}">${t}</button>`)
                .join("")}
            </div>
          </div>`
        )
        .join("");
      $$(".diag-row").forEach((row) => {
        row.querySelectorAll(".diag-btn").forEach((b) =>
          b.addEventListener("click", () => {
            row.querySelectorAll(".diag-btn").forEach((x) => x.classList.remove("is-on"));
            b.classList.add("is-on");
            diagAnswers[row.dataset.id] = parseInt(b.dataset.state, 10);
          })
        );
      });
    }

    $("#btnBackDiag").addEventListener("click", () => go(3));

    // 3 → 4：提交诊断（自报「能讲清/能应用」的，先做 30 秒校准再出报告）
    let checkupItems = [];
    let calibItems = [];
    $("#btnDiagDone").addEventListener("click", async () => {
      const items = Object.entries(diagAnswers).map(([concept_id, self_state]) => ({
        concept_id,
        self_state,
      }));
      if (!items.length) {
        return toast("先给几个概念做个自报（没听过也算一种回答）");
      }
      let d = null;
      try {
        d = await post("/api/diagnose", { items });
      } catch (e) {
        toast("提交失败：" + e.message);
        return;
      }
      checkupItems = items;
      calibItems = (d && d.calibrate) || [];
      if (calibItems.length) {
        renderCalib(calibItems);
        $("#calibBox").hidden = false;
        $("#checkupBody").hidden = true;
      } else {
        renderCalib([]);
        $("#calibBox").hidden = true;
        $("#checkupBody").hidden = false;
        renderCheckup(items);
      }
      go(4);
    });

    // 校准题：概念名 + 验证问题 + 一句话作答（留空 = 承认讲不清）
    function renderCalib(list) {
      const box = $("#calibList");
      if (!box) return;
      box.innerHTML = list
        .map(
          (c, i) => `<div class="diag-row" style="display:block" data-cid="${esc(c.concept_id)}">
            <div class="diag-name">
              <span class="diag-title">${esc(c.name)}</span>
              <span class="chip chip-${c.self_state}">你自报：${
                STATE_LABEL[c.self_state] || ""
              }</span>
            </div>
            <div class="muted small" style="margin:6px 0">${esc(c.question)}</div>
            <textarea class="calib-answer" data-i="${i}" rows="2"
              placeholder="用自己的话答一句就够；答不上来就留空"></textarea>
          </div>`
        )
        .join("");
    }

    $("#btnCalibDone").addEventListener("click", async () => {
      const answers = $$(".calib-answer").map((t) => (t.value || "").trim());
      const items = calibItems.map((c, i) => ({
        concept_id: c.concept_id,
        self_state: c.self_state,
        question: c.question,
        answer: answers[i] || "",
      }));
      if (!items.length) return;
      const btn = $("#btnCalibDone");
      btn.disabled = true;
      btn.textContent = "判分中…";
      try {
        const r = await post("/api/diagnose/verify", { items });
        const byId = {};
        (r.items || []).forEach((x) => {
          byId[x.concept_id] = x;
        });
        checkupItems = checkupItems.map((it) => {
          const x = byId[it.concept_id];
          return x && typeof x.self_state === "number"
            ? { ...it, self_state: x.self_state }
            : it;
        });
        const demoted = (r.items || []).filter((x) => x.demoted);
        if (demoted.length) {
          toast(
            `校准降档：${demoted.map((x) => x.name).join("、")} —— 这几项会重新排回学习队列`,
            "warn",
            5600
          );
        } else {
          toast("校准通过：确实讲得出机制，这几项按你自报的档位算", "ok", 3600);
        }
        renderCalib([]);
        renderCheckup(checkupItems);
        $("#calibBox").hidden = true;
        $("#checkupBody").hidden = false;
      } catch (e) {
        toast("验证失败：" + (e.message || "请稍后再试"));
      } finally {
        btn.disabled = false;
        btn.textContent = "提交验证";
      }
    });

    $("#btnCalibSkip").addEventListener("click", () => {
      renderCalib([]);
      renderCheckup(checkupItems);
      $("#calibBox").hidden = true;
      $("#checkupBody").hidden = false;
      toast("已跳过校准：这几项按自报算，没有证据支撑", "warn", 4000);
    });

    const STATE_LABEL = { 0: "没听过", 1: "听过讲不清", 2: "能讲清", 3: "能应用" };

    function renderCheckup(items) {
      const names = {};
      $$(".diag-row").forEach((r) => {
        names[r.dataset.id] = r.querySelector(".diag-title").textContent;
      });
      const groups = [[], [], [], []];
      items.forEach((it) => groups[it.self_state].push(it));
      $("#checkupKpis").innerHTML = [
        ["待新学", groups[0].length, "没听过：学习舱先给补丁式短讲"],
        ["需要 primer", groups[1].length, "听过讲不清：先给 90 秒 primer"],
        ["能讲清", groups[2].length, "学习舱直接讲机制与边界，3 天后复验"],
        ["能应用", groups[3].length, "学习舱不讲课，直接给案例题检验"],
      ]
        .map(
          ([l, v, n]) =>
            `<div class="kpi"><div class="kpi-label">${l}</div><div class="kpi-value">${v}</div><div class="kpi-note">${n}</div></div>`
        )
        .join("");
      $("#checkupList").innerHTML = items.length
        ? items
            .map(
              (it) =>
                `<div class="checkup-row"><span class="chip chip-${it.self_state}">${
                  STATE_LABEL[it.self_state]
                }</span><span>${esc(names[it.concept_id] || it.concept_id)}</span></div>`
            )
            .join("")
        : '<div class="empty"><p>已跳过摸底。</p></div>';
    }

    // 4 → 5：不再自动造题库（那是全系统最费 token 的动作，按需在练习页造）
    $("#btnMakePlan").addEventListener("click", () => {
      clearPending(); // 引导走完了，不用再续
      go(5);
    });

    // 刷新/中途离开回来：按后台真实状态接着走。
    // 建图是后台任务（DB 里的 work_item），刷新不会把它停掉 —— 所以这里只是"把界面接回去"。
    const TWO_HOURS = 2 * 3600 * 1000;
    const parseAt = (iso) =>
      iso ? new Date(/Z$|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z").getTime() : 0;

    async function resumeIfAny() {
      let p = readPending();
      if (!p) {
        // 本地没进度（比如这次刷新发生在这次改动之前）：2 小时内刚建、且地图已就绪的主题也接回去
        try {
          const d = await api("/api/topics");
          const t = (d.topics || [])[0];
          if (t && t.has_map && t.created_at && Date.now() - parseAt(t.created_at) < TWO_HOURS) {
            p = { topic_id: t.id, name: t.name, at: Date.now() };
          }
        } catch (_) {}
      }
      if (!p) return false;
      topicId = p.topic_id;
      try {
        const m = await api(`/api/map?topic_id=${topicId}`);
        const has = !!(m.topic && m.topic.has_map) || (m.concepts || []).length > 0;
        const pending = m.pending_map || 0;
        if (has) {
          toast(`已回到「${p.name || "这个主题"}」：地图已生成，接着摸底`, "ok", 3600);
          loadConcepts();
          go(3);
          return true;
        }
        if (pending) {
          toast("上次那张地图还在后台跑，继续等它完成", "ok", 3400);
        } else {
          // 既没地图也没排队 = 上次没跑起来，补一次，别让人干等
          await post(`/api/topics/${topicId}/map`, {});
          toast("上次建图没跑起来，已重新排队", "warn", 3400);
        }
        go(2);
        pollMap();
        return true;
      } catch (_) {
        return false;
      }
    }

    resumeIfAny().then((ok) => { if (!ok) go(0); });
  }

  // ---------------------------------------------------------------- 页面：总览（仪表盘）

  function fmtRel(iso) {
    if (!iso) return "";
    const t = new Date(/Z$|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z").getTime();
    const diff = (Date.now() - t) / 1000;
    if (diff < 60) return "刚刚";
    if (diff < 3600) return Math.floor(diff / 60) + " 分钟前";
    if (diff < 86400) return Math.floor(diff / 3600) + " 小时前";
    return `${new Date(t).getMonth() + 1}/${new Date(t).getDate()}`;
  }

  // KPI 数字滚动：纯数字（可含小数/结尾%）从 0 滚到目标值，非数字（—、8/25）直接显示
  function countUpNums(root) {
    $$(".kpi-value", root).forEach((el) => {
      const m = el.textContent.trim().match(/^(-?\d+(?:\.\d+)?)(%?)$/);
      if (!m) return;
      const target = parseFloat(m[1]);
      const suf = m[2] || "";
      const dec = (m[1].split(".")[1] || "").length;
      const dur = 600;
      const t0 = performance.now();
      const tick = (t) => {
        const p = Math.min(1, (t - t0) / dur);
        const e = 1 - Math.pow(1 - p, 3);
        el.textContent = (target * e).toFixed(dec) + suf;
        if (p < 1) requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    });
  }

  function renderBars(el, rows, key) {
    const vals = rows.map((r) => Number(r[key]) || 0);
    const max = Math.max(1, ...vals);
    const bars = rows
      .map((r, i) => {
        const v = Number(r[key]) || 0;
        const h = Math.round((v / max) * 100);
        const isLast = i === rows.length - 1;
        return `<div class="bar-wrap${isLast ? " is-today" : ""}" style="--i:${i}" title="${esc(r.date)}：${v}"><div class="bar" style="height:${
          v ? Math.max(6, h) : 0
        }%"></div></div>`;
      })
      .join("");
    el.innerHTML = `<div class="bars">${bars}</div>
      <div class="bars-axis"><span>${esc((rows[0] || {}).date || "")}</span>
      <span>${esc((rows[rows.length - 1] || {}).date || "")}</span></div>`;
  }

  function initDashboard() {
    const kpis = $("#kpis");
    if (!kpis) return;
    let days = 14;

    async function loadDash() {
      try {
        const d = await api(`/api/dashboard?days=${days}`);
        const k = d.kpi || {};
        const cards = [
          { label: "待复习", val: k.due_now, note: "到期概念", icon: "i-practice", tone: "warn" },
          { label: "已掌握", val: `${k.mastered ?? 0}/${k.tracked ?? 0}`, note: "掌握度 ≥ 0.8", icon: "i-map", tone: "ok" },
          { label: "连续天数", val: k.streak_days ?? 0, note: "今天练过即计入", icon: "i-activity", tone: "accent" },
          { label: "区间练习", val: k.attempts_period ?? 0, note: `近 7 天 ${k.attempts_7d ?? 0} 次`, icon: "i-today", tone: "slate" },
          { label: "平均分", val: k.avg_score == null ? "—" : Math.round(k.avg_score * 100) + "%", note: "按有评分记录算", icon: "i-practice", tone: "violet" },
          { label: "未解误解", val: k.misconceptions ?? 0, note: "做对后自动消除", icon: "i-x", tone: "err" },
        ];
        kpis.innerHTML = cards
          .map(
            (c, idx) =>
              `<div class="kpi" style="--i:${idx}">
                 <div class="kpi-top">
                   <span class="kpi-icon tone-${c.tone}"><svg class="icon"><use href="#${c.icon}"/></svg></span>
                   <span class="kpi-label">${c.label}</span>
                 </div>
                 <div class="kpi-value">${c.val ?? "—"}</div>
                 <div class="kpi-note">${c.note}</div>
               </div>`
          )
          .join("");
        countUpNums(kpis);

        const chart = $("#trendChart");
        const trend = d.trend || [];
        const total = trend.reduce((a, b) => a + (b.attempts || 0), 0);
        if (chart) {
          if (!total) {
            chart.innerHTML =
              '<div class="empty"><p>还没有练习记录。</p></div>';
          } else {
            renderBars(chart, trend, "attempts");
          }
        }
        const meta = $("#trendMeta");
        if (meta) {
          meta.textContent = `练习 ${total} 次 · 主题 ${k.topics ?? 0} · 概念 ${
            k.concepts ?? 0
          } · 会话 ${k.conversations ?? 0}`;
        }

        const feed = $("#dashFeed");
        if (feed) {
          // 事件里的 actor 是内部角色代号，直接显示会让人看到 cartographer、
          // termchain 这类词。活动流只用中文说法。
          const ACTOR_LABEL = {
            mainagent: "系统",
            engine: "引擎",
            cartographer: "知识地图",
            examiner: "题库",
            bank: "题库",
            book: "资料处理",
            librarian: "资料解析",
            extractor: "结论抽取",
            termchain: "术语图谱",
            interviewer: "模拟面试",
            planner: "学习计划",
            tutor: "学习舱",
            reporter: "报告",
            critic: "一致性审查",
          };
          feed.innerHTML = (d.events || []).length
            ? d.events
                .map(
                  (e, idx) => `<div class="feed-item" style="--i:${idx}">
                    <span class="feed-dot lv-${esc(e.level || "info")}"></span>
                    <div class="feed-body">
                      <div class="feed-msg">${esc(e.message)}</div>
                      <div class="feed-meta">${esc(
                        ACTOR_LABEL[e.actor] || e.actor
                      )} · ${fmtRel(e.created_at)}</div>
                    </div>
                  </div>`
                )
                .join("")
            : '<div class="empty"><p>等待事件…</p></div>';
        }

        const tl = $("#dashTopics");
        if (tl) {
          tl.innerHTML = (d.topics || []).length
            ? d.topics
                .map(
                  (t, idx) => `<a class="topic-row" style="--i:${idx}" href="/practice">
                    <span class="topic-name">${esc(t.name)}</span>
                    <span class="muted small">${t.concepts} 概念 · ${esc(t.evidence)}${
                      t.has_map ? "" : " · 建图中"
                    }</span>
                  </a>`
                )
                .join("")
            : '<div class="empty"><p>还没有主题。点左上角「+ 学新主题」，或去「对话」说一句"我想搞懂 XXX"。</p></div>';
        }
      } catch (e) {
        toast("总览加载失败：" + e.message);
      }
    }

    async function loadPlan() {
      const plan = $("#todayPlan");
      if (!plan) return;
      try {
        // 不再由 UI 选时间预算：/api/today 按默认档排今日计划
        const d = await api(`/api/today?topic_id=${currentTopic()}`);
        const p = d.plan || {};
        const rows = [];
        rows.push(
          `<li class="plan-item"><span class="step">① 复习 ${
            (p.reviews || []).length
          } 个到期概念</span></li>`
        );
        (p.reviews || []).forEach((r) =>
          rows.push(
            `<li class="plan-item clickable"><span class="step">↳ 到期：${esc(
              r.name || r.concept_id
            )}</span><a class="eta" href="/practice?concept_id=${esc(
              r.concept_id
            )}">去复习 →</a></li>`
          )
        );
        (p.lessons || []).forEach((l) =>
          rows.push(
            `<li class="plan-item"><span class="step">② 新学：${esc(l.name)}</span>
             <a class="eta" href="/study?concept_name=${encodeURIComponent(l.name)}&one_line=${encodeURIComponent(l.one_line || "")}">开讲 →</a></li>`
          )
        );
        if (p.outputs)
          rows.push(
            '<li class="plan-item"><span class="step">③ 输出：用一句话讲清它</span></li>'
          );
        plan.innerHTML = rows.join("") || '<li class="plan-item muted">（今天没有安排）</li>';
      } catch (e) {
        plan.innerHTML = `<li class="plan-item muted">计划加载失败：${esc(e.message)}</li>`;
      }
    }

    function loadAll() {
      loadDash();
      loadPlan();
    }

    $$(".seg-btn[data-days]").forEach((b) =>
      b.addEventListener("click", () => {
        $$(".seg-btn[data-days]").forEach((x) => x.classList.remove("is-on"));
        b.classList.add("is-on");
        days = parseInt(b.dataset.days, 10) || 14;
        loadDash();
      })
    );

    window.__onTopicChange = loadAll;
    loadAll();
    setInterval(loadDash, 30000);
  }

  // ---------------------------------------------------------------- 启动

  function initGlobal() {
    initTopicSelect();
    initTheme();
    initSidebar();
    initJobsChip();

    $$(".nav-item").forEach((a) => {
      if (a.dataset.nav === page) a.classList.add("is-on");
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
        // 对话页的表单类名是 conv-composer，只查 form.composer 会漏掉它
        const f = $("form.composer, form.conv-composer");
        if (f && !f.hidden) f.requestSubmit();
      }
    });
  }

  // ---------------------------------------------------------------- 后台任务指示器
  /* 队列任务（资料处理/建图/造题/术语图谱）状态存在 DB 里，切页面、刷新、
     重启服务都不丢 —— 但用户看不见就等于没跑。这里每 4 秒查一次 /api/jobs，
     顶栏亮个「后台任务 N」，点开能看到具体在做什么；跑完给一次 toast。

     轮询只在已登录时开：未登录查 /api/jobs 会被 401 拦，没必要白打。 */
  function initJobsChip() {
    const chip = $("#jobsChip");
    const pop = $("#jobsPop");
    const body = $("#jobsPopBody");
    if (!chip || !pop || !body) return;

    const SEEN_KEY = "ilearn.jobs.seen";
    let seen = new Set();
    try {
      seen = new Set(JSON.parse(sessionStorage.getItem(SEEN_KEY) || "[]"));
    } catch (_) {}
    let timer = null;

    // 运行时长：造题 / 资料处理动辄几分钟，只写「进行中」会让人以为卡死。
    // 后端时间戳是 UTC 但不带时区（"2026-11-18T17:22:09"），直接 Date.parse
    // 会被浏览器当成本地时间：东八区用户凭空多出 8 小时，「刚跑 3 分钟」显示成
    // 「480 分」。这里和其它页面一致，缺时区标记时补 Z 再解析。
    const parseAt = (iso) =>
      iso ? new Date(/Z$|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z").getTime() : NaN;
    const elapsed = (j) => {
      if (j.state !== "running" || !j.created_at) return "";
      const s = Math.max(0, Math.round((Date.now() - parseAt(j.created_at)) / 1000));
      if (!Number.isFinite(s)) return "";
      return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${s % 60} 秒`;
    };

    const paint = (items) => {
      const total = items.length;
      chip.hidden = total === 0;
      if (!total) pop.hidden = true; // 任务跑完就收起浮层，不把过期列表留在屏幕上
      if (total) {
        $("#jobsChipText").textContent = `后台任务 ${total}`;
        chip.title = items
          .map((j) => {
            const t = elapsed(j);
            return j.label + (j.state === "running" ? `（进行中${t ? " " + t : ""}）` : "（排队）");
          })
          .join("、");
      }
      chip.classList.toggle(
        "is-running",
        items.some((j) => j.state === "running")
      );
      const bar = (j) => {
        // 造题库一次十几分钟，只有「进行中」看不出有没有往前走；
        // progress 只在后台任务真的上报进度时才出现。
        // 两种上报方式：按 done/total 计数（造题），或按 percent 估算
        // （术语谱系这种单次长调用拿不到稳定的分母）。
        const pr = j.progress;
        if (!pr) return "";
        const hasPct = pr.percent !== undefined && pr.percent !== null && Number.isFinite(Number(pr.percent));
        if (!hasPct && !Number(pr.total)) return "";
        let pct, text;
        if (hasPct) {
          pct = Math.max(0, Math.min(100, Math.round(Number(pr.percent))));
          text = `${pct}%`;
        } else {
          const totalN = Number(pr.total);
          const done = Math.max(0, Math.min(Number(pr.done) || 0, totalN));
          pct = Math.round((done / totalN) * 100);
          text = `${done}/${totalN}`;
        }
        if (pr.note) text += ` · ${esc(pr.note)}`;
        return (
          `<div class="jobs-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}">` +
          `<div class="jobs-progress-bar" style="width:${pct}%"></div></div>` +
          `<div class="jobs-progress-text">${text}</div>`
        );
      };
      body.innerHTML = total
        ? items
            .map(
              (j) =>
                `<div class="jobs-item">` +
                `<div class="jobs-row">` +
                `<span class="jobs-state ${j.state}" aria-hidden="true"></span>` +
                `<span class="jobs-label">${esc(j.label)}</span>` +
                `<span class="jobs-state-text">${
                  j.state === "running" ? `进行中${elapsed(j) ? " " + elapsed(j) : ""}` : "排队中"
                }</span>` +
                (j.topic_name ? `<span class="jobs-topic">${esc(j.topic_name)}</span>` : "") +
                (j.attempts ? `<span class="jobs-topic">重试 ${j.attempts} 次</span>` : "") +
                `</div>` +
                bar(j) +
                `</div>`
            )
            .join("")
        : '<div class="jobs-empty">没有正在运行的任务</div>';
    };

    // 完成提示：最近两分钟内结束的任务，每个只提示一次（sessionStorage 记 id）
    const notifyDone = (recent) => {
      let changed = false;
      (recent || []).forEach((j) => {
        if (!j.id || seen.has(j.id)) return;
        seen.add(j.id);
        changed = true;
        if (j.state === "done") toast(`${j.label}已完成`, "ok", 3200);
        else if (j.rate_limited) {
          toast(`${j.label}被网关限流，可稍后重试`, "err", 5200);
          showRateLimitPopup(j.error);
        } else toast(`${j.label}失败：${j.error || "原因见任务详情"}`, "err", 5200);
        document.dispatchEvent(new CustomEvent("ilearn:job-done", { detail: j }));
      });
      if (changed) {
        try {
          sessionStorage.setItem(SEEN_KEY, JSON.stringify([...seen].slice(-50)));
        } catch (_) {}
      }
    };

    async function tick() {
      try {
        const d = await api("/api/jobs");
        paint(d.items || []);
        // 后台任务被限流时（可能正在自动重试），也提示一次；
        // showRateLimitPopup 自带 10 分钟冷却，不会每 4 秒刷屏。
        if ([...(d.items || []), ...(d.recent || [])].some((j) => j.rate_limited)) {
          showRateLimitPopup();
        }
        notifyDone(d.recent);
      } catch (e) {
        // 未登录 / 服务不可用：收起指示器，别打扰浏览
        chip.hidden = true;
        pop.hidden = true;
        if (String(e && e.message).includes("401")) stop();
      }
    }

    function start() {
      if (timer) return;
      tick();
      timer = setInterval(tick, 4000);
    }
    function stop() {
      clearInterval(timer);
      timer = null;
    }

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) stop();
      else start();
    });

    // 手动刷新入口：入队后立刻查一次，不用等 4 秒
    window.ilearnJobsRefresh = tick;

    chip.addEventListener("click", (e) => {
      e.stopPropagation();
      pop.hidden = !pop.hidden;
      if (pop.hidden) return;
      const r = chip.getBoundingClientRect();
      pop.style.top = r.bottom + 8 + "px";
      pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - pop.offsetWidth - 8)) + "px";
    });
    document.addEventListener("click", (e) => {
      if (!pop.hidden && !pop.contains(e.target)) pop.hidden = true;
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") pop.hidden = true;
    });
    pop.addEventListener("click", (e) => e.stopPropagation());

    authReady.then(() => {
      const btn = $("#btnAuth");
      if (btn && btn.dataset.logged === "1") start();
    });
  }

  // 本页说明 = 贴在问号按钮下方的小浮卡（非全屏弹窗）
  function initHelp() {
    const btn = document.getElementById("btnHelp");
    if (!btn) return;
    const card = document.getElementById("helpModal");
    const body = document.getElementById("helpBody");
    if (!card || !body) return;

    const isOpen = () => !card.hidden;
    const close = () => { card.hidden = true; };

    // 跟着按钮定位：默认落在下方、右对齐；下方空间不够就翻到上方
    const place = () => {
      card.hidden = false;
      const r = btn.getBoundingClientRect();
      const w = card.offsetWidth;
      const h = card.offsetHeight;
      let top = r.bottom + 8;
      if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 8);
      const left = Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8));
      card.style.top = top + "px";
      card.style.left = left + "px";
    };

    const open = () => {
      const src = document.querySelector(".page-help");
      if (src) {
        // 只要正文：各页 .page-help 段首自带 <svg> 图标，别把它抄进卡片
        const clone = src.cloneNode(true);
        clone.querySelectorAll("svg, .icon, use").forEach((n) => n.remove());
        body.innerHTML = clone.innerHTML.trim() || '<p class="muted">（暂无说明）</p>';
      } else {
        body.innerHTML = '<p class="muted">（暂无说明）</p>';
      }
      place();
    };

    btn.addEventListener("click", (e) => { e.stopPropagation(); isOpen() ? close() : open(); });
    card.addEventListener("click", (e) => e.stopPropagation()); // 卡内操作不当作"点别处"
    document.addEventListener("click", () => { if (isOpen()) close(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && isOpen()) close(); });
    window.addEventListener("resize", () => { if (isOpen()) place(); });
  }

  function initTerms() {
    const $seed = $("#seedInput");
    const $b = $("#rngBreadth"), $bk = $("#rngBack"), $fw = $("#rngFwd");
    const $vb = $("#valBreadth"), $vbk = $("#valBack"), $vfw = $("#valFwd");
    const $gen = $("#btnGenerate");
    const $status = $("#genStatus");
    const $graphCard = $("#graphCard");
    const $canvas = $("#termCanvas");
    const $viewport = $("#termViewport");
    const $edges = $("#termEdges");
    const $history = $("#historyList");
    const $adoptBar = $("#adoptBar");
    const $adoptCount = $("#adoptCount");
    const $adoptRing = $("#adoptRing"), $adoptTopic = $("#adoptTopic");
    const $adoptStatus = $("#adoptStatus");
    const $btnAdoptAll = $("#btnAdoptAll"), $btnAdoptClear = $("#btnAdoptClear"), $btnAdopt = $("#btnAdopt");
    let pollTimer = null;
    let lastGraph = null, lastSeed = "", currentChainId = "";
    // 整图缩放到容器：画布本身仍按力导向需要的尺寸生成（节点要空间），
    // 只是用一个 scale 把它塞进可视区，生成完不用滚动就能看到整体轮廓。
    let graphW = 0, graphH = 0, fitK = 1;
    let userMoved = false;  // 用户手动拖过节点后，自动收敛结束不再改视野
    function fitView() {
      if (!graphW || !graphH) return;
      const $outer = $("#termGraph");
      const availW = Math.max(320, $outer.clientWidth || 900);
      const availH = Math.max(320, Math.min(window.innerHeight * 0.72, 860));
      // 按节点实际占据的范围算，而不是按给力导向预留的大画布：
      // 画布比内容大一圈，照画布缩放就会"图太小、四周一大片空白"。
      let minX = 0, minY = 0, maxX = graphW, maxY = graphH;
      const ns = simState ? simState.nodes : null;
      if (ns && ns.length) {
        minX = Infinity; minY = Infinity; maxX = -Infinity; maxY = -Infinity;
        ns.forEach((n) => {
          minX = Math.min(minX, n.x - 96);
          maxX = Math.max(maxX, n.x + 96);
          minY = Math.min(minY, n.y - 52);
          maxY = Math.max(maxY, n.y + 52);
        });
      }
      const pad = 12;
      const bw = Math.max(1, maxX - minX), bh = Math.max(1, maxY - minY);
      // 下限 0.45：再小字就看不清，宁可出滚动条；上限 1：不放大到糊。
      // 用户反馈整图偏小，这里整体再放大 1.25 倍（上限也从 1 抬到 1.25，轻微放大不糊）。
      const GRAPH_ZOOM = 1.25;
      const k =
        Math.max(0.45, Math.min((availW - pad * 2) / bw, (availH - pad * 2) / bh, 1)) *
        GRAPH_ZOOM;
      fitK = k;
      $canvas.style.transform =
        `translate(${pad - minX * k}px, ${pad - minY * k}px) scale(${k})`;
      $viewport.style.width = Math.round(bw * k + pad * 2) + "px";
      $viewport.style.height = Math.round(bh * k + pad * 2) + "px";
      // 正好铺满时不需要滚动；万一内容仍超出（触到 0.45 下限），居中开始看
      requestAnimationFrame(() => {
        $outer.scrollLeft = Math.max(0, ($outer.scrollWidth - $outer.clientWidth) / 2);
      });
    }
    let selected = new Set();
    let ringByName = new Map();

    const adoptStatus = (msg, kind) => {
      $adoptStatus.textContent = msg;
      $adoptStatus.style.color = kind === "err" ? "var(--danger,#dc2626)" : (kind === "ok" ? "var(--ok,#16a34a)" : "");
    };

    function syncSelected() {
      $adoptCount.textContent = `已选 ${selected.size} 个`;
      $btnAdopt.disabled = !selected.size || !currentChainId;
      // 有选中时：选中的高亮，其余变淡 —— 一眼看出哪些会进学习舱
      $canvas.classList.toggle("has-selection", selected.size > 0);
      $canvas.querySelectorAll(".node-card").forEach((card) => {
        const on = selected.has(card.dataset.name);
        card.classList.toggle("is-selected", on);
        const box = card.querySelector(".node-check");
        if (box) box.checked = on;
      });
    }

    function toggleSelect(name) {
      if (selected.has(name)) selected.delete(name);
      else selected.add(name);
      syncSelected();
    }

    function selectByRing(v) {
      if (!v) return;
      // 「距离 N」= 种子到距离 N 以内的全部节点（含种子与中间各层），不是只选第 N 层
      const limit = v === "all" ? Infinity : Number(v);
      ringByName.forEach((r, name) => {
        if (r <= limit) selected.add(name);
      });
      // 全选按钮等价于选最大距离；下拉里不再单独放「全部节点」
      $adoptRing.value = v === "all" ? String(Math.max(...ringByName.values())) : v;
      syncSelected();
    }

    async function loadAdoptTopics() {
      try {
        const d = await api("/api/topics");
        const keep = $adoptTopic.value || "__new__";
        // 一个下拉说清两件事：默认新建专题，也可以并入某个已有主题
        $adoptTopic.innerHTML =
          '<option value="__new__">＋ 新建专题（默认）</option>' +
          (d.topics || []).map((t) => `<option value="${esc(t.id)}">并入：${esc(t.name)}</option>`).join("");
        $adoptTopic.value = keep;
      } catch (_) { /* 非致命：新建专题仍可用 */ }
    }

    async function adoptSelected() {
      if (!currentChainId) { adoptStatus("请先载入一张图谱", "err"); return; }
      if (!selected.size) { adoptStatus("请先勾选要加入的概念", "err"); return; }
      const target = $adoptTopic.value || "__new__";
      const payload = {
        names: Array.from(selected),
        new_topic: target === "__new__",
        topic_id: target === "__new__" ? "" : target,
      };
      $btnAdopt.disabled = true;
      adoptStatus("正在加入学习舱…");
      try {
        const d = await api(`/api/terms/${encodeURIComponent(currentChainId)}/adopt`, {
          method: "POST",
          body: JSON.stringify(payload),
        });
        if (!d.ok) { adoptStatus(d.error || "加入失败", "err"); $btnAdopt.disabled = false; return; }
        // 全局主题切到落点，学习舱首屏就能看到这批概念
        adoptTopic({ topic_id: d.topic_id, name: d.topic_name });
        setTopicPref(d.topic_id);
        const skipped = (d.skipped || []).length;
        adoptStatus(
          `已加入 ${(d.adopted || []).length} 个概念到「${d.topic_name}」` +
          (skipped ? `，${skipped} 个已存在被跳过` : "") +
          "；正在前往学习舱…",
          "ok"
        );
        loadHistory();
        setTimeout(() => { location.href = "/study"; }, 900);
      } catch (e) {
        adoptStatus("加入失败：" + e.message, "err");
        $btnAdopt.disabled = false;
      }
    }

    const syncVals = () => { $vb.textContent = $b.value; $vbk.textContent = $bk.value; $vfw.textContent = $fw.value; };
    [$b, $bk, $fw].forEach((r) => r.addEventListener("input", syncVals));
    syncVals();

    const drawer = $("#termDrawer"), drawerMask = $("#drawerMask");
    const closeDrawer = () => { drawer.hidden = true; drawerMask.hidden = true; };
    $("#drawerClose").addEventListener("click", closeDrawer);
    drawerMask.addEventListener("click", closeDrawer);

    const setStatus = (msg, kind) => {
      $status.textContent = msg;
      $status.style.color = kind === "err" ? "var(--danger,#dc2626)" : (kind === "ok" ? "var(--ok, #16a34a)" : "");
    };
    async function loadHistory() {
      try {
        const d = await api("/api/terms");
        if (d.ok) renderHistory(d.chains || []);
      } catch (e) { /* 非致命 */ }
    }

    function renderHistory(chains) {
      if (!chains.length) { $history.innerHTML = '<div class="muted small">还没有生成记录。</div>'; return; }
      $history.innerHTML = "";
      chains.forEach((c, i) => {
        const el = document.createElement("div");
        el.className = "hist-item";
        el.style.setProperty("--i", i);
        const st = c.status === "done" ? "done" : (c.status === "failed" ? "failed" : "");
        el.innerHTML =
          `<span class="hist-name">${esc(c.seed)}</span>` +
          `<span class="hist-status ${st}">${esc(c.status)}</span>` +
          `<span class="hist-meta">${c.nodes} 节点${c.adopted_topic_id ? " · 已入学习舱" : ""}</span>`;
        el.addEventListener("click", () => loadChain(c.id));
        $history.appendChild(el);
      });
    }

    async function loadChain(id) {
      try {
        const d = await api("/api/terms/" + encodeURIComponent(id));
        if (!d.ok) { setStatus(d.error || "读取失败", "err"); return; }
        if (d.graph) { renderGraph(d.seed, d.graph, d.id); }
        else { setStatus(`该图谱状态：${d.status || "未知"}`); }
      } catch (e) { setStatus("读取失败：" + e.message, "err"); }
    }

    // 放射状布局：种子在圆心，奠基概念占左半圈、衍生概念占右半圈，
    // 以种子为根 BFS 出的层级决定落在第几环。卡片/配色/抽屉/高亮都沿用原来的。
    function renderGraph(seed, graph, chainId) {
      // 换图才清空勾选；窗口 resize 重绘同一张图时保留选择，别让用户白选
      const switching = !!chainId && chainId !== currentChainId;
      lastSeed = seed; lastGraph = graph;
      userMoved = false;  // 换图/重绘：重新按内容贴合
      if (chainId) currentChainId = chainId;
      if (switching) selected = new Set();
      ringByName = new Map();
      stopSim();  // 换图/重绘前停掉旧模拟，别让上一张图的 tick 操作已删除的 DOM
      $graphCard.hidden = false;
      $adoptBar.hidden = false;
      $("#graphTitle").textContent = `知识谱系 · ${seed}`;
      // 清掉上一张图的节点 / 连线 / 装饰环，保留 <defs> 里的箭头 marker
      $canvas.querySelectorAll(".node-card, .term-edge, .term-ring").forEach((el) => el.remove());
      const nodes = (graph.nodes || []).filter((n) => n && n.name);
      const edges = graph.edges || [];
      const centerNode =
        nodes.find((n) => n.side === "center") ||
        nodes.find((n) => n.name === seed) ||
        nodes[0];
      if (!centerNode) return;
      const centerName = centerNode.name;

      const adj = new Map();
      nodes.forEach((n) => adj.set(n.name, new Set()));
      edges.forEach((e) => {
        if (adj.has(e.from) && adj.has(e.to)) {
          adj.get(e.from).add(e.to);
          adj.get(e.to).add(e.from);
        }
      });
      const depth = new Map([[centerName, 0]]);
      const queue = [centerName];
      while (queue.length) {
        const cur = queue.shift();
        for (const nx of adj.get(cur) || []) {
          if (!depth.has(nx)) { depth.set(nx, depth.get(cur) + 1); queue.push(nx); }
        }
      }

      const buckets = { backward: new Map(), forward: new Map() };
      // 环数跟着节点规模走：链挖得再深也压进 2~4 环，否则画布会被拉成几千像素的细长条。
      // 用比例映射而不是「超过的就丢到最外环」，深层节点会均匀摊到各环，不会挤成一坨。
      const total = Math.max(1, nodes.length - 1);
      const maxD = total <= 10 ? 2 : (total <= 24 ? 3 : 4);
      const maxRaw = Math.max(1, ...Array.from(depth.values()));
      let nB = 0, nF = 0;
      nodes.forEach((n) => {
        if (n.name === centerName) return;
        const side = n.side === "backward" ? "backward" : "forward";
        const raw = Math.max(1, depth.get(n.name) || 1);
        const d = maxRaw <= maxD
          ? raw
          : Math.min(maxD, Math.max(1, Math.round(1 + ((raw - 1) * (maxD - 1)) / (maxRaw - 1))));
        if (!buckets[side].has(d)) buckets[side].set(d, []);
        buckets[side].get(d).push(n);
        if (side === "backward") nB++; else nF++;
      });
      const TAU = Math.PI * 2;
      let spanB = 0, spanF = 0;
      if (nB && nF) {
        spanB = Math.max(1.0, Math.min(TAU - 1.0, (TAU * nB) / (nB + nF)));
        spanF = TAU - spanB;
      } else if (nB) spanB = TAU;
      else spanF = TAU;

      // 半径随层级递增，并保证同环相邻卡片的弧长够宽，不会挤在一起
      const R0 = 165, dR = 145, MIN_ARC = 180;
      const radii = [0];
      for (let d = 1; d <= maxD; d++) {
        let r = R0 + (d - 1) * dR;
        [["backward", spanB], ["forward", spanF]].forEach(([side, span]) => {
          const m = (buckets[side].get(d) || []).length;
          if (m && span > 0) r = Math.max(r, (m * MIN_ARC) / span);
        });
        radii[d] = Math.max(r, radii[d - 1] + dR);
      }
      const maxR = Math.max(R0, ...radii.slice(1));
      // 力导向需要活动空间：画布比纯放射布局更宽松，节点才有地方散开
      const W = Math.max($graphCard.clientWidth || 900, 2 * maxR + 260);
      const H = Math.max(560, 2 * maxR + 260);
      const cx = W / 2, cy = H / 2;
      $canvas.style.width = W + "px";
      $canvas.style.height = H + "px";
      $edges.setAttribute("viewBox", `0 0 ${W} ${H}`);
      graphW = W; graphH = H;

      // 初始坐标仍按放射布局给，避免一上来乱飞；随后交给力导向收敛
      const pos = new Map([[centerName, { x: cx, y: cy }]]);
      [["backward", spanB, Math.PI], ["forward", spanF, 0]].forEach(([side, span, mid]) => {
        if (!span) return;
        const start = mid - span / 2;
        buckets[side].forEach((arr, d) => {
          arr.forEach((n, i) => {
            const a = start + (span * (i + 0.5)) / arr.length;
            pos.set(n.name, { x: cx + radii[d] * Math.cos(a), y: cy + radii[d] * Math.sin(a) });
          });
        });
      });

      // 「按距离选」用图上的真实 BFS 距离，不再是压缩后的环号
      nodes.forEach((n) =>
        ringByName.set(n.name, n.name === centerName ? 0 : (depth.get(n.name) || 1))
      );
      const dists = Array.from(new Set(ringByName.values())).sort((a, b) => a - b);
      $adoptRing.innerHTML =
        '<option value="">按距离选…</option>' +
        dists.map((d) => {
          const total = Array.from(ringByName.values()).filter((x) => x <= d).length;
          return `<option value="${d}">${d === 0 ? "仅种子" : `距离 ${d} 以内`}（${total} 个）</option>`;
        }).join("");

      const nodeEls = {};
      const simNodes = [];
      nodes.forEach((n, i) => {
        const p = pos.get(n.name);
        if (!p) return;
        const isCenter = n.name === centerName;
        const card = document.createElement("div");
        card.className = "node-card selectable" + (isCenter ? " is-center" : (n.side === "backward" ? " is-backward" : " is-forward"));
        card.dataset.node = "n" + i;
        card.dataset.name = n.name;
        card.style.left = p.x + "px";
        card.style.top = p.y + "px";
        const box = document.createElement("input");
        box.type = "checkbox";
        box.className = "node-check";
        box.setAttribute("aria-label", `选择「${n.name}」`);
        box.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        box.addEventListener("click", (ev) => {
          ev.stopPropagation();
          toggleSelect(n.name);  // 勾选框始终可用，不再需要先开开关
        });
        card.appendChild(box);
        const nm = document.createElement("div");
        nm.className = "node-name";
        nm.textContent = n.name;
        card.appendChild(nm);
        if (n.one_line) {
          const ol = document.createElement("div");
          ol.className = "node-line";
          ol.textContent = n.one_line;
          card.appendChild(ol);
        }
        card.addEventListener("click", () => {
          if (card._dragged) { card._dragged = false; return; }  // 拖完不触发抽屉
          openDrawer(n);  // 点卡片看解释；勾选只走右上角的框
        });
        bindDrag(card, n.name);
        $canvas.appendChild(card);
        nodeEls[card.dataset.node] = card;
        simNodes.push({
          name: n.name,
          el: card,
          x: p.x, y: p.y, vx: 0, vy: 0,
          fx: null, fy: null,
          depth: depth.get(n.name) || 0,
          isCenter,
        });
      });
      const links = buildEdges(edges, nodeEls);
      startSim(simNodes, links, { cx, cy, W, H });
      fitView();
      syncSelected();
    }

    // ---------------------------------------------------------------- 力导向布局
    // 目标：别再把节点钉死在同心环上。弹簧决定「相连的靠近」，斥力保证卡片不重叠，
    // 径向约束保留「种子居中、按图距离分层」的结构，向心力防止整图散架。
    // 节点可以拖动整理，拖到哪就停在哪；点「重新布局」会松手重新收敛。
    let simState = null;
    let simRaf = null;
    let dragNode = null;

    function stopSim() {
      if (simRaf) cancelAnimationFrame(simRaf);
      simRaf = null;
      simState = null;
      dragNode = null;
    }

    function wakeSim() {
      if (simState && !simRaf) simRaf = requestAnimationFrame(simState.tick);
    }

    function startSim(ns, links, box) {
      stopSim();
      const byName = new Map(ns.map((n) => [n.name, n]));
      links.forEach((l) => { l.a = byName.get(l.from); l.b = byName.get(l.to); });

      const HW = 92, HH = 38;
      const trim = (from, to) => {
        const dx = to.x - from.x, dy = to.y - from.y;
        const tx = dx !== 0 ? HW / Math.abs(dx) : Infinity;
        const ty = dy !== 0 ? HH / Math.abs(dy) : Infinity;
        const t = Math.min(tx, ty, 0.45);
        return { x: from.x + dx * t, y: from.y + dy * t };
      };
      const paint = () => {
        ns.forEach((n) => { n.el.style.left = n.x + "px"; n.el.style.top = n.y + "px"; });
        links.forEach((l) => {
          if (!l.a || !l.b) return;
          const p1 = trim(l.a, l.b), p2 = trim(l.b, l.a);
          l.el.setAttribute("x1", p1.x); l.el.setAttribute("y1", p1.y);
          l.el.setAttribute("x2", p2.x); l.el.setAttribute("y2", p2.y);
        });
      };

      const tick = () => {
        const st = simState;
        if (!st) return;
        const a = st.alpha;

        links.forEach((l) => {
          if (!l.a || !l.b) return;
          const dx = l.b.x - l.a.x, dy = l.b.y - l.a.y;
          const dist = Math.max(1, Math.hypot(dx, dy));
          const f = ((dist - 175) / dist) * 0.025 * a;  // 理想边长 175px
          const fx = dx * f, fy = dy * f;
          l.a.vx += fx; l.a.vy += fy;
          l.b.vx -= fx; l.b.vy -= fy;
        });

        for (let i = 0; i < ns.length; i++) {
          const n = ns[i];
          for (let j = i + 1; j < ns.length; j++) {
            const m = ns[j];
            let dx = n.x - m.x, dy = n.y - m.y;
            let d2 = dx * dx + dy * dy;
            if (d2 < 1) { dx = Math.random() - 0.5; dy = Math.random() - 0.5; d2 = 1; }
            const dist = Math.sqrt(d2);
            // 库仑斥力 + 卡片最小间距（168px 宽卡片不能叠在一起）
            const rep = (24000 / d2 + (dist < 195 ? (195 - dist) * 0.06 : 0)) * a;
            const ux = dx / dist, uy = dy / dist;
            n.vx += ux * rep; n.vy += uy * rep;
            m.vx -= ux * rep; m.vy -= uy * rep;
          }
        }

        ns.forEach((n) => {
          n.vx += (box.cx - n.x) * 0.004 * a;
          n.vy += (box.cy - n.y) * 0.004 * a;
          const target = n.isCenter ? 0 : 150 + Math.min(n.depth, 6) * 120;
          const dx = n.x - box.cx, dy = n.y - box.cy;
          const dist = Math.max(1, Math.hypot(dx, dy));
          const rf = (dist - target) * 0.012 * a;  // 径向约束：离种子越远越靠外
          n.vx -= (dx / dist) * rf;
          n.vy -= (dy / dist) * rf;
        });

        ns.forEach((n) => {
          if (n.fx !== null && n.fx !== undefined) {
            n.x = n.fx; n.y = n.fy; n.vx = 0; n.vy = 0;
          } else {
            n.vx *= 0.85; n.vy *= 0.85;
            const sp = Math.hypot(n.vx, n.vy);
            if (sp > 24) { n.vx = (n.vx / sp) * 24; n.vy = (n.vy / sp) * 24; }
            n.x += n.vx; n.y += n.vy;
          }
          n.x = Math.max(100, Math.min(box.W - 100, n.x));
          n.y = Math.max(80, Math.min(box.H - 80, n.y));
        });

        paint();
        st.alpha = Math.max(0.005, st.alpha * 0.985);
        if (st.alpha > 0.02 || dragNode) simRaf = requestAnimationFrame(tick);
        else {
          simRaf = null;
          // 力导向稳定后再贴合一次：节点散开后的真实边界和初始半径不同，
          // 不重算就会留下偏大的空白（或个别卡片被裁）。
          if (!userMoved) fitView();
        }
      };

      simState = { nodes: ns, links, box, alpha: 1, tick, paint };
      paint();
      wakeSim();
    }

    function bindDrag(card, name) {
      let sx = 0, sy = 0, moved = false;
      card.addEventListener("pointerdown", (ev) => {
        if (ev.button !== 0 || !simState) return;
        const n = simState.nodes.find((x) => x.name === name);
        if (!n) return;
        dragNode = n;
        moved = false;
        sx = ev.clientX; sy = ev.clientY;
        n.fx = n.x; n.fy = n.y;
        card.classList.add("is-dragging");
        if (card.setPointerCapture) { try { card.setPointerCapture(ev.pointerId); } catch (_) {} }
        ev.preventDefault();
      });
      card.addEventListener("pointermove", (ev) => {
        if (!dragNode || dragNode.name !== name) return;
        // 画布可能整体缩放过：屏幕位移要换算回画布坐标，否则拖拽会"跟不上手"
        const dx = (ev.clientX - sx) / (fitK || 1), dy = (ev.clientY - sy) / (fitK || 1);
        if (Math.abs(dx) + Math.abs(dy) > 4) moved = true;
        dragNode.fx += dx; dragNode.fy += dy;
        sx = ev.clientX; sy = ev.clientY;
        simState.alpha = Math.max(simState.alpha, 0.3);  // 拖动时让周围节点让位
        wakeSim();
      });
      const end = () => {
        if (!dragNode || dragNode.name !== name) return;
        dragNode = null;
        card.classList.remove("is-dragging");
        // fx/fy 保留：节点停在用户拖到的位置，模拟继续衰减到稳定
        if (moved) { card._dragged = true; userMoved = true; }
      };
      card.addEventListener("pointerup", end);
      card.addEventListener("pointercancel", end);
    }

    function buildEdges(edges, nodeEls) {
      const links = [];
      edges.forEach((e) => {
        if (!e.from || !e.to || e.from === e.to) return;
        const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
        line.setAttribute("class", "term-edge " + (e.type || "leads_to"));
        line.setAttribute("marker-end", e.type === "prereq" ? "url(#arrowPre)" : "url(#arrowLead)");
        line.dataset.from = e.from; line.dataset.to = e.to;
        $edges.appendChild(line);
        links.push({ from: e.from, to: e.to, el: line });
      });
      Object.values(nodeEls).forEach((el) => {
        el.addEventListener("mouseenter", () => highlight(el.dataset.name, nodeEls, edges));
        el.addEventListener("mouseleave", () => unhighlight(nodeEls));
      });
      return links;
    }

    function highlight(name, nodeEls, edges) {
      const related = new Set([name]);
      edges.forEach((e) => { if (e.from === name) related.add(e.to); if (e.to === name) related.add(e.from); });
      Object.values(nodeEls).forEach((el) => el.classList.toggle("dim", !related.has(el.dataset.name)));
      Array.from($edges.querySelectorAll("line")).forEach((l) => {
        const on = l.dataset.from === name || l.dataset.to === name;
        l.classList.toggle("dim", !on);
        l.classList.toggle("hi", on);
      });
    }
    function unhighlight(nodeEls) {
      Object.values(nodeEls).forEach((el) => el.classList.remove("dim"));
      Array.from($edges.querySelectorAll("line")).forEach((l) => { l.classList.remove("dim"); l.classList.remove("hi"); });
    }

    function openDrawer(n) {
      $("#drawerName").textContent = n.name || "";
      const sideText = n.side === "center" ? "种子术语" : (n.side === "backward" ? "往前追溯 · 奠基概念" : "往后延伸 · 衍生概念");
      $("#drawerSide").textContent = sideText;
      $("#drawerDesc").textContent = n.one_line || "（暂无解释）";
      drawer.hidden = false; drawerMask.hidden = false;
    }

    async function generate() {
      const seed = $seed.value.trim();
      if (!seed) { setStatus("请先填写种子术语", "err"); $seed.focus(); return; }
      $gen.disabled = true;
      setStatus("已提交，后台深挖中…");
      try {
        const d = await api("/api/terms", {
          method: "POST",
          body: JSON.stringify({
            seed,
            breadth: +$b.value,
            forward_depth: +$fw.value,
            backward_depth: +$bk.value,
          }),
        });
        if (d.ok && d.chain_id) { pollChain(d.chain_id); }
        else { setStatus(d.error || "生成失败", "err"); $gen.disabled = false; }
      } catch (e) {
        setStatus(e.message || "请求失败", "err");
        $gen.disabled = false;
      }
    }

    function pollChain(id) {
      if (pollTimer) clearInterval(pollTimer);
      pollTimer = setInterval(async () => {
        try {
          const d = await api("/api/terms/" + encodeURIComponent(id));
          if (!d.ok) return;
          if (d.status === "done" && d.graph) {
            clearInterval(pollTimer); pollTimer = null;
            renderGraph(d.seed, d.graph, id);
            setStatus("生成完成 ✔", "ok");
            $gen.disabled = false;
            loadHistory();
          } else if (d.status === "failed") {
            clearInterval(pollTimer); pollTimer = null;
            setStatus("生成失败：" + (d.error || "未知错误"), "err");
            $gen.disabled = false;
          } else {
            setStatus("深挖中… 当前状态：" + (d.status || "pending"));
          }
        } catch (e) { /* 继续轮询 */ }
      }, 1500);
    }

    let resizeT = null;
    window.addEventListener("resize", () => {
      if (lastGraph) { clearTimeout(resizeT); resizeT = setTimeout(() => renderGraph(lastSeed, lastGraph), 200); }
    });

    $gen.addEventListener("click", generate);
    $("#btnRelayout").addEventListener("click", () => {
      if (!simState) return;
      simState.nodes.forEach((n) => { n.fx = null; n.fy = null; });  // 松开所有拖动固定
      userMoved = false;   // 重新布局后允许再次贴合视野
      simState.alpha = 1;
      wakeSim();
    });
    $btnAdoptAll.addEventListener("click", () => selectByRing("all"));
    $btnAdoptClear.addEventListener("click", () => { selected.clear(); $adoptRing.value = ""; syncSelected(); });
    $adoptRing.addEventListener("change", () => selectByRing($adoptRing.value));
    $btnAdopt.addEventListener("click", adoptSelected);
    syncSelected();
    loadAdoptTopics();
    loadHistory();
  }

  document.addEventListener("DOMContentLoaded", () => {
    initGlobal();
    initHelp();
    ({
      today: initDashboard,
      start: initStart,
      chat: initChat,
      study: initStudy,
      practice: initPractice,
      quiz: initConceptQuiz,
      interview: initInterview,
      library: initLibrary,
      settings: initSettings,
      report: initReport,
      terms: initTerms,
    }[page] || (() => {}))();
  });
})();