#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""WorkBuddy 账号迁移 - 导入端（迁移包 → 账号B）。

重要：导入前请完全退出 WorkBuddy（或至少关闭所有会话窗口），否则数据库会被占用。
建议先跑 --dry-run 看清将要写入什么。

用法：
    python import_account.py --package E:\wb-transfer\wb-migrate-xxxx
    python import_account.py --package ... --dry-run
    python import_account.py --package ... --user-id <目标账号uid>            # 不登录也能指定
    python import_account.py --package ... --rewrite-home "C:\\Users\\NewUser" # 源机器用户目录改写
    python import_account.py --package ... --only sessions,memory,identity     # 只导入部分
    python import_account.py --package ... --merge-mode target                 # 冲突时反过来保留目标端

默认策略（目标端已有同目录/同文件时**合并**，冲突**以导入的为准**）：
  * 会话：保留原 cwd，uid 改写为目标账号，正文保留；同 id 会话以导入内容覆盖
  * 空间/工作空间：合并到目标账号，同名以导入为准，不删除目标账号其它数据
  * 技能：同名技能目录以导入版本覆盖（原目录先备份），其它技能保留
  * MCP：按服务名合并，同名服务以导入的配置覆盖（需要在界面重新授权）
  * 设置：按 JSON 键合并，同名键以导入的值覆盖
  * 身份文件(SOUL/IDENTITY/USER)：以导入内容为准覆盖
  * 记忆(MEMORY.md)：以导入内容为准覆盖，原内容备份
  * 任务/计划/产物/附件：同 id 以导入为准覆盖
  所有被覆盖/改动的原文件都会备份到 <数据目录>\_migrate-backup\<时间戳>\
  如需其它策略可用 --merge-mode merge（保留双方内容）或 target（保留目标端）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (config_dir, convert_path, cwd_slug, ensure, eprint, human_size,  # noqa: E402
                    read_json, write_json)

IDENTITY_FILES = ("SOUL.md", "IDENTITY.md", "USER.md", "BOOTSTRAP.md")


# --------------------------------------------------------------------------- utils
def find_current_uid(cfg: Path) -> str | None:
    """从未删除的会话里取最近活跃的 user_id。"""
    db = cfg / "workbuddy.db"
    if not db.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT user_id, COUNT(*) n FROM sessions WHERE deleted_at IS NULL "
            "GROUP BY user_id ORDER BY MAX(updated_at) DESC, n DESC LIMIT 1").fetchall()
        conn.close()
        return rows[0][0] if rows else None
    except sqlite3.Error:
        return None


def backup_path(cfg: Path, target: Path) -> Path:
    root = cfg / "_migrate-backup" / time.strftime("%Y%m%d-%H%M%S")
    rel = target.name if target.parent == cfg else "_".join(target.relative_to(cfg).parts)
    dest = root / rel
    ensure(dest.parent)
    return dest


def safe_copy(src: Path, dst: Path, cfg: Path, dry: bool, copied: list, skipped: list,
              mode: str = "source") -> None:
    if not src.exists():
        return
    if src.resolve() == dst.resolve() if dst.exists() else False:
        skipped.append(f"{dst.name}（已是同一文件）")
        return
    if dst.exists() and mode == "target":
        skipped.append(f"{dst.name}（已有，保留目标端）")
        return
    if dry:
        copied.append(str(dst))
        return
    if dst.exists():
        b = backup_path(cfg, dst)
        if dst.is_dir():
            shutil.copytree(dst, b, dirs_exist_ok=True)
        else:
            ensure(b.parent)
            shutil.copy2(dst, b)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        ensure(dst.parent)
        shutil.copy2(src, dst)
    copied.append(str(dst))


def rewrite_uid(obj, old_uid: str, new_uid: str):
    """递归把嵌在字符串里的旧 uid 替换为目标 uid（只做精确子串替换）。"""
    if not old_uid or old_uid == new_uid:
        return obj
    if isinstance(obj, str):
        return obj.replace(old_uid, new_uid)
    if isinstance(obj, list):
        return [rewrite_uid(x, old_uid, new_uid) for x in obj]
    if isinstance(obj, dict):
        return {k: rewrite_uid(v, old_uid, new_uid) for k, v in obj.items()}
    return obj


