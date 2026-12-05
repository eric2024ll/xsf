import argparse
import json
import sys
from pathlib import Path

from .config import (
    get_data_dir, get_collections_dir, list_collections,
    validate_collection_name,
)
from .db import init_db, get_conn
from .ingest import (
    ingest_native_pdf, ingest_scanned_pdf, ingest_markdown, remove_doc,
)
from .search import search, get_block_lines, get_context


def cmd_init(args):
    colls = list_collections()
    if colls:
        for coll in colls:
            init_db(coll)
        print(f'已初始化 {len(colls)} 个书架的 DB')
    else:
        print('暂无书架，首次上传时自动创建 DB')
    print(f'  数据目录: {get_data_dir()}')
    print(f'  书架目录: {get_collections_dir()}')


def cmd_add(args):
    import sqlite3  # noqa: F401  (OCR 回退的环境故障判别用)
    err = validate_collection_name(args.collection)
    if err:
        print(f'错误: 书架名不合法: {err}', file=sys.stderr)
        sys.exit(1)
    pdf_path = Path(args.file)
    if not pdf_path.exists():
        print(f'错误: 文件不存在: {pdf_path}', file=sys.stderr)
        sys.exit(1)
    suffix = pdf_path.suffix.lower()
    if suffix not in ('.pdf', '.md', '.markdown'):
        hint = ''
        if suffix in ('.epub', '.doc', '.docx', '.docm'):
            hint = ('；epub/Word 通道已退役 (2026-10-31 格式收敛), '
                    '外部转 PDF 后入库: epub 用 Calibre ebook-convert, '
                    'Word 用 soffice --headless --convert-to pdf')
        print(f'错误: 仅支持 PDF 或 Markdown 文件{hint}', file=sys.stderr)
        sys.exit(1)
    is_md = suffix in ('.md', '.markdown')

    init_db(args.collection)

    tags = []
    if args.primary:
        tags.append('primary')
    if args.secondary:
        tags.append('secondary')
    if args.reference:
        tags.append('reference')
    if not tags:
        tags = ['primary']
    source_tags = json.dumps(tags)

    if getattr(args, 'provider', None) and not args.ocr and not is_md:
        print('提示: --provider 仅在原生提取失败回退 OCR 时生效',
              file=sys.stderr)

    if is_md and args.ocr:
        print('错误: Markdown 不支持 --ocr（文本即原件）',
              file=sys.stderr)
        sys.exit(1)

    try:
        if is_md:
            result = ingest_markdown(
                pdf_path,
                collection=args.collection,
                cite_key=args.cite_key,
                title=args.title,
                author=args.author,
                source_tags=source_tags,
            )
        elif args.ocr:
            result = ingest_scanned_pdf(
                pdf_path,
                collection=args.collection,
                cite_key=args.cite_key,
                title=args.title,
                author=args.author,
                source_tags=source_tags,
                provider_id=args.provider,
            )
        else:
            # 2026-10-31 管线收敛: 强制 anydoc 原生提取, 整篇不可转回退扫描件 OCR
            try:
                result = ingest_native_pdf(
                    pdf_path,
                    collection=args.collection,
                    cite_key=args.cite_key,
                    title=args.title,
                    author=args.author,
                    source_tags=source_tags,
                )
            except (sqlite3.Error, OSError) as e:
                # 环境故障 (锁/磁盘满/IO): 换管线救不了, 不回退直接失败
                print(f'环境故障, 未回退 OCR: {e}', file=sys.stderr)
                sys.exit(1)
            except Exception as ne:
                print(f'anydoc 不可转 ({ne}), 转扫描件 OCR', file=sys.stderr)
                result = ingest_scanned_pdf(
                    pdf_path,
                    collection=args.collection,
                    cite_key=args.cite_key,
                    title=args.title,
                    author=args.author,
                    source_tags=source_tags,
                    provider_id=args.provider,
                )
    except Exception as e:
        if 'UNIQUE constraint' in str(e):
            print(f'跳过: {pdf_path.name} 已在书架 [{args.collection}] 中',
                  file=sys.stderr)
            sys.exit(1)
        raise

    title = result.get('title') or pdf_path.name
    from .ingest import attach_original
    orig = attach_original(args.collection, result['doc_id'], pdf_path)
    print(f'已导入: {title}')
    print(f'  书架: {args.collection}')
    print(f'  页/块/行: {result["pages"]} / {result["blocks"]} / {result["lines"]}')
    print(f'  原件: {orig}')


