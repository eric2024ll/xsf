"""目录树索引 (2026-12-02 PageIndex 思路 P1)。

把目录卡 (doc_cards.kind='toc') 与 PDF 内嵌书签统一成每篇文献一棵树,
落到 doc_toc_nodes + doc_toc_fts。检索侧只用两件事:
节点命中 (章节名可搜) 与页码范围 (范围内块加权)。

页码语义两种, 用 page_kind 区分:
- pdf:     PDF 页 (书签, 与 blocks_fts.page_num 同域, 可直接比较)
- printed: 原书页 (目录卡), 需 documents.page_map 校准才能落到 PDF 页

设计依据见 mem 小书房/design/目录树检索-PageIndex调研.md:
结构只做并行加权, 不做前置路由 (arXiv 2610.10170: 两阶段在 1508 篇时
章节召回掉到 0.17-0.20, 整体 -0.033)。
"""

import json
import re
import sqlite3
from pathlib import Path

from .config import get_collections_dir, resolve_original_path


_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]')


def _clean_label(s) -> str:
    """去控制字符 (PDF 书签常见 NUL) 并 trim; 纯数字/单字标签无检索价值。"""
    t = _CTRL_RE.sub('', str(s or '')).strip()
    if not t or t.isdigit():
        return ''
    return t


def _int_page(v):
    try:
        n = int(v)
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


# ── 解析: 两种来源 → 统一点列表 ────────────────────────

def card_nodes(content_json: str, status: str) -> list:
    """目录卡 content → 节点列表 (parent 用列表下标)。

    节点字段: label/category/page_num/children。缺 page_num 的节点
    仍进索引 (章节名可搜), 但不参与范围加权。
    """
    try:
        c = json.loads(content_json or '{}')
    except (ValueError, TypeError):
        return []
    tree = c.get('tree') or c.get('nodes') or []
    out = []

    def walk(nodes, parent_idx, depth, parents):
        for n in nodes if isinstance(nodes, list) else []:
            if not isinstance(n, dict):
                continue
            kids = n.get('children') or []
            label = _clean_label(n.get('label'))
            if not label:
                walk(kids, parent_idx, depth, parents)
                continue
            cat = str(n.get('category') or '').strip() or None
            idx = len(out)
            out.append({
                'parent': parent_idx,
                'label': label,
                'category': cat,
                'path': ' / '.join(parents + [label]),
                'start_page': _int_page(n.get('page_num')),
                'depth': depth,
                'status': status or 'draft',
            })
            walk(kids, idx, depth + 1, parents + [label])

    walk(tree, None, 0, [])
    return out


def bookmark_nodes(toc: list) -> list:
    """PyMuPDF get_toc(simple=True) 输出 → 节点列表。

    toc: [[level, title, page], ...], level 从 1 开始, page 是 PDF 页。
    """
    out = []
    stack = []          # 当前祖先链的列表下标
    for item in toc or []:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        level, title, page = item[0], item[1], item[2]
        label = _clean_label(title)
        if not label:
            continue
        depth = max(0, int(level) - 1)
        stack = stack[:depth]
        parent = stack[-1] if stack else None
        parents = [out[i]['label'] for i in stack]
        idx = len(out)
        out.append({
            'parent': parent,
            'label': label,
            'category': None,
            'path': ' / '.join(parents + [label]),
            'start_page': _int_page(page),
            'depth': depth,
            'status': 'reviewed',
        })
        stack.append(idx)
    return out


# ── 写库 ──────────────────────────────────────────────