# --------------------------------------------------------------------------- 导入各模块
def import_db(cfg: Path, pkg: Path, new_uid: str, args, log: dict) -> None:
    """会话 / 空间 / 工作空间 / 自动化 / 本地技能索引 → workbuddy.db"""
    data = read_json(pkg / "db" / "account.json", None)
    if not data:
        eprint("[warn] 迁移包里没有数据库数据，跳过")
        return
    old_uid = data.get("user_id") or ""
    db = cfg / "workbuddy.db"
    if not db.exists():
        raise SystemExit(f"[!] 找不到数据库 {db}")

    sessions = data.get("sessions") or []
    spaces = rewrite_uid(data.get("spaces") or [], old_uid, new_uid)
    space_folders = data.get("space_folders") or []
    space_lib = data.get("space_library_folders") or []
    workspaces = data.get("workspaces") or []
    trust = data.get("workspace_trust_decisions") or []
    automations = rewrite_uid(data.get("automations") or [], old_uid, new_uid)
    automation_runs = data.get("automation_runs") or []
    automation_state = data.get("automation_runtime_state") or []
    usage = data.get("session_usage") or []
    interrupts = data.get("session_turn_interruptions") or []
    model_switches = rewrite_uid(data.get("session_model_switch_events") or [], old_uid, new_uid)
    local_skills = data.get("local_skills") or []

    log["sessions"] = len(sessions)
    if args.dry_run:
        eprint(f"      [dry-run] 将写入 {len(sessions)} 个会话、{len(spaces)} 个空间、{len(workspaces)} 个工作空间")
        return

    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA foreign_keys=OFF")
    cur = conn.cursor()

    def cols(table: str) -> list[str]:
        return [r[1] for r in cur.execute(f"PRAGMA table_info('{table}')")]

    def upsert(table: str, row: dict, keys: tuple[str, ...]) -> str:
        """upsert；返回 inserted / updated / skipped"""
        table_cols = cols(table)
        if not table_cols:
            return "skipped"
        payload = {k: v for k, v in row.items() if k in table_cols}
        if not payload:
            return "skipped"
        where = " AND ".join(f"{k}=?" for k in keys if k in table_cols)
        if where:
            exists = cur.execute(
                f"SELECT 1 FROM '{table}' WHERE {where}",
                tuple(payload[k] for k in keys if k in table_cols)).fetchone()
            if exists:
                sets = ",".join(f"{k}=?" for k in payload if k not in keys)
                if not sets:
                    return "skipped"
                cur.execute(f"UPDATE '{table}' SET {sets} WHERE {where}",
                            tuple(payload[k] for k in payload if k not in keys)
                            + tuple(payload[k] for k in keys if k in table_cols))
                return "updated"
        names = ",".join(f"'{k}'" for k in payload)
        marks = ",".join("?" for _ in payload)
        try:
            cur.execute(f"INSERT INTO '{table}' ({names}) VALUES ({marks})", tuple(payload.values()))
            return "inserted"
        except sqlite3.IntegrityError:
            # 唯一约束冲突（键判断没覆盖到组合主键时）→ 回退为按全部非键列更新
            sets = ",".join(f"{k}=?" for k in payload if k not in keys)
            if not sets or not where:
                return "skipped"
            cur.execute(f"UPDATE '{table}' SET {sets} WHERE {where}",
                        tuple(payload[k] for k in payload if k not in keys)
                        + tuple(payload[k] for k in keys if k in table_cols))
            return "updated"

    combined = {"inserted": 0, "updated": 0, "skipped": 0}
    try:
        cur.execute("BEGIN")
        # 会话
        for s in sessions:
            s = rewrite_uid(s, old_uid, new_uid)
            s["user_id"] = new_uid
            r = upsert("sessions", s, ("id",))
            combined[r] += 1
        # 空间
        for row in spaces:
            row["user_id"] = new_uid
            combined[upsert("spaces", row, ("id",))] += 1
        for row in space_folders:
            combined[upsert("space_folders", row, ("space_id", "path"))] += 1
        for row in space_lib:
            combined[upsert("space_library_folders", row, ("space_id", "path"))] += 1
        # 工作空间（无账号字段，按路径去重）
        for row in workspaces:
            combined[upsert("workspaces", row, ("path",))] += 1
        for row in trust:
            combined[upsert("workspace_trust_decisions", row, ("workspace_key",))] += 1
        # 自动化
        for row in automations:
            combined[upsert("automations", row, ("id",))] += 1
        for row in automation_runs:
            combined[upsert("automation_runs", row, ("id",))] += 1
        for row in automation_state:
            keys = tuple(k for k in ("automation_id", "id") if k in row) or ("id",)
            combined[upsert("automation_runtime_state", row, keys)] += 1
        # 会话用量与中断（额度是设备级的，这里仅保留会话大小信息）
        for row in usage:
            combined[upsert("session_usage", row, ("session_id",))] += 1
        for row in interrupts:
            # 主键是 (session_id, request_id)
            combined[upsert("session_turn_interruptions", row, ("session_id", "request_id"))] += 1
        for row in model_switches:
            # 主键是 id（自增 UUID）；无 id 时退化为 (session_id, created_at, anchor_request_id)
            if "id" in row:
                keys = ("id",)
            else:
                keys = tuple(k for k in ("session_id", "created_at", "anchor_request_id") if k in row)
            combined[upsert("session_model_switch_events", row, keys)] += 1
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        raise SystemExit(f"[!] 写入数据库失败，已回滚：{e}")
    conn.close()
    log["db_result"] = combined
    eprint(f"      数据库写入：新增 {combined['inserted']} / 更新 {combined['updated']} / 跳过 {combined['skipped']}")


