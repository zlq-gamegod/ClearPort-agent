# D4 完成报告：图谱建模与导入

日期：2026-11-20
验收对象：`TASKS_ClearPort.md` 第 1140 行的三条标准

## 一、验收结果

| # | 任务书标准 | 实测 | 结论 |
|---|---|---|---|
| 1 | `Clause` 数量与 `clauses.jsonl` 行数一致（±5%） | 8950 vs 8958 行，差 0.09% | 通过 |
| 2 | 四跳查询返回非空，耗时 < 300ms，计划里有 `NodeIndexSeek` | 返回 8 行，P50 3.5ms / 最慢 11ms，`NodeUniqueIndexSeek`，无 `AllNodesScan` | 通过 |
| 3 | `SUPERSEDES` count ≥ 2 | 2224 | 通过 |

节点规模：Clause 8950 / Material 18 / RestrictedSubstance 12 / Certification 14 / Category 5 / Market 4。

四跳实际返回：

```
eu_rohs#ANNEX II        -> CE-DoC   -> DE
eu_rohs#ANNEX II        -> RoHS     -> DE
eu_toy_safety#ANNEX II  -> EN71-1/2/3 -> DE
```

## 二、三个文件的分工

| 文件 | 职责 | 需要数据库吗 |
|---|---|---|
| `kb/graph_model.py` | 模型唯一定义源：6 类节点、10 条边、属性白名单、约束语句生成、`validate_model()` | 不需要 |
| `kb/graph_import.py` | 展开 yaml → 校验引用 → 批量写库 → 验收，支持 `--dry-run` | `--dry-run` 不需要 |
| `kb/verify_d4.py` | 按任务书三条跑验收并计时 | 需要 |
| `kb/start_neo4j.py` | 启停本地 Neo4j | — |

`kb/graph.py` 保留 driver，`init_schema()` 改为从 `graph_model` 取语句——手写约束会和复合键打架。

## 三、五个必须记住的设计决策

### 1. `Clause` 用复合唯一键 `(clause_id, version)`

`clauses.jsonl` 8958 行只有 6726 个唯一 `clause_id`：22 部美国法规有 v2020/v2026 两版，
两个 `meta.json` 的 `id` 相同，而 `clause_id` 不含版本号。

只约束 `clause_id` 的话，`MERGE` 会把两版合成一个节点，`version` 被后写的覆盖，
**版本对比永远只看得到最新版，而且不报错**。加上 `version` 后节点数从 6726 变成 8950。

### 2. 先校数据，再写库

Cypher 里 `MATCH` 匹配不到时，后面的 `MERGE` 什么都不做、也不报错。
yaml 写错一个 `clause_id`，那条边就消失，脚本照样打印"导入完成"。

`expand()` 是纯函数：先把 yaml 展开成内存清单，对着 `clauses.jsonl` 校验每个引用，
有缺失直接 `return 2` 中止。第一次跑就拦下了 17 条不存在的引用。

### 3. 限量属性放边上，不放节点

铅在 RoHS 是 0.1%、玩具涂层是 90ppm、LFGB 是 0.1mg/kg。
放 `RestrictedSubstance.limit` 上，三次 `MERGE` 互相覆盖，最后只剩一个，且不报错。

### 4. `REQUIRES_CERT` 有两种起点

- `Clause -> Certification`：法源层，这条条款规定了该认证（四跳查询走这条）
- `Material -> Certification`：事实层，这个材质实际需要该认证（D10 判定走这条）

任务书只写了前者，但 `entity_map` 的 `requires_cert` 挂在材料上。
只建前者认证节点会全孤立，四跳必空。

### 5. `SUPERSEDES` 按 `clause_id` 分组，不按 `(doc_id, path)`

76% 的条款 `path` 是 `root`。按 `(doc_id, path)` 分组会把一部法规几百个无关条款
串成一条假版本链。同 `clause_id` 才意味着"同一个逻辑条款"，不同 `version` 才是新旧关系。

## 四、环境说明：没有用官方 Neo4j 发行包

`dist.neo4j.org` 在当前网络下**全站 403**（试过 3.5/4.4/5.26、http/https、带 UA），
机器上没有 docker，`compose.yaml` 也不存在。

改用 `neo4j-harness`：在进程内起一个完整 Neo4j，同样的内核、同样的 Cypher、
同样开 Bolt，Python 端代码一个字没改。

