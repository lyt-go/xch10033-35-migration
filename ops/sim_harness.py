#!/usr/bin/env python3
"""卷/容器模拟测试台（本机无 Docker 运行时时的等价设施）。

映射关系：
- 目录 volumes/legacy  ↔ 旧容器匿名/绑定存储（WORKBENCH_DB 指向其中的 sqlite）
- 目录 volumes/named   ↔ 命名卷 workbench_named_data
- 一个 uvicorn 子进程  ↔ 一个 backend 容器
- migrate-volume.py    ↔ Compose 一次性 migrate 服务

只提供原语，业务验收场景全部放在 ops/test_e2e.py。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
VENV_PY = BACKEND / ".venv" / "bin" / "python"
RUNTIME = ROOT / "runtime-sim"
LEGACY_VOL = RUNTIME / "volumes" / "legacy"
NAMED_VOL = RUNTIME / "volumes" / "named"
LEGACY_DB = LEGACY_VOL / "workbench.sqlite3"
NAMED_DB = NAMED_VOL / "workbench.sqlite3"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class SimContainer:
    """以指定「卷」上的库启动的后端进程。"""

    def __init__(self, name: str, db_path: Path):
        self.name = name
        self.db_path = db_path
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None
        self.log = RUNTIME / f"{name}.log"

    def start(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["WORKBENCH_DB"] = str(self.db_path)
        env["PYTHONPATH"] = str(BACKEND)
        self.proc = subprocess.Popen(
            [
                str(VENV_PY), "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1", "--port", str(self.port),
            ],
            cwd=BACKEND, env=env,
            stdout=open(self.log, "ab"), stderr=subprocess.STDOUT,
        )
        self._wait_healthy()

    def _wait_healthy(self, timeout: float = 20.0) -> None:
        import urllib.request
        deadline = time.time() + timeout
        last_err = None
        while time.time() < deadline:
            if self.proc and self.proc.poll() is not None:
                raise RuntimeError(f"{self.name} 进程提前退出，见 {self.log}")
            try:
                with urllib.request.urlopen(f"{self.base}/api/health", timeout=1) as resp:
                    if resp.status == 200:
                        return
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                time.sleep(0.25)
        raise RuntimeError(f"{self.name} 健康检查超时：{last_err}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()


def reset_volumes() -> None:
    """清空模拟卷，保证测试可重复。"""
    import shutil
    if RUNTIME.exists():
        shutil.rmtree(RUNTIME)
    LEGACY_VOL.mkdir(parents=True)
    NAMED_VOL.mkdir(parents=True)


def run_migrate(*args: str) -> subprocess.CompletedProcess:
    """等价于 docker compose run migrate。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BACKEND)
    return subprocess.run(
        [sys.executable, str(ROOT / "ops" / "migrate-volume.py"), *args],
        cwd=ROOT, env=env, text=True, capture_output=True, check=False,
    )