def cmd_search(args):
    results = search(args.query, collection=args.collection,
                     limit=args.limit, source_type=args.source_type)
    if not results:
        print('未找到匹配结果')
        return

    print(f'找到 {len(results)} 条结果:\n')
    for i, r in enumerate(results, 1):
        title = r.get('title') or r.get('filename', '?')
        cite = f' [{r["cite_key"]}]' if r.get('cite_key') else ''
        print(f'[{i}] {title}{cite}')
        print(f'    书架: {args.collection} | '
              f'页 {r["page_num"]} | 段 {r["block_num"]}')

        lines = get_block_lines(r['doc_id'], r['page_num'], r['block_num'],
                                args.collection)
        text = ' '.join(lines)
        if len(text) > 200:
            text = text[:200] + '...'
        print(f'    {text}')
        print()


def cmd_context(args):
    """显示命中块的上下文"""
    lines = get_context(args.doc_id, args.page, args.block,
                        radius=args.radius, collection=args.collection)
    if not lines:
        print('未找到内容')
        return

    for line in lines:
        marker = '▶' if line['block_num'] == args.block else ' '
        print(f'  {marker} [{line["block_num"]}:{line["line_num"]}] '
              f'{line["text"]}')


def cmd_remove(args):
    remove_doc(args.doc_id, args.collection)
    print(f'已删除 doc_id={args.doc_id} (书架: {args.collection})')


def cmd_stats(args):
    colls = list_collections()
    if not colls:
        print('暂无书架')
        return

    total_docs = 0
    total_lines = 0
    total_blocks = 0

    print('小書房统计')
    for coll in colls:
        conn = get_conn(coll)
        try:
            n_docs = conn.execute(
                'SELECT COUNT(*) FROM documents').fetchone()[0]
            n_lines = conn.execute(
                'SELECT COUNT(*) FROM lines').fetchone()[0]
            n_blocks = conn.execute(
                'SELECT COUNT(*) FROM blocks_fts').fetchone()[0]
            pages = conn.execute(
                'SELECT COALESCE(SUM(page_count), 0) FROM documents'
            ).fetchone()[0]
        finally:
            conn.close()
        total_docs += n_docs
        total_lines += n_lines
        total_blocks += n_blocks
        print(f'  书架 [{coll}]: {n_docs} 篇, {pages} 页, '
              f'{n_blocks} 块, {n_lines} 行')

    print(f'\n合计: {total_docs} 文献, {total_blocks} 文本块, '
          f'{total_lines} 文本行')


