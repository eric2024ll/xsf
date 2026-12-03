"""X-8 召回语义弱 AND 自测 (2026-12-03)。

直接运行: python tests/test_weak_and.py
也可被 pytest 收集。

覆盖: 并集召回 (≥1 词即入, 补回跨块/单词漏检) / tok_n 计数与排序 /
IDF 自动停用 (高频词剔除+relaxation 报告, 全高频保底) / block_cooc
强通道仍在前。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix='xsf_weak_')
os.environ['XSF_DATA'] = _TMP
os.environ['XSF_COLLECTIONS_DIR'] = os.path.join(_TMP, 'collections')
os.environ['XSF_SCAN_INTERVAL'] = '3600'

from xsf.db import init_db, get_conn  # noqa: E402
from xsf.search import search_grouped  # noqa: E402


def _seed():
    init_db('weaktest')
    conn = get_conn('weaktest')
    # 文档级弱 AND 题材: 盐业/贸易 分块分布
    # doc1 只有盐业; doc2 两词; doc3 只有贸易
    conn.execute(
        "INSERT INTO documents (id, filename, title, cite_key, page_count) "
        "VALUES (1, 'a.pdf', '盐业志', 'k1', 1)")
    conn.execute(
        "INSERT INTO documents (id, filename, title, cite_key, page_count) "
        "VALUES (2, 'b.pdf', '盐贸志', 'k2', 2)")
    conn.execute(
        "INSERT INTO documents (id, filename, title, cite_key, page_count) "
        "VALUES (3, 'c.pdf', '贸易志', 'k3', 1)")
    rows = [
        (1, 1, 1, '盐业 盐业', '本境盐业颇旺'),
        (2, 1, 1, '盐业 盐业 贸易 贸易', '盐业与贸易俱盛'),
        (2, 2, 1, '贸易 贸易', '贸易之利最厚'),
        (3, 1, 1, '贸易 贸易', '本境贸易通外埠'),
    ]
    for r in rows:
        conn.execute(
            "INSERT INTO blocks_fts (doc_id, page_num, block_num, text, raw) "
            "VALUES (?, ?, ?, ?, ?)", r)
    # IDF 题材: 12 篇都含「本境」(高频), 2 篇含「马赫坡」(稀有)
    for i in range(4, 16):
        conn.execute(
            "INSERT INTO documents (id, filename, title, cite_key, "
            "page_count) VALUES (?, ?, ?, ?, 1)",
            (i, f'd{i}.pdf', f'志{i}', f'kd{i}'))
        raw = '本境 村落 十二' if i < 14 else '本境 马赫坡 社众'
        conn.execute(
            "INSERT INTO blocks_fts (doc_id, page_num, block_num, text, raw) "
            "VALUES (?, 1, 1, ?, ?)", (i, raw, raw))
    conn.commit()
    return conn


def main():
    _seed()

    # 1. 弱 AND 并集: 盐业 贸易 → 3 篇全入池 (旧交集只回 doc2)
    r = search_grouped('盐业 贸易', 'weaktest')
    ids = {g['doc_id']: g for g in r['groups']}
    assert {1, 2, 3} <= set(ids), f"并集缺篇: {set(ids)}"
    assert ids[2].get('tok_n') == 2, f"doc2 tok_n={ids[2].get('tok_n')}"
    assert ids[1].get('tok_n') == 1 and ids[3].get('tok_n') == 1
    # block_cooc (同块共现) 仍是最前
    assert ids[2]['channels'] == ['block_cooc']
    # doc_cooc 组内 tok_n 降序
    doc_cooc = [g for g in r['groups'] if g['channels'] == ['doc_cooc']]
    tn = [g['tok_n'] for g in doc_cooc]
    assert tn == sorted(tn, reverse=True), f"tok_n 未降序: {tn}"
    print('1. 弱 AND 并集 + tok_n 排序 ok')

    # 2. IDF 自动停用: 本境 (12/15 > 0.3) 被剔, 马赫坡 保留
    r2 = search_grouped('本境 马赫坡', 'weaktest')
    relax = [x for x in r2['relaxation'] if x['step'] == 'stopword_idf']
    assert any(x['token'] == '本境' for x in relax), f"IDF 未剔本境: {relax}"
    got = {g['doc_id'] for g in r2['groups']}
    assert got <= {14, 15}, f"高频词污染池: {got}"
    print('2. IDF 自动停用 + 池不受高频词污染 ok')

    # 3. 全高频查询保底: 取 df 最小的词
    r3 = search_grouped('本境 村落', 'weaktest')
    got3 = {g['doc_id'] for g in r3['groups']}
    assert got3, '全高频查询保底失败 (空池)'
    assert any(x['step'] == 'stopword_idf'
               for x in r3['relaxation']), '保底查询未记 IDF 剔除'
    print('3. 全高频查询保底 ok')


if __name__ == '__main__':
    main()
    print('all ok')
