"""D7 门面验收：权限 + 审批 + 审计。

和旧版的区别：旧版每条 PASS 只说明"权限表里写了这个值"。
这版每条都要能被"改坏"——去掉任何一行判断，对应的 PASS 就会变 FAIL。

    python scripts/test_permission.py
"""
import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path
from typing import cast

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.sessions import Connection
from langchain_mcp_adapters.tools import load_mcp_tools

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.registry import (AUDIT, InvalidApproval, NeedsApproval,  # noqa: E402
                            NeedsDualApproval, ToolGateway, UnknownTool)

FORM: dict[str, object] = {"case_id": "t1", "market": "DE", "findings": []}
DEL: dict[str, object] = {"case_id": "t1"}
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + (f"   {detail}" if detail else ""))
    if not ok:
        FAILED.append(label)


class _Stub:
    """delete_case_record 还没实现（D20 才有），但"双人审批"的规则现在就得能验。

    用一个替身进网关，测的是门面逻辑，不碰任何真实文件。
    """

    name: str
    description: str
    args: dict[str, object]

    def __init__(self, name: str) -> None:
        self.name = name
        self.description = "stub tool for gateway test"
        self.args = {}

    async def ainvoke(self, _args: dict[str, object]) -> str:
        return json.dumps({"ok": True, "deleted": "stub"}, ensure_ascii=False)


def conn(script: str) -> dict[str, object]:
    return {
        "command": sys.executable,
        "transport": "stdio",
        "args": [str(ROOT / "mcp_servers" / script)],
        "cwd": str(ROOT),
        "env": dict(os.environ),
        # 首次握手要加载 BM25 / 表格模型，5 秒默认超时不够
        "session_kwargs": {"read_timeout_seconds": timedelta(seconds=120)},
    }


async def main() -> None:
    connections = cast(dict[str, Connection], cast(object, {
        "catalog": conn("catalog_server.py"),
        "filing": conn("filing_server.py"),
    }))
    client = MultiServerMCPClient(connections)

    # 常驻会话：get_tools() 每次 invoke 都会重开子进程，测出来的几百毫秒是进程启动
    async with AsyncExitStack() as stack:
        tools: list[BaseTool] = []
        for name in ("catalog", "filing"):
            s = await stack.enter_async_context(client.session(name))
            tools += await load_mcp_tools(s, server_name=name)

        stub = cast(BaseTool, cast(object, _Stub("delete_case_record")))
        gw = ToolGateway([*tools, stub], tenant="test")

        print("\n--- 1. 存在性先于权限 ---")
        try:
            _ = await gw.call("delete_case_record_but_typo", DEL)
            check("不存在的工具抛 UnknownTool", False, "竟然执行了")
        except Exception as e:
            # 不用 except UnknownTool 精确捕获：如果实现退化成"先判权限"，
            # 这里会拿到 NeedsDualApproval，应该报 FAIL 而不是让脚本崩掉
            check("不存在的工具抛 UnknownTool", isinstance(e, UnknownTool), type(e).__name__)

        print("\n--- 2. read 直通 ---")
        out = await gw.call("list_products", {})
        check("read 允许", '"ok": true' in out)

        print("\n--- 3. write 无审批被拦 ---")
        try:
            _ = await gw.call("generate_filing_form", FORM)
            check("write 未审批被拦", False)
        except NeedsApproval as e:
            check("write 未审批被拦", e.need == 1 and e.got == 0)

        print("\n--- 4. 审批不能自报 ---")
        try:
            _ = await gw.call("generate_filing_form", FORM, approval_ids=["deadbeef0000"])
            check("伪造 approval_id 被拒", False)
        except InvalidApproval as e:
            check("伪造 approval_id 被拒", "不存在" in str(e))

        print("\n--- 5. 审批绑定参数 ---")
        aid = gw.store.grant("generate_filing_form", FORM, "alice")
        try:
            _ = await gw.call("generate_filing_form", {**FORM, "case_id": "t2"},
                          approval_ids=[aid])
            check("审批不能挪用到别的参数", False)
        except InvalidApproval as e:
            check("审批不能挪用到别的参数", "参数" in str(e))

        print("\n--- 6. 审批后放行 ---")
        out = await gw.call("generate_filing_form", FORM, approval_ids=[aid])
        check("审批后放行", '"ok": true' in out, out[:60])
        payload = cast(dict[str, object], json.loads(out))
        filing = cast(str, payload.get("path"))

        print("\n--- 7. 一次性 ---")
        try:
            _ = await gw.call("generate_filing_form", FORM, approval_ids=[aid])
            check("approval 不可重放", False)
        except InvalidApproval as e:
            check("approval 不可重放", "已被使用" in str(e))

        print("\n--- 8. 双人审批 = 两个不同的人 ---")
        a1 = gw.store.grant("delete_case_record", DEL, "alice")
        a2 = gw.store.grant("delete_case_record", DEL, "alice")
        try:
            _ = await gw.call("delete_case_record", DEL, approval_ids=[a1, a2])
            check("同一人批两次不算双人", False)
        except NeedsDualApproval:
            check("同一人批两次不算双人", True)

        a3 = gw.store.grant("delete_case_record", DEL, "bob")
        out = await gw.call("delete_case_record", DEL, approval_ids=[a1, a3])
        check("两个不同审批人放行", '"ok": true' in out)

        print("\n--- 9. 路径越界 ---")
        # 关键：传一个**真实存在**但不在 data/filings 下的文件。
        # 传 ../../etc/passwd 的话，"文件不存在"也能让断言通过，测不出守卫。
        target = "data/products.json"
        p1 = gw.store.grant("export_pdf", {"filing_path": target}, "alice")
        out = await gw.call("export_pdf", {"filing_path": target}, approval_ids=[p1])
        d = cast(dict[str, object], json.loads(out))
        check("真实存在的越界文件被拦", d.get("ok") is False and "越界" in str(d.get("error")),
              str(d.get("error")))

        # 前缀绕过：data/filings_backup 以 data/filings 开头，startswith 会放行
        trap = "data/filings_backup/x.json"
        p2 = gw.store.grant("export_pdf", {"filing_path": trap}, "alice")
        out = await gw.call("export_pdf", {"filing_path": trap}, approval_ids=[p2])
        d = cast(dict[str, object], json.loads(out))
        check("filings_backup 前缀不能绕过", d.get("ok") is False and "越界" in str(d.get("error")),
              str(d.get("error")))

        print("\n--- 10. 合法导出放行 ---")
        p3 = gw.store.grant("export_pdf", {"filing_path": filing}, "alice")
        out = await gw.call("export_pdf", {"filing_path": filing}, approval_ids=[p3])
        check("filings 目录内可导出", '"ok": true' in out, out[:60])

    print("\n--- 11. 审计 ---")
    rows = [cast(dict[str, object], json.loads(x))
            for x in AUDIT.read_text(encoding="utf-8").splitlines()[-14:]]
    tail = rows[-14:]
    check("有 allow:write:approved 记录",
          any(r.get("decision") == "allow:write:approved" for r in tail))
    check("审计里带审批人",
          any(r.get("approvers") == ["alice"] for r in tail))
    check("被拦的调用也有记录",
          any(str(r.get("decision", "")).startswith("blocked:") for r in tail))
    await asyncio.to_thread(print, f"   最近 3 条: {json.dumps(tail[-3:], ensure_ascii=False)}")

    print()
    if FAILED:
        print(f"{len(FAILED)} 条未通过: {FAILED}")
        raise SystemExit(1)
    print("全部通过")


if __name__ == "__main__":
    asyncio.run(main())