def import_session_files(cfg: Path, pkg: Path, sessions: list, new_uid: str, args, log: dict) -> None:
    """把会话正文放回 ~/.workbuddy/projects/<slug>/ 下（路径与原账号一致，凭 cwd 计算 slug）。"""
    src_root = pkg / "sessions"
    if not src_root.exists():
        return
    by_id = {s["id"]: s for s in sessions}
    n = 0
    for d in src_root.glob("*"):
        if not d.is_dir():
            continue
        sid = d.name
        s = by_id.get(sid)
        if not s:
            continue
        cwd = s.get("cwd") or ""
        if args.rewrite_home:
            cwd = convert_path(cwd, args.rewrite_home)
        if not cwd:
            continue
        slug = cwd_slug(cwd)
        proj = ensure(cfg / "projects" / slug)
        if args.dry_run:
            n += 1
            continue
        shutil.copy2(d / f"{sid}.jsonl", proj / f"{sid}.jsonl")
        if (d / "attachments").is_dir():
            shutil.copytree(d / "attachments", proj / sid, dirs_exist_ok=True)
        for extra in (f"{sid}.meta.json", f"{sid}.acp-session.json", f"{sid}.file-rollback.ndjson"):
            if (d / extra).exists():
                shutil.copy2(d / extra, proj / extra)
        n += 1
    log["session_files"] = n
    eprint(f"      会话正文写入 {n} 个")


