# -*- coding: utf-8 -*-
"""SpeakThread 后端模块：users（多用户数据隔离，MU-1/MU-2，见 docs/03-多用户数据隔离方案.md）。

- 注册表 data/users.json：{"schemaVersion":1,"users":[{id,name,token,createdAt}]}
- 用户私有数据 data/users/<uid>/：progress/reviews/chats/mistakes/custom_agents.json + backups/
- 共享只读数据（courses/vocab/listening/daily_sentences）留在 data/ 原地，不隔离
- 请求身份：X-User-Token 头 → uid_for_token()；请求线程内 set_current(uid)，
  current_file()/user_lock() 按线程解析路径与锁（ThreadingHTTPServer 每连接一线程）
- token 是非对抗凭证（本机单用户场景防误写，不防恶意伪造；Phase 2 再加密码/TLS）
"""

import json
import os
import secrets
import shutil
import threading
import time
from pathlib import Path

from common import DATA_DIR, write_json_atomic

# B2：显式公开接口（供 server.py / api/* 具名导入，替代 from users import *）
__all__ = ['USERS_DIR', 'REGISTRY_FILE', 'DEFAULT_UID', 'PRIVATE_FILES', 'REGISTRY_LOCK',
           'RegistryCorruptError', 'UsernameTakenError', 'save_registry', 'list_users', 'get_user',
           'uid_for_token', 'create_user', 'delete_user', 'rename_user', 'set_current', 'current_uid',
           'user_dir', 'user_file', 'current_file', 'user_backups_dir', 'user_lock',
           'ensure_skeleton', 'migrate_legacy']

USERS_DIR = DATA_DIR / "users"
REGISTRY_FILE = USERS_DIR / "users.json"
DEFAULT_UID = "u_default"                      # 旧单机数据迁移归到这个用户
# 用户私有的数据文件名（共享数据不在这里）
# FEAT-02：weakness.json（弱点画像缓存）与 weakness_log.json（任务完成事件）——派生数据，可重建
# R8 WP5（P1-10/B-01）：quiz_attempts.json（小测记录，真值入备份）+ dict_feedback.json（查词反馈，私有）
PRIVATE_FILES = ("progress.json", "reviews.json", "chats.json", "mistakes.json",
                 "custom_agents.json", "weakness.json", "weakness_log.json",
                 "quiz_attempts.json", "dict_feedback.json")

_tls = threading.local()
_locks = {}
_locks_guard = threading.Lock()
# R8 WP5（P1-10/B-01）：注册表读-改-写全局锁——ThreadingHTTPServer 每请求一线程，
# 并发创建/删除/改名用户时旧实现会互相覆盖 users.json（丢账号）。
# 所有触及注册表的写路径必须在锁内完成「读→改→写」整段。
REGISTRY_LOCK = threading.Lock()
# Windows 上杀毒/索引进程可能短暂锁住刚替换的 users.json（PermissionError）——
# 原子写失败时短退避重试（3~5 次、20~80ms），仍失败则抛给调用方。
_SAVE_RETRIES = 4
_SAVE_RETRY_SECONDS = 0.06


class RegistryCorruptError(Exception):
    """users.json 注册表损坏——启动时应拒绝服务（数据归属不明），而不是静默重建。"""


class UsernameTakenError(ValueError):
    """FIX-09：用户名已被占用（查重忽略大小写/首尾空白）——路由层映射为 400 USERNAME_TAKEN。"""


# ------------------------------------------------------------------
# 注册表读写
# ------------------------------------------------------------------
def _load_registry():
    """读注册表；不存在 → None；损坏 → RegistryCorruptError（拒绝静默覆盖）。"""
    if not REGISTRY_FILE.exists():
        return None
    try:
        d = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        raise RegistryCorruptError(f"users.json 无法解析：{e}")
    if not isinstance(d, dict) or not isinstance(d.get("users"), list):
        raise RegistryCorruptError("users.json 结构不合法（缺 users 数组）")
    return d


