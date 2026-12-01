
import os

from neo4j import GraphDatabase

from kb.graph_model import (
    constraint_statements,
    drop_legacy_statements,
    index_statements,
)

driver = GraphDatabase.driver(  # pyright: ignore[reportUnknownMemberType]
    os.environ.get("NEO4J_URI") or "bolt://localhost:7687",
    auth=(
        os.environ.get("NEO4J_USER") or "neo4j",
        os.environ.get("NEO4J_PASSWORD") or "clearport123",
    ),
)


def init_schema() -> None:
    with driver.session() as s:  # pyright: ignore[reportUnknownMemberType]
        # 先删早期单键约束，再建复合约束
        for stmt in drop_legacy_statements():
            _ = s.run(stmt)
        for stmt in constraint_statements() + index_statements():
            _ = s.run(stmt)
