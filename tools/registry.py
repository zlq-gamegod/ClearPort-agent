"""所有工具调用的唯一门面：权限判定 + 审批核验 + 审计。

三条不变量，缺一条这个门面就是装饰品：

1. **存在性先于权限**。不存在的工具必须抛 UnknownTool，不能因为"权限不够"
   而显得被正确拦截——否则一个从没实现的工具也能让权限测试 PASS。
2. **审批不是布尔开关**。必须持有审批台签发的 approval_id，且绑定
   (工具名, 参数哈希)。换工具、换参数、重放一次，全部失效。
3. **被拦下的调用也落审计**。只记成功的审计等于没有审计。
"""
import hashlib
import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import cast

from langchain_core.tools import BaseTool

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "logs" / "audit.jsonl"


class Perm(str, Enum):
    READ = "read"
    WRITE = "write"
    PRIV = "privileged"


class UnknownTool(Exception):
    """工具没注册进网关。与"没权限"必须是两种错误。"""


class NeedsApproval(Exception):
    """写工具缺审批。LangGraph 侧捕获后走 interrupt。"""

    tool: str
    tool_args: Mapping[str, object]
    need: int
    got: int

    def __init__(self, tool: str, args: Mapping[str, object], need: int, got: int) -> None:
        self.tool = tool
        self.tool_args = args
        self.need = need
        self.got = got
        super().__init__(f"工具 {tool} 需要 {need} 个有效审批，收到 {got} 个")


class NeedsDualApproval(NeedsApproval):
    """特权工具需要两个**不同审批人**。同一个人批两次不算。"""


class InvalidApproval(Exception):
    """审批 id 不存在 / 已用过 / 与工具或参数不匹配。"""


def args_hash(args: Mapping[str, object]) -> str:
    """参数指纹。审批绑在这个值上，而不是绑在"这次调用"上。"""
    raw = json.dumps(dict(args), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# 显式登记，不靠工具名猜
PERMS: dict[str, Perm] = {
    "search_regulation": Perm.READ,
    "get_clause": Perm.READ,
    "diff_versions": Perm.READ,
    "parse_pdf": Perm.READ,
    "extract_table": Perm.READ,
    "ocr_image": Perm.READ,
    "query_applicable_clauses": Perm.READ,
    "impact_of_material": Perm.READ,
    "cert_path": Perm.READ,
    "get_product": Perm.READ,
    "list_products": Perm.READ,
    "list_bom": Perm.READ,
    "generate_filing_form": Perm.WRITE,
    "export_pdf": Perm.WRITE,
    "delete_case_record": Perm.PRIV,       # 预留
    "override_verdict": Perm.PRIV,         # 预留
}


def _audit(tenant: str, tool: str, args: Mapping[str, object], decision: str,
           cost_ms: float, approvers: list[str] | None = None) -> None:
    AUDIT.parent.mkdir(parents=True, exist_ok=True)
    rec: dict[str, object] = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tenant": tenant, "tool": tool,
        # 只记指纹不记原文：审计要能追责，不该顺手把申报材料写进日志
        "args_hash": args_hash(args),
        "decision": decision, "latency_ms": round(cost_ms, 1),
    }
    if approvers:
        rec["approvers"] = approvers
    with AUDIT.open("a", encoding="utf-8") as f:
        _ = f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _as_text(value: object) -> str:
    """MCP 适配后的 tool 返回内容块列表，统一拼成文本。"""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        chunks: list[str] = []
        for item in cast(list[object], value):
            if isinstance(item, dict):
                raw = cast(dict[str, object], item).get("text")
            else:
                raw = cast(object, getattr(item, "text", None))
            if isinstance(raw, str):
                chunks.append(raw)
        return "".join(chunks)
    return json.dumps(value, ensure_ascii=False)


@dataclass
class Grant:
    approval_id: str
    tool: str
    args_hash: str
    approver: str
    granted_at: str
    consumed: bool = False


