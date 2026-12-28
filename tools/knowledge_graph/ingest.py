#!/usr/bin/env python3
"""Ingest a Markdown document into GraphFin as an agent-oriented knowledge graph.

The graph keeps the document verbatim and addressable (Document -> Section ->
Chunk), lifts typed entities out of it (Concept, Service, Fact), records
provenance (source path, git commit, sha256, line ranges) and attaches native
GraphFin time series to the nodes whose state changes over time (document and
section metrics, concept signals, service health, fact validity).

Usage:
  python3 tools/knowledge_graph/ingest.py \
      --host 127.0.0.1 --port 7071 --graph knowledge \
      --file docs/getting-started.md

Requires only the Python standard library. Re-running is an upsert: stable
vertex ids are reused and a new observation is appended to each series, so the
graph accumulates history without duplicating nodes.
"""

import argparse
import datetime
import hashlib
import json
import math
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from collections import OrderedDict


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 7071
DEFAULT_GRAPH = "knowledge"
DEFAULT_FILE = "docs/getting-started.md"
DEFAULT_USER = "admin"
DEFAULT_PASSWORD = "73@TuGraph"
DEFAULT_GRAPH_DESC = "GraphFin documentation knowledge graph for AI agents"


# ---------------------------------------------------------------------------
# Cypher helpers
# ---------------------------------------------------------------------------

