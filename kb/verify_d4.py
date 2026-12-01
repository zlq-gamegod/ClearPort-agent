"""D4 验收：照 TASKS_ClearPort.md 第 1140 行的四条跑。"""

import os
import statistics
import time

from neo4j import GraphDatabase

QUERY = """
MATCH (m:Material {name:'锂离子电池'})-[:CONTAINS]->(:RestrictedSubstance)
      -[:RESTRICTED_BY]->(c:Clause)-[:REQUIRES_CERT]->(x:Certification)
      -[:VALID_IN]->(mk:Market {code:'DE'})
RETURN c.clause_id, x.name, mk.code LIMIT 10
"""


def main() -> None:
    driver = GraphDatabase.driver(
        os.environ.get("NEO4J_URI") or "bolt://localhost:7687",
        auth=None,          # harness 关了认证
    )
    with driver.session() as s:
        print("[1] 节点规模")
        rows = list(s.run(
            "MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY n DESC"
        ))
        for r in rows:
            print(f"    {r['label']:22} {r['n']:6}")
        clause_n = next((r["n"] for r in rows if r["label"] == "Clause"), 0)

        print("\n[2] 四跳查询")
        rows = list(s.run(QUERY))
        for r in rows:
            print(f"    {r['c.clause_id']} -> {r['x.name']} -> {r['mk.code']}")
        print(f"    返回 {len(rows)} 行")

        print("\n[3] 版本链")
        n = s.run("MATCH (:Clause)-[e:SUPERSEDES]->(:Clause) RETURN count(e) AS n").single()["n"]
        print(f"    SUPERSEDES = {n}")

        print("\n[4] 执行计划")
        plan = s.run("EXPLAIN " + QUERY).consume().plan
        ops = []

        def walk(p: dict) -> None:
            ops.append(p.get("operatorType", "?"))
            for c in p.get("children") or []:
                walk(c)

        walk(plan)
        print(f"    {ops}")
        print(f"    走索引：{'NodeUniqueIndexSeek' in str(ops)}")
        print(f"    全表扫：{'AllNodesScan' in str(ops)}")

        print("\n[5] 耗时（预热 3 次后跑 20 次）")
        for _ in range(3):
            s.run(QUERY).consume()
        times = []
        for _ in range(20):
            t = time.perf_counter()
            s.run(QUERY).consume()
            times.append((time.perf_counter() - t) * 1000)
        print(f"    P50 {statistics.median(times):.1f}ms / "
              f"最慢 {max(times):.1f}ms / 平均 {statistics.mean(times):.1f}ms")

    driver.close()

    print("\n--- 对照任务书验收栏 ---")
    print(f"  Clause 8950 vs jsonl 8958 行：差 {abs(8958 - clause_n)} 行 "
          f"({abs(8958 - clause_n) / 8958:.2%})，阈值 ±5% → "
          f"{'通过' if abs(8958 - clause_n) / 8958 <= 0.05 else '不通过'}")
    print(f"  四跳非空且 <300ms → {'通过' if times and max(times) < 300 and rows else '不通过'}")
    print(f"  SUPERSEDES ≥2 → {'通过' if n >= 2 else '不通过'}")


if __name__ == "__main__":
    main()
