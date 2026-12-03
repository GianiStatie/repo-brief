"""The MCP server for one repository: `repo-brief serve`.

It offers repo-brief's own tools, one tool per script group this client may use,
and the overview and map as resources. What a client may use follows the fixed
rules in `catalog` (SPEC.md, "Tool groups"), narrowed by `--groups`.
Over HTTP, the Host header is checked and a bearer token can be required; off
loopback it must be. Needs `repo-brief[mcp]`.
"""
import hmac
import os
import sys
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from .. import catalog, log as log_mod, overview, pages, trust
from . import settings as settings_mod
from . import tools as tools_mod
from . import watch as watch_mod

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
RUNS_PROJECT = ToolAnnotations(read_only_hint=False, open_world_hint=False)
# Claude Code keeps the first 4,096 characters of a server's instructions, and
# the rest of ours stays under 1,500.
WRITTEN_LIMIT = 2500
# The pages are named in the instructions, within what is left of that.
PAGES_LINE_LIMIT = 400
DESCRIBED_PREFIX = "This repository"


def _client_name(ctx) -> str:
    try:
        return ctx.session.client_params.client_info.name or "mcp"
    except AttributeError:
        return "mcp"


def _client_session(ctx) -> str:
    """The client's own session id, when it sends one.

    OpenCode puts `ai.opencode/sessionID` in every request's `_meta`; a client
    that names no session gets none, which is the honest answer.
    """
    try:
        meta = dict(ctx.meta or {})
    except (TypeError, ValueError):
        return ""
    for key, value in meta.items():
        if isinstance(value, str) and str(key).lower().endswith(("sessionid", "session_id")):
            return value
    return ""


def _result_size(result) -> int:
    if isinstance(result, dict):
        return sum(
            len(str(part.get("text") or ""))
            for part in result.get("content") or []
            if isinstance(part, dict)
        )
    return 0


class LogCalls:
    """Record every tool a client calls, when the log is on.

    The client's calls are the record of what its agent looked for here, and how
    often. A failure to log never reaches the caller.
    """

    def __init__(self, root: Path):
        self.root = Path(root)

    async def __call__(self, ctx, call_next):
        if ctx.method != "tools/call" or not log_mod.enabled(self.root):
            return await call_next(ctx)
        params = dict(ctx.params or {})
        tool = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        started = time.monotonic()

        def record(result=None, is_error=False):
            log_mod.record_call(
                self.root,
                tool,
                arguments,
                client=_client_name(ctx),
                client_session=_client_session(ctx),
                result_bytes=_result_size(result),
                duration_ms=int((time.monotonic() - started) * 1000),
                is_error=is_error,
            )

        try:
            result = await call_next(ctx)
        except Exception:
            record(is_error=True)
            raise
        record(result, bool(isinstance(result, dict) and result.get("isError")))
        return result


def _described(description: str, text: str) -> str:
    """A tool's description, led by the repository's line when it has one.

    A client that connects several repositories gets `repo_context` from each;
    the line is how its agent tells them apart.
    """
    return "%s: %s\n\n%s" % (DESCRIBED_PREFIX, description, text) if description else text


def _pages_line(root: Path) -> str:
    """The pages by name, as many as fit; "" when there are none."""
    names = [row["name"] for row in pages.listing(root)]
    if not names:
        return ""
    lead = (
        "Pages say how the code works, each statement with the lines it rests on; "
        "repo_context quotes the ones that match a question. Read one whole at "
        "repo://pages/<name>: "
    )
    shown = []
    for name in names:
        if len(lead) + len(", ".join(shown + [name])) > PAGES_LINE_LIMIT - 20:
            break
        shown.append(name)
    more = " and %d more" % (len(names) - len(shown)) if len(shown) < len(names) else ""
    return "%s%s%s." % (lead, ", ".join(shown), more)


