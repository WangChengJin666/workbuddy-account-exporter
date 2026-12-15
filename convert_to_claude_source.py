#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""可选路径：把迁移包转换成 WorkBuddy 原生「数据导入」可识别的 Claude Code 数据源。

WorkBuddy 自带 设置 → 数据导入（Claude Code / Cursor / ChatGPT / Claude Cowork），
但它只扫描本机固定位置，且不认 WorkBuddy 自己的数据格式。本脚本把迁移包里的会话
转换成 Claude Code 的 jsonl 结构，放到：
    <claude-root>\projects\<cwd 编码目录>\<sessionId>.jsonl
然后在目标账号上打开 WorkBuddy → 设置 → 数据导入 → 从 Claude Code 导入即可。

注意：
  * 转换只保留「用户消息 + 助手最终回复」，工具调用等中间过程不会带过去
  * 需要云端的记忆/连接器不会被这项功能导入
  * 若目标机器原本就有 ~/.claude，请用 --claude-root 指向一个新的临时目录，
    给完后可以删掉，避免污染你自己的 Claude Code 数据

用法：
    python convert_to_claude_source.py --package E:\wb-transfer\wb-migrate-xxxx
    python convert_to_claude_source.py --package ... --claude-root C:\wb-transfer\claude-source
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ensure, eprint, read_json, write_json  # noqa: E402

TEXT_TYPES = {"text", "input_text", "output_text"}


def encode_cwd(cwd: str) -> str:
    """仿照 Claude Code 的项目目录名编码。

    真实规则（已用本机 ~/.claude/projects 下的目录核对）：``:`` 和 ``\\`` 各自逐字符
    替换成 ``-``，不做相邻压缩，中文等非 ASCII 字符原样保留。例如::

        D:////opensourcePrj////30sgame  ->  D--opensourcePrj-30sgame
        D:////易训////档案系统////x        ->  D--易训-档案系统-x
    """
    if not cwd:
        return "root"
    p = cwd.replace("/", "\\")
    out = p.replace(":", "-").replace("\\", "-")
    return out.strip("-") or "root"


def stable_uuid(seed: str) -> str:
    h = hashlib.md5(seed.encode("utf-8")).hexdigest()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


_USER_QUERY_RE = re.compile(r"<user_query>(.*?)</user_query>", re.S)
_INJECT_MARKERS = ("<user_info>", "<identity_context>", "<system-reminder", "<memory_and_skills_reminder>",
                   "# AGENTS.md instructions")


def strip_injected(text: str) -> str:
    """去掉 WorkBuddy 注入的上下文块，只留下真正的用户提问。

    真实会话里，一条 user 消息常常是「<user_info>…<identity_context>…<user_query>真正的问题</user_query>」
    拼在一起。按 <user_query> 抽取能干净地还原用户输入；没有该标签时，若整条都以注入
    标记开头则视为纯注入上下文并丢弃。
    """
    if not text:
        return ""
    t = text.strip()
    m = _USER_QUERY_RE.findall(t)
    if m:
        return "\n".join(x.strip() for x in m if x.strip()).strip()
    if t.startswith(_INJECT_MARKERS):
        return ""
    # 注入块去掉后若还有残留文本也一并处理
    for tag in ("user_info", "identity_context"):
        t = re.sub(rf"<{tag}[^>]*>.*?</{tag}>", "", t, flags=re.S)
    return t.strip()


def visible_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") in TEXT_TYPES and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(p for p in parts if p.strip()).strip()


def convert_session(sid: str, meta: dict, source: Path) -> list[dict] | None:
    """返回要写入的 jsonl 记录列表（claude 格式）；无有效消息返回 None。"""
    title = (meta.get("custom_title") or meta.get("title") or sid).strip()
    cwd = meta.get("cwd") or ""
    created = meta.get("created_at") or int(time.time() * 1000)
    lines: list[dict] = []
    messages = 0
    try:
        raw = source.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    for line in raw:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("type") != "message":
            continue
        role = rec.get("role")
        if role not in ("user", "assistant"):
            continue
        text = visible_text(rec.get("content"))
        if role == "user":
            text = strip_injected(text)
        else:
            text = text.strip()
        if not text:
            continue
        ts = rec.get("timestamp") or created
        if isinstance(ts, (int, float)) and ts > 1e12:
            iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts / 1000))
        else:
            iso = str(ts)
        msg_id = stable_uuid(f"{sid}:{messages}")
        lines.append({
            "type": role,
            "uuid": msg_id,
            "parentUuid": None if not lines else lines[-1]["uuid"],
            "sessionId": sid,
            "cwd": cwd,
            "isSidechain": False,
            "message": {"role": role, "content": text},
            "timestamp": iso,
        })
        messages += 1
    if messages == 0:
        return None
    return lines


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="生成 WorkBuddy 原生「数据导入 → Claude Code」可识别数据源")
    ap.add_argument("--package", required=True, help="export_account.py 生成的迁移包")
    ap.add_argument("--claude-root", default=None,
                    help="Claude Code 数据目录；默认使用 ~/.claude（若已有数据请显式指定新目录）")
    return ap


def main_cli(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)

    pkg = Path(args.package).resolve()
    meta = read_json(pkg / "db" / "account.json", None)
    if not meta:
        raise SystemExit(f"[!] 迁移包无效：{pkg}")
    sessions = meta.get("sessions") or []
    root = Path(args.claude_root).expanduser().resolve() if args.claude_root \
        else (Path.home() / ".claude")
    projects = ensure(root / "projects")
    if root.name == ".claude" and any(projects.iterdir()):
        eprint("[!] 默认的 ~/.claude/projects 已有内容，为避免污染请用 --claude-root 指定一个新目录")

    ok = 0
    skipped = 0
    for s in sessions:
        sid = s.get("id")
        cwd = s.get("cwd") or ""
        src = pkg / "sessions" / sid / f"{sid}.jsonl"
        if not src.exists():
            skipped += 1
            continue
        recs = convert_session(sid, s, src)
        if not recs:
            skipped += 1
            continue
        out_dir = ensure(projects / encode_cwd(cwd))
        with (out_dir / f"{sid}.jsonl").open("w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        ok += 1
    write_json(root / "wb-convert-meta.json", {
        "source_package": str(pkg),
        "user_id": meta.get("user_id"),
        "converted": ok,
        "skipped": skipped,
        "at": int(time.time() * 1000),
    })
    eprint(f"[√] 已转换 {ok} 个会话（跳过 {skipped} 个无正文的）到 {projects}")
    eprint("    下一步：登录目标账号 → 设置 → 数据导入 → 从 Claude Code 导入 → 勾选会话/项目后导入")
    eprint("    导入完成后可以删除上面的 claude-root 临时目录")
    return 0


def main() -> int:
    return main_cli(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
