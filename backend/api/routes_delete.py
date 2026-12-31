"""阶段 B1：DELETE 路由（原 server.py _dispatch_delete 的分支逐段迁移，逻辑零改动）。

dispatch_delete(self, path) 由 server.py 外壳调用；准入与 token 校验在外壳完成。
"""

import urllib.parse
import re
import json
import time
import sys
import os
import mimetypes
import shutil
import hashlib
import datetime
import difflib
import threading
import uuid
import tempfile
from pathlib import Path

# server.py 已把 backend/ 加入 sys.path（脚本式/包式运行皆可），按平级模块导入
from common import MODELS_DIR, write_json_atomic, safe_unlink  # noqa: F401,F403
from users import RegistryCorruptError, uid_for_token, delete_user, get_user, DEFAULT_UID, current_file, user_lock  # noqa: F401,F403
from store import load_reviews, backup_daily, load_chats, load_custom, load_lesson_runs  # noqa: F401,F403
from models import MODELS, STT_FW_NAMES, stt_dir, stt_legacy_path, model_local_path, llm_model_in_use  # noqa: F401,F403



def _delete_reviews_item(self, path):
    # FIX-11（FIX-03 改动 A）：生词本「已掌握」联动 SRS——
    # DELETE /api/reviews/{word}：从 reviews.json 删除该词（大小写不敏感），
    # 该词回到「新词」池，GET /api/reviews/queue 会重新给出它
    word = urllib.parse.unquote(path.split("/")[-1]).strip().lower()
    if not word:
        return self.send_json({"error": "缺少词", "code": "INVALID_FIELD", "field": "word"}, 400)
    try:
        with user_lock("reviews.json"):
            data = load_reviews()
            key = next((k for k in data if k.lower() == word), None)
            if key is None:
                return self.send_json({"error": "词不在复习表中", "code": "NOT_FOUND"}, 404)
            del data[key]
            # FIX-12：每日首次写入前备份 reviews.json（留 7 天）
            backup_daily("reviews", current_file("reviews.json"))
            write_json_atomic(current_file("reviews.json"), data)
        return self.send_json({"ok": True, "removed": key})
    except Exception as e:
        return self.send_json({"error": str(e), "code": "INTERNAL"}, 500)

def _delete_chats_item(self, path):
    # FEAT-02：删除一条会话归档（data/chats.json）
    cid = urllib.parse.unquote(path.split("/")[-1])
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", cid):
        return self.send_json({"error": "非法的归档 id", "code": "INVALID_FIELD", "field": "id"}, 400)
    try:
        with user_lock("chats.json"):
            d = load_chats()
            idx = next((i for i, c in enumerate(d["chats"]) if c.get("id") == cid), None)
            if idx is None:
                return self.send_json({"error": f"找不到归档 {cid}", "code": "NOT_FOUND"}, 404)
            del d["chats"][idx]
            write_json_atomic(current_file("chats.json"), d)
        return self.send_json({"ok": True, "removed": cid})
    except Exception as e:
        return self.send_json({"error": str(e), "code": "INTERNAL"}, 500)

