# Copyright (c) 2025-2026 Datalayer, Inc.
# Distributed under the terms of the MIT License.

"""The page of a kind: what the frame serves for a kind that names a view,
and what the page's own lines do with a host of MCP Apps (run under Node,
against a host played by the test)."""

import base64
import hashlib
import json
import re
import shutil
import subprocess
from typing import Any, Dict, Sequence

import pytest

pytest.importorskip("reactor_mcp_server")

from reactor_mcp_server import build_host  # noqa: E402
from reactor_mcp_server.extensions import apps  # noqa: E402
from reactor_mcp_server.extensions.apps import APP_MIME_TYPE  # noqa: E402

from loro_sync import DocumentModel, MemoryStore, RoomServer  # noqa: E402
from loro_sync.kinds.document import node_text  # noqa: E402
from loro_sync.mcp import Caller, DirectLocator, KindExtension, Rooms, blank_seed  # noqa: E402
from loro_sync.mcp.pages import PROTOCOL_VERSION, page_document, read_view  # noqa: E402
from loro_sync.rooms import serve_websockets  # noqa: E402

URI = "ui://test-documents/view.html"
DRAWING = 'window.datalayerView = { render(root, data, host) { root.textContent = data.blocks.join("|"); } };'


class Documents(KindExtension):
    kind = "document"
    toolset = "documents"
    plugin = "test-documents"
    version = "1.2.3"
    model = DocumentModel
    description = "Show a document."
    view = "test_documents"

    def view_source(self) -> tuple[str, str]:
        return DRAWING, "p { margin: 0 }"

    def tools(self) -> Sequence[Any]:
        async def show(room_id: str, offset: int = 0) -> Any:
            """Show a document in the conversation."""
            async with self.read(room_id) as session:
                blocks = [node_text(block) for block in session.model.blocks()][offset:]
                return self.shown(
                    f"The document is shown: {len(blocks)} blocks.",
                    {"blocks": blocks},
                    {"room_id": room_id, "offset": offset},
                )

        return [self.show_spec(show, "Show Document"), *self.shared()]


@pytest.fixture
async def rooms():
    server = RoomServer(MemoryStore(), autosave_delay=0.05, idle_timeout=0.5)
    listener = await serve_websockets(server, "localhost", 0)

    async def caller() -> Caller:
        return Caller(credential="editor", user_id="agent:ada", name="Ada's agent")

    url = f"ws://localhost:{listener.sockets[0].getsockname()[1]}"
    rooms = Rooms(locator=DirectLocator(url), caller=caller, seed=blank_seed, open_timeout=3.0)
    yield rooms
    await rooms.sessions.close()
    listener.close()
    await server.shutdown()
    await listener.wait_closed()


def scripts_of(html: str) -> list[str]:
    return re.findall(r"<script>(.*?)</script>", html, flags=re.S)


async def page_of(server: Any) -> Any:
    [content] = list(await server.read_resource(URI))
    return content


async def test_the_page_is_served_and_the_show_tool_names_it(rooms):
    server = build_host([Documents(rooms), apps.extension()], name="pages-test").build().server
    tools = {tool.name: tool for tool in await server.list_tools()}
    assert tools["document_show"].meta == {"ui": {"resourceUri": URI}}
    assert tools["document_show"].annotations.read_only_hint is True
    assert tools["document_get_presence"].meta is None
    [resource] = [each for each in await server.list_resources() if str(each.uri) == URI]
    assert resource.mime_type == APP_MIME_TYPE
    # No origin to reach and no permission: only the border is said.
    assert resource.meta == {"ui": {"prefersBorder": True}}
    content = await page_of(server)
    assert content.mime_type == APP_MIME_TYPE
    html = content.content
    assert html.startswith("<!doctype html>")
    assert scripts_of(html)[0] == DRAWING and '"document_show"' in scripts_of(html)[1]