def import_user_files(cfg: Path, pkg: Path, new_uid: str, old_uid: str, args, log: dict) -> None:
    """SOUL/IDENTITY/USER、账号记忆、storage 下的用户级数据。"""
    # storage/user-<uid>*
    for d in (pkg / "user").glob(f"user-{old_uid}*"):
        if not d.is_dir():
            continue
        target_name = d.name.replace(old_uid, new_uid)
        safe_copy(d, cfg / "storage" / target_name, cfg, args.dry_run, log["copied"], log["skipped"])

    # 身份文件
    personal = cfg / f"user-{new_uid}-personal"
    ensure(personal) if not args.dry_run else None
    identity_src = pkg / "user" / f"user-{old_uid}-personal"
    for name in IDENTITY_FILES:
        src = identity_src / name
        if not src.exists():
            src = pkg / "user" / "_root-templates" / name
        if not src.exists():
            continue
        personal_target = personal / name
        root_target = cfg / name
        mode = args.merge_mode
        if mode == "target":  # 保留目标端已有身份
            if personal_target.exists() and personal_target.read_text(encoding="utf-8", errors="ignore").strip():
                log["skipped"].append(f"{name}（--merge-mode target 保留目标端）")
                continue
        # source / merge：身份文件就是"以导入为准"覆盖；merge 模式下若目标已有内容，先合并成一段再写
        for target in (personal_target, root_target):
            existing = ""
            if target.exists():
                existing = target.read_text(encoding="utf-8", errors="ignore")
            if mode == "merge" and existing.strip():
                incoming = src.read_text(encoding="utf-8", errors="ignore").rstrip()
                b = backup_path(cfg, target)
                ensure(b.parent)
                if not args.dry_run:
                    shutil.copy2(target, b)
                    target.write_text(existing.rstrip() + "\n\n<!-- 以下为导入内容 -->\n" + incoming + "\n",
                                      encoding="utf-8")
                log["copied"].append(f"{target}（已合并）")
            else:
                safe_copy(src, target, cfg, args.dry_run, log["copied"], log["skipped"])

    if personal.exists():
        # 清掉模板版的 BOOTSTRAP.md，避免目标账号再次被引导"认名字"
        if (personal / "BOOTSTRAP.md").exists() and args.remove_bootstrap and not args.dry_run:
            (personal / "BOOTSTRAP.md").unlink()
            (cfg / "BOOTSTRAP.md").unlink(missing_ok=True)
            log["copied"].append("已删除 BOOTSTRAP.md（身份已确定）")

    # 记忆
    for f in (pkg / "memory").glob(f"{old_uid}_memory.md*"):
        target = cfg / "memory" / f.name.replace(old_uid, new_uid)
        if f.name.endswith(".bak"):
            continue
        merge_memory(f, target, cfg, args.dry_run, log, args.merge_mode)
    for f in (pkg / "memory").glob(f"{old_uid}_memery.md*"):
        if f.name.endswith(".bak"):
            continue
        target = cfg / "memery" / f.name.replace(old_uid, new_uid)
        merge_memory(f, target, cfg, args.dry_run, log, args.merge_mode)


def merge_memory(src: Path, target: Path, cfg: Path, dry: bool, log: dict,
                 merge_mode: str = "source") -> None:
    incoming = src.read_text(encoding="utf-8", errors="ignore").strip()
    if not incoming:
        return
    if dry:
        log["copied"].append(f"[dry-run] 合并记忆 → {target}")
        return
    ensure(target.parent)
    if not target.exists():
        target.write_text(incoming + "\n", encoding="utf-8")
        log["copied"].append(str(target))
        return
    current = target.read_text(encoding="utf-8", errors="ignore")
    if incoming in current:
        log["skipped"].append(f"{target.name}（内容完全相同）")
        return
    if merge_mode == "target":
        log["skipped"].append(f"{target.name}（已有内容，--merge-mode target 保留目标端）")
        return
    if merge_mode == "merge":
        # merge：保留两边内容，目标在前、导入内容追加在后
        b = backup_path(cfg, target)
        ensure(b.parent)
        shutil.copy2(target, b)
        sep = "\n\n---\n\n## 迁移自原账号的内容\n\n"
        target.write_text(current.rstrip() + sep + incoming + "\n", encoding="utf-8")
        log["copied"].append(f"{target}（已追加）")
        return
    # source（默认）：以导入内容为准，先备份目标当前内容，再用导入内容覆盖
    b = backup_path(cfg, target)
    ensure(b.parent)
    shutil.copy2(target, b)
    target.write_text(incoming + "\n", encoding="utf-8")
    log["copied"].append(f"{target}（导入覆盖，原内容已备份）")