def _delete_model(self, path):
    mid = urllib.parse.unquote(path.split("/")[-1])
    m = next((x for x in MODELS if x["id"] == mid), None)
    if not m:
        return self.send_json({"error": "model not found", "code": "NOT_FOUND"}, 404)
    # 2026-12-31（P2-7 连带）：正在下载的模型不许删——下载线程还在往这个路径写 .part
    from download_manager import DOWNLOAD_MGR
    if DOWNLOAD_MGR.is_active(mid):
        return self.send_json({"error": "该模型正在下载中，请先取消下载再删除",
                               "code": "DOWNLOAD_IN_PROGRESS"}, 409)
    # 删除本地文件（按 kind 分目录），并清理配套 .onnx.json / .part
    # 注意顺序：配套文件要在主文件删除【之前】判断——主文件删掉后
    # exists() 恒为 False，旧写法里 .onnx.json 清理分支永远进不去（死代码）
    dest = model_local_path(mid)
    if dest:
        # FIX-15：正被 llama-server 加载的模型不许删（热删 mmap 文件会崩进程）
        if llm_model_in_use(mid):
            return self.send_json({"error": "该模型正被使用（LLM_MODEL 指向此文件），请先切换模型再删除",
                                   "code": "MODEL_IN_USE"}, 409)
        # BE-10：先删主文件、再删配套文件——主文件删失败时立即 500 且配套文件
        # 原封未动，不再产生「配套已删、主文件还在」的半死状态；反过来主文件
        # 已删而配套删除失败只是孤儿 json（重新下载会覆盖），可恢复。
        if dest.exists():
            # FIX-15：删除失败不得报 ok:true（原 safe_unlink 静默吞 OSError，
            # 文件被占用时照样返回「已删除」）。失败 → 明确 500。
            try:
                dest.unlink()
            except OSError as e:
                return self.send_json({"error": f"删除模型文件失败：{e}（文件可能被占用）",
                                       "code": "DELETE_FAILED"}, 500)
            if dest.exists():
                return self.send_json({"error": "删除后文件仍存在，请检查磁盘/权限",
                                       "code": "DELETE_FAILED"}, 500)
        json_dest = dest.with_suffix(".onnx.json")
        if json_dest.exists():
            safe_unlink(json_dest)
        part = dest.with_suffix(dest.suffix + ".part")
        if part.exists():
            safe_unlink(part)
    # STT 清理（评审BUG-04）：新目录布局 + 旧官方目录 + 旧版 ggml 文件一并清
    if m["kind"] == "stt":
        targets = [stt_dir(mid)]
        fw = STT_FW_NAMES.get(mid)
        if fw:
            targets.append(MODELS_DIR / "stt" / fw)
        legacy = stt_legacy_path(mid)
        if legacy:
            targets.append(legacy)
        for p in targets:
            try:
                if p.is_dir():
                    shutil.rmtree(p)
                elif p.exists():
                    p.unlink()
            except Exception as e:
                # FIX-15：删不掉也要如实报错，不返回 ok:true
                return self.send_json({"error": f"删除模型文件失败：{e}（文件可能被占用）",
                                       "code": "DELETE_FAILED"}, 500)
    # 2026-12-31（P2-7）：删除成功 → 联动清理
    #  ① STT/TTS 的内存模型缓存 + 预热状态（否则 /api/health 还报 ready、话筒还显示旧模型可用）
    #  ② downloads.json 里该模型的下载记录（原来删了模型还留着 done 记录）
    if m["kind"] in ("stt", "tts"):
        try:
            import ai as _ai
            _ai.reset_warm(m["kind"])
        except Exception as e:
            print(f"[models] 删除后重置 {m['kind']} 预热状态失败（不影响删除）：{e}")
    try:
        DOWNLOAD_MGR.forget(mid)
    except Exception as e:
        print(f"[models] 删除后清理下载记录失败（不影响删除）：{e}")
    return self.send_json({"ok": True, "deleted": mid})

def _delete_custom_scene(self, path):
    # FEAT-08：删除自定义场景 —— DELETE /api/custom/scene/{id}（2026-12-29：角色概念移除，只剩 scene）
    m = re.fullmatch(r"/api/custom/(scene)/([^/]+)", path)
    kind, cid = m.group(1), urllib.parse.unquote(m.group(2))
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,32}", cid):
        return self.send_json({"error": "非法的 id", "code": "INVALID_FIELD", "field": "id"}, 400)
    try:
        with user_lock("custom_agents.json"):
            d = load_custom()
            lst = d["scenes"]
            idx = next((i for i, x in enumerate(lst) if x.get("id") == cid), None)
            if idx is None:
                return self.send_json({"error": f"找不到自定义{kind} {cid}", "code": "NOT_FOUND"}, 404)
            del lst[idx]
            backup_daily("custom", current_file("custom_agents.json"))
            write_json_atomic(current_file("custom_agents.json"), d)
    except Exception as e:
        return self.send_json({"error": f"删除失败：{e}", "code": "INTERNAL"}, 500)
    return self.send_json({"ok": True, "removed": cid})

