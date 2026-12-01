# ClearPort 跨境合规智能体

> **状态：🚧 正在开发中（WIP）**
>
> 已完成 D1–D8（环境与工具 → 数据与知识层 → 工具治理层），D9 起的 agent 编排尚未落地。接口与数据结构可能变动，暂不建议用于生产。

面向跨境商品合规审查场景的智能体：把法规检索、知识图谱查询、文档解析和多源数据查询接成一条可追溯的处理链。核心思路是**事实靠工具精确查询、规则靠检索召回、写操作必须审批**。

## 已完成模块（D1–D8）

- **D1–D3 数据层**：法规原文采集（EU / US / JP），按「章 → 条 → 款」切分，产出 8958 条 `clauses.jsonl`。
- **D4 知识图谱**：Neo4j 6 类节点 / 10 条边，导入 8950 个 Clause 节点、2224 条 `SUPERSEDES` 版本链；四跳查询 P50 3.5ms。
- **D5 混合检索**：向量（Chroma）+ BM25 + 编号精确匹配三路召回，RRF 融合，图库不可用时熔断降级。40 条评测集，R@5 = 0.950。
- **D6–D7 MCP 工具层**：法规检索、PDF / 表格解析、OCR、图谱查询、商品库、申报单等工具；统一网关做三级权限（read / write / privileged）、审批凭据校验与审计日志。
- **D8 语义路由**：embedding 工具路由，按意图选 Top-8 工具注入，token 从 1452 降到 611。30 条评测集，Top-8 完全命中 21/30。

## 技术栈

LangGraph · LangChain · MCP · Neo4j · Chroma · BM25 · text-embedding-v3 · Python

## 目录结构

```
agent/          AgentState 定义
kb/             法规切分、图谱建模导入、混合检索
mcp/ mcp_servers/  MCP 客户端与工具服务器
tools/          权限网关、审批凭据、语义路由
graph/          图编排（D9 起逐步落地）
eval/           检索与工具路由评测脚本及标注集
data/regs/      法规原文（含来源元数据）
data/split/     切分产物 clauses.jsonl
logs/audit.jsonl 调用审计日志（只记参数指纹，不记原文）
```

## 快速开始

```bash
# 1. 安装依赖
python -m venv .venv && . .venv/Scripts/activate   # Windows
pip install -r requirement.txt

# 2. 配置环境变量（参考 .env.example，API Key 不要提交）
cp .env.example .env

# 3. 重建本地索引（向量库未入库，需本地生成）
python -m kb.retriever          # 灌向量到 data/chroma/
python -m kb.graph_import       # 导入图谱（需先启动 Neo4j）

# 4. 跑评测
python -m eval.eval_retrieval
python -m eval.eval_tool_route
```

## 设计决策记录

[d4 图谱建模报告](D4_REPORT.md) 记录了几个踩过的坑：`Clause` 用 `(clause_id, version)` 复合唯一键避免双版本被静默合并、限量属性放边上不放节点、导入前离线校验引用。这些细节决定了版本对比和四跳查询是否正确。

详细任务拆解见 [TASKS_ClearPort.md](TASKS_ClearPort.md)。
