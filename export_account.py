#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""WorkBuddy 账号迁移 - 导出端（账号A → 迁移包）。

用法（建议先完全退出 WorkBuddy，或至少确认没有会话正在生成）：
    python export_account.py
    python export_account.py --config-dir E:/WorkBuddyConfigData --out E:\wb-transfer
    python export_account.py --no-tasks --no-artifacts      # 瘦身导出

导出内容与账号的绑定关系：
  * 账号级：会话(含正文/工具结果/附加文件)、工作空间、空间、技能、MCP、记忆、
            账号身份文件(SOUL/IDENTITY/USER/MEMORY)、设置与外观、任务清单/计划/产物/自动化
  * 设备级（不随账号导出，由目标端自行补配）：认证凭据、插件缓存 key、
            使用量/计费、模型审计等
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import config_dir, cwd_slug, ensure, eprint, human_size, read_json, write_json  # noqa: E402

PACKAGE_FORMAT = "workbuddy-account-migrate/1"

# 只复制这些设备级文件，其余一律不导出
DEVICE_CONFIG_FILES = [
    "mcp.json",
    "mcp-approvals.json",
    "models.json",
    "appearance-resources",
    "settings.json",
]

# 参考性导出，导入端默认不自动写入
REFERENCE_DIRS = ["skills", "plugins"]
REFERENCE_FILES = ["plugins/installed_plugins.json", "plugins/configured-plugins.json"]


def open_db_ro(cfg: Path, work: Path) -> sqlite3.Connection:
    """复制一份数据库快照再读取，避免锁住正在运行的客户端。"""
    src = cfg / "workbuddy.db"
    if not src.exists():
        raise SystemExit(f"[!] 找不到数据库：{src}")
    snap = work / "_db_snapshot" / "workbuddy.db"
    ensure(snap.parent)
    shutil.copy2(src, snap)
    for ext in ("-wal", "-shm"):
        s = cfg / f"workbuddy.db{ext}"
        if s.exists():
            shutil.copy2(s, snap.with_name(snap.name + ext))
    conn = sqlite3.connect(str(snap))
    conn.row_factory = sqlite3.Row
    return conn


def table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info('{table}')")]


def rows_of(conn: sqlite3.Connection, table: str, where: str = "", params=()) -> list[dict]:
    try:
        cols = table_columns(conn, table)
    except sqlite3.Error:
        return []
    if not cols:
        return []
    sql = f"SELECT * FROM '{table}'"
    if where:
        sql += f" WHERE {where}"
    try:
        return [dict(r) for r in conn.execute(sql, params)]
    except sqlite3.Error as e:
        eprint(f"[warn] 读取 {table} 失败（将跳过）：{e}")
        return []


def detect_user_ids(conn: sqlite3.Connection) -> list[str]:
    ids = []
    try:
        ids = [r[0] for r in conn.execute(
            "SELECT user_id, COUNT(*) n FROM sessions GROUP BY user_id ORDER BY n DESC")]
    except sqlite3.Error:
        pass
    if not ids:
        ids = [r[0] for r in conn.execute("SELECT user_id FROM spaces GROUP BY user_id") if r[0]]
    return [i for i in ids if i]


def copy_tree(src: Path, dst: Path, stats: dict, label: str) -> None:
    if not src.exists():
        return
    before = stats["bytes"]
    try:
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True, symlinks=False)
        else:
            ensure(dst.parent)
            shutil.copy2(src, dst)
    except Exception as e:
        eprint(f"[warn] 复制 {label} 失败：{e}")
        return
    size = dir_size(dst) if dst.is_dir() else (dst.stat().st_size if dst.exists() else 0)
    stats["bytes"] = before + size
    stats["files"] += 1


def dir_size(p: Path) -> int:
    total = 0
    if p.is_file():
        try:
            return p.stat().st_size
        except OSError:
            return 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def count_task_dirs(pkg: Path) -> int:
    """统计迁移包里实际导出的任务数（tasks/<dir>/）。"""
    d = pkg / "tasks"
    if not d.exists():
        return 0
    return sum(1 for x in d.glob("*") if x.is_dir())