def _delete_user(self, path, raw=b""):
    # MU-1：删除用户 —— DELETE /api/users/{id}；须已登录（任意有效 token），
    # 不许删自己正在登录的用户；注册表损坏 → 500
    # FIX-09：① 默认用户不可删（403 FORBIDDEN）② 删除他人必须 body 带
    # {"confirmName":"<原始name>"} 且完全一致（400 CONFIRM_REQUIRED）
    m = re.fullmatch(r"/api/users/([^/]+)", path)
    uid = uid_for_token(self.headers.get("X-User-Token") or "")
    if not uid:
        return self.send_json({"error": "请先登录后再删除用户", "code": "NOT_LOGIN"}, 401)
    target = urllib.parse.unquote(m.group(1))
    if target == uid:
        return self.send_json({"error": "不能删除当前登录的用户自己",
                               "code": "INVALID_FIELD", "field": "userId"}, 400)
    rec = get_user(target)
    if not rec:
        return self.send_json({"error": f"用户不存在：{target}", "code": "NOT_FOUND"}, 404)
    if target == DEFAULT_UID or rec.get("id") == DEFAULT_UID:
        return self.send_json({"error": "默认用户不可删除", "code": "FORBIDDEN", "field": "userId"}, 403)
    payload = {}
    if raw.strip():
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            payload = {}
    if not isinstance(payload, dict) or payload.get("confirmName") != rec.get("name"):
        return self.send_json({"error": "请输入要删除用户的完整用户名以确认",
                               "code": "CONFIRM_REQUIRED", "field": "confirmName"}, 400)
    try:
        ok = delete_user(target)
    except RegistryCorruptError as e:
        return self.send_json({"error": f"用户注册表损坏：{e}", "code": "REGISTRY_CORRUPT"}, 500)
    if not ok:
        return self.send_json({"error": f"用户不存在：{target}", "code": "NOT_FOUND"}, 404)
    return self.send_json({"ok": True, "removed": target})


def _delete_lesson_run(self, path):
    # FEAT-01：删除单条课时记录 —— DELETE /api/lesson-runs/{id}
    rid = urllib.parse.unquote(path.split("/")[-1])
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", rid):
        return self.send_json({"error": "非法的 id", "code": "INVALID_FIELD", "field": "id"}, 400)
    try:
        with user_lock("lesson_runs.json"):
            d = load_lesson_runs()
            idx = next((i for i, x in enumerate(d["runs"]) if x.get("id") == rid), None)
            if idx is None:
                return self.send_json({"error": f"找不到课时记录 {rid}", "code": "NOT_FOUND"}, 404)
            del d["runs"][idx]
            write_json_atomic(current_file("lesson_runs.json"), d)
    except Exception as e:
        return self.send_json({"error": f"删除失败：{e}", "code": "INTERNAL"}, 500)
    return self.send_json({"ok": True, "removed": rid})


def dispatch_delete(self, path, raw=b""):
    """按序分发（与原 _dispatch_delete 的 if 链顺序一致）。raw 为已读取的请求体（FIX-09 confirmName）。"""
    # FIX-11（FIX-03 改动 A）：生词本「已掌握」联动 SRS——
    # DELETE /api/reviews/{word}：从 reviews.json 删除该词（大小写不敏感），
    # 该词回到「新词」池，GET /api/reviews/queue 会重新给出它
    if path.startswith("/api/reviews/"):
        return _delete_reviews_item(self, path)
    # FEAT-01：删除单条课时记录（/api/lesson-runs/{id}）
    if path.startswith("/api/lesson-runs/"):
        return _delete_lesson_run(self, path)
    # FEAT-02：删除一条会话归档（data/chats.json）
    if path.startswith("/api/chats/"):
        return _delete_chats_item(self, path)
    # P2-3 模型库删除接口：DELETE /api/models/{id} 删除本地模型文件
    if path.startswith("/api/models/"):
        return _delete_model(self, path)
    # FEAT-08：删除自定义场景（2026-12-29：角色概念移除，只剩 scene）
    m = re.fullmatch(r"/api/custom/(scene)/([^/]+)", path)
    if m:
        return _delete_custom_scene(self, path)
    # MU-1：删除用户（不许删自己正在登录的用户；注册表损坏 → 500）
    m = re.fullmatch(r"/api/users/([^/]+)", path)
    if m:
        return _delete_user(self, path, raw)
    return self.send_json({"error": "not found", "code": "NOT_FOUND"}, 404)
