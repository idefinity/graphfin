#!/usr/bin/env python3
"""Run the documented AI-agent queries against the GraphFin knowledge graph.

Examples:
  python3 tools/knowledge_graph/agent_queries.py --query overview
  python3 tools/knowledge_graph/agent_queries.py --query outline
  python3 tools/knowledge_graph/agent_queries.py --query section \
      --section sec:docs-getting-started-md:03
  python3 tools/knowledge_graph/agent_queries.py --query concept \
      --concept series.as_of
  python3 tools/knowledge_graph/agent_queries.py --query evidence \
      --concept series.as_of
  python3 tools/knowledge_graph/agent_queries.py --query facts
  python3 tools/knowledge_graph/agent_queries.py --query services
  python3 tools/knowledge_graph/agent_queries.py --query top-concepts
  python3 tools/knowledge_graph/agent_queries.py --script "MATCH (n) RETURN count(n) AS c"

The output is JSON: {"query": ..., "cypher": ..., "columns": [...], "rows": [{...}]}.
Collection cells returned by REST stay JSON text, exactly as the server sends them.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ingest import DEFAULT_GRAPH, DEFAULT_HOST, DEFAULT_PASSWORD, DEFAULT_PORT, DEFAULT_USER, \
    RestClient, cypher_literal  # noqa: E402


QUERIES = {
    "overview": (
        "Document identity, freshness and latest metrics",
        "MATCH (d:Document) "
        "RETURN d.id AS document, d.title AS title, d.path AS path, d.commit AS commit, "
        "d.sha256 AS sha256, series.count(d, 'metrics') AS snapshots, "
        "series.latest(d, 'metrics') AS metrics",
    ),
    "outline": (
        "Ordered section outline",
        "MATCH (d:Document)-[:HAS_SECTION]->(s:Section) "
        "RETURN s.id AS id, s.ord AS ord, s.title AS title, s.level AS level, "
        "s.parent_id AS parent_id, s.line_start AS line_start, s.line_end AS line_end "
        "ORDER BY s.ord",
    ),
    "section": (
        "Verbatim chunks of one section in reading order",
        "MATCH (s:Section {id: $section})-[:HAS_CHUNK]->(c:Chunk) WHERE c.is_current = 1 "
        "RETURN c.id AS id, c.ord AS ord, c.kind AS kind, c.language AS language, "
        "c.line_start AS line_start, c.line_end AS line_end, c.text AS text "
        "ORDER BY c.ord",
    ),
    "concept": (
        "Concept record and latest signal series point",
        "MATCH (k:Concept {name: $concept}) "
        "RETURN k.name AS name, k.category AS category, k.description AS description, "
        "k.mentions AS mentions, k.occurrences AS occurrences, "
        "k.first_section_id AS first_section_id, series.latest(k, 'signals') AS signals",
    ),
    "evidence": (
        "Chunks that mention a concept, with provenance",
        "MATCH (c:Chunk)-[:MENTIONS]->(k:Concept {name: $concept}) WHERE c.is_current = 1 "
        "RETURN c.id AS id, c.section_id AS section_id, c.ord AS ord, c.kind AS kind, "
        "c.language AS language, c.line_start AS line_start, c.text AS text "
        "ORDER BY c.section_id, c.ord",
    ),
    "code": (
        "Code blocks that mention a concept",
        "MATCH (c:Chunk {kind: 'code'})-[:MENTIONS]->(k:Concept {name: $concept}) "
        "WHERE c.is_current = 1 "
        "RETURN c.section_id AS section_id, c.language AS language, "
        "c.line_start AS line_start, c.text AS code ORDER BY c.line_start",
    ),
    "facts": (
        "Current normative/operational facts",
        "MATCH (f:Fact) WHERE f.is_current = 1 "
        "RETURN f.id AS id, f.kind AS kind, f.severity AS severity, "
        "f.statement AS statement, f.section_id AS section_id, f.line_start AS line_start "
        "ORDER BY f.id",
    ),
    "services": (
        "Live services with probe count and latest health observation",
        "MATCH (s:Service) "
        "RETURN s.name AS name, s.protocol AS protocol, s.host AS host, s.port AS port, "
        "s.url AS url, s.role AS role, series.count(s, 'health') AS probes, "
        "series.latest(s, 'health') AS health ORDER BY s.port",
    ),
    "top-concepts": (
        "Most frequent concepts",
        "MATCH (c:Concept) "
        "RETURN c.name AS name, c.category AS category, c.mentions AS mentions, "
        "c.occurrences AS occurrences ORDER BY c.occurrences DESC, c.name LIMIT 10",
    ),
}

PLACEHOLDERS = {
    "section": ("--section", "section"),
    "concept": ("--concept", "concept"),
    "evidence": ("--concept", "concept"),
    "code": ("--concept", "concept"),
}


def rows_as_dicts(response):
    columns = [col["name"] for col in response.get("header", [])]
    rows = []
    for row in response.get("result", []):
        item = {}
        for index, name in enumerate(columns):
            item[name] = row[index] if index < len(row) else None
        rows.append(item)
    return columns, rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--graph", default=DEFAULT_GRAPH)
    parser.add_argument("--user", default=DEFAULT_USER)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument("--query", choices=sorted(QUERIES.keys()), default="overview")
    parser.add_argument("--section", default="")
    parser.add_argument("--concept", default="")
    parser.add_argument("--script", default="", help="ad-hoc Cypher instead of --query")
    args = parser.parse_args(argv)

    client = RestClient(args.host, args.port, args.user, args.password)
    if args.script:
        script = args.script
        name = "script"
    else:
        name, script = QUERIES[args.query]
        if args.query in PLACEHOLDERS:
            option, kind = PLACEHOLDERS[args.query]
            value = getattr(args, kind)
            if not value:
                parser.error("%s requires %s" % (args.query, option))
            script = script.replace("$" + kind, cypher_literal(value))
    response = client.query(args.graph, script)
    columns, rows = rows_as_dicts(response)
    print(json.dumps({"query": name, "cypher": script, "columns": columns, "rows": rows},
                     indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
