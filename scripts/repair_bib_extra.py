#!/usr/bin/env python3
"""修复 bib_data 嵌套 extra 子对象 (2026-12-20).

背景: 外部导入脚本把 year/publisher 等书目字段写成 bib_data.extra 对象,
顶层缺 year → docs/query --year / search --year 筛不到 (考据书架 33 篇)。
修复: 用 bib_utils.normalize_bib_data 把 extra 键并入顶层 (已有非空值不覆盖),
     删除 extra; 其余顶层键 (含 text_pages/meta_title 等外来键) 原样保留。
写库前自动备份 xsf.db 为 xsf.db.bak-<时间戳>; 幂等.

用法:
    .venv/bin/python scripts/repair_bib_extra.py --dry-run
    .venv/bin/python scripts/repair_bib_extra.py            # 写库 (自动备份)
    .venv/bin/python scripts/repair_bib_extra.py -c 考据
"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from xsf.env import load_env  # noqa: E402
load_env()
from xsf.config import list_collections, get_db_path  # noqa: E402
from xsf.db import get_conn  # noqa: E402
from xsf.bib_utils import normalize_bib_data  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--collection", help="只处理指定书架 (默认全部)")
    ap.add_argument("--dry-run", action="store_true", help="只报告不写库")
    args = ap.parse_args()

    colls = [args.collection] if args.collection else list_collections()
    total = 0
    for coll in colls:
        try:
            db_path = get_db_path(coll)
        except Exception:
            continue
        if not Path(db_path).exists():
            continue
        conn = get_conn(coll)
        try:
            rows = conn.execute(
                "SELECT id, cite_key, bib_data FROM documents "
                "WHERE bib_data IS NOT NULL AND bib_data != ''").fetchall()
            todo = []
            for r in rows:
                try:
                    d = json.loads(r["bib_data"])
                except (ValueError, TypeError):
                    continue
                if not (isinstance(d, dict) and isinstance(d.get("extra"), dict)):
                    continue
                nd = normalize_bib_data(dict(d))
                added = sorted(k for k in nd if k not in d)
                todo.append((r["id"], r["cite_key"] or "", added, nd))
            if not todo:
                continue
            print(f"[{coll}] 待修 {len(todo)} 篇")
            for doc_id, ck, added, nd in todo:
                print(f"  id={doc_id} {ck} +{','.join(added) or '(无新增键)'}")
            if args.dry_run:
                total += len(todo)
                continue
            backup = Path(str(db_path) + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
            shutil.copy2(db_path, backup)
            print(f"[{coll}] 备份: {backup}")
            for doc_id, _ck, _added, nd in todo:
                conn.execute(
                    "UPDATE documents SET bib_data = ? WHERE id = ?",
                    (json.dumps(nd, ensure_ascii=False), doc_id))
            conn.commit()
            total += len(todo)
        finally:
            conn.close()
    print(("DRY-RUN " if args.dry_run else "") + f"合计 {total} 篇")


if __name__ == "__main__":
    main()
