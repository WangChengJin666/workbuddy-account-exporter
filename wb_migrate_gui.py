#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""WorkBuddy 账号数据迁移工具 · 图形界面

把 A 账号（或当前账号）的 WorkBuddy 数据导出到指定目录，再导入到另一账号。
界面就是「导出 / 导入」两个标签页，所有参数都用下拉框和目录选择完成。

用法：
    python wb_migrate_gui.py
打包后的 exe 直接双击运行即可。
"""
from __future__ import annotations

import io
import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

APP_TITLE = "WorkBuddy 账号迁移工具"
APP_VERSION = "1.0"

# 让同目录下其它脚本可被 import（PyInstaller 打包后也在同一临时目录）
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

try:
    import common
    import export_account
    import import_account
except Exception as e:  # pragma: no cover - 启动期环境问题
    common = export_account = import_account = None
    _IMPORT_ERROR = e
else:
    _IMPORT_ERROR = None


# --------------------------------------------------------------------------- 后台线程日志
class QueueWriter(io.TextIOBase):
    """把子模块 print 到 stderr 的内容转发到队列；带线程安全。"""

    def __init__(self, q: "queue.Queue[tuple]") -> None:
        self.q = q

    def write(self, s: str) -> int:  # type: ignore[override]
        if s:
            self.q.put(("log", s.rstrip("\n")))
        return len(s)

    def flush(self) -> None:  # type: ignore[override]
        pass


# --------------------------------------------------------------------------- 主窗口
class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"{APP_TITLE}  v{APP_VERSION}")
        self.geometry("900x680")
        self.minsize(820, 600)

        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.worker: threading.Thread | None = None
        self.busy = False
        # 账号下拉框：显示文字 -> uid 的映射（显示的是可读描述，不是裸 id）
        self._uid_map: dict[int, dict[str, str]] = {}
        self._accounts_cache: dict[str, list[dict]] = {}

        self._build_style()
        self._build_ui()
        self.after(120, self._drain_queue)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        # 启动后自动探测当前数据目录里的账号，省一步手动刷新
        self.after(200, self._init_accounts)

    # ---- 样式 ----
    def _build_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 14, "bold"))
        style.configure("Hint.TLabel", foreground="#666666")
        style.configure("Go.TButton", font=("Microsoft YaHei UI", 11, "bold"))

    # ---- 界面 ----
    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=14)
        root.pack(fill="both", expand=True)

        ttk.Label(root, text=APP_TITLE, style="Title.TLabel").pack(anchor="w")
        ttk.Label(root, text="导出当前账号的 WorkBuddy 数据到迁移包，再导入到另一个账号。",
                  style="Hint.TLabel").pack(anchor="w", pady=(2, 10))

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True)
        self.nb = nb
        self.exp_tab = ttk.Frame(nb, padding=12)
        self.imp_tab = ttk.Frame(nb, padding=12)
        nb.add(self.exp_tab, text="  导出  ")
        nb.add(self.imp_tab, text="  导入  ")
        self._build_export_tab()
        self._build_import_tab()

        # 通用日志区
        log_frame = ttk.LabelFrame(root, text="运行日志", padding=8)
        log_frame.pack(fill="both", expand=True, pady=(10, 0))
        self.log_text = tk.Text(log_frame, height=8, wrap="word", state="disabled",
                                font=("Consolas", 9))
        sb = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # 底部状态栏
        bar = ttk.Frame(root)
        bar.pack(fill="x", pady=(8, 0))
        self.status = ttk.Label(bar, text="就绪", style="Hint.TLabel")
        self.status.pack(side="left")
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=240)
        self.progress.pack(side="right")

    # ---------------------------------------------------------------- 导出页
    def _build_export_tab(self) -> None:
        f = self.exp_tab

        pad = {"sticky": "w", "pady": 6}

        # 数据目录
        row = ttk.Frame(f)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="WorkBuddy 数据目录：").pack(side="left")
        ttk.Button(row, text="浏览…", command=self._pick_exp_cfg).pack(side="right")
        self.exp_cfg = ttk.Entry(row)
        self.exp_cfg.pack(side="left", fill="x", expand=True, padx=6)
        try:
            self.exp_cfg.insert(0, str(common.config_dir()))
        except Exception:
            pass

        # 账号
        row = ttk.Frame(f)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="要导出的账号：").pack(side="left")
        self.exp_uid = ttk.Combobox(row, state="readonly")
        self.exp_uid.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(row, text="刷新账号", command=self._refresh_uids).pack(side="right")

        # 输出目录
        row = ttk.Frame(f)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="导出到目录：").pack(side="left")
        ttk.Button(row, text="浏览…", command=self._pick_exp_out).pack(side="right")
        self.exp_out = ttk.Entry(row)
        self.exp_out.pack(side="left", fill="x", expand=True, padx=6)

        # 选项
        opts = ttk.LabelFrame(f, text="导出内容")
        opts.pack(fill="x", pady=(8, 4))
        self.exp_tasks = tk.BooleanVar(value=True)
        self.exp_artifacts = tk.BooleanVar(value=True)
        self.exp_reference = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="任务清单与计划", variable=self.exp_tasks).grid(row=0, column=0, sticky="w", padx=8, pady=4)
        ttk.Checkbutton(opts, text="产物与文件变更明细", variable=self.exp_artifacts).grid(row=0, column=1, sticky="w", padx=8, pady=4)
        ttk.Checkbutton(opts, text="技能等参考资源", variable=self.exp_reference).grid(row=0, column=2, sticky="w", padx=8, pady=4)

        # 按钮
        btns = ttk.Frame(f)
        btns.pack(fill="x", pady=(10, 0))
        self.exp_go = ttk.Button(btns, text="开始导出", style="Go.TButton",
                                 command=self._do_export)
        self.exp_go.pack(side="left")
        ttk.Button(btns, text="打开导出目录", command=self._open_exp_out).pack(side="left", padx=8)
        ttk.Label(btns, text="导出不会改动任何数据，只读取并复制。", style="Hint.TLabel").pack(side="left", padx=8)

    # ---------------------------------------------------------------- 导入页
    def _build_import_tab(self) -> None:
        f = self.imp_tab

        # 迁移包
        row = ttk.Frame(f)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="迁移包目录：").pack(side="left")
        ttk.Button(row, text="读取信息", command=self._load_pkg_info).pack(side="right", padx=4)
        ttk.Button(row, text="浏览…", command=self._pick_imp_pkg).pack(side="right")
        self.imp_pkg = ttk.Entry(row)
        self.imp_pkg.pack(side="left", fill="x", expand=True, padx=6)

        self.imp_info = ttk.Label(f, text="（选择迁移包后点「读取信息」）", style="Hint.TLabel",
                                  justify="left", anchor="w")
        self.imp_info.pack(fill="x", pady=(2, 6))

        # 目标数据目录
        row = ttk.Frame(f)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="目标数据目录：").pack(side="left")
        ttk.Button(row, text="浏览…", command=self._pick_imp_cfg).pack(side="right")
        self.imp_cfg = ttk.Entry(row)
        self.imp_cfg.pack(side="left", fill="x", expand=True, padx=6)
        try:
            self.imp_cfg.insert(0, str(common.config_dir()))
        except Exception:
            pass

        # 目标账号
        row = ttk.Frame(f)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="目标账号：").pack(side="left")
        self.imp_uid = ttk.Combobox(row, state="readonly")
        self.imp_uid.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(row, text="刷新账号", command=self._refresh_imp_uids).pack(side="right")

        # 策略
        opt = ttk.LabelFrame(f, text="导入策略")
        opt.pack(fill="x", pady=(8, 4))
        self.imp_mode = tk.StringVar(value="source")
        ttk.Radiobutton(opt, text="合并，冲突时以导入内容为准（推荐）", value="source",
                        variable=self.imp_mode).grid(row=0, column=0, sticky="w", padx=8, pady=3)
        ttk.Radiobutton(opt, text="合并，冲突时保留目标端已有内容", value="target",
                        variable=self.imp_mode).grid(row=0, column=1, sticky="w", padx=8, pady=3)
        self.imp_keep_skills = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt, text="同名技能保留目标端（不覆盖）", variable=self.imp_keep_skills).grid(
            row=1, column=0, columnspan=2, sticky="w", padx=8, pady=3)

        row = ttk.Frame(opt)
        row.grid(row=2, column=0, columnspan=2, sticky="w", padx=8, pady=3)
        ttk.Label(row, text="换机时把会话路径改写到：").pack(side="left")
        self.imp_home = ttk.Entry(row)
        self.imp_home.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Label(row, text="（可不填）", style="Hint.TLabel").pack(side="left")

        self.imp_dry = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt, text="仅预览（dry-run，不写入任何文件）", variable=self.imp_dry).grid(
            row=3, column=0, columnspan=2, sticky="w", padx=8, pady=3)

        # 提示
        tip = ttk.Label(
            f,
            text="提示：导入前请先退出 WorkBuddy。导入后会自动备份到 <数据目录>/_migrate-backup/，"
                 "完成后重启 WorkBuddy 生效；MCP/连接器需在界面里重新授权。",
            style="Hint.TLabel", wraplength=820, justify="left")
        tip.pack(fill="x", pady=(4, 0))

        # 按钮
        btns = ttk.Frame(f)
        btns.pack(fill="x", pady=(10, 0))
        self.imp_go = ttk.Button(btns, text="开始导入", style="Go.TButton",
                                 command=self._do_import)
        self.imp_go.pack(side="left")
        ttk.Button(btns, text="打开备份目录", command=self._open_backup).pack(side="left", padx=8)

    # ---------------------------------------------------------------- 选择目录
    def _initial_dir(self, entry: ttk.Entry) -> str:
        v = entry.get().strip()
        try:
            p = Path(v)
            if p.is_dir():
                return str(p)
        except Exception:
            pass
        return str(Path.home())

    def _pick_exp_cfg(self) -> None:
        d = filedialog.askdirectory(title="选择 WorkBuddy 数据目录",
                                    initialdir=self._initial_dir(self.exp_cfg))
        if d:
            self.exp_cfg.delete(0, "end")
            self.exp_cfg.insert(0, d)
            self._refresh_uids()

    def _pick_exp_out(self) -> None:
        d = filedialog.askdirectory(title="选择导出存放目录",
                                    initialdir=self._initial_dir(self.exp_out))
        if d:
            self.exp_out.delete(0, "end")
            self.exp_out.insert(0, d)

    def _pick_imp_pkg(self) -> None:
        d = filedialog.askdirectory(title="选择迁移包目录")
        if d:
            self.imp_pkg.delete(0, "end")
            self.imp_pkg.insert(0, d)
            self._load_pkg_info()

    def _pick_imp_cfg(self) -> None:
        d = filedialog.askdirectory(title="选择目标 WorkBuddy 数据目录",
                                    initialdir=self._initial_dir(self.imp_cfg))
        if d:
            self.imp_cfg.delete(0, "end")
            self.imp_cfg.insert(0, d)
            self._refresh_imp_uids()

    def _open_exp_out(self) -> None:
        d = self.exp_out.get().strip()
        self._open_dir(d)

    def _open_backup(self) -> None:
        cfg = self.imp_cfg.get().strip()
        if not cfg:
            return
        self._open_dir(str(Path(cfg) / "_migrate-backup"))

    def _open_dir(self, path: str) -> None:
        try:
            p = Path(path)
            if not p.exists():
                messagebox.showinfo(APP_TITLE, f"目录还不存在：\n{p}")
                return
            os.startfile(str(p))  # type: ignore[attr-defined]
        except Exception as e:
            messagebox.showwarning(APP_TITLE, f"无法打开目录：{e}")

    # ---------------------------------------------------------------- 账号列表
    def _account_rows(self, cfg: str) -> list[dict]:
        """读取某个数据目录里的账号，并组装成人类可读的描述。

        本地没有保存账号昵称（是加密的），所以用这些信息组合出可辨认的标签：
        账号类型（个人/企业）+ 会话数 + 最近活跃会话标题 + 空间名 + uid 尾部。
        """
        try:
            import sqlite3
            db = Path(cfg) / "workbuddy.db"
            if not db.exists():
                return []
            profiles = common.account_profiles(Path(cfg))
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            # 统计口径与导出脚本一致：包含 deleted_at 已置位的会话（导出会带走全部）
            uids = [r[0] for r in conn.execute(
                "SELECT user_id, COUNT(*) AS n FROM sessions "
                "GROUP BY user_id ORDER BY n DESC").fetchall() if r[0]]
            rows = []
            for uid in uids:
                n = conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=?",
                                 (uid,)).fetchone()[0]
                n_active = conn.execute(
                    "SELECT COUNT(*) FROM sessions WHERE user_id=? AND deleted_at IS NULL",
                    (uid,)).fetchone()[0]
                recent = [r[0] for r in conn.execute(
                    "SELECT title FROM sessions WHERE user_id=? "
                    "AND title IS NOT NULL AND title<>'' ORDER BY updated_at DESC LIMIT 2",
                    (uid,)).fetchall()]
                ts = conn.execute(
                    "SELECT MAX(updated_at) FROM sessions WHERE user_id=?",
                    (uid,)).fetchone()[0]
                spaces = [r[0] for r in conn.execute(
                    "SELECT name FROM spaces WHERE user_id=? AND name IS NOT NULL AND name<>'' LIMIT 3",
                    (uid,)).fetchall()]
                prof = profiles.get(uid, {})
                if prof.get("type"):
                    atype = {"personal": "个人", "enterprise": "企业"}.get(prof.get("type"), "")
                elif prof.get("uin") is None and uid not in profiles:
                    # 不在登录档案里：说明是已退出登录的历史账号（只剩本地会话）
                    atype = "历史账号"
                else:
                    atype = ""
                when = ""
                if ts:
                    try:
                        when = time.strftime("%m-%d %H:%M", time.localtime(ts / 1000))
                    except (OSError, ValueError, OverflowError):
                        when = ""
                rows.append({"uid": uid, "n": n, "n_active": n_active, "recent": recent,
                             "spaces": spaces, "atype": atype, "when": when,
                             "uin": prof.get("uin", "")})
            conn.close()
            return rows
        except Exception:
            return []

    def _label_of(self, row: dict) -> str:
        """拼出下拉框里显示的一行文字。"""
        bits = []
        if row["atype"]:
            bits.append(row["atype"])
        n = row["n"]
        n_active = row.get("n_active", n)
        if n_active != n:
            bits.append(f"{n} 个会话（{n_active} 个未归档）")
        else:
            bits.append(f"{n} 个会话")
        if row["when"]:
            bits.append(f"最近 {row['when']}")
        if row["recent"]:
            bits.append("「" + row["recent"][0][:18] + "」")
        elif row["spaces"]:
            bits.append("空间 " + "/".join(row["spaces"][:2]))
        # uid 尾部用于和别处看到的 id 对照
        tail = row["uid"][-6:] if len(row["uid"]) > 6 else row["uid"]
        return f"{' · '.join(bits)}   [id …{tail}]"

    def _fill_account_combo(self, combo: ttk.Combobox, cfg: str, prefer_uid: str | None) -> None:
        """把账号填进下拉框；显示文字与实际 uid 通过 self._uid_map 关联。"""
        rows = self._account_rows(cfg)
        if not hasattr(self, "_uid_map") or self._uid_map is None:
            self._uid_map = {}
        self._uid_map[id(combo)] = {self._label_of(r): r["uid"] for r in rows}
        labels = list(self._uid_map[id(combo)].keys())
        combo["values"] = labels
        cur = combo.get()
        want = prefer_uid or self._uid_map[id(combo)].get(cur)
        picked = None
        for lab, uid in self._uid_map[id(combo)].items():
            if uid == want:
                picked = lab
                break
        if picked is None and labels:
            picked = labels[0]
        if picked:
            combo.set(picked)
        else:
            combo.set("")
        self._accounts_cache[cfg] = rows

    def _uid_from_combo(self, combo: ttk.Combobox) -> str | None:
        """从下拉框当前显示文字反查 uid。"""
        lab = combo.get().strip()
        if not lab:
            return None
        m = getattr(self, "_uid_map", {}).get(id(combo), {})
        return m.get(lab)

    def _init_accounts(self) -> None:
        """启动时自动填充两个页签的账号下拉，并给导出目录一个默认值。"""
        try:
            self._refresh_uids()
            self._refresh_imp_uids()
            if not self.exp_out.get().strip():
                # 默认导出到「桌面/WorkBuddy迁移」
                home = Path.home()
                for cand in ("Desktop", "OneDrive/Desktop", "桌面"):
                    d = home / cand
                    if d.is_dir():
                        self.exp_out.insert(0, str(d / "WorkBuddy迁移"))
                        break
        except Exception as e:
            self._log(f"初始化账号列表失败：{e}")

    def _refresh_uids(self) -> None:
        cfg = self.exp_cfg.get().strip()
        prev = self._uid_from_combo(self.exp_uid) if hasattr(self, "_uid_map") else None
        self._fill_account_combo(self.exp_uid, cfg, prev)
        rows = self._accounts_cache.get(cfg, [])
        if rows:
            summary = "；".join(f"…{r['uid'][-6:]}={r['n']}个会话" for r in rows)
            self._log(f"发现 {len(rows)} 个账号：{summary}")
            self._log("下拉框里已按「类型 · 会话数 · 最近活跃 · 最近会话标题」显示，可直接辨认")
        else:
            self._log("该目录里没有账号会话" if cfg else "请先选择 WorkBuddy 数据目录")

    def _refresh_imp_uids(self) -> None:
        cfg = self.imp_cfg.get().strip()
        cur = import_account.find_current_uid(Path(cfg)) if cfg and Path(cfg, "workbuddy.db").exists() else None
        self._fill_account_combo(self.imp_uid, cfg, cur)

    # ---------------------------------------------------------------- 迁移包信息
    def _load_pkg_info(self) -> None:
        p = self.imp_pkg.get().strip()
        if not p:
            return
        try:
            manifest = common.read_json(Path(p) / "manifest.json", None)
            if not manifest:
                self.imp_info.configure(text="这不是有效的迁移包（缺少 manifest.json）")
                return
            src = manifest.get("source", {})
            cnt = manifest.get("counts", {})
            size = manifest.get("size_bytes") or 0
            self.imp_info.configure(
                text=f"源账号：{src.get('user_id','?')}    导出时间："
                     f"{time.strftime('%Y-%m-%d %H:%M', time.localtime((manifest.get('exported_at') or 0)/1000))}\n"
                     f"会话 {cnt.get('sessions',0)} 个（正文 {cnt.get('session_files', cnt.get('sessions',0))} 个）  "
                     f"空间 {cnt.get('spaces',0)} 个  技能 {cnt.get('skills',0)} 个  "
                     f"体积 {common.human_size(size)}")
        except Exception as e:
            self.imp_info.configure(text=f"读取迁移包失败：{e}")

    # ---------------------------------------------------------------- 日志与队列
    def _log(self, text: str) -> None:
        if not text:
            return
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _drain_queue(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "done":
                    self._finish(payload)
                elif kind == "error":
                    self._fail(payload)
        except queue.Empty:
            pass
        self.after(120, self._drain_queue)

    # ---------------------------------------------------------------- 导出执行
    def _do_export(self) -> None:
        if self.busy:
            return
        cfg = self.exp_cfg.get().strip()
        out = self.exp_out.get().strip()
        if not cfg:
            messagebox.showwarning(APP_TITLE, "请先选择 WorkBuddy 数据目录")
            return
        if not out:
            messagebox.showwarning(APP_TITLE, "请先选择导出存放目录")
            return
        if not Path(cfg, "workbuddy.db").exists():
            messagebox.showerror(APP_TITLE, f"目录里没有 workbuddy.db：\n{cfg}")
            return
        uid = self._uid_from_combo(self.exp_uid) or None
        args = SimpleNamespace(
            config_dir=cfg, user_id=uid, out=out,
            tasks=self.exp_tasks.get(), artifacts=self.exp_artifacts.get(),
            reference=self.exp_reference.get(),
        )
        self._start(
            f"导出到 {out}",
            lambda: export_account.run(args),
            done_kind="export",
        )

    # ---------------------------------------------------------------- 导入执行
    def _do_import(self) -> None:
        if self.busy:
            return
        pkg = self.imp_pkg.get().strip()
        cfg = self.imp_cfg.get().strip()
        if not pkg:
            messagebox.showwarning(APP_TITLE, "请先选择迁移包目录")
            return
        if not Path(pkg, "manifest.json").exists():
            messagebox.showerror(APP_TITLE, f"这不是有效的迁移包（缺少 manifest.json）：\n{pkg}")
            return
        if not cfg:
            messagebox.showwarning(APP_TITLE, "请先选择目标 WorkBuddy 数据目录")
            return
        if not Path(cfg, "workbuddy.db").exists():
            messagebox.showerror(APP_TITLE, f"目标目录里没有 workbuddy.db：\n{cfg}")
            return
        uid = self._uid_from_combo(self.imp_uid) or None
        args = SimpleNamespace(
            package=pkg, config_dir=cfg, user_id=uid,
            rewrite_home=self.imp_home.get().strip() or None,
            merge_mode=self.imp_mode.get(),
            remove_bootstrap=True,
            overwrite_skills=not self.imp_keep_skills.get(),
            only="", dry_run=self.imp_dry.get(),
        )
        # ---- 安全保护：不允许误导入到「当前正在使用的账号」 ----
        # 目标账号若是当前登录账号（或与迁移包源账号相同），默认阻止，需二次确认。
        try:
            mf = common.read_json(Path(pkg) / "manifest.json", {}) or {}
            src_uid = (mf.get("source") or {}).get("user_id")
        except Exception:
            src_uid = None
        cur_uid = None
        try:
            cur_uid = import_account.find_current_uid(Path(cfg))
        except Exception:
            pass

        protected = []
        if uid and cur_uid and uid == cur_uid:
            protected.append(f"目标账号就是当前登录账号：{uid}")
        if src_uid and uid and src_uid == uid:
            protected.append(f"目标账号与迁移包源账号相同：{uid}")
        if protected:
            msg = ("\n".join(protected) +
                   "\n\n导入会改写该账号的数据，可能影响你正在使用的会话。\n"
                   "强烈建议换一个账号，或把数据导到另一台机器 / 另一份数据目录。\n\n"
                   "确定仍要继续吗？")
            if not messagebox.askyesno(APP_TITLE + " · 请确认", msg, default="no"):
                self.status.configure(text="已取消导入（保护当前账号）")
                self._log("[已取消] 目标账号受保护，未执行导入")
                return
        if not args.dry_run:
            if not messagebox.askyesno(
                    APP_TITLE,
                    "开始导入？\n\n导入前请确认已退出 WorkBuddy。\n"
                    "过程中的覆盖会先备份到 <数据目录>/_migrate-backup/。"):
                return
        self._start(f"导入 {Path(pkg).name}", lambda: import_account.run(args), done_kind="import")

    # ---------------------------------------------------------------- 任务执行框架
    def _start(self, label: str, fn, done_kind: str) -> None:
        self.busy = True
        self.exp_go.configure(state="disabled")
        self.imp_go.configure(state="disabled")
        self.progress.start(80)
        self.status.configure(text=f"正在{label} …")
        self._log(f"\n===== {time.strftime('%H:%M:%S')} {label} =====")

        def target() -> None:
            old_err = sys.stderr
            sys.stderr = QueueWriter(self.q)
            try:
                result = fn()
                self.q.put(("done", {"kind": done_kind, "result": result}))
            except SystemExit as e:
                self.q.put(("error", str(e)))
            except Exception as e:
                self.q.put(("error", f"{e}\n{traceback.format_exc()}"))
            finally:
                sys.stderr = old_err

        self.worker = threading.Thread(target=target, daemon=True)
        self.worker.start()

    def _finish(self, payload: dict) -> None:
        self.busy = False
        self.progress.stop()
        self.exp_go.configure(state="normal")
        self.imp_go.configure(state="normal")
        self.status.configure(text="完成")
        kind = payload.get("kind")
        result = payload.get("result")
        if kind == "export":
            self._log(f"[完成] 迁移包已生成：{result}")
            messagebox.showinfo(APP_TITLE, f"导出完成：\n\n{result}")
        else:
            self._log("[完成] 导入结束，请重启 WorkBuddy 让数据生效。")
            messagebox.showinfo(APP_TITLE, "导入完成。\n\n请重启 WorkBuddy 让数据生效；\nMCP / 连接器可能需要重新授权。")

    def _fail(self, msg: str) -> None:
        self.busy = False
        self.progress.stop()
        self.exp_go.configure(state="normal")
        self.imp_go.configure(state="normal")
        self.status.configure(text="失败")
        self._log(f"[失败] {msg}")
        messagebox.showerror(APP_TITLE, f"操作失败：\n\n{msg[:1200]}")

    def _on_close(self) -> None:
        if self.busy:
            if not messagebox.askyesno(APP_TITLE, "还有任务在运行，确定要退出吗？"):
                return
        self.destroy()


def _cli(args: list[str]) -> int:
    """无界面模式：exe 后带参数时直接执行导出/导入，返回退出码。

    用法：
        WorkBuddy账号迁移工具.exe export --out D:////wb-transfer [--user-id UID]
        WorkBuddy账号迁移工具.exe import --package D:////wb-transfer////wb-migrate-xxx [--user-id UID]
        WorkBuddy账号迁移工具.exe convert --package ... --claude-root ...
    """
    sub = args[0].lower()
    rest = args[1:]
    if sub == "export":
        return export_account.main_cli(rest)
    if sub == "import":
        return import_account.main_cli(rest)
    if sub == "convert":
        try:
            import convert_to_claude_source as c2c
        except Exception as e:
            print(f"无法加载转换模块：{e}", file=sys.stderr)
            return 1
        return c2c.main_cli(rest)
    print(f"未知命令：{args[0]}\n可用：export / import / convert", file=sys.stderr)
    return 2


def main() -> int:
    if _IMPORT_ERROR is not None:
        # 用 Tk 显示启动失败信息
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror(APP_TITLE, f"初始化失败：{_IMPORT_ERROR}")
            r.destroy()
        except Exception:
            print(f"初始化失败：{_IMPORT_ERROR}", file=sys.stderr)
        return 1
    if len(sys.argv) > 1:
        return _cli(sys.argv[1:])
    app = App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