def import_settings(cfg: Path, pkg: Path, args, log: dict) -> None:
    """设置与 MCP：与目标已有内容合并，键名/服务名冲突时以导入内容为准。"""
    src = pkg / "config" / "settings.json"
    if src.exists():
        incoming = read_json(src, {}) or {}
        target = cfg / "settings.json"
        current = read_json(target, {}) or {}

        # 递归按「同名键」合并：dict 会继续下沉，普通值冲突时按 merge_mode 决定归属
        # （默认 source：导入覆盖；target：保留目标端），目标端独有的键始终保留
        def merge_value(cur_val, inc_val):
            if isinstance(cur_val, dict) and isinstance(inc_val, dict):
                out = dict(cur_val)
                for k, v in inc_val.items():
                    if k in out:
                        out[k] = merge_value(out[k], v)
                    else:
                        out[k] = v
                return out
            if args.merge_mode == "target":
                return cur_val
            return inc_val

        def merge_settings(cur: dict, inc: dict) -> dict:
            return merge_value(cur, inc)

        if args.dry_run:
            merged = merge_settings(current, incoming)
            log["copied"].append(f"[dry-run] settings.json（合并 {len(merged)} 个键，冲突以导入为准）")
        elif merge_settings(current, incoming) != current:
            merged = merge_settings(current, incoming)
            b = backup_path(cfg, target)
            ensure(b.parent)
            if target.exists():
                shutil.copy2(target, b)
            write_json(target, merged)
            conflicts = len(set(current) & set(incoming))
            log["copied"].append(f"{target}（合并 {len(merged)} 个键，冲突 {conflicts} 个以导入为准）")
        else:
            log["skipped"].append("settings.json（与导入内容一致）")

    src = pkg / "config" / "mcp.json"
    if src.exists():
        incoming = read_json(src, {}) or {}
        target = cfg / "mcp.json"
        current = read_json(target, {}) or {}
        if args.dry_run:
            log["copied"].append("[dry-run] mcp.json（按服务名合并，冲突以导入为准）")
        else:
            cur_servers = dict(current.get("mcpServers") or {})
            inc_servers = incoming.get("mcpServers") or {}
            conflicts = [n for n in inc_servers if n in cur_servers and cur_servers[n] != inc_servers[n]]
            if args.merge_mode == "target":
                for n, conf in inc_servers.items():
                    cur_servers.setdefault(n, conf)
            else:
                cur_servers.update(inc_servers)  # 导入内容覆盖同名服务
            merged = dict(current)
            merged.update({k: v for k, v in incoming.items() if k != "mcpServers"})
            merged["mcpServers"] = cur_servers
            if merged != current:
                if target.exists():
                    b = backup_path(cfg, target)
                    ensure(b.parent)
                    shutil.copy2(target, b)
                write_json(target, merged)
                log["copied"].append(
                    f"{target}（新增 {len(inc_servers) - len(cur_servers) + len(conflicts)} 个 MCP，"
                    f"冲突覆盖 {len(conflicts)} 个，需在界面里重新「信任/授权」）")
            else:
                log["skipped"].append("mcp.json（与导入内容一致）")

    # 外观等纯设备级资源：导入覆盖
    for name in ("appearance-resources", "models.json"):
        s = pkg / "config" / name
        if s.exists():
            safe_copy(s, cfg / name, cfg, args.dry_run, log["copied"], log["skipped"], args.merge_mode)


def import_skills(cfg: Path, pkg: Path, args, log: dict) -> None:
    src_root = pkg / "config" / "skills"
    if not src_root.exists():
        src_root = pkg / "reference" / "skills"
    if not src_root.exists():
        return
    for d in src_root.iterdir():
        if not d.is_dir() or not (d / "SKILL.md").exists():
            continue
        target = cfg / "skills" / d.name
        if target.exists() and not args.overwrite_skills:
            log["skipped"].append(f"skills/{d.name}（同名技能已存在，按 --keep-skills 保留）")
            continue
        if target.exists():
            log["copied"].append(f"skills/{d.name}（同名，导入覆盖，原目录已备份）")
        safe_copy(d, target, cfg, args.dry_run, log["copied"], log["skipped"], args.merge_mode)


