"""多路召回 + RRF 融合。

向量库用 Chroma 本地持久化模式（data/chroma/）：
  - 不需要起服务、不需要 docker，进程退出后数据还在；
  - embedding 全部由我们自己算（DashScope），所以调用时一律显式传 embeddings，
    不走 Chroma 自带的 onnx 模型（那会额外下载一个 80MB 的 MiniLM）。
"""
import json
import os
import pickle
import re
import sys
import time
from pathlib import Path
from typing import Final, cast, final

import chromadb
import jieba  # pyright: ignore[reportMissingTypeStubs]
from chromadb.api import ClientAPI
from chromadb.api.types import Embeddings
from chromadb.config import Settings
from dotenv import load_dotenv
from langchain_openai import OpenAIEmbeddings
from pydantic import SecretStr
from rank_bm25 import BM25Okapi  # pyright: ignore[reportMissingTypeStubs]

_ = load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
COLL = "reg_clauses"
DIM = int(os.getenv("EMBED_DIM") or "1024")
CHROMA_DIR = ROOT / "data" / "chroma"

embedding = OpenAIEmbeddings(
    model=os.getenv("EMBED_MODEL") or "text-embedding-v3",
    dimensions=DIM,
    # os.getenv 返回 str | None：先 or "" 保证为 str，再用 SecretStr 包装（安全且满足类型签名）。
    api_key=SecretStr(os.getenv("DASHSCOPE_API_KEY") or ""),
    base_url=os.getenv("DASHSCOPE_API_BASE_URL") or "",
    check_embedding_ctx_length=False,
)


def _make_client() -> ClientAPI:
    """本地持久化客户端：数据落在 data/chroma/，重启后还在。

    Chroma 的 PersistentClient 就是一个进程内的 sqlite + hnsw，
    单机单进程场景够用；多进程同时写同一目录会锁库。
    """
    return chromadb.PersistentClient(
        path=str(CHROMA_DIR),
        settings=Settings(anonymized_telemetry=False),
    )


client = _make_client()


def get_collection() -> chromadb.Collection:
    """取集合；不存在就建。

    embedding_function=None 是刻意的——我们每处调用都自带向量，
    让 Chroma 别再加载它自己的 onnx 编码器。
    """
    return client.get_or_create_collection(
        name=COLL,
        embedding_function=None,
        metadata={"hnsw:space": "cosine"},
    )


def load_clauses() -> list[dict[str, object]]:
    with (ROOT / "data/split/clauses.jsonl").open(encoding="utf-8") as f:
        return [cast(dict[str, object], json.loads(line)) for line in f]


def as_str(value: object) -> str:
    """将字段安全转换为字符串：仅接受 str，其余视为空串。"""
    return value if isinstance(value, str) else ""


def dedupe(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """按 (clause_id, version) 去重。

    clauses.jsonl 里有 8 行真重复（同 id、同版本、同文本，来源应该某个目录被扫了两次）。
    图侧 D4 用复合键已经把它们合成一个 Clause 节点，向量侧不去重的话，
    同一条款能同时占据 top-k 的两个位置，白占召回位。
    去重后条数应与图里的 Clause 节点数一致（8950）。
    """
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, object]] = []
    for r in rows:
        key = (as_str(r.get("clause_id")), as_str(r.get("version")))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def _point_id(row: dict[str, object]) -> str:
    """Chroma 的 id 必须是 str，且同一集合内唯一。

    clause_id 不含版本号（22 部美国法规有 v2020/v2026 两版共用同一个 id），
    所以必须把 version 拼进去，否则两版会互相覆盖。
    """
    return f"{as_str(row.get('clause_id'))}||{as_str(row.get('version'))}"


def _meta(row: dict[str, object]) -> dict[str, str]:
    """metadata 只收标量，None 会让 Chroma 报错，统一转成空串。

    text 不进 metadata（Chroma 对 metadata 长度有限制），走 documents 字段。
    """
    return {
        "clause_id": as_str(row.get("clause_id")),
        "doc_id": as_str(row.get("doc_id")),
        "path": as_str(row.get("path")),
        "version": as_str(row.get("version")),
    }


