# -*- coding: utf-8 -*-
r"""FIX-08：为隔离测试准备一个数据目录（precommit / 同机多开用，绝不碰真实 data/）。

用法：
  runtime\python\python.exe tools\seed_testdata.py <目标目录> [--token <token>]

做三件事（幂等，已存在的文件不覆盖）：
  1. 复制共享只读数据 vocab/courses/daily_sentences/listening.json 到目标目录；
  2. 建 users/users.json 注册表（默认用户 u_default + 指定 token）；
  3. 建 u_default 的私有数据骨架（progress/reviews/chats/mistakes/custom_agents）。

最后打印一行 JSON：{"dataDir": ..., "uid": ..., "token": ...}，
调用方把 uid/token 以 ST_UID / ST_TOKEN 传给回归脚本即可。
"""
import argparse, json, pathlib, shutil, secrets, sys, time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "data"                       # 真实数据目录（只读源，不写）
SHARED_FILES = ("vocab.json", "courses.json", "daily_sentences.json", "listening.json")
DEFAULT_UID = "u_default"

def seed(dst: pathlib.Path, token: str):
    dst.mkdir(parents=True, exist_ok=True)
    # 1) 共享只读数据
    for name in SHARED_FILES:
        src = SRC / name
        if src.exists() and not (dst / name).exists():
            shutil.copy2(src, dst / name)
    # 2) 用户注册表
    users_dir = dst / "users"
    users_dir.mkdir(parents=True, exist_ok=True)
    reg_file = users_dir / "users.json"
    if not reg_file.exists():
        reg = {"schemaVersion": 1,
               "users": [{"id": DEFAULT_UID, "name": "默认用户", "token": token,
                          # isDefault：verify_p1p2.py 等回归脚本的 _load_user() 按此字段挑默认用户
                          # （缺它会取到 None → 用错 token → 隔离后端 401 NOT_LOGIN）
                          "isDefault": True,
                          "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "seededFor": "precommit"}]}
        reg_file.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    # 3) 私有数据骨架（与 users.ensure_skeleton 同口径）
    d = users_dir / DEFAULT_UID
    d.mkdir(parents=True, exist_ok=True)
    skeletons = {
        "progress.json": {"day": {"mins": 0, "rounds": 0, "sets": 0, "reviewed": 0,
                                  "listen_rounds": 0, "date": time.strftime("%Y-%m-%d"),
                                  "activity": ""},
                          "mins": 0, "sets": 0, "rounds": 0},
        "reviews.json": {},
        "chats.json": {"schemaVersion": 1, "chats": []},
        "mistakes.json": {"items": []},
        "custom_agents.json": {"schemaVersion": 1, "scenes": []},
    }
    for name, obj in skeletons.items():
        p = d / name
        if not p.exists():
            p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"dataDir": str(dst), "uid": DEFAULT_UID, "token": token}, ensure_ascii=False))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("target", help="隔离数据目录（会被创建/填充，绝不写真实 data/）")
    ap.add_argument("--token", default=None, help="默认用户的 token（不指定则随机生成）")
    args = ap.parse_args()
    token = args.token or secrets.token_urlsafe(24)
    seed(pathlib.Path(args.target).resolve(), token)

if __name__ == "__main__":
    main()