def import_misc(cfg: Path, pkg: Path, sessions: list, new_uid: str, args, log: dict) -> None:
    """任务、计划、产物、附件。"""
    ids = {s["id"] for s in sessions}
    for d in (pkg / "tasks").glob("*") if (pkg / "tasks").exists() else []:
        if d.is_dir() and d.name in ids:
            safe_copy(d, cfg / "tasks" / d.name, cfg, args.dry_run, log["copied"], log["skipped"], args.merge_mode)
    if (pkg / "plans").exists():
        for p in (pkg / "plans").rglob("*"):
            if p.is_file():
                rel = p.relative_to(pkg / "plans")
                safe_copy(p, cfg / "plans" / rel, cfg, args.dry_run, log["copied"], log["skipped"], args.merge_mode)
    for sub in ("artifact-index", "changes-index", "changes-detail"):
        d = pkg / "artifacts" / sub
        if not d.exists():
            continue
        for p in d.iterdir():
            if p.name.split(".")[0] in ids:
                safe_copy(p, cfg / sub / p.name, cfg, args.dry_run, log["copied"], log["skipped"], args.merge_mode)
    att = pkg / "attachments"
    if att.exists():
        for p in att.rglob("*"):
            if p.is_file() and p.name.split(".")[0] in ids:
                rel = p.relative_to(att)
                safe_copy(p, cfg / rel, cfg, args.dry_run, log["copied"], log["skipped"], args.merge_mode)


# --------------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="把 WorkBuddy 迁移包导入到目标账号")
    ap.add_argument("--package", required=True, help="export_account.py 生成的迁移包目录")
    ap.add_argument("--config-dir", default=None, help="目标端 WorkBuddy 数据目录，默认自动探测")
    ap.add_argument("--user-id", default=None, help="目标账号 uid；默认取当前登录账号")
    ap.add_argument("--rewrite-home", default=None,
                    help=r"源机器用户目录，如 C:\Users\OldUser；填写后把会话 cwd 改写到当前用户目录")
    ap.add_argument("--merge-mode", choices=["source", "merge", "target"],
                    default="source",
                    help="冲突处理策略：source=导入覆盖(默认)；merge=合并保留双方(记忆/设置)；target=保留目标端")
    ap.add_argument("--remove-bootstrap", action="store_true", default=True)
    ap.add_argument("--keep-bootstrap", dest="remove_bootstrap", action="store_false")
    ap.add_argument("--keep-skills", dest="overwrite_skills", action="store_false", default=True,
                    help="同名技能保留目标端（默认导入覆盖）")
    ap.add_argument("--only", default="", help="只导入某些模块，逗号分隔：db,sessions,user,settings,skills,misc")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要做什么，不写任何文件")
    ap.add_argument("--force-same-account", action="store_true",
                    help="允许导入到当前登录账号 / 与源账号相同的账号（默认阻止，防误操作）")
    return ap


