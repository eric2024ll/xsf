---
name: xsf
description: "小書房 (xsf) 个人文献池检索与元数据订正. 查询书架 (collections)、FTS5 全文+子串检索（繁简互容）、上下文/关键词定位、元数据筛选、实体图谱（归一实体/提及锚点/共现邻居）、统计; 经用户授权后可订正文献元数据 (PATCH API, bib_data 回写). 适用于晚清乡土志等 OCR 文献池的引文核对与史料定位. 触发词: 小书房、小書房、xsf、文献池、乡土志检索、全文检索、实体图谱、查实体、cite_key、引文核对、史料定位、查原文页码、改元数据、订正 bib."
---

# 小書房 (xsf) 检索与元数据订正

个人文献池检索系统. 服务地址链 (自动顺延, 任一可用即命中):
① 本机 `http://127.0.0.1:8090` → ② 内网 GPU 机 `http://192.168.1.113:8090` (2026-09-30 云端已停用, 链止于此);
`XSF_URL` 环境变量可整体覆盖. 数据分两层: 库 (SQLite) 在本机 `~/xsf-data/db/`, **原件 PDF 在 NAS `/mnt/nas/xsf-collections/`** (见下节速查表). 本 skill 以**只读检索**为主;
**元数据订正**经用户明示授权后走 PATCH API (见「元数据订正」节); 文档级写入/管理 (上传、删除、重 OCR、导入导出) 仍走 Web 界面; **LLM 生成** (卡片资产/实体图谱编译/知识地图) 走 `xsf gen cards|wiki|entities` CLI, 不在此.

> Windows 便携版: 服务同样监听 `127.0.0.1:8090` (地址链①天然命中).

## 文件层与后备路径（本机专用）

> **本节路径与地址链均绑定 eric 本机 (WSL) 环境, 非通用配置**——换机器需重配, 不得当作 xsf 系统的固有属性.

| 项 | 路径 / 公式 | 备注 |
|---|---|---|
| 原件 PDF | `/mnt/nas/xsf-collections/<书架>/files/<doc_id>/original.pdf` | **唯一正本**; 本地 `~/xsf-data/collections/` 是踩坑目录 (2026-10-21 CLI 缺 `XSF_COLLECTIONS_DIR` 误落、syncthing 清场丢过文件), 勿引用; `~/.bashrc` 已固化该变量 |
| 书架库 | `/home/eric/xsf-data/db/<书架>/xsf.db` | 服务离线时的只读后备: `/home/eric/xsf/.venv/bin/python` 直查 (本机无 `sqlite3` 命令行) |
| CLI | `/home/eric/xsf/.venv/bin/xsf` | search/stats 等只读后备; 代码仓 `/home/eric/xsf` |
| preview 链接 | `http://100.102.64.68:8090/collections/{书架}/doc/{doc_id}/preview?page={PDF页码}` | 页面级引注链接, 全库标准见 mem 仓 AGENTS.md「小書房引注标准」; 无具体页用 `?page=1`; 正文引注整体链接化, 例 `[（张翼 2026：3）](…preview?page=3)`; 服务离线时链接失效但文本引注完整可读——`xsf_api.py preview` 可离线拼链接 |

检索引擎: **xsf API** (FTS5 关键词 + 页/块/行定位) — 走 `xsf_api.py`, 见下.

## 用法

```bash
python3 ~/.agents/skills/xsf/xsf_api.py <子命令> [参数]
```

- 服务无认证 (本地客户端); `XSF_URL` 环境变量可覆盖服务地址.
- 输出 JSON. 全局 flag: `--pretty` (缩进), `--mark` (保留 `<mark>` 高亮, 默认剥除).
  flag 放子命令前后均可.

## 命令对照