def cypher_literal(value):
    """Render a Python value as a Cypher literal.

    Single-quoted strings keep real newlines (GraphFin's Cypher does not
    interpret \\n as a newline), escape backslashes first and then quotes.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite double cannot be stored")
        return repr(value)
    text = str(value)
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def slugify(text, max_len=80):
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug or "x")[:max_len]


def github_anchor(text):
    anchor = text.strip().lower()
    anchor = re.sub(r"[^\w\s-]", "", anchor)
    anchor = re.sub(r"\s+", "-", anchor)
    return anchor.strip("-")


def strip_inline_markdown(text):
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\*([^*]+)\*", r"\1", text)
    text = text.replace("_", "_")
    return text.strip()


def word_count(text):
    return len(re.findall(r"\w+", text, flags=re.UNICODE))


# ---------------------------------------------------------------------------
# REST client
# ---------------------------------------------------------------------------

class RestClient(object):
    def __init__(self, host, port, user, password, timeout=120):
        self.base = "http://%s:%d/" % (host, port)
        self.timeout = timeout
        self.token = None
        login = self._post("login", {"user": user, "password": password})
        self.token = login["jwt"]

    def _post(self, path, body):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise RuntimeError("HTTP %d for %s: %s" % (exc.code, path, detail[:1200]))

    def query(self, graph, script):
        """Run a Cypher statement and return the full response object."""
        return self._post("cypher", {"script": script, "graph": graph})

    def cypher(self, graph, script):
        return self.query(graph, script).get("result", [])


def execute(client, graph, script):
    """Run one statement, returning its result rows."""
    try:
        return client.cypher(graph, script)
    except RuntimeError:
        raise


def try_ddl(client, graph, script):
    """Run DDL, treating an 'already exists' error as success.

    Returns True when the statement was applied, False when the object
    already existed.
    """
    try:
        client.cypher(graph, script)
        return True
    except RuntimeError as exc:
        msg = str(exc).lower()
        if "already exist" in msg or "defined more than once" in msg:
            return False
        raise


def ensure_graph(client, graph, description):
    try:
        client.cypher("default", "CALL dbms.graph.createGraph(%s, %s, 1)" % (
            cypher_literal(graph), cypher_literal(description)))
    except RuntimeError as exc:
        if "already exist" not in str(exc).lower():
            raise
    for _ in range(60):
        rows = client.cypher("default", "CALL dbms.graph.listGraphs()")
        if any(row and row[0] == graph for row in rows):
            return
        time.sleep(0.5)
    raise RuntimeError("graph %r did not become visible" % graph)


def reset_graph(client, graph):
    try:
        client.cypher("default", "CALL dbms.graph.deleteGraph(%s)" % cypher_literal(graph))
    except RuntimeError as exc:
        msg = str(exc).lower()
        if "not exist" not in msg and "cannot find" not in msg and "no such graph" not in msg:
            raise
    for _ in range(60):
        rows = client.cypher("default", "CALL dbms.graph.listGraphs()")
        if not any(row and row[0] == graph for row in rows):
            return
        time.sleep(0.5)
    raise RuntimeError("graph %r still exists after deleteGraph" % graph)


# ---------------------------------------------------------------------------
# GraphFin schema
# ---------------------------------------------------------------------------

# Each tuple is (label, [(field, type), ...]). "id" is the primary field;
# every other field is optional so MERGE (n {id: ...}) SET ... works.
VERTEX_SCHEMA = [
    ("Document", [
        ("id", "STRING"),
        ("title", "STRING"),
        ("path", "STRING"),
        ("kind", "STRING"),
        ("summary", "STRING"),
        ("commit", "STRING"),
        ("sha256", "STRING"),
        ("lines", "INT64"),
        ("bytes", "INT64"),
        ("ingested_at", "STRING"),
        ("entry_section", "STRING"),
        ("current_revision", "STRING"),
    ]),
    ("Revision", [
        ("id", "STRING"),
        ("document_id", "STRING"),
        ("commit", "STRING"),
        ("sha256", "STRING"),
        ("ingested_at", "STRING"),
        ("bytes", "INT64"),
        ("lines", "INT64"),
        ("sections", "INT64"),
        ("chunks", "INT64"),
        ("code_blocks", "INT64"),
        ("concepts", "INT64"),
        ("facts", "INT64"),
        ("is_current", "INT64"),
    ]),
    ("Section", [
        ("id", "STRING"),
        ("document_id", "STRING"),
        ("title", "STRING"),
        ("level", "INT64"),
        ("ord", "INT64"),
        ("anchor", "STRING"),
        ("parent_id", "STRING"),
        ("line_start", "INT64"),
        ("line_end", "INT64"),
        ("word_count", "INT64"),
        ("summary", "STRING"),
        ("link_targets", "STRING"),
        ("is_current", "INT64"),
    ]),
    ("Chunk", [
        ("id", "STRING"),
        ("document_id", "STRING"),
        ("section_id", "STRING"),
        ("ord", "INT64"),
        ("kind", "STRING"),
        ("language", "STRING"),
        ("text", "STRING"),
        ("line_start", "INT64"),
        ("line_end", "INT64"),
        ("words", "INT64"),
        ("is_current", "INT64"),
    ]),
    ("Concept", [
        ("id", "STRING"),
        ("name", "STRING"),
        ("aliases", "STRING"),
        ("category", "STRING"),
        ("description", "STRING"),
        ("documents", "STRING"),
        ("mentions", "INT64"),
        ("occurrences", "INT64"),
        ("first_section_id", "STRING"),
        ("is_curated", "INT64"),
    ]),
    ("Service", [
        ("id", "STRING"),
        ("name", "STRING"),
        ("protocol", "STRING"),
        ("host", "STRING"),
        ("port", "INT64"),
        ("role", "STRING"),
        ("container", "STRING"),
        ("url", "STRING"),
        ("last_up", "INT64"),
        ("last_latency_ms", "DOUBLE"),
    ]),
    ("Fact", [
        ("id", "STRING"),
        ("document_id", "STRING"),
        ("section_id", "STRING"),
        ("chunk_id", "STRING"),
        ("statement", "STRING"),
        ("kind", "STRING"),
        ("severity", "STRING"),
        ("line_start", "INT64"),
        ("line_end", "INT64"),
        ("is_current", "INT64"),
    ]),
]

SERIES_SCHEMA = [
    ("Document", "metrics", [
        ("words", "INT64"),
        ("sections", "INT64"),
        ("chunks", "INT64"),
        ("code_blocks", "INT64"),
        ("concepts", "INT64"),
        ("facts", "INT64"),
    ]),
    ("Section", "activity", [
        ("words", "INT64"),
        ("chunks", "INT64"),
        ("concepts", "INT64"),
    ]),
    ("Concept", "signals", [
        ("mentions", "INT64"),
        ("occurrences", "INT64"),
        ("confidence", "DOUBLE"),
    ]),
    ("Service", "health", [
        ("up", "INT64"),
        ("latency_ms", "DOUBLE"),
    ]),
    ("Fact", "validity", [
        ("valid", "INT64"),
        ("confidence", "DOUBLE"),
    ]),
]

EDGE_LABELS = [
    "HAS_SECTION",      # Document -> Section
    "HAS_CHUNK",        # Section -> Chunk
    "HAS_REVISION",     # Document -> Revision
    "HAS_FACT",         # Section -> Fact
    "MENTIONS",         # Chunk|Section -> Concept
    "DESCRIBES",        # Chunk|Section -> Service
    "ABOUT",            # Fact -> Concept
]

INDEXES = [
    ("Document", "path"),
    ("Section", "title"),
    ("Chunk", "section_id"),
    ("Concept", "name"),
    ("Fact", "kind"),
    ("Revision", "document_id"),
    ("Service", "name"),
]


def ensure_schema(client, graph):
    for label, fields in VERTEX_SCHEMA:
        parts = []
        for name, ftype in fields:
            optional = "false" if name == "id" else "true"
            parts.append("%s, %s, %s" % (cypher_literal(name), cypher_literal(ftype), optional))
        script = "CALL db.createVertexLabel(%s, 'id', %s)" % (
            cypher_literal(label), ", ".join(parts))
        try_ddl(client, graph, script)
    for label in EDGE_LABELS:
        try_ddl(client, graph, "CALL db.createEdgeLabel(%s, '[]')" % cypher_literal(label))
    for label, field, measures in SERIES_SCHEMA:
        spec = ", ".join("{name:%s, type:%s}" % (cypher_literal(n), cypher_literal(t))
                          for n, t in measures)
        try_ddl(client, graph,
                "CALL db.createSeriesField(%s, %s, [%s], {}) YIELD field RETURN field"
                % (cypher_literal(label), cypher_literal(field), spec))
    for label, field in INDEXES:
        try_ddl(client, graph,
                "CALL db.addIndex(%s, %s, false)" % (cypher_literal(label), cypher_literal(field)))


def upsert_vertex(client, graph, label, ident, props):
    assignments = []
    for key in sorted(props):
        assignments.append("n.%s = %s" % (key, cypher_literal(props[key])))
    script = "MERGE (n:%s {id: %s})" % (label, cypher_literal(ident))
    if assignments:
        script += " SET " + ", ".join(assignments)
    client.cypher(graph, script)


def ensure_edge(client, graph, src_label, src_id, rel, dst_label, dst_id):
    script = ("MATCH (a:%s {id: %s}), (b:%s {id: %s}) "
              "MERGE (a)-[r:%s]->(b)") % (
        src_label, cypher_literal(src_id), dst_label, cypher_literal(dst_id), rel)
    client.cypher(graph, script)


def append_series(client, graph, label, ident, field, ts_us, measures):
    parts = []
    for name in sorted(measures):
        parts.append("%s: %s" % (name, cypher_literal(measures[name])))
    script = ("MATCH (n:%s {id: %s}) "
              "CALL series.append(n, %s, {ts: %d, %s}) YIELD written RETURN written") % (
        label, cypher_literal(ident), cypher_literal(field), int(ts_us), ", ".join(parts))
    client.cypher(graph, script)


def mark_not_current(client, graph, label, doc_id):
    script = "MATCH (n:%s {document_id: %s}) SET n.is_current = 0" % (
        label, cypher_literal(doc_id))
    client.cypher(graph, script)


# ---------------------------------------------------------------------------
# Entities to lift out of the document
# ---------------------------------------------------------------------------

# Curated high-value concepts for the GraphFin usage guide. A concept is only
# stored if at least one of its aliases occurs in the document.
CURATED_CONCEPTS = [
    ("rest-api", "REST API", ["REST API", "REST / HTTP", "REST", "HTTP"],
     "interface", r"\bREST\b|\bHTTP\b"),
    ("rpc", "RPC", ["RPC", "brpc"], "interface", r"\bRPC\b|\bbrpc\b"),
    ("bolt", "Bolt", ["Bolt"], "interface", r"\bBolt\b"),
    ("cypher", "Cypher", ["Cypher"], "query-language", r"\bCypher\b"),
    ("docker", "Docker", ["Docker", "docker"], "tool", r"\bDocker\b|\bdocker\b"),
    ("graphfin", "GraphFin", ["GraphFin"], "product", r"\bGraphFin\b"),
    ("series-as-of", "series.as_of", ["series.as_of", "series_as_of"], "api",
     r"series\.as_of|series_as_of"),
    ("series-at", "series.at", ["series.at"], "api", r"series\.at\b"),
    ("series-latest", "series.latest", ["series.latest"], "api", r"series\.latest\b"),
    ("admin-credentials", "admin credentials", ["admin", "73@TuGraph"], "credential",
     r"73@TuGraph|default credentials|development account"),
    ("graphfin-dev-data", "graphfin-dev-data", ["graphfin-dev-data", "/data"],
     "storage", r"graphfin-dev-data|`/data`|/data volume"),
    ("durable", "durable", ["durable", "--durable true"], "config",
     r"\bdurable\b|--durable\s+true"),
    ("neo4j-driver", "neo4j==4.4.6", ["neo4j==4.4.6", "neo4j", "GraphDatabase"],
     "client-library", r"neo4j==4\.4\.6|\bneo4j\b|GraphDatabase"),
    ("lgraph-server", "lgraph_server", ["lgraph_server"], "binary", r"lgraph_server"),
    ("standalone-config", "lgraph_standalone.json", ["lgraph_standalone.json"],
     "config", r"lgraph_standalone\.json"),
    ("qa-compile-image", "QA_COMPILE_IMAGE", ["QA_COMPILE_IMAGE"], "config",
     r"QA_COMPILE_IMAGE"),
    ("qa-skip-image-pin", "QA_SKIP_IMAGE_PIN", ["QA_SKIP_IMAGE_PIN", "QA_SKIP_IMAGE_PIN=1"],
     "config", r"QA_SKIP_IMAGE_PIN"),
    ("graphfin-dev", "graphfin-dev", ["graphfin-dev"], "container", r"graphfin-dev(?!-data)"),
    ("series-telemetry", "SeriesTelemetry", ["SeriesTelemetry", "telemetry.py"],
     "example", r"SeriesTelemetry|telemetry\.py"),
    ("series-financial", "SeriesFinancial", ["SeriesFinancial", "financial.py"],
     "example", r"SeriesFinancial|financial\.py"),
    ("merge-gates", "merge gates", ["merge gates", "ci/merge/run.sh"],
     "process", r"merge gates|ci/merge/run\.sh"),
    ("docker-desktop", "Docker Desktop", ["Docker Desktop"], "tool",
     r"Docker Desktop"),
    ("host-docker-internal", "host.docker.internal", ["host.docker.internal"],
     "config", r"host\.docker\.internal"),
    ("loopback", "host loopback", ["host loopback", "loopback", "127.0.0.1"],
     "constraint", r"host loopback|loopback|127\.0\.0\.1"),
]

# Live services that the usage guide exposes. Each Service is probed at
# ingestion time; the result becomes one point of its `health` series.
SERVICES = [
    {"id": "service:rest", "name": "REST API", "protocol": "HTTP",
     "host": "127.0.0.1", "port": 7071,
     "role": "HTTP Cypher API, login, management", "url": "http://127.0.0.1:7071",
     "probe": "rest"},
    {"id": "service:rpc", "name": "RPC", "protocol": "brpc",
     "host": "127.0.0.1", "port": 9091,
     "role": "native Python/C++ client (enable_rpc)", "url": "127.0.0.1:9091",
     "probe": "tcp"},
    {"id": "service:bolt", "name": "Bolt", "protocol": "Bolt",
     "host": "127.0.0.1", "port": 7687,
     "role": "Neo4j-driver compatible path (bolt_port)", "url": "bolt://127.0.0.1:7687",
     "probe": "tcp"},
]

# Sentences that carry normative or operational value for an agent.
FACT_PATTERNS = [
    ("credential", "warning", r"default credentials are"),
    ("constraint", "critical", r"before exposing the service"),
    ("constraint", "critical", r"publishes only on host loopback|exposed only on the host loopback"),
    ("persistence", "info", r"persists database files|survives container restarts"),
    ("config", "info", r"`?durable`? is off by default|--durable true"),
    ("caveat", "warning", r"schema creation is not idempotent"),
    ("caveat", "warning", r"predates `?series\.as_of`?|frozen pre-`?series\.as_of`? candidate"),
    ("caveat", "info", r"(published|upstream) TuGraph runtime images do not contain"),
    ("caveat", "info", r"no public GraphFin runtime image"),
    ("constraint", "warning", r"skips the image-ID check|not\*\* the pinned baseline|not the pinned baseline"),
    ("api", "info", r"return collection cells.*as JSON text"),
    ("constraint", "warning", r"do not run gates while source or binaries are changing"),
    ("constraint", "warning", r"required skipped cases fail"),
    ("constraint", "warning", r"clients`? gate requires the real pinned Neo4j driver"),
    ("config", "info", r"HA starts three servers|appropriate resource budget"),
]

SERVICE_PATTERNS = {
    "service:rest": r"\bREST\b|\bHTTP\b|127\.0\.0\.1:7071|(?<!\d)7071(?!\d)",
    "service:rpc": r"\bRPC\b|127\.0\.0\.1:9091|(?<!\d)9091(?!\d)|host\.docker\.internal:9091",
    "service:bolt": r"\bBolt\b|127\.0\.0\.1:7687|(?<!\d)7687(?!\d)|bolt://",
}


# ---------------------------------------------------------------------------
# Markdown parsing
# ---------------------------------------------------------------------------

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE_RE = re.compile(r"^```\s*([\w.+-]*)\s*$")
TABLE_RE = re.compile(r"^\s*\|")
QUOTE_RE = re.compile(r"^\s*>\s?")
LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")


def parse_markdown(text):
    """Parse Markdown into sections; each section owns ordered chunks.

    Returns a list of sections:
      {level, title, line_start, line_end, chunks: [
          {kind, language, text, line_start, line_end}]}
    """
    lines = text.split("\n")
    sections = []
    current = {"level": 0, "title": "Preamble", "line_start": 1, "line_end": 1,
               "chunks": [], "is_preamble": True}
    pending_paragraph = []
    pending_kind = "paragraph"
    i = 0
    n = len(lines)

    def flush_paragraph():
        nonlocal pending_paragraph, pending_kind
        if pending_paragraph:
            current["chunks"].append({
                "kind": pending_kind,
                "language": "",
                "text": "\n".join(pending_paragraph),
                "line_start": pending_paragraph_start,
                "line_end": pending_paragraph_start + len(pending_paragraph) - 1,
            })
        pending_paragraph = []
        pending_kind = "paragraph"

    pending_paragraph_start = 1
    while i < n:
        line = lines[i]
        line_no = i + 1

        fence = FENCE_RE.match(line)
        if fence:
            flush_paragraph()
            fence_line = line_no
            language = fence.group(1) or ""
            code_lines = []
            i += 1
            while i < n and not re.match(r"^```\s*$", lines[i]):
                code_lines.append(lines[i])
                i += 1
            closing = i + 1 if i < n else i
            current["chunks"].append({
                "kind": "code",
                "language": language,
                "text": "\n".join(code_lines),
                "line_start": fence_line,
                "line_end": closing,
            })
            i += 1
            continue

        heading = HEADING_RE.match(line)
        if heading:
            flush_paragraph()
            current["line_end"] = line_no - 1
            sections.append(current)
            current = {"level": len(heading.group(1)),
                       "title": heading.group(2).strip(),
                       "line_start": line_no, "line_end": line_no,
                       "chunks": [], "is_preamble": False}
            i += 1
            continue

        if not line.strip():
            flush_paragraph()
            i += 1
            continue

        if TABLE_RE.match(line):
            if pending_kind != "table":
                flush_paragraph()
                pending_kind = "table"
                pending_paragraph_start = line_no
            elif not pending_paragraph:
                pending_paragraph_start = line_no
            pending_paragraph.append(line)
            i += 1
            continue

        if QUOTE_RE.match(line):
            if pending_kind != "note":
                flush_paragraph()
                pending_kind = "note"
                pending_paragraph_start = line_no
            elif not pending_paragraph:
                pending_paragraph_start = line_no
            pending_paragraph.append(line)
            i += 1
            continue

        if LIST_RE.match(line):
            flush_paragraph()
            item = [line]
            j = i + 1
            while j < n and lines[j].strip() and not LIST_RE.match(lines[j]) \
                    and not FENCE_RE.match(lines[j]) and not HEADING_RE.match(lines[j]) \
                    and not TABLE_RE.match(lines[j]) and not QUOTE_RE.match(lines[j]) \
                    and lines[j].startswith((" ", "\t")):
                item.append(lines[j])
                j += 1
            current["chunks"].append({
                "kind": "bullet",
                "language": "",
                "text": "\n".join(item),
                "line_start": line_no,
                "line_end": j,
            })
            i = j
            continue

        if pending_kind in ("table", "note"):
            flush_paragraph()
        if not pending_paragraph:
            pending_paragraph_start = line_no
        pending_kind = "paragraph"
        pending_paragraph.append(line)
        i += 1

    flush_paragraph()
    current["line_end"] = n
    sections.append(current)

    # Drop an empty preamble when the document starts with a heading.
    if sections and sections[0].get("is_preamble") and not sections[0]["chunks"]:
        sections = sections[1:]
    for sec in sections:
        if not sec["chunks"]:
            sec["line_end"] = max(sec["line_start"], sec["line_end"])
    return sections


# ---------------------------------------------------------------------------
# Document -> graph model
# ---------------------------------------------------------------------------

def summarize_section(section):
    for chunk in section["chunks"]:
        if chunk["kind"] in ("paragraph", "bullet", "note"):
            text = strip_inline_markdown(chunk["text"]).replace("\n", " ")
            text = re.sub(r"\s+", " ", text).strip()
            if text:
                return text[:180]
    return ""


def extract_links(text):
    targets = []
    for match in re.finditer(r"\[[^\]]*\]\(([^)]+)\)", text):
        targets.append(match.group(1))
    return targets


def build_model(path, doc_id, commit, raw_text, sha256):
    sections = parse_markdown(raw_text)
    doc_slug = slugify(doc_id.replace("doc:", ""))
    title = "Untitled"
    for sec in sections:
        if sec["level"] == 1:
            title = strip_inline_markdown(sec["title"])
            break
    if title == "Untitled" and sections:
        title = strip_inline_markdown(sections[0]["title"])

    section_nodes = []
    chunk_nodes = []
    level_stack = []
    for s_index, sec in enumerate(sections, start=1):
        sec_id = "sec:%s:%02d" % (doc_slug, s_index)
        sec_title = strip_inline_markdown(sec["title"])
        while level_stack and level_stack[-1][0] >= sec["level"]:
            level_stack.pop()
        parent_id = level_stack[-1][1] if level_stack else ""
        level_stack.append((sec["level"], sec_id))
        section_node = {
            "id": sec_id,
            "document_id": doc_id,
            "title": sec_title,
            "level": sec["level"],
            "ord": s_index,
            "anchor": github_anchor(sec_title),
            "parent_id": parent_id,
            "line_start": sec["line_start"],
            "line_end": sec["line_end"],
            "summary": summarize_section(sec),
            "link_targets": "",
            "chunks": [],
        }
        links = []
        for c_index, chunk in enumerate(sec["chunks"], start=1):
            kind = chunk["kind"]
            chunk_id = "%s:%s:%02d:%02d" % (
                "code" if kind == "code" else "chunk", doc_slug, s_index, c_index)
            chunk_node = {
                "id": chunk_id,
                "document_id": doc_id,
                "section_id": sec_id,
                "ord": c_index,
                "kind": kind,
                "language": chunk.get("language", ""),
                "text": chunk["text"],
                "line_start": chunk["line_start"],
                "line_end": chunk["line_end"],
                "words": word_count(chunk["text"]),
            }
            links.extend(extract_links(chunk["text"]))
            section_node["chunks"].append(chunk_node)
            chunk_nodes.append(chunk_node)
        section_node["link_targets"] = "\n".join(links)
        section_nodes.append(section_node)

    return {
        "id": doc_id,
        "slug": doc_slug,
        "path": path,
        "title": title,
        "kind": "usage-guide",
        "commit": commit,
        "sha256": sha256,
        "bytes": len(raw_text.encode("utf-8")),
        "lines": len(raw_text.split("\n")),
        "sections": section_nodes,
        "chunks": chunk_nodes,
    }


# ---------------------------------------------------------------------------
# Entity extraction
# ---------------------------------------------------------------------------

CURATED_PATTERNS = {}
for _cid, _name, _aliases, _category, _pattern in CURATED_CONCEPTS:
    CURATED_PATTERNS[_cid] = re.compile(_pattern, re.IGNORECASE)


def curated_aliases():
    aliases = {}
    for cid, name, names, category, pattern in CURATED_CONCEPTS:
        for alias in [name] + list(names):
            aliases[alias.lower()] = cid
    return aliases


def categorize_token(token):
    if token.startswith("-"):
        return "flag"
    if token.startswith("/") or (("/" in token) and "." in token.rsplit("/", 1)[-1]):
        return "path"
    if "=" in token:
        return "config"
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$", token):
        return "identifier"
    if any(ch.isdigit() for ch in token) and (":" in token or token.count(".") >= 2):
        return "address-or-version"
    return "code"


def collect_concepts(doc_model):
    """Return an ordered dict of concept id -> concept record."""
    concepts = OrderedDict()
    alias_map = curated_aliases()
    for cid, name, names, category, pattern in CURATED_CONCEPTS:
        concepts["concept:" + cid] = {
            "id": "concept:" + cid,
            "name": name,
            "aliases": ", ".join([name] + list(names)),
            "category": category,
            "description": "",
            "documents": set(),
            "mentions": 0,
            "occurrences": 0,
            "first_section_id": "",
            "is_curated": 1,
        }

    # Inline-code tokens become concepts too unless a curated alias owns them.
    for chunk in doc_model["chunks"]:
        if chunk["kind"] == "code":
            continue
        for match in re.finditer(r"`([^`\n]+)`", chunk["text"]):
            token = match.group(1).strip()
            if not token or len(token) > 64:
                continue
            if re.match(r"^\d+$", token) or token in ("...",):
                continue
            if token.startswith(("{", "[")):
                continue
            if token.lower() in alias_map:
                continue
            cid = "concept:code:" + slugify(token)
            if cid not in concepts:
                concepts[cid] = {
                    "id": cid,
                    "name": token,
                    "aliases": token,
                    "category": categorize_token(token),
                    "description": "Verbatim inline-code token from %s" % doc_model["path"],
                    "documents": set(),
                    "mentions": 0,
                    "occurrences": 0,
                    "first_section_id": "",
                    "is_curated": 0,
                }
    return concepts


def find_concepts_in_text(text, concepts):
    """Return concept ids that occur in `text`."""
    found = []
    for concept in concepts.values():
        if concept["is_curated"]:
            pattern = CURATED_PATTERNS[concept["id"].split(":", 1)[1]]
            if pattern.search(text):
                found.append(concept["id"])
        else:
            token = concept["name"]
            if token and token in text:
                found.append(concept["id"])
    return found


def count_occurrences(text, concept, concepts_by_id):
    if concept["is_curated"]:
        cid = concept["id"].split(":", 1)[1]
        return len(CURATED_PATTERNS[cid].findall(text))
    return text.count(concept["name"])


def collect_facts(doc_model):
    facts = []
    patterns = [(kind, severity, re.compile(pat, re.IGNORECASE))
                for kind, severity, pat in FACT_PATTERNS]
    for section in doc_model["sections"]:
        for chunk in section["chunks"]:
            if chunk["kind"] == "code":
                continue
            normalized = re.sub(r"\s+", " ", chunk["text"]).strip()
            for sentence in re.split(r"(?<=[.!?])\s+", normalized):
                sentence = sentence.strip()
                if not sentence:
                    continue
                for kind, severity, pattern in patterns:
                    if pattern.search(sentence):
                        facts.append({
                            "document_id": doc_model["id"],
                            "section_id": section["id"],
                            "chunk_id": chunk["id"],
                            "statement": sentence,
                            "kind": kind,
                            "severity": severity,
                            "line_start": chunk["line_start"],
                            "line_end": chunk["line_end"],
                        })
                        break
    for index, fact in enumerate(facts, start=1):
        fact["id"] = "fact:%s:%02d" % (doc_model["slug"], index)
    return facts


def probe_service(service, rest_client=None):
    """Probe a local endpoint and return (up, latency_ms)."""
    host = service["host"]
    port = service["port"]
    started = time.monotonic()
    try:
        sock = socket.create_connection((host, port), timeout=3.0)
        sock.close()
        tcp_latency = (time.monotonic() - started) * 1000.0
        if service.get("probe") == "rest" and rest_client is not None:
            t0 = time.monotonic()
            rest_client.cypher("default", "RETURN 1 AS ok")
            return 1, (time.monotonic() - t0) * 1000.0
        return 1, tcp_latency
    except Exception:
        return 0, 0.0


# ---------------------------------------------------------------------------
# Main ingestion
# ---------------------------------------------------------------------------

def ingest_document(client, graph, doc_model, ts_us, probe_services=True,
                     rest_client_for_probe=None):
    doc = doc_model
    doc_id = doc["id"]
    counts = {"sections": len(doc["sections"]),
              "chunks": len(doc["chunks"]),
              "code_blocks": sum(1 for c in doc["chunks"] if c["kind"] == "code"),
              "words": sum(c["words"] for c in doc["chunks"])}

    concepts = collect_concepts(doc)
    facts = collect_facts(doc)

    # Resolve concept mentions before writing: Concept vertices must exist
    # before any Chunk -> Concept edge is created.
    for concept in concepts.values():
        mentions = 0
        occurrences = 0
        first_section = ""
        for section in doc["sections"]:
            for chunk in section["chunks"]:
                if concept["id"] in find_concepts_in_text(chunk["text"], {concept["id"]: concept}):
                    mentions += 1
                    occurrences += count_occurrences(chunk["text"], concept, concepts)
                    if not first_section:
                        first_section = section["id"]
        concept["mentions"] = mentions
        concept["occurrences"] = occurrences
        concept["first_section_id"] = first_section
        if mentions:
            concept["documents"].add(doc_id)

    # Mark previous rows of this document as historical before upserting.
    for label in ("Section", "Chunk", "Fact"):
        mark_not_current(client, graph, label, doc_id)
    # Revisions are marked below by document_id.
    script = "MATCH (n:Revision {document_id: %s}) SET n.is_current = 0" % cypher_literal(doc_id)
    client.cypher(graph, script)

    # --- Document & revision ---
    rev_key = "rev:%s:%s" % (doc["slug"], doc["sha256"][:12])
    upsert_vertex(client, graph, "Document", doc_id, {
        "title": doc["title"],
        "path": doc["path"],
        "kind": doc["kind"],
        "summary": doc["sections"][0]["summary"] if doc["sections"] else "",
        "commit": doc["commit"],
        "sha256": doc["sha256"],
        "lines": doc["lines"],
        "bytes": doc["bytes"],
        "current_revision": rev_key,
        "entry_section": doc["sections"][0]["id"] if doc["sections"] else "",
    })
    upsert_vertex(client, graph, "Revision", rev_key, {
        "document_id": doc_id,
        "commit": doc["commit"],
        "sha256": doc["sha256"],
        "ingested_at": datetime.datetime.utcfromtimestamp(ts_us / 1e6).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bytes": doc["bytes"],
        "lines": doc["lines"],
        "sections": counts["sections"],
        "chunks": counts["chunks"],
        "code_blocks": counts["code_blocks"],
        "concepts": len(concepts),
        "facts": len(facts),
        "is_current": 1,
    })
    ensure_edge(client, graph, "Document", doc_id, "HAS_REVISION", "Revision", rev_key)
    upsert_vertex(client, graph, "Document", doc_id, {
        "ingested_at": datetime.datetime.utcfromtimestamp(ts_us / 1e6).strftime("%Y-%m-%dT%H:%M:%SZ"),
    })

    # --- Concepts (before chunks so MENTIONS edges find their target) ---
    for concept in concepts.values():
        if concept["mentions"] == 0:
            continue
        upsert_vertex(client, graph, "Concept", concept["id"], {
            "name": concept["name"],
            "aliases": concept["aliases"],
            "category": concept["category"],
            "description": concept["description"],
            "documents": ",".join(sorted(concept["documents"])),
            "mentions": concept["mentions"],
            "occurrences": concept["occurrences"],
            "first_section_id": concept["first_section_id"],
            "is_curated": concept["is_curated"],
        })

    # --- Sections and chunks ---
    section_concepts = {}
    for section in doc["sections"]:
        upsert_vertex(client, graph, "Section", section["id"], {
            "document_id": doc_id,
            "title": section["title"],
            "level": section["level"],
            "ord": section["ord"],
            "anchor": section["anchor"],
            "parent_id": section["parent_id"],
            "line_start": section["line_start"],
            "line_end": section["line_end"],
            "word_count": sum(c["words"] for c in section["chunks"]),
            "summary": section["summary"],
            "link_targets": section["link_targets"],
            "is_current": 1,
        })
        ensure_edge(client, graph, "Document", doc_id, "HAS_SECTION", "Section", section["id"])
        sec_concepts = set()
        for chunk in section["chunks"]:
            upsert_vertex(client, graph, "Chunk", chunk["id"], {
                "document_id": doc_id,
                "section_id": section["id"],
                "ord": chunk["ord"],
                "kind": chunk["kind"],
                "language": chunk["language"],
                "text": chunk["text"],
                "line_start": chunk["line_start"],
                "line_end": chunk["line_end"],
                "words": chunk["words"],
                "is_current": 1,
            })
            ensure_edge(client, graph, "Section", section["id"], "HAS_CHUNK", "Chunk", chunk["id"])
            concept_ids = find_concepts_in_text(chunk["text"], concepts)
            for cid in concept_ids:
                ensure_edge(client, graph, "Chunk", chunk["id"], "MENTIONS", "Concept", cid)
                sec_concepts.add(cid)
        section_concepts[section["id"]] = sec_concepts

    # --- Facts ---
    for fact in facts:
        upsert_vertex(client, graph, "Fact", fact["id"], {
            "document_id": doc_id,
            "section_id": fact["section_id"],
            "chunk_id": fact["chunk_id"],
            "statement": fact["statement"],
            "kind": fact["kind"],
            "severity": fact["severity"],
            "line_start": fact["line_start"],
            "line_end": fact["line_end"],
            "is_current": 1,
        })
        ensure_edge(client, graph, "Section", fact["section_id"], "HAS_FACT", "Fact", fact["id"])
        for cid in find_concepts_in_text(fact["statement"], concepts):
            ensure_edge(client, graph, "Fact", fact["id"], "ABOUT", "Concept", cid)

    # Section -> Concept aggregate edges.
    for section in doc["sections"]:
        for cid in section_concepts[section["id"]]:
            if cid in concepts:
                ensure_edge(client, graph, "Section", section["id"], "MENTIONS", "Concept", cid)

    # --- Services ---
    health_results = []
    for service in SERVICES:
        if probe_services:
            up, latency_ms = probe_service(service, rest_client_for_probe)
        else:
            up, latency_ms = -1, 0.0
        upsert_vertex(client, graph, "Service", service["id"], {
            "name": service["name"],
            "protocol": service["protocol"],
            "host": service["host"],
            "port": service["port"],
            "role": service["role"],
            "container": "graphfin-dev",
            "url": service["url"],
            "last_up": up,
            "last_latency_ms": latency_ms,
        })
        if probe_services:
            append_series(client, graph, "Service", service["id"], "health", ts_us,
                          {"up": up, "latency_ms": latency_ms})
        health_results.append({"id": service["id"], "name": service["name"],
                                "port": service["port"], "up": up,
                                "latency_ms": latency_ms})
        pattern = SERVICE_PATTERNS[service["id"]]
        for chunk in doc["chunks"]:
            if re.search(pattern, chunk["text"], re.IGNORECASE):
                ensure_edge(client, graph, "Chunk", chunk["id"], "DESCRIBES",
                             "Service", service["id"])
        for section in doc["sections"]:
            joined = "\n".join(" " + c["text"] for c in section["chunks"])
            if re.search(pattern, joined, re.IGNORECASE):
                ensure_edge(client, graph, "Section", section["id"], "DESCRIBES",
                             "Service", service["id"])

    # --- Series observations (one point per ingest run) ---
    append_series(client, graph, "Document", doc_id, "metrics", ts_us, {
        "words": counts["words"],
        "sections": counts["sections"],
        "chunks": counts["chunks"],
        "code_blocks": counts["code_blocks"],
        "concepts": len([c for c in concepts.values() if c["mentions"] > 0]),
        "facts": len(facts),
    })
    for section in doc["sections"]:
        append_series(client, graph, "Section", section["id"], "activity", ts_us, {
            "words": sum(c["words"] for c in section["chunks"]),
            "chunks": len(section["chunks"]),
            "concepts": len(section_concepts[section["id"]]),
        })
    for concept in concepts.values():
        if concept["mentions"] == 0:
            continue
        append_series(client, graph, "Concept", concept["id"], "signals", ts_us, {
            "mentions": concept["mentions"],
            "occurrences": concept["occurrences"],
            "confidence": 1.0,
        })
    for fact in facts:
        append_series(client, graph, "Fact", fact["id"], "validity", ts_us, {
            "valid": 1,
            "confidence": 1.0,
        })

    active_concepts = [c for c in concepts.values() if c["mentions"] > 0]
    top_concepts = sorted(active_concepts,
                           key=lambda c: (-c["occurrences"], c["name"]))[:15]
    return {
        "document_id": doc_id,
        "title": doc["title"],
        "source_path": doc["path"],
        "source_commit": doc["commit"],
        "source_sha256": doc["sha256"],
        "source_bytes": doc["bytes"],
        "source_lines": doc["lines"],
        "revision_id": rev_key,
        "timestamp_us": ts_us,
        "ingested_at": datetime.datetime.utcfromtimestamp(ts_us / 1e6).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "counts": {
            "sections": counts["sections"],
            "chunks": counts["chunks"],
            "code_blocks": counts["code_blocks"],
            "concepts": len(active_concepts),
            "facts": len(facts),
            "services": len(SERVICES),
        },
        "top_concepts": [{"name": c["name"], "category": c["category"],
                           "mentions": c["mentions"], "occurrences": c["occurrences"]}
                          for c in top_concepts],
        "facts_by_kind": dict(_count_by_kind(facts)),
        "services": health_results,
    }


def _count_by_kind(facts):
    counts = {}
    for fact in facts:
        counts[fact["kind"]] = counts.get(fact["kind"], 0) + 1
    return sorted(counts.items())


def git_commit():
    try:
        return os.popen("git rev-parse HEAD 2>/dev/null").read().strip() or "unknown"
    except Exception:
        return "unknown"


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def resolve_file(path):
    """Use `path` as given when it exists, else try it under the repo root."""
    if os.path.isabs(path) or os.path.exists(path):
        return path
    candidate = os.path.join(repo_root(), path)
    return candidate if os.path.exists(candidate) else path


def display_path(path):
    real = os.path.abspath(path)
    root = os.path.abspath(repo_root())
    if real.startswith(root + os.sep):
        real = os.path.relpath(real, root)
    return real.replace(os.sep, "/")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--graph", default=DEFAULT_GRAPH)
    parser.add_argument("--file", default=DEFAULT_FILE)
    parser.add_argument("--doc-id", default="")
    parser.add_argument("--user", default=DEFAULT_USER)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument("--reset", action="store_true",
                        help="delete and recreate the graph before ingesting")
    parser.add_argument("--no-probe", action="store_true",
                        help="skip live service health probes")
    parser.add_argument("--ts", type=int, default=0,
                        help="observation timestamp in epoch microseconds (default: now)")
    parser.add_argument("--out", default="",
                        help="write the JSON ingestion report to this path")
    args = parser.parse_args(argv)

    path = resolve_file(args.file)
    with open(path, "r", encoding="utf-8") as fh:
        raw_text = fh.read()
    sha256 = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    doc_path = display_path(path)
    doc_id = args.doc_id or ("doc:" + doc_path)
    ts_us = args.ts or int(time.time() * 1_000_000)

    client = RestClient(args.host, args.port, args.user, args.password)
    if args.reset:
        reset_graph(client, args.graph)
    ensure_graph(client, args.graph, DEFAULT_GRAPH_DESC)
    ensure_schema(client, args.graph)

    model = build_model(doc_path, doc_id, git_commit(), raw_text, sha256)
    report = ingest_document(client, args.graph, model, ts_us,
                              probe_services=not args.no_probe,
                              rest_client_for_probe=client)
    report["graph"] = args.graph
    report["architecture"] = os.uname().machine if hasattr(os, "uname") else "unknown"
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