def build_index(limit: int | None = None, rebuild: bool = False) -> None:
    """灌向量。默认是**幂等覆盖**，不是先删后建。

    为什么默认不删：一旦 delete_collection 成功、后面 add 因任何原因失败
    （API 配额、断网、Ctrl+C、参数报错），你会得到一个空库，而且不报错——
    count 是 0，下次查询静默返回空列表。改条款时用 upsert 覆盖即可。
    只有真的要丢弃多余旧数据（条款被删减）时才传 rebuild=True。
    """
    rows = dedupe(load_clauses())
    if limit:
        rows = rows[:limit]

    if rebuild:
        try:
            client.delete_collection(COLL)
        except Exception:
            pass  # 集合不存在，正常
    col = get_collection()

    # 通义 text-embedding-v3 单次输入上限 10 条，超过直接 400
    # （InternalError.Algo.InvalidParameter: batch size ... not larger than 10）。
    # 任务卡里写的 32/64 是 OpenAI 的口径，在 DashScope 上不成立。
    batch = int(os.getenv("EMBED_BATCH") or "10")
    for i in range(0, len(rows), batch):
        chunk = rows[i : i + batch]
        texts = [as_str(r.get("text"))[:TEXT_LIMIT] for r in chunk]
        vecs = embedding.embed_documents(texts)
        col.upsert(
            ids=[_point_id(r) for r in chunk],
            embeddings=cast(Embeddings, vecs),
            metadatas=[_meta(r) for r in chunk],
            documents=texts,
        )
        print(f"\r灌入 {min(i + batch, len(rows))}/{len(rows)}", end="")
    print()


def count() -> int:
    return get_collection().count()


def search_vector(query: str, k: int = 5) -> list[tuple[str, float]]:
    """向量单路检索，返回 [(clause_id, 相似度)]。

    Chroma 存的是距离（cosine distance = 1 - 相似度），这里转回相似度，
    方便和后面 RRF 的调试输出对照。
    """
    col = get_collection()
    qv = embedding.embed_query(query)
    res = col.query(
        query_embeddings=[qv],
        n_results=k,
        include=["metadatas", "distances"],
    )
    metas = (res.get("metadatas") or [[]])[0]
    dists = (res.get("distances") or [[]])[0]
    return [
        (as_str((m or {}).get("clause_id")), 1.0 - float(d))
        for m, d in zip(metas, dists)
    ]


RE_CODE: Final = re.compile(
    r"\b(?:UN\s?38\.3|IEC\s?\d{4,5}|EN\s?\d{3,5}|Article\s+\d+|[A-Z]{2,5}-\d{2,4})\b",
    re.I,
)
TEXT_LIMIT = 2000


def _cut(text: str) -> list[str]:
    """jieba 分词并统一为 list[str]；jieba 无存根，cast 在此集中收敛。"""
    words = cast(object, jieba.cut(text))  # pyright: ignore[reportUnknownMemberType]
    return list(cast(list[str], words))


TOKEN_CACHE = ROOT / "data" / "cache" / "tokens.pkl"


def _tokenize(rows: list[dict[str, object]]) -> list[list[str]]:
    """jieba 分词，结果按源文件指纹缓存成 pickle。

    为什么必须缓存：8950 条冷分词要 15 秒以上，而 MCP server 每次启动都要重建
    BM25。stdio 客户端的握手等不了 15 秒，表现是 `Connection closed` /
    `TimeoutError`——看着像 server 崩了，其实只是慢。缓存命中后启动降到 1 秒级。
    clauses.jsonl 一变（重切条款）指纹就变，自动重算，不会用到过期缓存。
    """
    src = ROOT / "data" / "split" / "clauses.jsonl"
    try:
        st = src.stat()
        key = f"{st.st_mtime_ns}:{st.st_size}:{len(rows)}"
    except OSError:
        key = f"0:0:{len(rows)}"

    if TOKEN_CACHE.exists():
        try:
            with TOKEN_CACHE.open("rb") as f:
                cached = cast(object, pickle.load(f))
            if isinstance(cached, dict):
                box = cast(dict[str, object], cached)
                if box.get("key") == key and isinstance(box.get("tokens"), list):
                    return cast(list[list[str]], box["tokens"])
        except Exception:
            pass  # 缓存损坏当没有，重算

    tokens = [_cut(as_str(r.get("text"))[:TEXT_LIMIT]) for r in rows]
    try:
        TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
        with TOKEN_CACHE.open("wb") as f:
            pickle.dump({"key": key, "tokens": tokens}, f)
    except OSError:
        pass  # 写不进缓存不影响功能，只是下次还慢
    return tokens


def _fold(ids: list[str]) -> list[str]:
    """同一 clause_id 只留第一次出现。

    库里同一条款的两个版本（v2020/v2026）会分别命中，文本和分数完全一样。
    不折叠的话它们在 RRF 里各加一次分，反而把"同一句话的两个版本"顶得更靠前。
    """
    seen: set[str] = set()
    out: list[str] = []
    for cid in ids:
        if cid in seen:
            continue
        seen.add(cid)
        out.append(cid)
    return out