def count_skill_dirs(pkg: Path) -> int:
    """统计迁移包里的技能数：优先 config/skills，其次 reference/skills。"""
    for cand in (pkg / "config" / "skills", pkg / "reference" / "skills"):
        if cand.exists():
            n = sum(1 for x in cand.glob("*/SKILL.md"))
            if n:
                return n
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="导出 WorkBuddy 某账号的全部数据到迁移包")
    ap.add_argument("--config-dir", default=None, help="WorkBuddy 数据目录，默认自动探测")
    ap.add_argument("--user-id", default=None, help="要导出的账号 uid，默认自动取会话最多的账号")
    ap.add_argument("--out", default=None, help="输出目录，默认 ./transfer-package")
    ap.add_argument("--include-tasks", dest="tasks", action="store_true", default=True,
                    help="导出任务清单/计划/产物（默认开启）")
    ap.add_argument("--no-tasks", dest="tasks", action="store_false")
    ap.add_argument("--include-artifacts", dest="artifacts", action="store_true", default=True,
                    help="导出产物与文件变更明细（默认开启，体积可能较大）")
    ap.add_argument("--no-artifacts", dest="artifacts", action="store_false")
    ap.add_argument("--include-reference", dest="reference", action="store_true", default=True,
                    help="额外导出技能/插件目录作为参考（默认开启）")
    ap.add_argument("--no-reference", dest="reference", action="store_false")
    return ap