def save_registry(reg):
    """原子写注册表；Windows 文件被短暂占用（AV/索引）时短退避重试。
    注意：调用方若在做「读-改-写」，必须已持有 REGISTRY_LOCK（见 create/delete/rename）。"""
    last = None
    for i in range(_SAVE_RETRIES):
        try:
            write_json_atomic(REGISTRY_FILE, reg)
            return
        except PermissionError as e:
            last = e
            time.sleep(_SAVE_RETRY_SECONDS * (i + 1))
    raise last


def list_users():
    """用户清单（不含 token——列表接口不暴露凭证）。损坏抛 RegistryCorruptError。"""
    reg = _load_registry()
    if reg is None:
        return []
    out = []
    for u in reg["users"]:
        if not isinstance(u, dict):
            continue
        out.append({"id": u.get("id"), "name": u.get("name"),
                    "createdAt": u.get("createdAt"), "isDefault": u.get("id") == DEFAULT_UID})
    return out


def get_user(uid):
    reg = _load_registry()
    if reg is None:
        return None
    return next((u for u in reg["users"] if u.get("id") == uid), None)


def uid_for_token(token):
    """token → uid；不存在/为空 → None。"""
    token = (token or "").strip()
    if not token:
        return None
    reg = _load_registry()
    if reg is None:
        return None
    return next((u.get("id") for u in reg["users"]
                 if isinstance(u, dict) and u.get("token") == token), None)


def create_user(name):
    """新建用户：校验名字 → 生成 id/token → 建目录+骨架 → 写注册表。返回 {id,name,token}。
    FIX-09：重名拒绝（忽略大小写/首尾空白）→ UsernameTakenError。"""
    name = str(name or "").strip()
    if not name or len(name) > 20:
        raise ValueError("name 须为 1~20 个字符")
    # R8 WP5（P1-10）：锁内完成 读→查重→生成→写注册表→建目录 整段；
    # 目录创建失败时回滚注册表条目，不产生「注册表有、目录无」的半状态。
    with REGISTRY_LOCK:
        reg = _load_registry()
        if reg is None:
            reg = {"schemaVersion": 1, "users": []}
        if any(str(u.get("name") or "").strip().lower() == name.lower() for u in reg["users"]):
            raise UsernameTakenError("用户名已存在，请换一个")
        for _ in range(8):
            uid = "u_" + secrets.token_hex(3)
            if not any(u.get("id") == uid for u in reg["users"]):
                break
        else:
            raise RuntimeError("无法生成不重复的用户 id")
        rec = {"id": uid, "name": name, "token": secrets.token_urlsafe(24),
               "createdAt": time.strftime("%Y-%m-%d %H:%M:%S")}
        reg["users"].append(rec)
        try:
            ensure_skeleton(uid)
        except OSError:
            # 目录/骨架创建失败 → 回滚注册表，不留孤儿条目
            reg["users"] = [u for u in reg["users"] if u.get("id") != uid]
            save_registry(reg)
            raise
        save_registry(reg)
    return {"id": uid, "name": name, "token": rec["token"]}


def delete_user(uid):
    """删除用户：先删 data/users/<uid>/ 整目录，成功后再落注册表。不存在 → False。
    M-2 修复：旧顺序先改注册表再 rmtree，目录删除失败（Windows 文件占用常见）
    会留下「注册表已删、数据目录还在」的孤儿目录且重试得 404。现在 rmtree 抛
    OSError 时注册表未动，调用方可重试。"""
    # R8 WP5（P1-10）：锁内整段（rmtree 失败 → 注册表未动，调用方可重试）
    with REGISTRY_LOCK:
        reg = _load_registry()
        if reg is None:
            return False
        if not any(u.get("id") == uid for u in reg["users"]):
            return False
        d = USERS_DIR / uid
        if d.exists():
            shutil.rmtree(d)          # 失败 → 抛 OSError，注册表未动，调用方可重试
        reg["users"] = [u for u in reg["users"] if u.get("id") != uid]
        save_registry(reg)
    return True