def cmd_doctor(args):
    """环境自检: 数据目录来源 / 书架与 DB 一致性 / 孤儿目录 / 多实例对比.

    便携版多入口 (小書房.exe GUI / xsf.exe CLI) 与双实例 (端口顺延) 场景下,
    书架「消失」多因数据目录分裂或孤儿目录; 本命令 30 秒定案.
    """
    import os
    import socket
    import sqlite3
    import time
    import urllib.request

    from .config import get_collections_dir, get_db_dir, find_orphan_collections
    from .env import find_env_file

    print('== 数据目录 ==')
    env_file = find_env_file()
    env_vals = {}
    if env_file:
        try:
            for raw in env_file.read_text('utf-8').splitlines():
                line = raw.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, _, v = line.partition('=')
                    env_vals[k.strip()] = v.strip()
        except (OSError, UnicodeDecodeError):
            env_vals = {}

    def src(key: str) -> str:
        if key not in os.environ:
            return '默认'
        if key in env_vals:
            if os.environ[key] == env_vals[key]:
                return f'配置: {env_file}'
            return '环境变量 (覆盖配置文件)'
        return '环境变量'

    print(f'  XSF_DATA         = {get_data_dir()}  [{src("XSF_DATA")}]')
    print(f'  XSF_DB_DIR       = {get_db_dir()}  [{src("XSF_DB_DIR")}]')
    try:
        coll_dir = get_collections_dir()
    except OSError as e:
        coll_dir = f'(不可达: {e})'
    print(f'  XSF_COLLECTIONS  = {coll_dir}  [{src("XSF_COLLECTIONS_DIR")}]')
    print(f'  配置文件: {env_file or "未找到 (.env / env.txt)"}')

    print('\n== 书架 (db/) ==')
    db_dir = get_db_dir()
    known = list_collections()
    if not known:
        print('  (无)')
    for c in known:
        try:
            size = (db_dir / c / 'xsf.db').stat().st_size
        except OSError:
            size = -1
        print(f'  {c}  {size} 字节')
    try:
        db_orphans, dir_orphans = find_orphan_collections()
    except OSError as e:
        db_orphans, dir_orphans = [], []
        print(f'  ! 孤儿目录探测失败 (目录不可达): {e}')
    for c in db_orphans:
        print(f'  ! 孤儿 DB 目录 (无有效 xsf.db, 列表不显示): {c}')
    for c in dir_orphans:
        print(f'  ! 投放孤儿 (collections/ 有目录无 DB, 文件不会被自动入库): {c}')

    print('\n== 服务实例 (127.0.0.1 本机端口) ==')
    try:
        base = int(os.environ.get('XSF_PORT', '8090'))
    except ValueError:
        base = 8090
    local = set(known)
    found = False
    for port in range(base, base + 10):
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=0.3):
                pass
        except OSError:
            continue
        found = True
        try:
            url = f'http://127.0.0.1:{port}/api/collections'
            with urllib.request.urlopen(url, timeout=2) as r:
                remote = set(json.loads(r.read()).get('collections', []))
        except Exception as e:
            print(f'  :{port} 在监听, 但 /api/collections 不可达 ({e})')
            continue
        if remote == local:
            print(f'  :{port} 书架与本机 db/ 一致 ({len(remote)} 个)')
        else:
            print(f'  ! :{port} 与本机 db/ 不一致 (该实例用了别的数据目录)')
            for c in sorted(remote - local):
                print(f'      仅该实例有: {c}')
            for c in sorted(local - remote):
                print(f'      仅本机 db/ 有: {c}')
    if not found:
        print(f'  ({base}~{base + 9} 无监听, 服务未启动)')

    if db_orphans or dir_orphans:
        print('\n提示: 孤儿目录可在 Web 书架页用同名新建书架修复 (自动补建 DB);'
              ' 投放孤儿修复后 folder_scan 下一周期即自动认领 uploads/ 文件')

    # ── 原件一致性体检 (2026-10-31 单布局: 只认 files/<id>/) ──
    print('\n== 原件体检 ==')
    croot = get_collections_dir()
    tot_orig = tot_virtual = tot_missing = tot_dirty = 0
    for c in known:
        dbp = db_dir / c / 'xsf.db'
        if not dbp.exists():
            continue
        conn = sqlite3.connect(dbp)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                'SELECT id, filename, linked_pdf, original_virtual, doc_type '
                'FROM documents').fetchall()
        except sqlite3.OperationalError:
            conn.close()
            continue
        n_orig = n_virt = n_miss = n_dirty = 0
        n_legacy_type = 0
        misses, dirts = [], []
        for r in rows:
            if r['doc_type'] in ('epub', 'office'):
                # 格式收敛 (2026-10-31) 后不应再有 epub/office 类型
                n_legacy_type += 1
            if r['original_virtual']:
                n_virt += 1
                continue
            lp = (r['linked_pdf'] or '').strip()
            if lp and not lp.startswith('files/'):
                # 脏数据: 历史 uploads 裸文件名 (单布局已废), 不计入断链
                n_dirty += 1
                if len(dirts) < 3:
                    dirts.append(f"#{r['id']} {lp}")
                continue
            p = (croot / c / lp) if lp else None
            if p and p.is_file():
                n_orig += 1
            else:
                n_miss += 1
                if len(misses) < 5:
                    misses.append(f"#{r['id']} {r['filename']}")
        conn.close()
        tot_orig += n_orig
        tot_virtual += n_virt
        tot_missing += n_miss
        tot_dirty += n_dirty
        line = f'  {c}: 原件 {n_orig}, 虚拟 {n_virt}'
        if n_legacy_type:
            line += f', !退役类型 {n_legacy_type} (epub/office, 跑 convert_epub_docs.py)'
        if n_dirty:
            line += f', !脏路径 {n_dirty} (如: {"; ".join(dirts)})'
        if n_miss:
            line += f', !断链 {n_miss} (如: {"; ".join(misses)})'
        print(line)
    if tot_missing or tot_dirty:
        if tot_dirty:
            print(f'  ! 共 {tot_dirty} 篇 linked_pdf 为历史 uploads 裸文件名 — '
                  '运行 scripts/migrate_original_files.py 归一化, '
                  '或确无原件的置 linked_pdf=NULL + original_virtual=1')
        if tot_missing:
            print(f'  ! 共 {tot_missing} 篇断链 — 跑 scripts/migrate_original_files.py '
                  '对账迁移; 确无原件的标 original_virtual=1')
    else:
        print(f'  合计: 原件 {tot_orig}, 虚拟 {tot_virtual}, 断链 0, 脏路径 0')

    # ── uploads 暂存区残留 (2026-10-31: uploads 仅作投放暂存) ──
    for c in known:
        updir = croot / c / 'uploads'
        if not updir.is_dir():
            continue
        leftovers = [f for f in updir.iterdir() if f.name != '@eaDir']
        # folder_scan 周期内的新投放不算残留
        stable = int(os.environ.get('XSF_SCAN_STABLE_SEC', '60'))
        olds = [f for f in leftovers
                if (time.time() - f.stat().st_mtime) > max(stable * 2, 300)]
        if olds:
            print(f'  ⚠ {c}/uploads 暂存区有 {len(olds)} 个陈旧文件 '
                  f'(如: {olds[0].name}) — folder_scan 未认领的历史残留, '
                  '确认后可清理')