async def test_the_page_is_one_document_that_fetches_nothing(rooms):
    server = build_host([Documents(rooms), apps.extension()], name="pages-test").build().server
    html = (await page_of(server)).content
    # Nothing is named that would be fetched: no src, no href, no import, no url().
    assert not re.search(r"""<(script|img|link|iframe|source|audio|video|object|embed)[^>]+(src|href|data)\s*=""", html, flags=re.I)
    assert not re.search(r"@import|url\(\s*['\"]?(https?:)?//", html, flags=re.I)
    assert len(scripts_of(html)) == 2
    [policy] = re.findall(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', html)
    policy = policy.replace("&#x27;", "'")
    assert "default-src 'none'" in policy and "connect-src 'none'" in policy and "frame-src 'none'" in policy
    assert "unsafe-eval" not in policy
    # The two scripts of the page are the only ones the policy lets run.
    allowed = dict(part.strip().split(" ", 1) for part in policy.split(";"))["script-src"].split()
    assert allowed == [
        "'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "'"
        for script in scripts_of(html)
    ]


async def test_show_answers_a_sentence_and_what_the_page_draws(rooms):
    server = build_host([Documents(rooms), apps.extension()], name="pages-test").build().server
    result = await server.call_tool("document_show", {"room_id": "doc-1"})
    assert not result.is_error
    # An empty document is one empty paragraph.
    assert [part.text for part in result.content] == ["The document is shown: 1 blocks."]
    assert result.structured_content == {"blocks": [""], "query": {"room_id": "doc-1", "offset": 0}}


async def test_a_host_without_pages_refuses_the_kind(rooms):
    host = build_host([Documents(rooms)], name="pages-test")
    with pytest.raises(Exception) as caught:
        host.build()
    assert "document_show declares ui=" in str(caught.value)


def test_a_script_that_could_close_its_element_is_refused():
    with pytest.raises(ValueError, match="</script"):
        page_document(title="Deck", tool="deck_show", name="x", version="1", script='var a = "</SCRIPT>";')
    with pytest.raises(ValueError, match="</style"):
        page_document(title="Deck", tool="deck_show", name="x", version="1", script="1", style="a{}</style>")
    with pytest.raises(ValueError, match="no script"):
        page_document(title="Deck", tool="deck_show", name="x", version="1", script=" ")


def test_a_kind_without_a_view_has_no_page_and_no_show_tool():
    class Plain(Documents):
        view = ""

    plain = Plain(Rooms(locator=DirectLocator("ws://localhost:1")))
    assert plain.contributions() == ()
    with pytest.raises(ValueError, match="names no view"):
        plain.show_spec(lambda: None, "Show")


def test_a_package_without_its_view_says_so():
    with pytest.raises(RuntimeError, match="loro_sync/view/view.js is missing"):
        read_view("loro_sync")


# -- the page's own lines, with a host played by the test

HOST = r"""
const [drawing, bridge] = JSON.parse(require("fs").readFileSync(0, "utf8"));
const sent = []; const listeners = []; const style = {}; const log = [];
const element = () => ({ textContent: "", style: { setProperty(name, value) { style[name] = value; } } });
const nodes = { "dla-view": element(), "dla-note": element() };
const parent = { postMessage(message) { sent.push(message); } };
const window = { parent, addEventListener(type, listener) { listeners.push(listener); }, matchMedia: () => ({ matches: false }) };
const clicks = [];
const document = { getElementById: (id) => nodes[id], addEventListener(type, listener) { if (type === "click") clicks.push(listener); }, documentElement: { style: { setProperty(name, value) { style[name] = value; } }, scrollWidth: 0, scrollHeight: 0 } };
const run = (code) => new Function("window", "document", code)(window, document);
run(drawing);
const render = window.datalayerView.render;
let api = null;
window.datalayerView.render = (root, data, host) => { api = host; log.push(["render", JSON.parse(JSON.stringify(data)), host.theme, host.busy]); render(root, data, host); };
run(bridge);
const deliver = (data, source = parent) => listeners.forEach((listener) => listener({ source, data }));
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
(async () => {
  const first = sent.shift();
  log.push(["first", first]);
  // A message that is not the host's is not read.
  deliver({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: { structuredContent: { blocks: ["no"] } } }, {});
  deliver({ jsonrpc: "2.0", id: first.id, result: { protocolVersion: first.params.protocolVersion,
    hostCapabilities: { serverTools: {}, openLinks: {} },
    hostContext: { theme: "dark", styles: { variables: { "--color-text-primary": "#fff", "color": "red" } } } } });
  await tick();
  log.push(["after-initialize", sent.splice(0)]);
  deliver({ jsonrpc: "2.0", method: "ui/notifications/tool-result",
    params: { content: [{ type: "text", text: "shown" }], structuredContent: { blocks: ["a", "b"], query: { room_id: "r", offset: 0 } } } });
  log.push(["drawn", nodes["dla-view"].textContent]);
  const again = api.show({ offset: 1 });
  const second = api.show({ offset: 2 });
  const call = sent.shift();
  log.push(["call", call, sent.length]);
  deliver({ jsonrpc: "2.0", id: call.id, result: { content: [], structuredContent: { blocks: ["b"], query: { room_id: "r", offset: 1 } } } });
  log.push(["answered", await again, await second, nodes["dla-view"].textContent]);
  const refused = api.show({ offset: 9 });
  deliver({ jsonrpc: "2.0", id: sent.shift().id, result: { isError: true, content: [{ type: "text", text: "No such block." }] } });
  log.push(["refused", await refused, nodes["dla-note"].textContent, nodes["dla-view"].textContent]);
  api.open("javascript:alert(1)"); api.open("https://datalayer.ai/x");
  log.push(["links", sent.splice(0)]);
  // A link pressed in the page: not followed, asked of the host; a script's address is not asked.
  const press = (href) => { const event = { prevented: false, preventDefault() { this.prevented = true; },
    target: { closest: () => ({ getAttribute: () => href }) } }; clicks.forEach((listener) => listener(event)); return event.prevented; };
  log.push(["pressed", press("mailto:ada@example.com"), press("javascript:alert(1)"), sent.splice(0).map((message) => message.params.url)]);
  deliver({ jsonrpc: "2.0", id: 77, method: "ui/resource-teardown", params: { reason: "closed" } });
  log.push(["teardown", sent.splice(0)]);
  deliver({ jsonrpc: "2.0", method: "ui/notifications/host-context-changed", params: { theme: "light" } });
  log.push(["style", style, api.theme]);
  console.log(JSON.stringify(log));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node runs the page's script")
def test_the_page_speaks_with_its_host():
    html = page_document(
        title="Document", tool="document_show", name="test-documents", version="1.2.3", script=DRAWING
    )
    ran = subprocess.run(
        ["node", "-e", HOST], input=json.dumps(scripts_of(html)), capture_output=True, text=True, timeout=30
    )
    assert ran.returncode == 0, ran.stderr
    log: Dict[str, Any] = {entry[0]: entry[1:] for entry in json.loads(ran.stdout) if entry[0] != "render"}
    renders = [entry[1:] for entry in json.loads(ran.stdout) if entry[0] == "render"]
    [first] = log["first"]
    assert first["method"] == "ui/initialize" and first["jsonrpc"] == "2.0"
    assert first["params"] == {
        "protocolVersion": PROTOCOL_VERSION,
        "appInfo": {"name": "test-documents", "version": "1.2.3"},
        "appCapabilities": {},
    }
    # Initialized is said once the host answered, and nothing was drawn of a stranger's message.
    assert log["after-initialize"] == [[{"jsonrpc": "2.0", "method": "ui/notifications/initialized", "params": {}}]]
    assert log["drawn"] == ["a|b"]
    # One call for two presses, with what was asked and what changed.
    call, left = log["call"]
    assert call["method"] == "tools/call" and left == 0
    assert call["params"] == {"name": "document_show", "arguments": {"room_id": "r", "offset": 1}}
    assert log["answered"] == [True, False, "b"]
    # A refusal is said, and what was drawn stays.
    assert log["refused"] == [False, "No such block.", "b"]
    [links] = log["links"]
    assert [(message["method"], message["params"]) for message in links] == [
        ("ui/open-link", {"url": "https://datalayer.ai/x"})
    ]
    assert log["pressed"] == [True, True, ["mailto:ada@example.com"]]
    assert log["teardown"] == [[{"jsonrpc": "2.0", "id": 77, "result": {}}]]
    style, theme = log["style"]
    assert style == {"--color-text-primary": "#fff"} and theme == "light"
    # Drawn with the host's theme, busy while the call is under way.
    assert [(theme, busy) for _, theme, busy in renders][:3] == [("dark", False), ("dark", True), ("dark", False)]