def run(args) -> Path:
    """执行导出，返回生成的迁移包路径。可由 GUI 或其他脚本直接调用。"""
    cfg = Path(args.config_dir).resolve() if args.config_dir else config_dir()
    if not (cfg / "workbuddy.db").exists():
        raise SystemExit(f"[!] 不是有效的 WorkBuddy 数据目录：{cfg}")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = Path(args.out).resolve() if args.out else Path.cwd() / "transfer-package"
    conn = open_db_ro(cfg, out)
    uid = args.user_id or (detect_user_ids(conn) or [None])[0]
    if not uid:
        raise SystemExit("[!] 数据库里没有找到任何账号会话，请用 --user-id 指定账号 uid")

    pkg = out / f"wb-migrate-{uid[:8]}-{stamp}"
    ensure(pkg)
    stats = {"files": 0, "bytes": 0}
    eprint(f"[*] 数据目录：{cfg}")
    eprint(f"[*] 导出账号：{uid}")
    eprint(f"[*] 输出目录：{pkg}")

    # ---------- 1. SQLite：按账号过滤 ----------
    eprint("[1/9] 读取数据库 ...")
    sessions = [s for s in rows_of(conn, "sessions") if s.get("user_id") == uid]
    spaces = [s for s in rows_of(conn, "spaces") if s.get("user_id") == uid]
    space_ids = {s["id"] for s in spaces}
    space_folders = [f for f in rows_of(conn, "space_folders") if f.get("space_id") in space_ids]
    space_lib = [f for f in rows_of(conn, "space_library_folders")
                 if f.get("space_id") in space_ids]
    model_switches = [r for r in rows_of(conn, "session_model_switch_events")
                      if r.get("user_id") == uid]

    sess_ids = {s["id"] for s in sessions}
    session_usage = [r for r in rows_of(conn, "session_usage") if r.get("session_id") in sess_ids]
    interruptions = [r for r in rows_of(conn, "session_turn_interruptions")
                     if r.get("session_id") in sess_ids]

    # 工作空间与信任记录（表本身不带账号字段，导入端按需合并）
    workspaces = rows_of(conn, "workspaces")
    trust = rows_of(conn, "workspace_trust_decisions")

    # 自动化按归属账号过滤（表结构随版本变化，做防御性读取）
    automations, automation_runs, automation_state = [], [], []
    acols = table_columns(conn, "automations")
    if acols:
        owner_col = next((c for c in ("owner_user_id", "user_id", "created_by") if c in acols), None)
        automations = rows_of(conn, "automations", f"{owner_col}=?" if owner_col else "", (uid,) if owner_col else ())
        if not automations and not owner_col:
            automations = rows_of(conn, "automations")
    if table_columns(conn, "automation_runs"):
        automation_runs = rows_of(conn, "automation_runs")
    if table_columns(conn, "automation_runtime_state"):
        automation_state = rows_of(conn, "automation_runtime_state")

    local_skills = rows_of(conn, "local_skills")

    db_payload = {
        "format": PACKAGE_FORMAT,
        "kind": "sqlite",
        "exported_at": int(time.time() * 1000),
        "user_id": uid,
        "sessions": sessions,
        "spaces": spaces,
        "space_folders": space_folders,
        "space_library_folders": space_lib,
        "session_usage": session_usage,
        "session_turn_interruptions": interruptions,
        "session_model_switch_events": model_switches,
        "workspaces": workspaces,
        "workspace_trust_decisions": trust,
        "automations": automations,
        "automation_runs": automation_runs,
        "automation_runtime_state": automation_state,
        "local_skills": local_skills,
    }
    write_json(pkg / "db" / "account.json", db_payload)
    write_json(pkg / "db" / "account.summary.json", {
        "sessions": len(sessions),
        "spaces": len(spaces),
        "space_folders": len(space_folders),
        "session_usage": len(session_usage),
        "workspaces": len(workspaces),
        "automations": len(automations),
        "local_skills": len(local_skills),
        "earliest_session": min((s.get("created_at") or 0) for s in sessions) if sessions else 0,
        "latest_session": max((s.get("updated_at") or 0) for s in sessions) if sessions else 0,
    })
    eprint(f"      会话 {len(sessions)} 个 / 空间 {len(spaces)} 个 / 自动化 {len(automations)} 个")
    conn.close()

    # ---------- 2. 会话正文与附加文件 ----------
    eprint("[2/9] 复制会话正文 ...")
    proj_root = cfg / "projects"
    sess_files_dir = pkg / "sessions"
    missing = 0
    copied = 0
    for s in sessions:
        sid = s["id"]
        cwd = s.get("cwd") or ""
        slug = cwd_slug(cwd)
        cand_dirs = []
        if slug:
            cand_dirs.append(proj_root / slug)
        # 兜底：按 sid 在所有项目目录里找
        if not any((d / f"{sid}.jsonl").exists() for d in cand_dirs):
            for d in proj_root.iterdir() if proj_root.exists() else []:
                if d.is_dir() and (d / f"{sid}.jsonl").exists():
                    cand_dirs.append(d)
                    break
        hit = None
        for d in cand_dirs:
            if (d / f"{sid}.jsonl").exists():
                hit = d
                break
        if hit is None:
            missing += 1
            continue
        dest = ensure(sess_files_dir / sid)
        shutil.copy2(hit / f"{sid}.jsonl", dest / f"{sid}.jsonl")
        sub = hit / sid
        if sub.is_dir():
            shutil.copytree(sub, dest / "attachments", dirs_exist_ok=True)
        for extra in (f"{sid}.meta.json", f"{sid}.acp-session.json", f"{sid}.file-rollback.ndjson"):
            if (hit / extra).exists():
                shutil.copy2(hit / extra, dest / extra)
        stats["bytes"] += dir_size(dest)
        stats["files"] += 1
        copied += 1
    eprint(f"      已复制 {copied} 个会话正文，缺失 {missing} 个")
    write_json(pkg / "sessions" / "_index.json", {
        "copied": copied, "missing": missing,
        "broken": [s["id"] for s in sessions if not (sess_files_dir / s["id"] / f"{s['id']}.jsonl").exists()],
    })

    # ---------- 3. 账号级用户文件 ----------
    eprint("[3/9] 复制账号身份与记忆 ...")
    for d in (cfg / "storage").glob(f"user-{uid}*"):
        if d.is_dir():
            copy_tree(d, pkg / "user" / d.name, stats, f"storage/{d.name}")
    for f in (cfg / f"user-{uid}-personal").glob("*"):
        if f.is_file():
            copy_tree(f, pkg / "user" / f"user-{uid}-personal" / f.name, stats, f.name)
    for f in (cfg / "memory").glob(f"{uid}_memory.md*"):
        copy_tree(f, pkg / "memory" / f.name, stats, f"MEMORY {f.name}")
    for f in (cfg / "memery").glob(f"{uid}_memery.md*"):
        copy_tree(f, pkg / "memory" / f.name, stats, f"MEMERY {f.name}")
    for name in ("BOOTSTRAP.md", "IDENTITY.md", "SOUL.md", "USER.md"):
        if (cfg / name).exists():
            copy_tree(cfg / name, pkg / "user" / "_root-templates" / name, stats, name)

    # ---------- 4. 设备级配置 ----------
    eprint("[4/9] 复制配置（技能/MCP/设置） ...")
    for name in DEVICE_CONFIG_FILES:
        src = cfg / name
        if src.exists():
            copy_tree(src, pkg / "config" / name, stats, name)
    if args.reference:
        for d in ("skills",):
            if (cfg / d).exists():
                copy_tree(cfg / d, pkg / "reference" / d, stats, d)

    # ---------- 5. 任务清单 / 计划 ----------
    if args.tasks:
        eprint("[5/9] 复制任务清单与计划 ...")
        tasks_dir, plans_dir = cfg / "tasks", cfg / "plans"
        plan_files = set()
        for s in sessions:
            pd = plans_dir / s["id"]
            if pd.is_dir():
                for f in pd.rglob("*"):
                    if f.is_file():
                        plan_files.add(f.relative_to(plans_dir).as_posix())
        for tdir in tasks_dir.glob("*"):
            if not tdir.is_dir():
                continue
            k = tdir.name
            text = ""
            for jf in list(tdir.glob("*.json"))[:8]:
                try:
                    text += jf.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    pass
            plain = text.replace("\\\\", "\\")
            if not any(pid in plain for pid in sess_ids if pid):
                continue
            copy_tree(tdir, pkg / "tasks" / k, stats, f"task {k}")
        for rel in sorted(plan_files):
            copy_tree(plans_dir / rel, pkg / "plans" / rel, stats, f"plan {rel}")
        for f in (cfg / "plans").glob("*.*"):
            copy_tree(f, pkg / "plans" / f.name, stats, f"plan {f.name}")
    else:
        eprint("[5/9] 跳过任务清单（--no-tasks）")

    # ---------- 6. 产物 / 文件变更明细 ----------
    if args.artifacts:
        eprint("[6/9] 复制产物索引与变更明细 ...")
        ai = cfg / "artifact-index"
        if ai.is_dir():
            for f in ai.glob("*.json"):
                if f.stem in sess_ids:
                    copy_tree(f, pkg / "artifacts" / "artifact-index" / f.name, stats, f.name)
        ci = cfg / "changes-index"
        if ci.is_dir():
            for f in ci.glob("*.json"):
                if f.stem in sess_ids:
                    copy_tree(f, pkg / "artifacts" / "changes-index" / f.name, stats, f.name)
        cd = cfg / "changes-detail"
        if cd.is_dir():
            for d in cd.glob("*"):
                if d.name in sess_ids:
                    copy_tree(d, pkg / "artifacts" / "changes-detail" / d.name, stats, d.name)
    else:
        eprint("[6/9] 跳过产物（--no-artifacts）")

    # ---------- 7. 图片 / 附件缓存（按会话 id 文件名匹配） ----------
    eprint("[7/9] 复制附件缓存 ...")
    for dname in ("clipboard-images", "blobs", "knowledge-upload-tmp"):
        d = cfg / dname
        if not d.is_dir():
            continue
        for f in d.rglob("*"):
            if not f.is_file():
                continue
            if any(sid in f.name for sid in sess_ids):
                copy_tree(f, pkg / "attachments" / dname / f.relative_to(d).as_posix(), stats, f.name)

    # ---------- 8. 迁移清单 ----------
    eprint("[8/9] 生成清单 ...")
    src_user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    manifest = {
        "format": PACKAGE_FORMAT,
        "exported_at": int(time.time() * 1000),
        "source": {
            "config_dir": str(cfg),
            "user_id": uid,
            "username": src_user,
            "home": str(Path.home()),
            "hostname": os.environ.get("COMPUTERNAME") or "",
            "version": read_json(cfg / "startup-seed-version.json", {}),
        },
        "counts": {
            "sessions": len(sessions),
            "spaces": len(spaces),
            "workspaces": len(workspaces),
            "automations": len(automations),
            "tasks": count_task_dirs(pkg),
            "skills": count_skill_dirs(pkg),
            "session_files": len(list((pkg / "sessions").glob("*/*.jsonl"))) if (pkg / "sessions").exists() else 0,
        },
        "scope": {
            "account_level": [
                "sessions（会话正文 + 工具结果 + 附加文件）",
                "spaces / space_folders（工作空间分组）",
                "workspaces + workspace_trust_decisions",
                "automations（定时/一次性自动化）",
                "memory（账号记忆）+ user-<uid>-personal 下的 SOUL/IDENTITY/USER",
                "local_skills（本机技能）",
                "settings / appearance-resources / mcp / models",
                "tasks / plans / artifacts",
            ],
            "device_level_not_exported": [
                "auth/（登录凭据）",
                "credentials/、keyblob（加密密钥）",
                "usage-log.json、session_usage 计费额度",
                "插件缓存 binaries/、native-runtimes/",
            ],
        },
        "notice": "导入前请确认目标账号已登录，并且目标端未在运行中执行导入。",
        "size_bytes": stats["bytes"],
    }
    write_json(pkg / "manifest.json", manifest)

    eprint("[9/9] 完成")
    total = dir_size(pkg)
    eprint(f"[√] 迁移包：{pkg}")
    eprint(f"    体积 {human_size(total)}，会话 {len(sessions)} 个")
    if missing:
        eprint(f"[!] 有 {missing} 个会话的正文字缺失（可能是已归档或被清理），导入时仍会保留元数据")
    print(pkg)
    return pkg


def main_cli(argv: list[str]) -> int:
    """供 GUI/打包入口调用的命令行入口。"""
    args = build_parser().parse_args(argv)
    run(args)
    return 0


def main() -> int:
    return main_cli(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