def _progress(msg):
    print(f'  {msg}', flush=True)


def _require_collection(name):
    err = validate_collection_name(name)
    if err:
        print(f'错误: 书架名不合法: {err}', file=sys.stderr)
        sys.exit(1)
    if name not in list_collections():
        print(f'错误: 书架不存在: {name}', file=sys.stderr)
        sys.exit(1)


def cmd_fix_added(args):
    """存量迁移 (2026-11-13 定稿): 书目数据删 urldate + 补入库日期 added。

    背景: 网页来源强制 urldate 方案撤销 —— urldate 是 biblatex「访问日期」,
    会被引文格式渲染; 入库日期改用自定义字段 added 一律显式保存。
    只动已有书目数据的文献 (不给空书目造 bib_data); 幂等。
    """
    from .bib_utils import ensure_added

    colls = ([args.collection] if getattr(args, 'collection', None)
             else list_collections())
    if not colls:
        print('暂无书架')
        return
    g_drop = g_fill = 0
    for coll in colls:
        _require_collection(coll)
        conn = get_conn(coll)
        dropped = filled = skipped = 0
        try:
            rows = conn.execute(
                "SELECT id, bib_data, created_at FROM documents").fetchall()
            for r in rows:
                try:
                    data = json.loads(r['bib_data'] or '{}')
                except (json.JSONDecodeError, TypeError):
                    data = None
                if not isinstance(data, dict) or not data:
                    skipped += 1
                    continue
                new_data = ensure_added(data, r['created_at'] or '',
                                        drop_urldate=True)
                if new_data == data:
                    continue
                if 'urldate' in data:
                    dropped += 1
                if not (data.get('added') or '').strip():
                    filled += 1
                conn.execute(
                    "UPDATE documents SET bib_data = ? WHERE id = ?",
                    (json.dumps(new_data, ensure_ascii=False), r['id']))
            conn.commit()
        finally:
            conn.close()
        note = f', 无书目跳过 {skipped} 篇' if skipped else ''
        print(f'{coll}: 删 urldate {dropped} 篇, 补 added {filled} 篇{note}')
        g_drop += dropped
        g_fill += filled
    print(f'合计: 删 urldate {g_drop} 篇, 补 added {g_fill} 篇')