def run(args) -> dict:
    """执行导入，返回报告字典。可由 GUI 或其他脚本直接调用。"""
    pkg = Path(args.package).resolve()
    manifest = read_json(pkg / "manifest.json", None)
    if not manifest:
        raise SystemExit(f"[!] 不是有效的迁移包（缺少 manifest.json）：{pkg}")
    db_payload = read_json(pkg / "db" / "account.json", None)
    if not db_payload:
        raise SystemExit("[!] 迁移包缺少 db/account.json")
    old_uid = db_payload.get("user_id") or manifest.get("source", {}).get("user_id") or ""

    cfg = Path(args.config_dir).resolve() if args.config_dir else config_dir()
    if not (cfg / "workbuddy.db").exists():
        raise SystemExit(f"[!] 目标数据目录无效：{cfg}")

    new_uid = args.user_id or find_current_uid(cfg)
    if not new_uid:
        raise SystemExit("[!] 无法确定目标账号 uid：请先在 WorkBuddy 里登录目标账号，"
                         "或用 --user-id 显式指定")
    if new_uid == old_uid and not getattr(args, "force_same_account", False):
        raise SystemExit(
            f"[!] 目标账号与迁移包源账号相同（{new_uid}），这会把数据合并回原账号，可能影响你"
            f"正在使用的数据。\n    请换一个账号（--user-id）或在另一台机器/另一份数据目录导入；"
            f"\n    确实要合并回原账号时，追加 --force-same-account。")
    if new_uid == old_uid:
        eprint(f"[!] 已允许导入回源账号（{new_uid}）：--force-same-account")

    # 若目标目录的「当前登录账号」与迁移包源账号不同，但用户没显式指定 --user-id，
    # 说明 new_uid 来自 find_current_uid —— 即会写入当前登录账号，这里同样需要确认。
    try:
        current_uid = find_current_uid(cfg)
    except Exception:
        current_uid = None
    if (not getattr(args, "user_id", None) and current_uid and current_uid != old_uid
            and not getattr(args, "force_same_account", False)):
        eprint(f"[!] 目标数据目录的当前登录账号是 {current_uid}，将把数据导入到该账号。"
               f"如果想导入到别的账号，请用 --user-id 指定。")

    only = {x.strip() for x in args.only.split(",") if x.strip()}
    todo = lambda m: (not only) or (m in only)  # noqa: E731

    if not args.dry_run:
        # 整体备份数据库，出问题可直接还原
        bdir = cfg / "_migrate-backup" / time.strftime("%Y%m%d-%H%M%S")
        ensure(bdir)
        for f in ("workbuddy.db", "settings.json", "mcp.json", "mcp-approvals.json"):
            if (cfg / f).exists():
                shutil.copy2(cfg / f, bdir / f)
        eprint(f"[*] 已备份数据库与配置文件到 {bdir}")

    log = {"copied": [], "skipped": []}
    t0 = time.time()
    eprint(f"[*] 源账号 {old_uid} → 目标账号 {new_uid}")
    eprint(f"[*] 目标数据目录 {cfg}")
    if args.dry_run:
        eprint("[*] DRY-RUN：以下操作不会真正写盘")

    sessions = db_payload.get("sessions") or []
    if todo("db"):
        eprint("[1/6] 导入数据库记录 ...")
        import_db(cfg, pkg, new_uid, args, log)
    if todo("sessions"):
        eprint("[2/6] 导入会话正文 ...")
        import_session_files(cfg, pkg, sessions, new_uid, args, log)
    if todo("user"):
        eprint("[3/6] 导入身份文件与记忆 ...")
        import_user_files(cfg, pkg, new_uid, old_uid, args, log)
    if todo("settings"):
        eprint("[4/6] 合并设置与 MCP ...")
        import_settings(cfg, pkg, args, log)
    if todo("skills"):
        eprint("[5/6] 安装技能 ...")
        import_skills(cfg, pkg, args, log)
    if todo("misc"):
        eprint("[6/6] 导入任务/计划/产物 ...")
        import_misc(cfg, pkg, sessions, new_uid, args, log)

    report = {
        "package": str(pkg),
        "source_user_id": old_uid,
        "target_user_id": new_uid,
        "dry_run": args.dry_run,
        "elapsed_ms": int((time.time() - t0) * 1000),
        "stats": log,
    }
    out = cfg / "_migrate-backup" / f"import-report-{time.strftime('%Y%m%d-%H%M%S')}.json"
    if not args.dry_run:
        write_json(out, report)
    eprint("")
    eprint(f"[√] 写入 {len(log['copied'])} 项，跳过 {len(log['skipped'])} 项")
    for s in log["skipped"][:30]:
        eprint(f"    - 跳过 {s}")
    if not args.dry_run:
        eprint(f"[*] 报告：{out}")
        eprint("[!] 请重启 WorkBuddy 让数据生效；若 MCP/连接器需要授权，请在连接器面板重新授权。")
    return report


def main_cli(argv: list[str]) -> int:
    """供 GUI/打包入口调用的命令行入口。"""
    args = build_parser().parse_args(argv)
    run(args)
    return 0


def main() -> int:
    return main_cli(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