class ApprovalStore:
    """审批凭据的唯一签发处。

    `grant()` 只该由审批界面调用（D21 的 `/case/{id}/pending` 那个网页），
    agent 侧拿不到它——网关对外只暴露 `call(..., approval_ids=[...])`。

    当前是进程内存储，够 D7 用。D21 换 Redis 时只要实现
    `grant` / `redeem` 两个方法，上层不用动。
    """

    def __init__(self) -> None:
        self._grants: dict[str, Grant] = {}

    def grant(self, tool: str, args: Mapping[str, object], approver: str) -> str:
        if not approver.strip():
            # 没有审批人的审批不算审批，否则又退化成布尔开关
            raise ValueError("审批人不能为空")
        g = Grant(
            approval_id=uuid.uuid4().hex[:12],
            tool=tool,
            args_hash=args_hash(args),
            approver=approver.strip(),
            granted_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self._grants[g.approval_id] = g
        return g.approval_id

    def redeem(self, ids: list[str], tool: str, args: Mapping[str, object],
               need: int) -> list[Grant]:
        """校验并一次性消费。任一条件不满足，整批都不消费。"""
        grants: list[Grant] = []
        seen: set[str] = set()
        want = args_hash(args)
        for aid in ids:
            g = self._grants.get(aid)
            if g is None:
                raise InvalidApproval(f"审批 {aid} 不存在")
            if aid in seen:
                raise InvalidApproval(f"审批 {aid} 被重复提交")
            seen.add(aid)
            if g.consumed:
                raise InvalidApproval(f"审批 {aid} 已被使用（一次性凭据）")
            if g.tool != tool:
                raise InvalidApproval(f"审批 {aid} 是给 {g.tool} 的，不能用于 {tool}")
            if g.args_hash != want:
                raise InvalidApproval(f"审批 {aid} 绑定的参数与本次调用不一致")
            grants.append(g)

        if len(grants) < need:
            raise NeedsApproval(tool, args, need, len(grants))
        if len({g.approver for g in grants}) < need:
            raise NeedsDualApproval(tool, args, need, len({g.approver for g in grants}))

        for g in grants:
            g.consumed = True
        return grants


# 模块级单例：签发它的地方和核验它的地方必须是同一份
STORE = ApprovalStore()


class ToolGateway:
    """把 langchain tools 包一层，所有调用必须经过 call()。"""

    _tools: dict[str, BaseTool]
    tenant: str
    store: ApprovalStore

    def __init__(self, tools: list[BaseTool], tenant: str = "default",
                 store: ApprovalStore | None = None) -> None:
        self._tools = {t.name: t for t in tools}
        self.tenant = tenant
        self.store = store if store is not None else STORE

    def names(self) -> list[str]:
        return sorted(self._tools)

    def schema(self, name: str) -> dict[str, object]:
        t = self._tools[name]
        return {
            "name": name,
            "description": t.description,
            "args": cast(dict[str, object], t.args),
        }

    async def call(self, name: str, args: Mapping[str, object], *,
                   approval_ids: list[str] | None = None) -> str:
        """唯一的执行入口。

        approval_ids 是审批台签发的凭据，不是"我批了"这个声明。
        """
        ids = list(approval_ids or [])

        # ① 存在性：必须在权限之前。否则漏实现的工具也会"被正确拦截"
        if name not in self._tools:
            _audit(self.tenant, name, args, "blocked:unknown_tool", 0)
            raise UnknownTool(f"未知工具: {name}；已注册: {', '.join(self.names())}")

        perm = PERMS.get(name, Perm.PRIV)          # 未登记默认最严
        need = {Perm.WRITE: 1, Perm.PRIV: 2}.get(perm, 0)

        grants: list[Grant] = []
        if need:
            if len(ids) < need:
                tag = "needs_approval" if need == 1 else "needs_dual"
                _audit(self.tenant, name, args, f"blocked:{tag}", 0)
                exc = NeedsApproval if need == 1 else NeedsDualApproval
                raise exc(name, args, need, len(ids))
            try:
                grants = self.store.redeem(ids, name, args, need)
            except NeedsDualApproval:
                _audit(self.tenant, name, args, "blocked:needs_dual", 0)
                raise
            except NeedsApproval:
                _audit(self.tenant, name, args, "blocked:needs_approval", 0)
                raise
            except InvalidApproval:
                _audit(self.tenant, name, args, "blocked:invalid_approval", 0)
                raise

        decision = f"allow:{perm.value}" + (":approved" if grants else "")
        t0 = time.perf_counter()
        try:
            out = _as_text(cast(object, await self._tools[name].ainvoke(dict(args))))
        except Exception as e:
            decision = f"error:{type(e).__name__}"
            out = json.dumps({"ok": False, "error": str(e), "hint": "工具执行异常"},
                             ensure_ascii=False)
        _audit(self.tenant, name, args, decision, (time.perf_counter() - t0) * 1000,
               [g.approver for g in grants])
        return out
