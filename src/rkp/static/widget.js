/*
 * <repo-assistant> - embeddable documentation assistant.
 *
 *   <script src="https://YOUR-API-ORIGIN/widget.js" defer></script>
 *   <repo-assistant project="my-project"></repo-assistant>
 *
 * Attributes: project (required), api, lang (auto|en|es), theme (auto|light|dark),
 * position (right|left).
 *
 * Built to run on locked-down pages. It needs exactly two CSP allowances for the
 * API origin (script-src and connect-src) and nothing else: styles are applied
 * through constructable stylesheets, there are no inline style attributes, and
 * model output is rendered by creating DOM nodes, never by assigning HTML.
 */
(() => {
  "use strict";
  if (customElements.get("repo-assistant")) return;

  const SCRIPT_ORIGIN = (() => {
    try {
      return new URL(document.currentScript.src).origin;
    } catch {
      return location.origin;
    }
  })();

  const STRINGS = {
    en: {
      launcher: "Ask the docs",
      subtitle: "Answers cite the repository",
      placeholder: "Ask about this project…",
      send: "Send",
      close: "Close",
      sources: "Sources",
      thinking: "Reading the documentation",
      lines: "lines",
      line: "line",
      commit: "Answers come from commit",
      unavailable: "The assistant is unavailable right now. Please try again shortly.",
      suggestions: "Try asking",
    },
    es: {
      launcher: "Pregunta a la documentación",
      subtitle: "Las respuestas citan el repositorio",
      placeholder: "Pregunta sobre este proyecto…",
      send: "Enviar",
      close: "Cerrar",
      sources: "Fuentes",
      thinking: "Leyendo la documentación",
      lines: "líneas",
      line: "línea",
      commit: "Respuestas basadas en el commit",
      unavailable: "El asistente no está disponible en este momento. Inténtalo de nuevo en breve.",
      suggestions: "Prueba a preguntar",
    },
  };

  const CSS = `
    :host {
      --rkp-accent: #2f6feb;
      --rkp-bg: #ffffff;
      --rkp-surface: #f4f5f7;
      --rkp-border: #d9dce1;
      --rkp-text: #1c2026;
      --rkp-muted: #5c6470;
      --rkp-on-accent: #ffffff;
      --rkp-shadow: 0 12px 40px rgba(15, 23, 42, 0.18);
      position: fixed;
      bottom: 20px;
      right: 20px;
      z-index: 2147483000;
      font: 14px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      color: var(--rkp-text);
    }
    :host([position="left"]) { right: auto; left: 20px; }
    :host([hidden]) { display: none; }
    :host([data-theme="dark"]) {
      --rkp-bg: #15181d;
      --rkp-surface: #1f242b;
      --rkp-border: #323943;
      --rkp-text: #e7eaee;
      --rkp-muted: #9aa3af;
      --rkp-shadow: 0 12px 40px rgba(0, 0, 0, 0.5);
    }
    * { box-sizing: border-box; }
    button { font: inherit; color: inherit; cursor: pointer; }
    .launcher {
      display: inline-flex; align-items: center; gap: 8px;
      padding: 11px 16px; border: 0; border-radius: 999px;
      background: var(--rkp-accent); color: var(--rkp-on-accent);
      font-weight: 600; box-shadow: var(--rkp-shadow);
    }
    .launcher:focus-visible, .icon-button:focus-visible, .chip:focus-visible,
    .send:focus-visible, a:focus-visible, textarea:focus-visible {
      outline: 2px solid var(--rkp-accent); outline-offset: 2px;
    }
    .launcher svg, .icon-button svg, .send svg { width: 18px; height: 18px; flex: none; }
    .panel {
      display: flex; flex-direction: column;
      width: min(400px, calc(100vw - 24px));
      height: min(600px, calc(100vh - 40px));
      background: var(--rkp-bg); border: 1px solid var(--rkp-border);
      border-radius: 14px; box-shadow: var(--rkp-shadow); overflow: hidden;
    }
    [hidden] { display: none !important; }
    header {
      display: flex; align-items: center; gap: 10px;
      padding: 12px 12px 12px 16px; border-bottom: 1px solid var(--rkp-border);
    }
    .titles { flex: 1; min-width: 0; }
    .title { font-weight: 650; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .subtitle { font-size: 12px; color: var(--rkp-muted); }
    .icon-button {
      display: grid; place-items: center; width: 32px; height: 32px;
      border: 0; border-radius: 8px; background: transparent; color: var(--rkp-muted);
    }
    .icon-button:hover { background: var(--rkp-surface); color: var(--rkp-text); }
    .log { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 12px; }
    .message { max-width: 100%; overflow-wrap: anywhere; }
    .message.user {
      align-self: flex-end; max-width: 85%;
      padding: 8px 12px; border-radius: 14px 14px 4px 14px;
      background: var(--rkp-accent); color: var(--rkp-on-accent);
    }
    .message.assistant p, .message.assistant ul, .message.assistant ol, .message.assistant pre { margin: 0 0 8px; }
    .message.assistant > :last-child { margin-bottom: 0; }
    .message.assistant ul, .message.assistant ol { padding-left: 20px; }
    .message.notice { color: var(--rkp-muted); }
    code {
      font: 12.5px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      background: var(--rkp-surface); border-radius: 4px; padding: 1px 4px;
    }
    pre { background: var(--rkp-surface); border-radius: 8px; padding: 10px; overflow-x: auto; }
    pre code { background: none; padding: 0; }
    a.cite {
      display: inline; margin: 0 1px; padding: 1px 5px; white-space: nowrap;
      border-radius: 6px; background: var(--rkp-surface); border: 1px solid var(--rkp-border);
      color: var(--rkp-accent); font-size: 11px; font-weight: 650;
      text-decoration: none; vertical-align: 1px;
    }
    a.cite:hover { border-color: var(--rkp-accent); }
    .sources { margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--rkp-border); font-size: 12px; }
    .sources-title { color: var(--rkp-muted); margin-bottom: 4px; }
    .sources ol { list-style: none; margin: 0; padding: 0; display: grid; gap: 3px; }
    .sources li { display: flex; gap: 6px; align-items: baseline; }
    .sources a.path { color: var(--rkp-text); text-decoration: none; overflow-wrap: anywhere; }
    .sources a.path:hover { color: var(--rkp-accent); text-decoration: underline; }
    .sources .range { color: var(--rkp-muted); white-space: nowrap; }
    .suggestions-title { font-size: 12px; color: var(--rkp-muted); }
    .chips { display: flex; flex-direction: column; gap: 6px; align-items: flex-start; }
    .chip {
      text-align: left; padding: 7px 11px; border-radius: 10px;
      border: 1px solid var(--rkp-border); background: var(--rkp-bg);
    }
    .chip:hover { border-color: var(--rkp-accent); color: var(--rkp-accent); }
    .dots { display: inline-flex; gap: 4px; margin-left: 6px; vertical-align: middle; }
    .dots i { width: 5px; height: 5px; border-radius: 50%; background: var(--rkp-muted); animation: rkp-pulse 1.2s infinite ease-in-out; }
    .dots i:nth-child(2) { animation-delay: 0.15s; }
    .dots i:nth-child(3) { animation-delay: 0.3s; }
    @keyframes rkp-pulse { 0%, 80%, 100% { opacity: 0.25; } 40% { opacity: 1; } }
    @media (prefers-reduced-motion: reduce) { .dots i { animation: none; opacity: 0.6; } }
    form { display: flex; gap: 8px; align-items: flex-end; padding: 10px 12px; border-top: 1px solid var(--rkp-border); }
    textarea {
      flex: 1; resize: none; min-height: 38px; max-height: 110px; padding: 8px 10px;
      border: 1px solid var(--rkp-border); border-radius: 10px;
      background: var(--rkp-bg); color: var(--rkp-text); font: inherit;
    }
    textarea::placeholder { color: var(--rkp-muted); }
    .send {
      display: grid; place-items: center; width: 38px; height: 38px; flex: none;
      border: 0; border-radius: 10px; background: var(--rkp-accent); color: var(--rkp-on-accent);
    }
    .send:disabled { opacity: 0.45; cursor: default; }
    footer { padding: 0 12px 10px; font-size: 11px; color: var(--rkp-muted); }
    footer a { color: inherit; }
    @media (max-width: 480px) {
      :host { right: 12px; bottom: 12px; }
      :host([position="left"]) { left: 12px; }
    }
  `;

  const ICONS = {
    chat: "M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H11l-4.5 4v-4h0A2.5 2.5 0 0 1 4 13.5z",
    close: "M6 6l12 12M18 6L6 18",
    send: "M4 12l16-8-6 16-3-7z",
  };

  function el(tag, props = {}, children = []) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else node.setAttribute(key, value);
    }
    for (const child of children) node.append(child);
    return node;
  }

  function icon(name) {
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(NS, "path");
    path.setAttribute("d", ICONS[name]);
    svg.append(path);
    return svg;
  }

  const REPOSITORY = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/;
  const COMMIT = /^[0-9a-f]{40}$/;

  /* A link is only ever made to the project's own repository on github.com.
     The API is not trusted here: if it were compromised or impersonated, it
     must not be able to point visitors anywhere else. */
  function safeGithubUrl(value, repository) {
    if (!REPOSITORY.test(repository || "") || repository.includes("..")) return null;
    try {
      const url = new URL(value);
      const inRepository = url.pathname.startsWith(`/${repository}/`);
      return url.protocol === "https:" && url.hostname === "github.com" && inRepository ? url.href : null;
    } catch {
      return null;
    }
  }

  async function sha256Hex(text) {
    if (!(globalThis.crypto && crypto.subtle)) return null; // not a secure context
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
    return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  }

  function rangeLabel(citation, strings) {
    return citation.start_line === citation.end_line
      ? `${strings.line} ${citation.start_line}`
      : `${strings.lines} ${citation.start_line}–${citation.end_line}`;
  }

  /* Renders a small, fixed subset of Markdown into DOM nodes. */
  function renderInline(parent, text, citations, strings, repository) {
    const pattern = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\[\d+\])/g;
    let last = 0;
    for (const match of text.matchAll(pattern)) {
      if (match.index > last) parent.append(text.slice(last, match.index));
      const token = match[0];
      if (token.startsWith("`")) {
        parent.append(el("code", { text: token.slice(1, -1) }));
      } else if (token.startsWith("**")) {
        parent.append(el("strong", { text: token.slice(2, -2) }));
      } else {
        const citation = citations.get(Number(token.slice(1, -1)));
        const href = citation && safeGithubUrl(citation.url, repository);
        if (href) {
          // Keep the marker on the same line as the words it supports.
          const previous = parent.lastChild;
          if (previous && previous.nodeType === Node.TEXT_NODE) {
            previous.textContent = previous.textContent.replace(/ +$/, " ");
          }
          parent.append(
            el("a", {
              class: "cite",
              href,
              target: "_blank",
              rel: "noopener noreferrer",
              title: `${citation.path} · ${rangeLabel(citation, strings)}`,
              text: String(citation.n),
            })
          );
        }
      }
      last = match.index + token.length;
    }
    if (last < text.length) parent.append(text.slice(last));
  }

  function renderMarkdown(container, markdown, citations, strings, repository) {
    const lines = markdown.replace(/\r/g, "").split("\n");
    let index = 0;
    while (index < lines.length) {
      const line = lines[index];
      if (!line.trim()) {
        index += 1;
      } else if (/^\s*```/.test(line)) {
        const code = [];
        index += 1;
        while (index < lines.length && !/^\s*```/.test(lines[index])) code.push(lines[index++]);
        index += 1;
        container.append(el("pre", {}, [el("code", { text: code.join("\n") })]));
      } else if (/^\s*([-*]|\d+[.)])\s+/.test(line)) {
        const ordered = /^\s*\d+[.)]\s+/.test(line);
        const list = el(ordered ? "ol" : "ul");
        while (index < lines.length && /^\s*([-*]|\d+[.)])\s+/.test(lines[index])) {
          const item = el("li");
          renderInline(item, lines[index].replace(/^\s*([-*]|\d+[.)])\s+/, ""), citations, strings, repository);
          list.append(item);
          index += 1;
        }
        container.append(list);
      } else {
        const paragraph = [];
        while (
          index < lines.length &&
          lines[index].trim() &&
          !/^\s*```/.test(lines[index]) &&
          !/^\s*([-*]|\d+[.)])\s+/.test(lines[index])
        ) {
          paragraph.push(lines[index++].replace(/^#{1,6}\s+/, ""));
        }
        const p = el("p");
        renderInline(p, paragraph.join(" "), citations, strings, repository);
        container.append(p);
      }
    }
  }

  class RepoAssistant extends HTMLElement {
    constructor() {
      super();
      this._root = this.attachShadow({ mode: "open" });
      this._project = null;
      this._busy = false;
      this._open = false;
    }

    connectedCallback() {
      if (this._built) return;
      this._built = true;
      this.hidden = true; // shown once the project has loaded and can answer
      this._api = (this.getAttribute("api") || SCRIPT_ORIGIN).replace(/\/+$/, "");
      this._projectId = this.getAttribute("project") || "";
      this._applyStyles();
      this._applyTheme();
      this._lang = this._pickLanguage(["en", "es"]);
      this._build();
      this._load();
    }

    get _t() {
      return STRINGS[this._lang] || STRINGS.en;
    }

    _applyStyles() {
      if ("adoptedStyleSheets" in this._root && "replaceSync" in CSSStyleSheet.prototype) {
        const sheet = new CSSStyleSheet();
        sheet.replaceSync(CSS);
        this._root.adoptedStyleSheets = [sheet];
      } else {
        this._root.append(el("style", { text: CSS }));
      }
    }

    _applyTheme() {
      const requested = this.getAttribute("theme") || "auto";
      const dark =
        requested === "dark" ||
        (requested === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);
      this.dataset.theme = dark ? "dark" : "light";
    }

    _pickLanguage(available) {
      const requested = (this.getAttribute("lang") || "auto").toLowerCase();
      const candidates =
        requested !== "auto"
          ? [requested]
          : [document.documentElement.lang, ...(navigator.languages || [navigator.language])];
      for (const candidate of candidates) {
        const short = String(candidate || "").slice(0, 2).toLowerCase();
        if (available.includes(short) && STRINGS[short]) return short;
      }
      return available.find((code) => STRINGS[code]) || "en";
    }

    _build() {
      const t = this._t;
      this._launcher = el("button", { class: "launcher", type: "button", "aria-expanded": "false" }, [
        icon("chat"),
        el("span", { text: t.launcher }),
      ]);
      this._launcher.addEventListener("click", () => this._toggle(true));

      this._title = el("div", { class: "title", text: "" });
      const close = el("button", { class: "icon-button", type: "button", "aria-label": t.close }, [icon("close")]);
      close.addEventListener("click", () => this._toggle(false));

      this._log = el("div", { class: "log", role: "log", "aria-live": "polite" });
      this._input = el("textarea", { rows: "1", placeholder: t.placeholder, "aria-label": t.placeholder });
      this._send = el("button", { class: "send", type: "submit", "aria-label": t.send }, [icon("send")]);
      const form = el("form", {}, [this._input, this._send]);
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        this._ask(this._input.value);
      });
      this._input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          this._ask(this._input.value);
        }
      });
      this._footer = el("footer");

      this._panel = el("div", { class: "panel", role: "dialog", "aria-label": t.launcher, hidden: "" }, [
        el("header", {}, [
          el("div", { class: "titles" }, [this._title, el("div", { class: "subtitle", text: t.subtitle })]),
          close,
        ]),
        this._log,
        form,
        this._footer,
      ]);
      this._panel.addEventListener("keydown", (event) => {
        if (event.key === "Escape") this._toggle(false);
      });
      this._root.append(this._panel, this._launcher);
    }

    _toggle(open) {
      this._open = open;
      this._panel.hidden = !open;
      this._launcher.hidden = open;
      this._launcher.setAttribute("aria-expanded", String(open));
      if (open) this._input.focus();
      else this._launcher.focus();
    }

    async _load() {
      try {
        const response = await fetch(`${this._api}/v1/projects/${encodeURIComponent(this._projectId)}`);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        this._project = await response.json();
      } catch (error) {
        // Stay hidden: a site should not show an assistant that cannot answer.
        console.warn(`repo-assistant: project "${this._projectId}" could not be loaded from ${this._api || "this origin"}`, error);
        return;
      }
      if (this._project.available === false) {
        console.info("repo-assistant: the assistant is not available yet, so it stays hidden");
        return;
      }
      this.hidden = false;
      const project = this._project;
      this._lang = this._pickLanguage(project.languages || ["en"]);
      const t = this._t;
      this._title.textContent = project.name;
      this._input.maxLength = project.max_question_chars || 400;
      this._input.placeholder = t.placeholder;
      this._launcher.lastChild.textContent = t.launcher;
      if (/^#[0-9a-f]{6}$/i.test(project.accent || "")) {
        this.style.setProperty("--rkp-accent", project.accent);
        // Pick dark or light text for the accent so buttons stay readable.
        const [r, g, b] = [1, 3, 5].map((i) => parseInt(project.accent.slice(i, i + 2), 16));
        const bright = (0.299 * r + 0.587 * g + 0.114 * b) / 255 > 0.6;
        this.style.setProperty("--rkp-on-accent", bright ? "#10151c" : "#ffffff");
      }

      const welcome = (project.welcome || {})[this._lang];
      if (welcome) this._append("assistant", el("p", { text: welcome }));
      const suggestions = (project.suggested_questions || {})[this._lang] || [];
      if (suggestions.length) {
        const chips = el("div", { class: "chips" });
        for (const question of suggestions) {
          const chip = el("button", { class: "chip", type: "button", text: question });
          chip.addEventListener("click", () => this._ask(question));
          chips.append(chip);
        }
        this._suggestions = el("div", { class: "message" }, [
          el("div", { class: "suggestions-title", text: t.suggestions }),
          chips,
        ]);
        this._log.append(this._suggestions);
      }

      const sha = project.snapshot && project.snapshot.sha;
      const commitUrl =
        COMMIT.test(sha || "") &&
        safeGithubUrl(`https://github.com/${project.repository}/tree/${sha}`, project.repository);
      if (commitUrl) {
        this._footer.append(
          `${t.commit} `,
          el("a", { href: commitUrl, target: "_blank", rel: "noopener noreferrer", text: sha.slice(0, 7) })
        );
      }
    }

    _append(kind, ...nodes) {
      const message = el("div", { class: `message ${kind}` }, nodes);
      this._log.append(message);
      this._log.scrollTop = this._log.scrollHeight;
      return message;
    }

    _notice(text) {
      return this._append("notice", el("p", { text }));
    }

    async _ask(raw) {
      const question = String(raw || "").trim();
      if (!question || this._busy || !this._project) return;
      this._busy = true;
      this._send.disabled = true;
      this._input.value = "";
      if (this._suggestions) {
        this._suggestions.remove();
        this._suggestions = null;
      }
      const t = this._t;
      const asked = this._append("user", question);
      const dots = el("span", { class: "dots", "aria-hidden": "true" }, [el("i"), el("i"), el("i")]);
      const pending = this._append("notice", el("span", { text: t.thinking }), dots);

      let payload = null;
      try {
        const body = JSON.stringify({ question, language: this._lang });
        const headers = { "Content-Type": "application/json" };
        // An API behind a signing proxy (CloudFront in front of a Lambda
        // function URL) needs the body hash to sign the request with.
        const hash = await sha256Hex(body);
        if (hash) headers["x-amz-content-sha256"] = hash;
        const response = await fetch(
          `${this._api}/v1/projects/${encodeURIComponent(this._projectId)}/ask`,
          { method: "POST", headers, body }
        );
        payload = await response.json();
      } catch {
        payload = null;
      }
      pending.remove();

      if (!payload || typeof payload.answer !== "string") {
        this._notice(t.unavailable);
      } else if (payload.status === "answered") {
        const citations = new Map((payload.citations || []).map((c) => [c.n, c]));
        const message = this._append("assistant");
        renderMarkdown(message, payload.answer, citations, t, this._project.repository);
        this._renderSources(message, [...citations.values()], t);
      } else {
        this._notice(payload.answer);
      }
      // Show the answer from its first line: bring the question to the top.
      this._log.scrollTop +=
        asked.getBoundingClientRect().top - this._log.getBoundingClientRect().top - 12;
      this._busy = false;
      this._send.disabled = false;
      this._input.focus();
    }

    _renderSources(message, citations, t) {
      const items = [];
      for (const citation of citations) {
        const href = safeGithubUrl(citation.url, this._project.repository);
        if (!href) continue;
        items.push(
          el("li", {}, [
            el("a", { class: "cite", href, target: "_blank", rel: "noopener noreferrer", text: String(citation.n) }),
            el("a", { class: "path", href, target: "_blank", rel: "noopener noreferrer", text: citation.path }),
            el("span", { class: "range", text: rangeLabel(citation, t) }),
          ])
        );
      }
      if (!items.length) return;
      message.append(
        el("div", { class: "sources" }, [
          el("div", { class: "sources-title", text: t.sources }),
          el("ol", {}, items),
        ])
      );
    }
  }

  customElements.define("repo-assistant", RepoAssistant);
})();
