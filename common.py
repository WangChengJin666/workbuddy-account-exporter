#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WorkBuddy 账号迁移工具 - 公共模块。

数据目录发现逻辑与 WorkBuddy 客户端保持一致：优先环境变量 WORKBUDDY_CONFIG_DATA，
其次 ~/.workbuddy（可被重定向为指向真实数据目录的软链/联接）。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ENV_VAR = "WORKBUDDY_CONFIG_DATA"


def config_dir() -> Path:
    """返回 WorkBuddy 数据根目录（展开软链后的真实路径）。"""
    env = os.environ.get(ENV_VAR, "").strip()
    p = Path(env) if env else Path.home() / ".workbuddy"
    try:
        p = p.resolve()
    except OSError:
        pass
    return p


def ensure(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def write_json(p: Path, obj: Any, indent: int = 2) -> None:
    ensure(p.parent)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")


def read_json(p: Path, default: Any = None) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def slugify(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "session"


def convert_path(win_path: str, new_home: str) -> str:
    """把源机器上位于用户主目录下的路径改写到目标机器主目录。"""
    if not win_path or not new_home:
        return win_path
    # 兼容 Windows 反斜杠与正斜杠
    norm = win_path.replace("/", "\\")
    m = re.match(r"^[A-Za-z]:\\Users\\[^\\]+(?=\\)", norm)
    if not m:
        return win_path
    src_home = m.group(0)
    if norm.lower().startswith(src_home.lower() + "\\"):
        return new_home.rstrip("\\/") + norm[len(src_home):]
    return win_path


def cwd_slug(cwd: str) -> str:
    """把会话工作目录转成 WorkBuddy 的 projects 目录名。

    客户端实际规则（已用真实目录核对）：盘符转小写，``:`` 与路径分隔符都替换成 ``-``，
    去掉首尾分隔符。例如（原始字符串字面量）::

        repr(r"C:\\Users\\Administrator\\WorkBuddy\\x")  ->  c-Users-Administrator-WorkBuddy-x

    注意：不要把带冒号的原始串直接当 Path 片段拼，Windows 上 ``C:xxx`` 会被识别为
    盘符锚点，导致父目录被丢弃、文件写到错误位置。
    """
    if not cwd:
        return ""
    p = cwd.replace("\\", "/").strip("/")
    # 盘符单独处理：仅把开头的单字母盘符转小写，其余路径不改变大小写
    if len(p) >= 2 and p[1] == ":":
        p = p[0].lower() + p[2:]
    return p.replace(":", "-").replace("/", "-")


def account_profiles(cfg: Path) -> dict[str, dict]:
    """读取本机保存的账号档案（昵称等是加密的，这里只取能用于辨认的明文字段）。

    来源：auth/workbuddy-desktop.info 里的 account / allAccounts。
    返回 {uid: {"type": "personal|enterprise", "uin": "...", "nickname_enc": bool}}。
    """
    out: dict[str, dict] = {}
    info = read_json(cfg / "auth" / "workbuddy-desktop.info", None)
    if not isinstance(info, dict):
        return out
    candidates = []
    if isinstance(info.get("account"), dict):
        candidates.append(info["account"])
    for x in (info.get("allAccounts") or []):
        if isinstance(x, dict):
            candidates.append(x)
    for acc in candidates:
        uid = acc.get("uid")
        if not uid:
            continue
        nick = acc.get("nickname")
        out[uid] = {
            "type": acc.get("type") or acc.get("accountType") or "",
            "uin": acc.get("uin") or "",
            "nickname_encrypted": isinstance(nick, dict) and "$wbEncrypted" in nick,
            "nickname": nick if isinstance(nick, str) else "",
        }
    return out


def human_size(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if f < 1024 or unit == "TB":
            return f"{f:.1f}{unit}" if unit != "B" else f"{int(f)}B"
        f /= 1024
    return f"{n}B"


def eprint(*a: Any, **kw: Any) -> None:
    print(*a, file=sys.stderr, **kw)