def rename_user(uid, name):
    """FIX-09：改名。返回 "ok" / "not_found" / "taken"；名字非法（1~20 字外）→ ValueError。
    查重忽略大小写/首尾空白，且不与自身比较（改回原名/自身允许）。"""
    name = str(name or "").strip()
    if not (1 <= len(name) <= 20):
        raise ValueError("name 须为 1~20 个字符")
    # R8 WP5（P1-10）：锁内查重+写入，防并发改名互相覆盖
    with REGISTRY_LOCK:
        reg = _load_registry()
        if reg is None:
            return "not_found"
        if any(u.get("id") != uid and str(u.get("name") or "").strip().lower() == name.lower()
               for u in reg["users"]):
            return "taken"
        u = next((x for x in reg["users"] if x.get("id") == uid), None)
        if not u:
            return "not_found"
        u["name"] = name
        save_registry(reg)
    return "ok"


# ------------------------------------------------------------------
# 请求线程内的身份解析（server.py 分发入口调用）
# ------------------------------------------------------------------
def set_current(uid):
    _tls.uid = uid


def current_uid():
    """当前线程的用户；未设置 → 回退 u_default（启动任务/直接 import 测试的兜底口径）。"""
    return getattr(_tls, "uid", None) or DEFAULT_UID


def user_dir(uid=None):
    d = USERS_DIR / (uid or current_uid())
    d.mkdir(parents=True, exist_ok=True)
    return d


def user_file(name, uid=None):
    return user_dir(uid) / name


def current_file(name):
    """当前线程用户的私有数据文件路径。"""
    return user_file(name, current_uid())


def user_backups_dir():
    d = user_dir() / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def user_lock(name):
    """按 (uid, 文件名) 取锁——不同用户互不串行，同一用户同文件串行。"""
    key = (current_uid(), name)
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


# ------------------------------------------------------------------
# 骨架与迁移
# ------------------------------------------------------------------
def ensure_skeleton(uid):
    """为新用户（或迁移后的用户）补齐私有文件骨架；已存在的文件不动。"""
    d = user_dir(uid)
    if not (d / "progress.json").exists():
        write_json_atomic(d / "progress.json",
                          {"day": {"mins": 0, "rounds": 0, "sets": 0, "reviewed": 0,
                                   "listen_rounds": 0, "date": time.strftime("%Y-%m-%d"),
                                   "activity": ""},
                           "mins": 0, "sets": 0, "rounds": 0})
    if not (d / "reviews.json").exists():
        write_json_atomic(d / "reviews.json", {})
    if not (d / "chats.json").exists():
        write_json_atomic(d / "chats.json", {"schemaVersion": 1, "chats": []})
    if not (d / "mistakes.json").exists():
        write_json_atomic(d / "mistakes.json", {"items": []})
    if not (d / "custom_agents.json").exists():
        write_json_atomic(d / "custom_agents.json", {"schemaVersion": 1, "scenes": []})
    # R8 WP5：小测记录骨架（写入方为学习工作台，R8 后续接入）
    if not (d / "quiz_attempts.json").exists():
        write_json_atomic(d / "quiz_attempts.json", {"schemaVersion": 1, "attempts": []})
    # R8 WP5：查词反馈骨架（define/feedback 路由已有读写，这里只补新用户骨架）
    if not (d / "dict_feedback.json").exists():
        write_json_atomic(d / "dict_feedback.json", {"entries": []})


def migrate_legacy():
    """一次性迁移（MU-2）：首次启动把 data/ 下 5 个私有 JSON 搬到 data/users/u_default/。
    已存在 users.json → 不做任何事（返回 []）；注册表损坏 → 抛 RegistryCorruptError。
    返回搬过的文件名列表（供启动日志）。"""
    if REGISTRY_FILE.exists():
        _load_registry()   # 只做损坏校验（损坏即抛，拒绝启动）
        return []
    USERS_DIR.mkdir(parents=True, exist_ok=True)
    d = user_dir(DEFAULT_UID)
    moved = []
    for name in PRIVATE_FILES:
        src = DATA_DIR / name
        if src.exists():
            shutil.move(str(src), str(d / name))
            moved.append(name)
    save_registry({"schemaVersion": 1,
                   "users": [{"id": DEFAULT_UID, "name": "默认用户",
                              "token": secrets.token_urlsafe(24),
                              "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "migratedFrom": "legacy"}]})
    ensure_skeleton(DEFAULT_UID)
    return moved