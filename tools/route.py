# pyright: reportAny=false
from dataclasses import dataclass
from typing import cast

import numpy as np
from langchain_core.tools import BaseTool
from langchain_openai import OpenAIEmbeddings
from numpy.typing import NDArray


@dataclass
class ToolDoc:
    name: str
    text: str


class ToolRouter:
    _embedder: OpenAIEmbeddings
    _docs: list[ToolDoc]
    _vecs: NDArray[np.float32]

    def __init__(self, tools: list[BaseTool], embedder: OpenAIEmbeddings) -> None:
        self._embedder = embedder
        self._docs = [
            ToolDoc(t.name, f"{t.name}\n{t.description or ''}\n参数: {t.args}")
            for t in tools
        ]
        self._vecs = np.array(
            embedder.embed_documents([d.text for d in self._docs]), dtype=np.float32
        )
        self._vecs /= np.linalg.norm(self._vecs, axis=1, keepdims=True) + 1e-9

    def route(self, intent: str, k: int = 8) -> list[str]:
        q = np.array(self._embedder.embed_query(intent), dtype=np.float32)
        q /= np.linalg.norm(q) + 1e-9
        sims = cast(NDArray[np.float32], self._vecs @ q)
        order = cast(NDArray[np.int64], np.argsort(-sims)[:k])
        return [self._docs[int(i)].name for i in order]

    def scores(self, intent: str) -> dict[str, float]:
        q = np.array(self._embedder.embed_query(intent), dtype=np.float32)
        q /= np.linalg.norm(q) + 1e-9
        sims = cast(NDArray[np.float32], self._vecs @ q)
        return {d.name: float(s) for d, s in zip(self._docs, sims)}