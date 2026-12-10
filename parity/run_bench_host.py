#!/usr/bin/env python3
"""用独立项目和存档目录启动已准备好的 macOS 原生测速宿主。"""

import argparse
from datetime import datetime, timezone
import json
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys
from uuid import uuid4


def port_number(value):
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("端口必须是整数。") from exc
    if not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError("端口须在 1024–65535 之间。")
    return port


def prepare_run(args, stage):
    """只复制小型项目；游戏资源与已编译的宿主保持只读。"""
    game = args.game.expanduser().resolve()
    source_project = stage / "project"
    executable = stage / "HeadlessHost.app/Contents/MacOS/HeadlessHost"
    managed = stage / "HeadlessHost.app/Contents/Resources/data_HeadlessHost_macos_arm64"
    pack = game / "Contents/Resources/Slay the Spire 2.pck"
    required = [
        pack, executable, source_project / "project.godot", source_project / "Host.tscn",
        source_project / "native_fmod.gdextension", source_project / "native_spine.gdextension",
        managed / "HeadlessHost.dll", managed / "HeadlessHost.runtimeconfig.json",
        managed / "HeadlessHost.deps.json", managed / "sts2.dll",
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise ValueError("缺少运行资源，请先编译并执行 parity/stage.py：\n  " + "\n  ".join(missing))
    if not os.access(executable, os.X_OK):
        raise ValueError(f"宿主文件不可执行：{executable}")
    source_dll = game / "Contents/Resources/data_sts2_macos_arm64/sts2.dll"
    source_hash = hashlib.sha256(source_dll.read_bytes()).hexdigest()
    staged_hash = hashlib.sha256((managed / "sts2.dll").read_bytes()).hexdigest()
    if source_hash != staged_hash or source_hash != "9cb4f1ad8c9f284aa8fec3122ffd6d780bbf543d875c817abdd12ff63fbf12b4":
        raise ValueError("游戏安装与已准备宿主的 DLL 必须同为项目锁定的 macOS v0.111.0。请重新 stage。")

    unique = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    requested = args.run_dir or stage / "bench-hosts" / f"{args.mode}-{unique}"
    requested = requested.expanduser()
    if requested.is_symlink():
        raise ValueError("运行目录不能是符号链接。")
    run_dir = requested.resolve()
    if run_dir.is_relative_to(game) or run_dir.is_relative_to(source_project):
        raise ValueError("运行目录不能放在真实游戏或待复制的 project 目录内。")
    if run_dir.exists() and (not run_dir.is_dir() or any(run_dir.iterdir())):
        raise ValueError(f"运行目录必须不存在或为空，拒绝覆盖：{run_dir}")

    # macOS Godot 会将 custom_user_dir_name 拼到 Application Support 下，
    # 绝对路径也会被当作相对名称。每次使用全新前缀，避免碰到真实游戏存档。
    user_name = "SlayTheModelParityBench-" + unique
    user_dir = Path.home() / "Library/Application Support" / user_name
    if user_dir.exists():
        raise ValueError(f"测试存档目录已存在，拒绝复用：{user_dir}")
    config = (source_project / "project.godot").read_text(encoding="utf-8")
    for key, value in (
        ("config/use_custom_user_dir", "true"),
        ("config/custom_user_dir_name", json.dumps(user_name, ensure_ascii=False)),
    ):
        config, count = re.subn(
            rf"^{re.escape(key)}\s*=.*$", lambda _match: f"{key}={value}",
            config, flags=re.MULTILINE,
        )
        if count != 1:
            raise ValueError(f"项目配置中应恰好有一项 {key}，实际为 {count}。")

    run_dir.mkdir(parents=True, exist_ok=True)
    project = run_dir / "project"
    shutil.copytree(source_project, project)
    (project / "project.godot").write_text(config, encoding="utf-8")
    (run_dir / "launch.json").write_text(json.dumps({"game": str(game), "mode": args.mode,
        "port": args.port, "user_dir": str(user_dir), "game_dll_sha256": source_hash}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 清除遗留测试场景/导出开关，避免测速误入修改属性的测试路径。
    excluded = {
        "STS2_HEADLESS_SCENARIO", "STS2_MONSTER_NUMBERS_OUTPUT",
        "STS2_MONSTER_NUMBERS_ASCENSION", "STS2_REGISTRY_OUTPUT",
    }
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("SENTRY") and key not in excluded}
    env.update(
        STS2_GAME_PACK=str(pack), STS2_HEADLESS_USER_DIR=str(user_dir),
        STS2_HEADLESS_FAST_MODE=args.mode, STS2_HEADLESS_PORT=str(args.port),
    )
    command = [str(executable), "--headless", "--path", str(project),
               "--log-file", str(run_dir / "godot.log"), "--force-steam=off"]
    return run_dir, command, env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", required=True, type=Path, help="真实游戏的 SlayTheSpire2.app 路径（只读）")
    parser.add_argument("--mode", choices=("fast", "instant"), default="instant", help="原生速度模式，默认 instant")
    parser.add_argument("--port", type=port_number, default=18777, help="本机 HTTP 端口，默认 18777")
    parser.add_argument("--run-dir", type=Path, help="不存在或为空的目录；默认自动创建 stage/bench-hosts/唯一目录")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("当前测速启动器仅支持 macOS。")
    stage = Path(__file__).resolve().parent / "stage"
    try:
        run_dir, command, env = prepare_run(args, stage)
        print(f"测速模式：{args.mode}；端口：{args.port}\n隔离运行目录：{run_dir}", flush=True)
        # 用宿主替换当前进程，外部停止该进程即可停止本次测试。
        # 宿主会再次核验 Godot 的实际 user:// 目录；不匹配便拒绝启动。
        os.execvpe(command[0], command, env)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
