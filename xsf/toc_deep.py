"""目录树深度检索 (PageIndex 思路 P3, 2026-12-02)。

对「语义指向某章节、但查询词不在章节名里」的查询, 把候选文献的目录树
(只给 title/path/页码范围, 不给正文) 交给 LLM 选节点, 选中节点再走
L1 的范围加权。

与 PageIndex 的差异: 不做「前置路由」(先选节点再检索会掉召回, 见
arXiv 2610.10170); 这里只对已召回文献补充结构信号, 全库检索照旧。
"""

import json
import re

from . import llm

_SYSTEM = """\
你是文献检索的结构路由器。给定一个查询和若干候选文献的目录树
(每行: 节点ID|章节路径|页码范围), 选出最可能包含答案的节点。

规则:
- 只选与查询语义直接相关的节点; 宁缺勿滥, 最多 6 个。
- 优先选最深的、范围最具体的节点; 父章节只在查询确实覆盖整章时选。
- 不确定就少选或不选, 不要凑数。

只输出 JSON: {"picks":[{"doc":123,"nodes":[45,46]}]}"""


def _tree_text(conn, docs: list, max_nodes: int = 25) -> tuple[str, dict]:
    """渲染候选树文本; 返回 (text, {doc_id: [node_id...]})。

    docs: [{'doc_id': int, 'title': str}]。每篇最多 max_nodes 个节点,
    优先保留有页码的深节点 (叶子优先)。
    """
    lines, valid = [], {}
    for d in docs:
        did = d['doc_id']
        nodes = conn.execute(
            "SELECT id, label, path, start_page, end_page, depth "
            "FROM doc_toc_nodes WHERE doc_id = ? "
            "ORDER BY depth DESC, start_page LIMIT ?", (did, max_nodes)
        ).fetchall()
        if not nodes:
            continue
        valid[did] = [n['id'] for n in nodes]
        lines.append(f'doc#{did} {d.get("title") or ""}')
        for n in nodes:
            span = (f"{n['start_page']}-{n['end_page'] or n['start_page']}"
                    if n['start_page'] else "?")
            lines.append(f"  {n['id']}|{n['path'] or n['label']}|{span}")
    return '\n'.join(lines), valid


def deep_pick(conn, query: str, docs: list, provider_id: str = None,
              max_docs: int = 8, max_nodes: int = 25) -> dict:
    """LLM 在候选目录树上选节点; 返回 {doc_id: [node_id]}。

    失败 (未配置/超时/JSON 坏) 返回 {}, 不影响主检索。
    """
    if not docs:
        return {}
    text, valid = _tree_text(conn, docs[:max_docs], max_nodes)
    if not text:
        return {}
    user = f"查询: {query}\n\n候选目录树:\n{text}"
    try:
        content, _ = llm.chat(
            [{'role': 'system', 'content': _SYSTEM},
             {'role': 'user', 'content': user}],
            provider_id=provider_id, max_tokens=400, timeout=60)
    except Exception:
        return {}
    picks = _parse_picks(content)
    out = {}
    for p in picks:
        did = p.get('doc')
        if did not in valid:
            continue
        keep = [n for n in (p.get('nodes') or [])
                if isinstance(n, int) and n in valid[did]]
        if keep:
            out[did] = keep[:8]
    return out


def _parse_picks(text: str) -> list:
    """容错解析 {"picks":[...]} (裸 JSON / 围栏 / 前后杂文)。"""
    t = (text or '').strip()
    m = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', t, re.S)
    if m:
        t = m.group(1)
    m = re.search(r'\{.*\}', t, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            if isinstance(d, dict) and isinstance(d.get('picks'), list):
                return d['picks']
        except (ValueError, TypeError):
            pass
    # 退化: 直接是一个数组
    m = re.search(r'\[.*\]', t, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            if isinstance(d, list):
                return d
        except (ValueError, TypeError):
            pass
    return []