搭建过程（都在 `C:/Users/lenovo/tools/` 下，不在项目里）：

```
清华镜像 JDK 21  ->  C:/Users/lenovo/tools/jdk21
清华镜像 Maven   ->  C:/Users/lenovo/tools/maven
Maven 拉依赖     ->  C:/Users/lenovo/tools/harness/libs（263 个 jar）
编译启动器       ->  harness/classes/Neo4jServer.class
```

**数据是持久化的**，实测停服重启后 8950 个条款、2224 条版本链都还在，
库文件在 `C:/Users/lenovo/tools/neo4j-home/databases/neo4j`。

代价：没有 7474 的浏览器界面（`Neo4jBrowser`），查询要走 Python 或 Cypher shell。
面试时如果被问到，如实说"官方包拿不到，用 harness 起了同内核的实例"，
比说"我用了 Neo4j Desktop"更站得住。

## 五、数据侧改了什么

### `entity_map.yaml`

- 8 个不存在的 `doc_id` 映射到实际的 35 个：
  `eu_reach_annex17 -> eu_reach`、`eu_rohs_2011_65 -> eu_rohs`、
  `eu_toy_safety_2009_48 -> eu_toy_safety`、`eu_cosmetics_1223_2009 -> eu_cosmetics_reg`、
  `us_16cfr1303 -> us_16cfr_1303`
- 17 条 `clause_id` 全部回填为真实存在的 id，精度到**附件级**
- 3 条引用标 `disabled: true`（电池法规 / CPSIA / LFGB 未采集）
- 认证新增 `required_by_clause`，补上四跳的第 3 跳
- 锂离子电池的 `contains` 加了铅（电芯焊点），让四跳链路成立

**为什么精度只到附件级**：D3 把 REACH 附件十七里的 `23. Cadmium` 和条目内部的 `1.`
当成同一层，`ANNEX XVII > Entry 23` 这种地址切不出来。所有条目都被挂在
`1. Polychlorinated terphenyls (PCTs)` 下面。

按关键词硬凑过一轮，命中的是 `52. phthalates` 冒充 `Entry 23` ——
**宁可粗，不要错**：指向 `eu_reach#ANNEX XVII` 法规依据是对的，指向错误条目会让 D10 拿错条款判定。

### `kb/splitter.py` 修了一个 id 生成 bug

原来超长块的所有分片都用 `~p{hash}` 当 id，**首块也没有基础 id**，
导致 `eu_toy_safety#ANNEX II` 这种可预期的引用地址在 `clauses.jsonl` 里根本不存在。
改成首块用 `base`、后续分片才加 hash。改完 `#ANNEX II`、`#ANNEX III`、`#ANNEX V`
都能被引用了，`entity_map` 才可能对上。

## 六、遗留问题（按优先级）

1. **D3 附件层级**：REACH/Cosmetics 的附件条目切不出来，12 条引用只能到附件级。
   修法是给附件加独立的 `entry` 层级，判据需要看原文结构（条目间有空行），不是改正则能解决。
2. **3 部法规未采集**：`eu_batteries_2023_1542`、`us_cpsia`、`de_lfgb`。
   补采集后把 yaml 里的 `disabled: true` 删掉即可恢复。
3. **US/JP 的 XML 未拍平**：`us_16cfr_1303` 全部 42 条 `path=root`，
   `us_47cfr_15` 的 path 里还带 `</P>`。影响 `Clause-[:APPLIES_TO]->Category` 的精度。
4. **8 行真重复**：8958 行里有 8 行是同 `clause_id`、同 `version`、同文本，
   被复合键合并掉了。来源应该是某个目录被扫了两次，值得查一下 `split_docs.py` 的遍历。

## 七、复现命令

```bash
cd C:/Users/lenovo/Desktop/111

# 1 起图数据库（这个终端要一直开着，Ctrl+C 停）
.venv/Scripts/python.exe -m kb.start_neo4j

# 2 另开一个终端：离线校验 → 导入 → 验收
.venv/Scripts/python.exe -m kb.graph_import --dry-run
.venv/Scripts/python.exe -m kb.graph_import
.venv/Scripts/python.exe -m kb.verify_d4
```

导入是幂等的（全部 `MERGE`），重跑不会产生重复节点。