def _instructions(root: Path, trusted: bool, groups: list, description: str = "") -> str:
    named = _pages_line(root)
    lines = [
        "repo-brief server for the repository %r." % root.name,
        description,
        overview.short(root),
        "repo_context finds where something lives and returns a read plan; repo_search "
        "ranks the files by the words they contain, for the names the code uses; "
        "repo_graph shows how the areas depend on each other; repo_dependents finds the "
        "usages of a class, for what uses it and what a change to it reaches; repo_changed "
        "lists the files the current change touches, what uses them and the tests to run; "
        "repo_tools lists the repo's scripts; "
        "repo_facts searches the facts the adapter extracted and repo_fact opens one.",
        "Resources: repo://overview and repo://map.",
        named,
    ]
    if groups:
        lines.append(
            "Script tools: %s." % ", ".join("repo_%s (%s)" % (group, group) for group in groups)
        )
    if not trusted:
        lines.append(
            "This repository is not trusted, so its scripts do not run here; "
            "`repo-brief trust` allows them."
        )
    written = overview.written(root)
    # The description and the pages' names come out of the written half's share,
    # so the whole still fits in what Claude Code keeps.
    limit = WRITTEN_LIMIT - len(description) - len(named)
    if len(written) > limit:
        written = written[:limit].rsplit("\n", 1)[0] + "\n\n(The rest is in repo://overview.)"
    if written:
        lines.append("From the overview's written section:\n\n" + written)
    return "\n\n".join(line for line in lines if line)


def build_server(root: Path, adapter, trusted=None, groups=None) -> MCPServer:
    """The server, without a transport. `groups` narrows the script groups.

    It runs no model of its own: the client's agent searches and reads with
    these tools, and answers.
    """
    root = Path(root)
    trusted = trust.is_trusted(root) if trusted is None else trusted
    narrowed = None if groups is None else set(groups) | {"brief"}
    allowed = catalog.allowed_groups(trusted, narrowed=narrowed)
    settings = settings_mod.load(root)
    description = settings_mod.description(root)
    script_groups = [
        group for group in tools_mod.SCRIPT_GROUPS
        if group in allowed and tools_mod.scripts_in(root, group)
    ]
    server = MCPServer(
        root.name,
        instructions=_instructions(root, trusted, script_groups, description),
        middleware=[LogCalls(root)],
    )

    watch = watch_mod.Watch(root, adapter)

    def read(tool: str, work) -> str:
        # The answer first, then the look at the tree: the first look dates the
        # files the answer was read from.
        return watch.lead(tools_mod.guard(tool, work))

    @server.tool(description=_described(description, tools_mod.CONTEXT_DESCRIPTION), annotations=READ_ONLY)
    def repo_context(query: str) -> str:
        return read("repo_context", lambda: tools_mod.context_text(root, adapter, query))

    @server.tool(description=_described(description, tools_mod.SEARCH_DESCRIPTION), annotations=READ_ONLY)
    def repo_search(query: str, limit: int = 10) -> str:
        return read("repo_search", lambda: tools_mod.search_text(root, adapter, query, limit))

    @server.tool(description=_described(description, tools_mod.GRAPH_DESCRIPTION), annotations=READ_ONLY)
    def repo_graph(area: str = "", task: str = "") -> str:
        return read("repo_graph", lambda: tools_mod.graph_text(root, adapter, area=area, task=task))

    @server.tool(description=_described(description, tools_mod.DEPENDENTS_DESCRIPTION), annotations=READ_ONLY)
    def repo_dependents(name: str) -> str:
        return read("repo_dependents", lambda: tools_mod.dependents_text(root, adapter, name))

    @server.tool(description=_described(description, tools_mod.CHANGED_DESCRIPTION), annotations=READ_ONLY)
    def repo_changed(base: str = "") -> str:
        return read("repo_changed", lambda: tools_mod.changed_text(root, adapter, base))

    @server.tool(
        description=_described(
            description, "The repository's scripts by group, and which groups this client may run."
        ),
        annotations=READ_ONLY,
    )
    def repo_tools() -> str:
        return tools_mod.catalog_text(root, trusted, groups=narrowed)

    @server.tool(description=_described(description, tools_mod.FACTS_DESCRIPTION), annotations=READ_ONLY)
    def repo_facts(query: str = "", kind: str = "", limit: int = 15) -> str:
        return tools_mod.facts_text(root, adapter, query, kind, limit)

    @server.tool(description=_described(description, tools_mod.FACT_DESCRIPTION), annotations=READ_ONLY)
    def repo_fact(id: str) -> str:
        return tools_mod.fact_text(root, adapter, id)

    for group in script_groups:
        _add_group_tool(server, root, group, trusted, settings.script_timeout_seconds, description)

    @server.resource("repo://overview", mime_type="text/markdown")
    def repo_overview() -> str:
        return tools_mod.overview_text(root) or "No overview yet; run `repo-brief update`."

    @server.resource("repo://pages/{name}", mime_type="text/markdown")
    def repo_page(name: str) -> str:
        return pages.read(root, name) or "No page %r; the server's instructions name the pages." % name

    @server.resource("repo://map", mime_type="text/markdown")
    def repo_map() -> str:
        return tools_mod.map_text(root) or "No map yet; run `repo-brief update`."

    return server