def cmd_clean_orphans(args):
    """清理历史孤儿数据 (2026-11-22)。

    - 15 张 doc_id 表中指向已删文献的行 (历史 remove_doc 未清无 FK
      CASCADE 的表所致, 如 ocr_page_state)
    - transcript_pages.transcript_id / entity_mentions.entity_id /
      entity_reports.mention_id / cards_fts.card_id 悬空行
    - 遗留 annotations 表: 数据清空并删表 (批注统一到 read_annotations,
      用户 2026-11-22 确认)
    幂等; 有清理动作的书架先备份 DB。--dry-run 只报告不动数据。
    """
    import sqlite3 as _sql

    doc_tables = ('lines', 'blocks_fts', 'page_regions', 'ocr_page_state',
                  'ocr_candidates', 'manual_transcripts', 'revision_log',
                  'annotations', 'read_annotations', 'read_chat',
                  'doc_cards', 'card_candidates', 'cards_fts',
                  'entity_mentions', 'entity_reports')
    colls = ([args.collection] if getattr(args, 'collection', None)
             else list_collections())
    dry = getattr(args, 'dry_run', False)
    stamp = __import__('time').strftime('%Y%m%d-%H%M%S')
    g_total = 0
    for coll in colls:
        _require_collection(coll)
        conn = get_conn(coll)
        plan = []   # (描述, SQL, params)
        try:
            for t in doc_tables:
                try:
                    n = conn.execute(
                        f'SELECT COUNT(*) FROM "{t}" WHERE doc_id NOT IN '
                        f'(SELECT id FROM documents)').fetchone()[0]
                except _sql.OperationalError:
                    continue
                if n:
                    plan.append((f'{t} doc_id孤儿 {n}',
                                 f'DELETE FROM "{t}" WHERE doc_id NOT IN '
                                 f'(SELECT id FROM documents)', ()))
            # 悬空外键
            fk_checks = [
                ('transcript_pages', 'transcript_id',
                 'SELECT id FROM manual_transcripts'),
                ('entity_mentions', 'entity_id', 'SELECT id FROM entities'),
                ('entity_reports', 'entity_id', 'SELECT id FROM entities'),
            ]
            for t, col, sub in fk_checks:
                try:
                    n = conn.execute(
                        f'SELECT COUNT(*) FROM "{t}" WHERE {col} NOT IN '
                        f'({sub})').fetchone()[0]
                except _sql.OperationalError:
                    continue
                if n:
                    plan.append((f'{t} {col}悬空 {n}',
                                 f'DELETE FROM "{t}" WHERE {col} NOT IN '
                                 f'({sub})', ()))
            try:
                n = conn.execute(
                    'SELECT COUNT(*) FROM entity_reports WHERE mention_id '
                    'IS NOT NULL AND mention_id NOT IN '
                    '(SELECT id FROM entity_mentions)').fetchone()[0]
                if n:
                    plan.append((f'entity_reports mention_id悬空 {n}',
                                 'DELETE FROM entity_reports WHERE mention_id '
                                 'IS NOT NULL AND mention_id NOT IN '
                                 '(SELECT id FROM entity_mentions)', ()))
            except _sql.OperationalError:
                pass
            try:
                n = conn.execute(
                    'SELECT COUNT(*) FROM cards_fts WHERE card_id IS NOT NULL '
                    'AND card_id NOT IN (SELECT id FROM doc_cards)').fetchone()[0]
                if n:
                    plan.append((f'cards_fts card_id悬空 {n}',
                                 'DELETE FROM cards_fts WHERE card_id IS NOT NULL '
                                 'AND card_id NOT IN (SELECT id FROM doc_cards)', ()))
            except _sql.OperationalError:
                pass
            # 遗留 annotations 表 (数据可清, 统一到 read_annotations)
            try:
                na = conn.execute('SELECT COUNT(*) FROM annotations').fetchone()[0]
                plan.append((f'annotations 遗留表删除 (含数据 {na} 条)',
                             'DROP TABLE annotations', ()))
            except _sql.OperationalError:
                pass

            if not plan:
                print(f'{coll}: 无孤儿')
                continue
            print(f'{coll}:')
            for desc, _, _ in plan:
                print(f'  {"[dry-run] " if dry else ""}{desc}')
            g_total += len(plan)
            if dry:
                continue
            # 备份后清理
            bdir = (get_data_dir() / 'backup'
                    / f'{stamp}-clean-orphans' / coll)
            bdir.mkdir(parents=True, exist_ok=True)
            bak = _sql.connect(bdir / 'xsf.db')
            try:
                with conn:
                    conn.backup(bak)
            finally:
                bak.close()
            for _, sql, params in plan:
                conn.execute(sql, params)
            conn.commit()
            print(f'  已清理, 备份: {bdir / "xsf.db"}')
        finally:
            conn.close()
    print(f'合计: {"预计" if dry else "已"}清理 {g_total} 项'
          + (' (dry-run 未动数据)' if dry else ''))


def cmd_reindex(args):
    """重建检索索引 (召回契约步5, 2026-12-02)。

    - 老库: blocks_fts 加 raw/translit 列 (init_db 触发迁移)
    - 全库: 以 lines 为事实源重算 raw/translit (去 HTML) + 刷新 index_meta
    导入/转移后若 raw 缺失, 跑一次即可; 幂等。
    """
    from .db import (init_db, rebuild_blocks_fts, _write_index_meta)

    colls = ([args.collection] if getattr(args, 'collection', None)
             else list_collections())
    if not colls:
        print('暂无书架')
        return
    # 重建为整表替换 (X-10 修复 v3): 先备份各书架 DB (镜像 clean-orphans)
    for coll in colls:
        _require_collection(coll)  # 先校验, 不存在的书架快速报错
    import sqlite3 as _sql
    from .config import get_db_path
    backup_dir = (get_data_dir() / 'backup' / 'reindex')
    backup_dir.mkdir(parents=True, exist_ok=True)
    for coll in colls:
        bak = backup_dir / f'{coll}.db'
        if not bak.exists():
            src = _sql.connect(get_db_path(coll))
            dst = _sql.connect(str(bak))
            src.backup(dst)
            dst.close()
            src.close()
            print(f'  备份: {bak}')
    for coll in colls:
        init_db(coll)          # 老库迁移 (blocks_fts 加列)
        conn = get_conn(coll)
        try:
            n = rebuild_blocks_fts(conn, clean=True)
            _write_index_meta(conn, force=True)
            print(f'{coll}: blocks_fts {n} 行, raw/translit 已重建')
        finally:
            conn.close()