def replace_doc_nodes(conn, doc_id: int, nodes: list,
                      source: str, page_kind: str) -> int:
    """替换某篇某来源的全部节点 (幂等)。返回写入节点数。"""
    conn.execute(
        "DELETE FROM doc_toc_nodes WHERE doc_id = ? AND source = ?",
        (doc_id, source))
    if not nodes:
        return 0
    id_map = {}
    for seq, n in enumerate(nodes):
        cur = conn.execute(
            """INSERT INTO doc_toc_nodes
               (doc_id, parent_id, label, category, path, start_page,
                end_page, page_kind, depth, source, status, seq)
               VALUES (?, NULL, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)""",
            (doc_id, n['label'], n.get('category'), n['path'],
             n.get('start_page'), page_kind, n.get('depth', 0),
             source, n.get('status') or 'draft', seq))
        id_map[seq] = cur.lastrowid
    for seq, n in enumerate(nodes):
        if n.get('parent') is not None:
            conn.execute(
                "UPDATE doc_toc_nodes SET parent_id = ? WHERE id = ?",
                (id_map[n['parent']], id_map[seq]))
    return len(nodes)


def finalize_ranges(conn, doc_id: int, source: str,
                    total_pages: int = None) -> None:
    """按先序 + 层级回填 end_page。

    节点在遇到下一个同级或更高层级节点时闭合; 父节点因此覆盖整棵子树。
    缺 start_page 的节点跳过 (不参与范围); 末尾未闭合节点用书末页收口。
    """
    rows = conn.execute(
        "SELECT id, start_page, depth FROM doc_toc_nodes "
        "WHERE doc_id = ? AND source = ? ORDER BY seq",
        (doc_id, source)).fetchall()
    stack = []          # [(id, depth)]
    last_start = None
    for r in rows:
        start = r['start_page']
        depth = r['depth'] or 0
        if start is not None:
            while stack and stack[-1][1] >= depth:
                nid, _ = stack.pop()
                conn.execute(
                    "UPDATE doc_toc_nodes SET end_page = MAX(?, start_page) "
                    "WHERE id = ?", (start - 1, nid))
            last_start = start
        stack.append((r['id'], depth))
    close_end = max(total_pages or 0, last_start or 0) or None
    if close_end:
        for nid, _ in stack:
            conn.execute(
                "UPDATE doc_toc_nodes "
                "SET end_page = MAX(COALESCE(end_page, ?), start_page) "
                "WHERE id = ?", (close_end, nid))


def rebuild_toc_fts(conn, doc_id: int = None) -> int:
    """重建节点 FTS (label/path/summary)。doc_id 为空则全库。"""
    if doc_id is None:
        conn.execute("DELETE FROM doc_toc_fts")
        rows = conn.execute(
            "SELECT id, doc_id, label, path, summary FROM doc_toc_nodes"
        ).fetchall()
    else:
        conn.execute("DELETE FROM doc_toc_fts WHERE doc_id = ?", (doc_id,))
        rows = conn.execute(
            "SELECT id, doc_id, label, path, summary FROM doc_toc_nodes "
            "WHERE doc_id = ?", (doc_id,)).fetchall()
    conn.executemany(
        "INSERT INTO doc_toc_fts(node_id, doc_id, label, path, summary) "
        "VALUES (?, ?, ?, ?, ?)",
        [(r['id'], r['doc_id'], r['label'], r['path'], r['summary'])
         for r in rows])
    return len(rows)


# ── 全量索引 ──────────────────────────────────────────

def _pdf_path(collection: str, doc_id: int, linked_pdf: str = None):
    if linked_pdf:
        p = resolve_original_path(collection, linked_pdf)
        if p is not None and p.exists():
            return p
    d = get_collections_dir() / collection / 'files' / str(doc_id)
    for name in ('original.pdf', 'original.PDF'):
        p = d / name
        if p.exists():
            return p
    return None


