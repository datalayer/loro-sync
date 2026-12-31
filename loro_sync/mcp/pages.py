# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The page of a kind: one artifact drawn in a conversation, by a host of MCP
Apps (``io.modelcontextprotocol/ui``, specification 2026-01-26).

Every kind's page is the same document around the kind's own drawing. This
module writes the document: its policy, its style, and the few lines that
speak the view side of MCP Apps with the host. The package that owns the kind
supplies one script (and a stylesheet) that draws its artifact from data:

    window.datalayerView = { render(root, data, host) { ... } };

``root`` is the element to draw in, ``data`` what the kind's ``<kind>_show``
tool answered (its structured content), and ``host`` what the page may ask:

- ``host.theme``: ``light`` or ``dark``, as the host says it.
- ``host.busy``: a call is under way; the page's controls are off.
- ``host.calls``: the host passes the page's calls of the tool on; without
  it the page draws what it was handed and offers nothing more.
- ``host.show(changed)``: call the kind's show tool again, with what the
  result in hand was asked (``data.query``) and what changed. One call of the
  tool through the host, under the checks of any other call; its result is
  drawn in place of the one in hand. Refused while a call is under way.
- ``host.open(url)``: ask the host to open a link (``https``, ``http`` or
  ``mailto``; anything else is not asked). A link pressed in the page is
  never followed there: it is asked of the host the same way.