def cmd_toc_index(args):
    """重建目录树索引 (PageIndex 思路 P1, 2026-12-02)。

    目录卡 (含 draft) + PDF 内嵌书签 → doc_toc_nodes/doc_toc_fts。
    幂等: 每次按来源整篇替换; 书签需读原件, 无原件文献跳过。
    """
    from .db import init_db
    from .toc import index_collection, toc_stats

    colls = ([args.collection] if getattr(args, 'collection', None)
             else list_collections())
    if not colls:
        print('暂无书架')
        return
    for coll in colls:
        _require_collection(coll)
        init_db(coll)
        conn = get_conn(coll)
        try:
            st = index_collection(
                conn, coll, bookmarks=not args.no_bookmarks, log=print)
            print(f"{coll}: 卡 {st['cards']} 篇/{st['card_nodes']} 节点, "
                  f"书签 {st['bookmarks']} 篇/{st['bookmark_nodes']} 节点, "
                  f"无原件跳过 {st['skipped']}")
            for r in toc_stats(conn):
                print(f"  {r['source']:8s} {r['page_kind']:7s} "
                      f"{r['docs']:4d} 篇 / {r['nodes']:5d} 节点 / "
                      f"带页码 {r['paged']}")
        finally:
            conn.close()


def cmd_toc_embed(args):
    """给目录树节点生成向量 (PageIndex 思路 P2, 2026-12-02)。

    节点文本 = label + 祖先路径; 存 doc_toc_nodes.embedding (float32)。
    需要 embed_api provider (OpenAI 兼容 /embeddings); 未配置时回退 llm_chat。
    幂等: 默认只补 embedding IS NULL 的节点; --rebuild 全部重算。
    """
    from .db import init_db
    from .toc_embed import embed_pending, vector_stats

    colls = ([args.collection] if getattr(args, 'collection', None)
             else list_collections())
    if not colls:
        print('暂无书架')
        return
    for coll in colls:
        _require_collection(coll)
        init_db(coll)
        conn = get_conn(coll)
        try:
            n = conn.execute(
                "SELECT COUNT(*) FROM doc_toc_nodes").fetchone()[0]
            if not n:
                print(f'{coll}: 无目录树, 先跑 xsf toc-index')
                continue
            st = embed_pending(conn, limit=args.limit,
                               rebuild=args.rebuild, logger=print)
            vs = vector_stats(conn)
            print(f"{coll}: {st['model']} · 本次 {st['done']} / "
                  f"待嵌 {st['total']} · 失败 {st['failed']} · "
                  f"覆盖 {vs['embedded']}/{vs['nodes']}")
        finally:
            conn.close()


def cmd_gen(args):
    """LLM 生成: 卡片候选 (cards) / 实体库 (entities)."""
    from . import generate as G
    from .llm import LLMNotConfigured
    act = getattr(args, 'gen_action', None)
    if not act:
        print('用法: xsf gen {cards|entities} -c 书架 …', file=sys.stderr)
        sys.exit(2)
    _require_collection(args.collection)
    from .config import get_llm_provider_cfg
    try:  # 提前校验 provider, 避免实体抽取吞异常后静默 0 提及
        get_llm_provider_cfg(args.provider)
    except RuntimeError as e:
        print(f'错误: {e}', file=sys.stderr)
        sys.exit(3)
    try:
        if act == 'cards':
            r = G.gen_cards_core(
                args.collection, args.doc_id, targets=args.targets,
                prompt=args.prompt, toc_source=args.toc_source,
                bib_source=args.bib_source, provider_id=args.provider,
                progress=_progress)
        else:  # entities
            ids = [args.doc_id] if args.doc_id else None
            r = G.gen_entitygraph_core(args.collection, doc_ids=ids,
                                       provider_id=args.provider,
                                       progress=_progress)
    except LLMNotConfigured as e:
        print(f'错误: 未配置 LLM provider: {e}', file=sys.stderr)
        sys.exit(3)
    except ValueError as e:
        print(f'错误: {e}', file=sys.stderr)
        sys.exit(1)
    print(json.dumps(r, ensure_ascii=False, indent=2))


