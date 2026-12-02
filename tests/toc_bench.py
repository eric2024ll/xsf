"""目录树通道召回基准 (2026-12-02 PageIndex 思路 P1)。

用法:
    XSF_DATA=... python tests/toc_bench.py [书架] [样本数]

构造: 取 doc_toc_nodes 的节点 label 作查询, 期望命中该节点所属文献。
分两组:
  - all:   全部抽样节点 (label 可能也出现在正文, L0 本就能中)
  - only:  正文 lines 不含该 label 的节点 (目录通道的独占增益)

指标: hit@10 (期望文献出现在前 10 组) / MRR / 全量命中率。
对比: L1 (目录通道开) vs L0 (monkey-patch _toc_hits 返回空)。
"""

import random
import sys

sys.path.insert(0, '.')

from xsf.config import get_db_path, list_collections  # noqa: E402
from xsf.db import get_conn  # noqa: E402
import xsf.search as search  # noqa: E402


def _pick_nodes(conn, n: int, only_absent: bool) -> list:
    rows = conn.execute(
        "SELECT id, doc_id, label FROM doc_toc_nodes "
        "WHERE length(label) BETWEEN 2 AND 30 "
        "AND start_page IS NOT NULL").fetchall()
    random.shuffle(rows)
    out = []
    for r in rows:
        label = (r['label'] or '').strip()
        if not label:
            continue
        if only_absent:
            hit = conn.execute(
                "SELECT 1 FROM lines WHERE doc_id = ? AND text LIKE ? LIMIT 1",
                (r['doc_id'], f'%{label}%')).fetchone()
            if hit:
                continue
        out.append((r['doc_id'], label))
        if len(out) >= n:
            break
    return out


def _run(collection: str, cases: list, l1: bool) -> dict:
    orig = search._toc_hits
    if not l1:
        search._toc_hits = lambda conn, q, limit=50: {}
    try:
        hit10 = rr = full = 0
        for doc_id, label in cases:
            res = search.search_grouped(label, collection=collection, limit=2000)
            ids = [g['doc_id'] for g in res['groups']]
            if doc_id in ids:
                full += 1
                rank = ids.index(doc_id) + 1
                if rank <= 10:
                    hit10 += 1
                rr += 1.0 / rank
        n = max(1, len(cases))
        return {'n': len(cases), 'hit10': hit10 / n, 'mrr': rr / n,
                'full': full / n}
    finally:
        search._toc_hits = orig


def main():
    coll = sys.argv[1] if len(sys.argv) > 1 else None
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    colls = [coll] if coll else list_collections()
    random.seed(7)
    for c in colls:
        if not get_db_path(c).exists():
            continue
        conn = get_conn(c)
        try:
            have = conn.execute(
                "SELECT COUNT(*) FROM doc_toc_nodes").fetchone()[0]
        except Exception:
            have = 0
        if not have:
            print(f'{c}: 无目录树, 跳过')
            conn.close()
            continue
        absent = _pick_nodes(conn, limit, only_absent=True)
        alln = _pick_nodes(conn, limit, only_absent=False)
        conn.close()
        print(f'── {c}: 树节点 {have}, 抽样 absent={len(absent)} all={len(alln)}')
        for name, cases in (('only(正文无)', absent), ('all', alln)):
            if not cases:
                continue
            l1 = _run(c, cases, l1=True)
            l0 = _run(c, cases, l1=False)
            print(f"  {name:12s} n={l1['n']:2d} "
                  f"hit@10 {l0['hit10']:.0%}→{l1['hit10']:.0%} "
                  f"MRR {l0['mrr']:.2f}→{l1['mrr']:.2f} "
                  f"全量 {l0['full']:.0%}→{l1['full']:.0%}")


if __name__ == '__main__':
    main()