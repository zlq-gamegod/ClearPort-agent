"""启动本地的 Neo4j（neo4j-harness 版），供 D4 导入和 D5+ 查询使用。

为什么不用官方发行包：
    dist.neo4j.org 在当前网络下全站 403，windows.zip 拿不到；机器上也没有 docker。
    改用 neo4j-harness —— 它在进程内起一个完整 Neo4j（同内核、同 Cypher、开 Bolt），
    对开发和验收等价：Python 端照常 bolt://localhost:7687，代码一个字不用改。

用法：
    python -m kb.start_neo4j           前台等待就绪后退出（服务留在后台）
    python -m kb.start_neo4j --stop    停掉

路径通过 .env 配置：
    NEO4J_JAVA          java.exe 的路径
    NEO4J_HARNESS_DIR   含 libs/ 和 classes/ 的目录
    NEO4J_DATA_DIR      图数据目录（默认 <NEO4J_HARNESS_DIR>/neo4j-home）
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "neo4j.log"

HOST, PORT = "127.0.0.1", 7687


def _load_env() -> None:
    """自己读 .env，不依赖 python-dotenv（启动脚本要能在任何 venv 里跑）。"""
    p = ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def is_up(timeout: float = 0.5) -> bool:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((HOST, PORT))
        return True
    except OSError:
        return False
    finally:
        s.close()


def start(background: bool = False) -> int:
    if is_up():
        print(f"Neo4j 已在运行（{HOST}:{PORT}）")
        return 0

    java = os.environ.get("NEO4J_JAVA", "")
    harness = os.environ.get("NEO4J_HARNESS_DIR", "")
    # home 是 harness 的工作目录（放日志/临时文件），data 是真数据目录。
    # harness 默认把数据丢临时目录，进程一退就空；所以 data 必须显式传给它。
    home = str(Path(harness) / "neo4j-home") if harness else ""
    data = os.environ.get("NEO4J_DATA_DIR") or (str(Path(home) / "data") if home else "")

    if not java or not harness:
        print("缺配置：请在 .env 里设置 NEO4J_JAVA 和 NEO4J_HARNESS_DIR")
        return 2
    if not Path(java).exists():
        print(f"找不到 java：{java}")
        return 2
    if not (Path(harness) / "classes" / "Neo4jServer.class").exists():
        print(f"{harness} 下没有编译好的 Neo4jServer.class")
        return 2

    cmd = [java, "-cp", "libs/*;classes", "Neo4jServer", home, data]

    if not background:
        # 默认前台：开一个终端挂着，Ctrl+C 停。
        # 这是唯一可靠的方式——Popen 出来的子进程会随父进程被一起回收
        # （实测：脚本退出 5 秒后端口就没了），看起来"启动成功"其实已经死了。
        print(f"前台运行，Bolt 就绪后访问 bolt://{HOST}:{PORT}，Ctrl+C 停止")
        try:
            return subprocess.run(cmd, cwd=harness).returncode
        except KeyboardInterrupt:
            print("\n已停止")
            return 0

    LOG.parent.mkdir(parents=True, exist_ok=True)
    log = LOG.open("a", encoding="utf-8", errors="ignore")
    log.write(f"\n=== start {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
    log.flush()

    proc = subprocess.Popen(
        cmd, cwd=harness, stdout=log, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    print(f"后台启动（pid={proc.pid}），日志 {LOG}")
    for i in range(60):
        if is_up():
            print(f"就绪：bolt://{HOST}:{PORT}（{i + 1}s）")
            return 0
        if proc.poll() is not None:
            print(f"进程已退出（code={proc.returncode}），看日志 {LOG}")
            return 3
        time.sleep(1)
    print("60 秒内没起来，看日志")
    return 4


def stop() -> int:
    # 按端口找 pid：这样不依赖我们记着 pid
    out = subprocess.run(
        ["netstat", "-ano"], capture_output=True, text=True, encoding="utf-8", errors="ignore"
    ).stdout
    pids = set()
    for line in out.splitlines():
        if f":{PORT}" in line and "LISTENING" in line:
            pids.add(line.split()[-1])
    if not pids:
        print("没有在监听 7687 的进程")
        return 0
    for pid in pids:
        subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True)
        print(f"已停止 pid={pid}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stop", action="store_true", help="停掉监听 7687 的进程")
    ap.add_argument("--background", action="store_true", help="后台运行（仅在能保住子进程的环境里有效）")
    args = ap.parse_args()
    _load_env()
    return stop() if args.stop else start(background=args.background)


if __name__ == "__main__":
    sys.exit(main())