@final
class HybridRetriever:
    """三路召回（向量 / BM25+编号 / 图扩展）+ RRF 融合。

    BM25 语料与向量库共用同一份 dedupe 后的条款，保证三路的 id 空间一致；
    否则图通道返回的 clause_id 在 BM25 的下标里找不到，融合会错位。
    """

    def __init__(self, use_graph: bool = True) -> None:
        self.rows: list[dict[str, object]] = dedupe(load_clauses())
        self.ids: list[str] = [as_str(r.get("clause_id")) for r in self.rows]
        texts = [as_str(r.get("text"))[:TEXT_LIMIT] for r in self.rows]
        # 编号精确命中要在"去掉空白+转小写"的文本上找。
        # 预计算一次（8950 条），避免每次查询都跑 8950 次正则替换。
        self.norm_texts: list[str] = [re.sub(r"\s+", "", t).lower() for t in texts]
        self.bm25: BM25Okapi = BM25Okapi(_tokenize(self.rows))
        self.use_graph: bool = use_graph
        # 图通道最近一次失败原因（None 表示正常）。
        # server 层据此判断要不要在结果里标 degraded——不能靠"结果少"来猜。
        self.last_graph_error: str | None = None
        # 熔断：图库挂了以后，每次查询都去连一遍要白等 2 秒（驱动重试）。
        # 记下恢复时间，窗口内直接跳过，等窗口过了再试一次。
        self._graph_down_until: float = 0.0

    def _vector(self, query: str, k: int) -> list[str]:
        return [cid for cid, _ in search_vector(query, k)]

    def _bm25(self, query: str, k: int) -> list[str]:
        raw = cast(
            object,
            self.bm25.get_scores(_cut(query)),  # pyright: ignore[reportUnknownMemberType]
        )
        scores = cast(list[float], raw)
        order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
        out = [self.ids[i] for i in order]
        # 编号精确命中提到最前：UN38.3 这种串在中文语料里常被 BM25 拆散。
        for code in cast(list[str], RE_CODE.findall(query)):
            norm = re.sub(r"\s+", "", code).lower()
            for i, text in enumerate(self.norm_texts):
                if norm in text and self.ids[i] not in out:
                    out.insert(0, self.ids[i])
        return _fold(out)[:k]

    def _graph(self, query: str, k: int) -> list[str]:
        if not self.use_graph:
            return []
        if time.monotonic() < self._graph_down_until:
            # 熔断窗口内直接跳过：图库没恢复时，每个查询都等 2 秒连接超时，
            # 用户体感是"检索变慢了"，而不是"图库挂了"。
            return []
        try:
            from kb.graph import driver

            with driver.session() as s:  # pyright: ignore[reportUnknownMemberType]
                res = s.run(
                    """
                    MATCH (m:Material)
                    WHERE any(a IN coalesce(m.aliases, []) + [m.name] WHERE $q CONTAINS a)
                    MATCH (m)-[:CONTAINS]->(:RestrictedSubstance)-[:RESTRICTED_BY]->(c:Clause)
                    RETURN DISTINCT c.clause_id AS cid
                    LIMIT $k
                    """,
                    q=query,
                    k=k,
                )
                out = [str(r["cid"]) for r in res]  # pyright: ignore[reportAny]
            self.last_graph_error = None
            self._graph_down_until = 0.0
            return out
        except Exception as e:
            # 图服务挂了不该让整条检索链断掉——三路里图是增强项，
            # 缺了会掉分，但不该返回 500。但**必须留下痕迹**，
            # 否则上游分不清"这条查询图上真的没有"和"图库根本没连上"。
            self.last_graph_error = f"{type(e).__name__}: {e}"
            self._graph_down_until = time.monotonic() + 30.0
            print(f"[warn] 图通道不可用，已跳过：{e}", file=sys.stderr)
            return []

    @staticmethod
    def _rrf(lists: list[list[str]], k: int = 60) -> list[str]:
        score: dict[str, float] = {}
        for lst in lists:
            for rank, cid in enumerate(_fold(lst), start=1):
                score[cid] = score.get(cid, 0.0) + 1.0 / (k + rank)
        return [cid for cid, _ in sorted(score.items(), key=lambda x: -x[1])]

    def search(self, query: str, top_k: int = 5, mode: str = "hybrid") -> list[str]:
        if mode == "vector":
            return _fold(self._vector(query, top_k))[:top_k]
        if mode == "bm25":
            return self._bm25(query, top_k)
        if mode == "graph":
            return _fold(self._graph(query, top_k))[:top_k]
        return self._rrf(
            [
                self._vector(query, top_k * 4),
                self._bm25(query, top_k * 4),
                self._graph(query, top_k * 4),
            ]
        )[:top_k]