**What the page cannot do.** It holds no token and reaches no network: its
content is the tool's result, handed to it by the host. Its policy
(``Content-Security-Policy``, in the document, beside the host's own) lets
nothing be fetched and lets two scripts run, named by their hashes: the
kind's drawing and the lines below. A script that came in an artifact is no
such script, wherever it landed in the page.

@module loro_sync.mcp.pages
"""

from __future__ import annotations

import base64
import hashlib
import json
from html import escape
from importlib import resources

#: The version of MCP Apps the page speaks.
PROTOCOL_VERSION = "2026-01-26"

#: Where a package keeps what draws its kind: ``<package>/view/view.js`` and,
#: when it has one, ``<package>/view/view.css``. Built by the package's own
#: release, so its wheel carries them.
VIEW_DIRECTORY = "view"
VIEW_SCRIPT = "view.js"
VIEW_STYLE = "view.css"

# The colours and the font are the host's where it passes its style variables
# (`hostContext.styles.variables`), its light or dark scheme otherwise.
BASE_STYLE = """
:root { color-scheme: light dark; font-family: var(--font-sans, system-ui, sans-serif); font-size: 13px;
  --dla-fg: var(--color-text-primary, CanvasText);
  --dla-dim: var(--color-text-secondary, color-mix(in srgb, CanvasText 65%, transparent));
  --dla-line: var(--color-border-primary, color-mix(in srgb, CanvasText 15%, transparent));
  --dla-soft: var(--color-background-secondary, color-mix(in srgb, CanvasText 6%, transparent));
  --dla-accent: var(--color-text-info, light-dark(#0969da, #58a6ff));
  --dla-danger: var(--color-text-danger, light-dark(#cf222e, #f85149));
  --dla-mono: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace); }
html, body { margin: 0; }
body { padding: 12px; color: var(--dla-fg); background: transparent; }
#dla-note { margin: 8px 0 0; color: var(--dla-dim); }
#dla-note:empty { display: none; }
.dla-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 8px; }
.dla-bar h1 { font-size: 14px; margin: 0; font-weight: 600; }
.dla-dim { color: var(--dla-dim); } .dla-grow { flex: 1; }
.dla-bar button, .dla-bar select { font: inherit; padding: 3px 8px; border-radius: 6px; border: 1px solid var(--dla-line);
  background: transparent; color: inherit; }
.dla-bar button { cursor: pointer; } .dla-bar button:disabled, .dla-bar select:disabled { opacity: .5; cursor: default; }
"""

# The view side of MCP Apps: `ui/initialize`, whose answer is the host's
# context, then `ui/notifications/initialized`; the tool's result comes as a
# notification; a tool is called with `tools/call`, sent to the host. Nothing
# is written to the console: what the page holds is somebody's artifact.
BRIDGE = """
(() => {
const TOOL = __TOOL__; const APP = __APP__; const PROTOCOL = __PROTOCOL__;
const host = window.parent; let next = 1; const waiting = new Map();
const state = { data: null, busy: false, theme: null, calls: false, links: false };
const root = document.getElementById("dla-view"); const note = document.getElementById("dla-note");
const view = window.datalayerView;
function send(message) { host.postMessage({ jsonrpc: "2.0", ...message }, "*"); }
function ask(method, params) {
  const id = next++;
  return new Promise((resolve, reject) => { waiting.set(id, { resolve, reject }); send({ id, method, params }); });
}
function say(text) { note.textContent = text || ""; }
function textOf(result) { return ((result && result.content) || []).map((part) => part.text || "").join(""); }
function dataOf(result) {
  const data = result && result.structuredContent;
  return data && typeof data === "object" ? data : null;
}
function scheme() {
  return state.theme || (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
}
const asked = {
  get theme() { return scheme(); },
  get busy() { return state.busy; },
  get calls() { return state.calls; },
  show(changed) {
    if (state.busy || !state.data || !state.calls) return Promise.resolve(false);
    const args = { ...(state.data.query || {}), ...(changed || {}) };
    for (const key of Object.keys(args)) if (args[key] == null) delete args[key];
    state.busy = true; draw();
    return ask("tools/call", { name: TOOL, arguments: args }).then((answered) => {
      if (answered && answered.isError) throw new Error(textOf(answered));
      const data = dataOf(answered); if (data) state.data = data;
      say(""); return true;
    }).catch((error) => { say((error && error.message) || "Refused"); return false; })
      .finally(() => { state.busy = false; draw(); });
  },
  open(url) {
    if (!state.links || !/^(https?:|mailto:)/i.test(String(url))) return;
    ask("ui/open-link", { url: String(url) }).catch(() => {});
  },
};
function draw() {
  if (!state.data || !view) return;
  try { view.render(root, state.data, asked); } catch (error) { say("This could not be drawn."); }
}
function context(given) {
  if (!given) return;
  if (given.theme === "light" || given.theme === "dark") {
    state.theme = given.theme; document.documentElement.style.colorScheme = given.theme;
  }
  const variables = (given.styles && given.styles.variables) || {};
  for (const name of Object.keys(variables)) {
    if (name.startsWith("--") && variables[name]) document.documentElement.style.setProperty(name, variables[name]);
  }
  draw();
}
window.addEventListener("message", (event) => {
  if (event.source !== host) return;
  const message = event.data || {};
  if (message.id != null && !message.method && waiting.has(message.id)) {
    const held = waiting.get(message.id); waiting.delete(message.id);
    if (message.error) held.reject(new Error(message.error.message || "Refused")); else held.resolve(message.result);
    return;
  }
  if (message.method === "ui/notifications/tool-result") {
    const result = message.params;
    if (result && result.isError) { say(textOf(result)); return; }
    const data = dataOf(result); if (data) { state.data = data; say(""); draw(); }
  } else if (message.method === "ui/notifications/tool-cancelled") {
    say("The call was cancelled.");
  } else if (message.method === "ui/notifications/host-context-changed") {
    context(message.params);
  } else if (message.id != null && (message.method === "ui/resource-teardown" || message.method === "ping")) {
    send({ id: message.id, result: {} });
  }
});
// A link never moves the page: the host is asked to open it.
document.addEventListener("click", (event) => {
  const link = event.target && event.target.closest && event.target.closest("a[href]");
  if (!link) return;
  event.preventDefault();
  asked.open(link.getAttribute("href"));
});
if (window.ResizeObserver) {
  new ResizeObserver(() => send({ method: "ui/notifications/size-changed",
    params: { width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight } }))
    .observe(document.documentElement);
}
if (!view) say("This page has nothing to draw with.");
ask("ui/initialize", { protocolVersion: PROTOCOL, appInfo: APP, appCapabilities: {} }).then((answered) => {
  const can = (answered && answered.hostCapabilities) || {};
  state.calls = !!can.serverTools; state.links = !!can.openLinks;
  context(answered && answered.hostContext);
  send({ method: "ui/notifications/initialized", params: {} });
}).catch(() => say("The host did not answer."));
})();
"""


def _hash(script: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii") + "'"


def _inline(what: str, text: str, closing: str) -> str:
    """A script or a stylesheet as it is written in the document: one that
    could close its own element is refused, not rewritten."""
    if closing in text.lower():
        raise ValueError(f"{what} holds {closing!r}: it cannot be written in the page")
    return text


def page_document(*, title: str, tool: str, name: str, version: str, script: str, style: str = "") -> str:
    """The document of a kind's page: the kind's drawing (``script``, with
    its ``style``) and the lines that speak with the host, under a policy
    that lets nothing else run and nothing be fetched.

    Args:
        title: the document's title.
        tool: the tool the page draws and may call again (``deck_show``).
        name: how the page names itself to the host (``datalayer-decks``).
        version: the version of the package that draws.
        script: the kind's drawing: it sets ``window.datalayerView``.
        style: the kind's stylesheet.
    """
    if not script.strip():
        raise ValueError(f"The page of {tool} has no script to draw with")
    drawing = _inline(f"The script of {tool}'s page", script, "</script")
    bridge = (
        BRIDGE.replace("__TOOL__", json.dumps(tool))
        .replace("__APP__", json.dumps({"name": name, "version": version}))
        .replace("__PROTOCOL__", json.dumps(PROTOCOL_VERSION))
    )
    sheet = _inline(f"The stylesheet of {tool}'s page", BASE_STYLE + style, "</style")
    # Read by the browser beside the host's own policy: a request must pass
    # both. Nothing is fetched (pictures and fonts written in the document
    # only), no frame, no form, and no script but these two.
    policy = (
        "default-src 'none'; "
        f"script-src {_hash(drawing)} {_hash(bridge)}; "
        "style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:; "
        "connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{escape(policy, quote=True)}">'
        f"<title>{escape(title)}</title><style>{sheet}</style></head><body>"
        '<div id="dla-view"></div><p id="dla-note" role="status"></p>'
        f"<script>{drawing}</script><script>{bridge}</script></body></html>"
    )


def read_view(package: str) -> tuple[str, str]:
    """The script and the stylesheet that draw a kind, from the package that
    ships them (``<package>/view/``). A package installed without them says
    so here, when its server is built."""
    directory = resources.files(package) / VIEW_DIRECTORY
    script = directory / VIEW_SCRIPT
    if not script.is_file():
        raise RuntimeError(
            f"{package}/{VIEW_DIRECTORY}/{VIEW_SCRIPT} is missing: the page of this kind is built with the "
            "package (its `build:view` script), and a wheel carries it."
        )
    style = directory / VIEW_STYLE
    return script.read_text(encoding="utf-8"), style.read_text(encoding="utf-8") if style.is_file() else ""


def page_uri(plugin: str) -> str:
    """The page of a kind's plugin: ``ui://datalayer-decks/view.html``."""
    return f"ui://{plugin}/view.html"


__all__ = [
    "BASE_STYLE",
    "PROTOCOL_VERSION",
    "VIEW_DIRECTORY",
    "VIEW_SCRIPT",
    "VIEW_STYLE",
    "page_document",
    "page_uri",
    "read_view",
]
