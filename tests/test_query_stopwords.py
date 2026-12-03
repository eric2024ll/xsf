"""X-6 查询脚手架停用词自测 (2026-12-03)。

直接运行: python tests/test_query_stopwords.py
也可被 pytest 收集。

覆盖: 多 token 查询剔除脚手架词 (relaxation 逐词报告) / 单 token 不过滤 /
门类词 (风俗/记载) 不受表影响 / 空查询。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix='xsf_stop_')
os.environ['XSF_DATA'] = _TMP
os.environ['XSF_COLLECTIONS_DIR'] = os.path.join(_TMP, 'collections')
os.environ['XSF_SCAN_INTERVAL'] = '3600'

from xsf.search import _fts_plan_parts  # noqa: E402


def _tokens_in_plan(parts, like_groups):
    toks = set()
    for p in parts:
        toks.update(w for w in __import__('re').findall(r'"([^"]+)"', p))
    for g in like_groups:
        toks.update(g)
    return toks


def main():
    # 1. 自然语言句: 脚手架词被剔除且逐词记 relaxation
    parts, likes, relax = _fts_plan_parts('查找关于书院或义学的记载')
    dropped = {r['token'] for r in relax if r['step'] == 'stopword_dropped'}
    assert {'查找', '关于', '或', '的'} <= dropped, f"dropped={dropped}"
    toks = _tokens_in_plan(parts, likes)
    assert '书院' in toks and '义学' in toks, f"toks={toks}"
    assert '查找' not in toks and '关于' not in toks
    print('1. 多 token 剔除脚手架 + relaxation 报告 ok')

    # 2. 单 token 查询不受影响
    parts, likes, relax = _fts_plan_parts('盐')
    assert not [r for r in relax if r['step'] == 'stopword_dropped']
    print('2. 单 token 不过滤 ok')

    # 3. 门类/体例词不入表: 记载/风俗 仍参与检索
    parts, likes, relax = _fts_plan_parts('关于风俗的记载')
    dropped = {r['token'] for r in relax if r['step'] == 'stopword_dropped'}
    toks = _tokens_in_plan(parts, likes)
    assert '风俗' in toks and '记载' in toks, f"toks={toks}"
    assert '风俗' not in dropped and '记载' not in dropped
    print('3. 门类/体例词不受表影响 ok')

    # 4. 全部 token 都是停用词时: 保底不过滤 (kept 为空则不剔除)
    parts, likes, relax = _fts_plan_parts('或 的 与')
    toks = _tokens_in_plan(parts, likes)
    assert toks, f"全停用词查询被清空: toks={toks}"
    print('4. 全停用词查询保底 ok')


if __name__ == '__main__':
    main()
    print('all ok')