def _add_group_tool(
    server: MCPServer, root: Path, group: str, trusted: bool, timeout: float, description: str = ""
) -> None:
    def run(script: str, args: str = "") -> str:
        return tools_mod.run_script(root, group, script, args, trusted=trusted, timeout=timeout)

    server.tool(
        name="repo_%s" % group,
        description=_described(description, tools_mod.group_description(root, group)),
        annotations=READ_ONLY if group == "inspect" else RUNS_PROJECT,
    )(run)


# -- HTTP -----------------------------------------------------------------

LOOPBACK = ("127.0.0.1", "localhost", "::1")
TOKEN_ENV = "REPO_BRIEF_HTTP_TOKEN"
HTTP_PATH = "/mcp"


class HttpRefused(Exception):
    """`serve --http` was asked for something unsafe."""


def _bracketed(name: str) -> str:
    # An IPv6 literal appears in a Host header as `[::1]:8765`.
    return "[%s]" % name if name.count(":") >= 2 and not name.startswith("[") else name


def http_security(host: str, allowed_hosts=()) -> TransportSecuritySettings:
    """Which Host and Origin headers a request may carry.

    Always loopback, the address the server binds to (unless it binds to every
    address), and each `--allowed-host`, with or without a port. Anything else
    is refused, which is what stops a web page from reaching the server through
    DNS rebinding.
    """
    names = list(LOOPBACK)
    if host not in ("0.0.0.0", "::", ""):
        names.append(host)
    names += [name.strip() for name in allowed_hosts if name.strip()]
    hosts, origins = [], []
    for name in dict.fromkeys(names):
        bare = _bracketed(name)
        hosts += [bare, bare + ":*"]
        origins += ["%s://%s%s" % (scheme, bare, port) for scheme in ("http", "https") for port in ("", ":*")]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins
    )


class BearerToken:
    """Refuse every HTTP request without `Authorization: Bearer <token>`."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)  # lifespan events pass through
            return
        given = b""
        for name, value in scope.get("headers") or []:
            if name == b"authorization":
                given = value
        scheme, _, credentials = given.partition(b" ")
        if scheme.lower() != b"bearer" or not hmac.compare_digest(credentials.strip(), self.token):
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"www-authenticate", b'Bearer realm="repo-brief"'),
                ],
            })
            await send({"type": "http.response.body", "body": b"Missing or wrong bearer token.\n"})
            return
        await self.app(scope, receive, send)


def http_app(server: MCPServer, host: str, allowed_hosts=(), token: str = ""):
    """The ASGI app `serve --http` runs, with every check SPEC.md asks for.

    A token is optional on loopback and required anywhere else: a server bound
    to a reachable address would otherwise run scripts for anyone who finds it.
    """
    if not token and host not in LOOPBACK:
        raise HttpRefused(
            "serving on %s reaches other machines: set %s to a secret first, and send it "
            "as `Authorization: Bearer <secret>`" % (host, TOKEN_ENV)
        )
    app = server.streamable_http_app(
        streamable_http_path=HTTP_PATH,
        transport_security=http_security(host, allowed_hosts),
        host=host,
    )
    return BearerToken(app, token) if token else app


def run(
    root: Path,
    adapter,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8765,
    groups=None,
    allowed_hosts=(),
) -> None:
    server = build_server(root, adapter, groups=groups)
    if transport != "http":
        server.run("stdio")
        return
    import uvicorn

    token = os.environ.get(TOKEN_ENV, "")
    app = http_app(server, host, allowed_hosts, token)
    print(
        "repo-brief: serving %s on http://%s:%d%s (%s)"
        % (root.name, _bracketed(host), port, HTTP_PATH, "bearer token required" if token else "no token, loopback only"),
        file=sys.stderr,
    )
    uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning")).run()