def cmd_autofill(args):
    """AI 填充多行制 draft 层 (翻译/对照), 整篇逐页."""
    from . import generate as G
    from .llm import LLMNotConfigured
    _require_collection(args.collection)
    from .config import get_llm_provider_cfg
    try:
        get_llm_provider_cfg(args.provider)
    except RuntimeError as e:
        print(f'错误: {e}', file=sys.stderr)
        sys.exit(3)
    try:
        r = G.autofill_doc(args.collection, args.doc_id, targets=args.targets,
                           provider_id=args.provider, progress=_progress,
                           only_missing=args.only_missing,
                           batch_blocks=args.batch_blocks,
                           batch_chars=args.batch_chars)
    except LLMNotConfigured as e:
        print(f'错误: 未配置 LLM provider: {e}', file=sys.stderr)
        sys.exit(3)
    except ValueError as e:
        print(f'错误: {e}', file=sys.stderr)
        sys.exit(1)
    print(json.dumps(r, ensure_ascii=False, indent=2))


def main():
    # 便携版/桌面版: 从 exe 旁 .env 补缺失环境变量 (已有环境变量优先)
    from .env import load_env
    load_env()
    # 输出重定向 (管道/文件) 时切 UTF-8, 防非 UTF-8 默认编码下中文报错;
    # 真控制台不动 (Windows 下 PEP 528 原生支持中文)
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty():
                stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError, OSError):
            pass
    parser = argparse.ArgumentParser(
        prog='xsf', description='小書房 — 文献池检索系统')
    sub = parser.add_subparsers(dest='command')

    sub.add_parser('init', help='初始化数据库')

    p_add = sub.add_parser('add', help='添加 PDF / Word 文档')
    p_add.add_argument('file', help='PDF文件路径')
    p_add.add_argument('-c', '--collection', required=True, help='书架名')
    p_add.add_argument('--cite-key', help='关联 cite_key')
    p_add.add_argument('--title', help='标题')
    p_add.add_argument('--author', help='作者')
    p_add.add_argument('--ocr', action='store_true',
                       help='扫描件OCR（vl_api provider）')
    p_add.add_argument('--provider',
                       help='OCR provider id（默认用 OCR 设置里的 default）')
    p_add.add_argument('--primary', dest='primary', action='store_true',
                       default=True, help='原始史料（默认）')
    p_add.add_argument('--no-primary', dest='primary', action='store_false',
                       help='取消原始史料标记')
    p_add.add_argument('--secondary', action='store_true', default=False,
                       help='标记为研究文献')
    p_add.add_argument('--reference', action='store_true', default=False,
                       help='标记为工具书')

    p_s = sub.add_parser('search', help='全文搜索')
    p_s.add_argument('query', help='搜索词')
    p_s.add_argument('-c', '--collection', required=True, help='限定书架')
    p_s.add_argument('-n', '--limit', type=int, default=20)
    p_s.add_argument('--source-type', choices=['primary', 'secondary',
                                               'reference'], default=None,
                     help='按来源类型过滤 (A3, 2026-11-05: 与 API/skill 对齐)')

    p_ctx = sub.add_parser('context', help='查看命中块上下文')
    p_ctx.add_argument('doc_id', type=int)
    p_ctx.add_argument('page', type=int)
    p_ctx.add_argument('block', type=int)
    p_ctx.add_argument('-c', '--collection', required=True, help='书架名')
    p_ctx.add_argument('-r', '--radius', type=int, default=1)

    p_rm = sub.add_parser('remove', help='删除文献')
    p_rm.add_argument('doc_id', type=int)
    p_rm.add_argument('-c', '--collection', required=True, help='书架名')

    sub.add_parser('stats', help='统计信息')
    sub.add_parser('doctor', help='环境自检: 数据目录/书架一致性/孤儿目录/多实例')

    p_fix = sub.add_parser(
        'fix-added',
        help='存量迁移: 书目数据删 urldate + 补入库日期 added (幂等)')
    p_fix.add_argument('-c', '--collection', help='限定书架 (缺省全部)')

    p_ti = sub.add_parser(
        'toc-index',
        help='重建目录树索引 (目录卡 + PDF 书签; 幂等)')
    p_ti.add_argument('-c', '--collection', help='限定书架 (缺省全部)')
    p_ti.add_argument('--no-bookmarks', action='store_true',
                      help='只导目录卡, 不读 PDF 书签')

    p_te = sub.add_parser(
        'toc-embed',
        help='目录树节点向量 (embed_api; 幂等, 只补缺失)')
    p_te.add_argument('-c', '--collection', help='限定书架 (缺省全部)')
    p_te.add_argument('--limit', type=int, help='最多处理多少节点 (试跑)')
    p_te.add_argument('--rebuild', action='store_true', help='全部重算')

    p_ri = sub.add_parser(
        'reindex',
        help='重建检索索引 raw/translit (召回契约步5; 幂等)')
    p_ri.add_argument('-c', '--collection', help='限定书架 (缺省全部)')

    p_co = sub.add_parser(
        'clean-orphans',
        help='清理孤儿数据 (doc_id 悬空/外键悬空/遗留 annotations 表), 先备份')
    p_co.add_argument('-c', '--collection', help='限定书架 (缺省全部)')
    p_co.add_argument('--dry-run', action='store_true', dest='dry_run',
                      help='只报告不清理')

    p_gen = sub.add_parser('gen', help='LLM 生成: 卡片候选/知识地图/实体库')
    gensub = p_gen.add_subparsers(dest='gen_action')
    g_cards = gensub.add_parser('cards',
                                help='生成卡片候选 (目录/摘要/元数据; 实体目标已移除)')
    g_cards.add_argument('-c', '--collection', required=True, help='书架名')
    g_cards.add_argument('--doc', type=int, required=True, dest='doc_id',
                         help='文献 id')
    g_cards.add_argument('--targets', default='toc,summary,meta',
                         help='逗号分隔: toc/summary/meta (entities 已移除: '
                              '实体仅经依据卡人工来源编译, 见 gen entities)')
    g_cards.add_argument('--prompt', help='自主补充提示 (meta 目标生效)')
    g_cards.add_argument('--toc-source', dest='toc_source',
                         help='目录文本 (目录解析优先)')
    g_cards.add_argument('--bib-source', dest='bib_source',
                         help='书目数据 BibTeX/RIS (meta 解析优先)')
    g_cards.add_argument('--provider', help='LLM provider id (默认用 default_llm)')
    g_ent = gensub.add_parser('entities', help='编译实体库 (仅依据人工来源: 依据卡/bib关键词/文献自带索引, 无 LLM 正文抽取)')
    g_ent.add_argument('-c', '--collection', required=True, help='书架名')
    g_ent.add_argument('--doc', type=int, dest='doc_id',
                       help='仅重建该文献 (省略则全书架)')
    g_ent.add_argument('--provider', help='LLM provider id')

    p_af = sub.add_parser('autofill', help='AI 填充多行制 draft (翻译/对照)')
    p_af.add_argument('-c', '--collection', required=True, help='书架名')
    p_af.add_argument('--doc', type=int, required=True, dest='doc_id',
                      help='文献 id (整篇逐页)')
    p_af.add_argument('--targets', default='gloss,trans',
                      help='逗号分隔: translit/gloss/trans')
    p_af.add_argument('--provider', help='LLM provider id')
    p_af.add_argument('--only-missing', action='store_true', dest='only_missing',
                      help='查缺补漏: 只翻译缺字段的行, 已有值不动')
    p_af.add_argument('--batch-blocks', type=int, default=4, dest='batch_blocks',
                      help='每批最大块数 (默认 4)')
    p_af.add_argument('--batch-chars', type=int, default=800, dest='batch_chars',
                      help='每批最大原文字符数 (默认 800)')

    args = parser.parse_args()

    dispatch = {
        'init': cmd_init, 'add': cmd_add, 'search': cmd_search,
        'context': cmd_context, 'remove': cmd_remove, 'stats': cmd_stats,
        'doctor': cmd_doctor, 'gen': cmd_gen, 'autofill': cmd_autofill,
        'fix-added': cmd_fix_added,
        'clean-orphans': cmd_clean_orphans,
        'reindex': cmd_reindex,
        'toc-index': cmd_toc_index,
        'toc-embed': cmd_toc_embed,
    }
    fn = dispatch.get(args.command)
    if fn:
        fn(args)
    else:
        parser.print_help()


if __name__ == '__main__':
    main()