| 命令 | 说明 | 响应关键字段 |
|------|------|-------------|
| `collections` | 列出书架 | `collections: [名...]` |
| `search <q> -c 书架 [-n N] [--source-type 标签] [--doc ID]` | FTS5 关键词检索 (繁简互容); `--doc` 限定单篇做文内定位 | `results[]: {doc_id, page_num, block_num, line_id, filename, title, cite_key, text}` |
| `context <doc_id> <page> <block> -c 书架 [-r R]` | 命中块上下文 (radius=前后块数) | `lines[]: {block_num, line_num, text, bbox, block_label}` |
| `hits <doc_id> <keyword> -c 书架` | 关键词在文内全部命中 | `hits[]: {page_num, block_num, line_id, snippet}` |
| `docs -c 书架 [-n N]` | 最近入库文献 | `docs[]: {id, cite_key, title, author, page_count, doc_type, is_primary...}` |
| `query -c 书架 [--tag/--author/--title/--year/--bib-type] [--sort 字段] [--order asc\|desc] [--page N] [-n N]` | 元数据筛选+分页 | `{total, page, pages, docs[]}`; author/title 模糊, tag/bib_type 精确, year=bib_data.date 前 4 位; sort: created_at/title/author/cite_key/page_count |
| `entities [q] -c 书架 [--category 类别] [--doc ID] [-n N]` | 实体图谱检索 (书架级归一实体) | `entities[]: {id, canonical, category, aliases[], ext_ids (如 {cbdb: PID}), props, mention_count}`; q 匹配规范名/别名 |
| `entity <id> -c 书架` | 实体详情 | `{id, canonical, category, aliases, ext_ids, props, mentions[]: {doc_id, page_num, block_num, surface, title}, additions[], neighbors[]: {id, canonical, category, co(共现次数)}}` |
| `preview <doc_id> -c 书架 [--page N]` | 拼页面级预览链接 (纯格式化, 不调服务, 离线可用) | `{url, collection, doc_id, page}` |
| `stats [书架]` | 统计 (省略书架=全库) | `{documents, blocks, lines, ocr_docs, born_digital_docs, source_tags}`; 全库多 `collections[]` |

## 典型工作流

1. **检索→核对原文**: `search` 拿到 `doc_id/page_num/block_num` → `context` 拉上下文核对 OCR 质量 (bbox 可判断版面, `block_label: vertical_text` 表示竖排).
2. **成段摘录**: `search --doc <doc_id> 关键词` 或 `hits` 定位起始块 → `context` 加大 `-r` 拉前后多块成段; 整页/整本全文走本地库直查 (`/home/eric/xsf-data/db/<书架>/xsf.db` 的 `lines` 表, 按 `doc_id`+`page_num` 取; 见「文件层与后备路径」表).
3. **文内定位**: 已知读过的文献 (`docs`/`query` 拿 doc_id) → `hits <doc_id> 关键词` 或 `search --doc <doc_id> 关键词` 列出全部出现位置 → `context` 逐处核对.
4. **元数据筛选**: `query --tag primary --year 1908 --sort page_count` 找一手史料; `docs` 看最近入库.
5. **实体关联**: `entities 曾国藩 -c 书架` 查归一实体 (别名命中曾文正/曾涤生) → `entity <id>` 取提及锚点 (跨文献证据链, 每条 `doc_id+page_num+block_num` 可接 `context` 核对原文) 与共现邻居 (同页共现人物) → 邻居 id 可继续 `entity` 展开多跳.

## 元数据订正（经用户授权）

> `xsf` CLI 无编辑命令; 订正走 Web API. 端点: `PATCH /collections/{书架}/doc/{doc_id}`, form 字段 `bib_data` = **完整 bib JSON 字符串** (非增量).

流程 (勘误四步):

1. **拉当前 bib**: `query --title ...` / `docs` 定位 doc → 取 `bib_data` 原文解析.
2. **改字段后整体回写**: 在解析出的 dict 上改 (year/number/journal/author...), 整体 `json.dumps` 回写——不可只发改动键, 其余字段会丢.
3. **回读验证**: 再次 `query` 该条, 核对改后字段.
4. **cite_key 副作用检查**: PATCH 触发服务端**自动重算 cite_key** (如 `hugheswarrington2026artificial` → `...2025...`); 改前先 grep 库内对旧 cite_key 的引用, 有活跃引用需同步更新.

纪律: 单条勘误 (有外部权威依据, 如 Crossref/期刊官网) 授权后可直接执行并报告; 批量改动先列清单 (id/现值/应为/依据) 待用户确认再执行. 文档上传/删除/重 OCR 仍走 Web 界面, 不在本 skill 范围.

## 注意事项

- OCR 文本可能有识别错误, 繁简体差异由检索层自动互转 (变体扩展), 但引文务必以 `context` 原文为准.
- 全文端点 `/doc/{id}/content` 已在服务端下线 (2026-12-02 随 Wiki 知识地图功能移除, v0.3.8 无此路由); `xsf_api.py` 相应不再提供 `content` 子命令, 不要再调用.
- 连接失败 = 脚本自动按服务链顺延 (本机→内网), 全挂时检查各机连通性或用 `XSF_URL` 手动指定.
- 检索词含引号 `"` 可能触发服务端 FTS 语法 500 (unterminated string), 避免在 q 里用引号; 不存在的书架报 500 no such table (先用 `collections` 核对书架名); 「测试」书架 db 为空文件 (历史遗留), 各命令均 500, 不可用.
- 本 skill 检索只读; 元数据订正仅限「元数据订正」节所述 PATCH 范围, 其余写操作不在此.