def index_doc(conn, collection: str, doc_id: int,
              bookmarks: bool = True, rebuild_fts: bool = True) -> dict:
    """重建单篇文献的目录树 (卡 + 书签), 幂等。

    入库/保存目录卡后由 toc_service 调用; 无卡无书签时清空该篇节点。
    返回 {'card_nodes': n, 'bookmark_nodes': n, 'has_pdf': bool}。
    """
    out = {'card_nodes': 0, 'bookmark_nodes': 0, 'has_pdf': False}
    row = conn.execute(
        "SELECT page_count, linked_pdf FROM documents WHERE id = ?",
        (doc_id,)).fetchone()
    if row is None:
        return out
    page_count = row['page_count']

    # ① 目录卡 (含 draft: 召回优先)
    card = conn.execute(
        "SELECT content, status FROM doc_cards "
        "WHERE doc_id = ? AND kind = 'toc'", (doc_id,)).fetchone()
    if card is not None:
        nodes = card_nodes(card['content'], card['status'])
        out['card_nodes'] = replace_doc_nodes(
            conn, doc_id, nodes, 'card', 'printed')
        finalize_ranges(conn, doc_id, 'card', page_count)
    else:
        conn.execute("DELETE FROM doc_toc_nodes "
                     "WHERE doc_id = ? AND source = 'card'", (doc_id,))

    # ② PDF 内嵌书签
    if bookmarks:
        try:
            import pymupdf
        except ImportError:
            pymupdf = None
        if pymupdf is not None:
            pdf = _pdf_path(collection, doc_id, row['linked_pdf'])
            if pdf is not None:
                out['has_pdf'] = True
                try:
                    d = pymupdf.open(str(pdf))
                    try:
                        toc = d.get_toc(simple=True)
                    finally:
                        d.close()
                except Exception:
                    toc = []
                if toc:
                    nodes = bookmark_nodes(toc)
                    out['bookmark_nodes'] = replace_doc_nodes(
                        conn, doc_id, nodes, 'bookmark', 'pdf')
                    finalize_ranges(conn, doc_id, 'bookmark',
                                    page_count or len(toc))
                else:
                    conn.execute(
                        "DELETE FROM doc_toc_nodes "
                        "WHERE doc_id = ? AND source = 'bookmark'", (doc_id,))
    if rebuild_fts:
        rebuild_toc_fts(conn, doc_id)
    return out


def index_collection(conn, collection: str, bookmarks: bool = True,
                     log=None) -> dict:
    """重建一个书架的目录树 (卡 + 书签), 幂等。

    返回 {'cards': 篇数, 'card_nodes': n, 'bookmarks': 篇数,
          'bookmark_nodes': n, 'skipped': n}。
    """
    stats = {'cards': 0, 'card_nodes': 0, 'bookmarks': 0,
             'bookmark_nodes': 0, 'skipped': 0}
    for row in conn.execute(
            "SELECT doc_id FROM doc_cards WHERE kind='toc'"):
        r = index_doc(conn, collection, row['doc_id'],
                      bookmarks=False, rebuild_fts=False)
        if r['card_nodes']:
            stats['cards'] += 1
            stats['card_nodes'] += r['card_nodes']

    if bookmarks:
        for row in conn.execute("SELECT id FROM documents"):
            r = index_doc(conn, collection, row['id'],
                          bookmarks=True, rebuild_fts=False)
            if r['bookmark_nodes']:
                stats['bookmarks'] += 1
                stats['bookmark_nodes'] += r['bookmark_nodes']
            elif not r['has_pdf']:
                stats['skipped'] += 1
            if log and stats['bookmarks'] and stats['bookmarks'] % 100 == 0:
                log(f"  书签 {stats['bookmarks']} 篇 / "
                    f"{stats['bookmark_nodes']} 节点")

    # toc 卡已迁到本表; 清掉 cards_fts 里的旧 toc 行, 避免双索引
    try:
        conn.execute("DELETE FROM cards_fts WHERE kind = 'toc'")
    except sqlite3.OperationalError:
        pass
    conn.commit()
    rebuild_toc_fts(conn)
    conn.commit()
    return stats


def toc_stats(conn) -> dict:
    """目录树覆盖统计 (供 CLI/端点展示)。"""
    rows = conn.execute(
        "SELECT source, page_kind, COUNT(*) AS nodes, "
        "COUNT(DISTINCT doc_id) AS docs, "
        "SUM(CASE WHEN start_page IS NOT NULL THEN 1 ELSE 0 END) AS paged "
        "FROM doc_toc_nodes GROUP BY source, page_kind").fetchall()
    return [dict(r) for r in rows]