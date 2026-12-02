"""OpenAI 兼容 / DashScope 原生 embedding 调用 (2026-12-02)。

texts → vectors。批量、重试、按 index 对齐。

provider 解析走 config.get_embed_provider_cfg (embed_api 优先, 回退 llm_chat)。

端点两种协议, 自动探测:
- OpenAI 兼容: POST {base}/embeddings            {"model","input":[...]}
- DashScope 原生: POST {base}/services/embeddings/text-embedding/text-embedding
  （base 形如 https://.../api/v1, 阿里云百炼控制台给的默认地址）

404/405 时自动换下一种, 成功后进程内记住该 base 的协议。
实测可用: qwen3.7-text-embedding-flash (1024 维, ¥0.125/M token)。
"""

import time

import requests

from .config import get_embed_provider_cfg

_NATIVE_SUFFIX = '/services/embeddings/text-embedding/text-embedding'
_EP_CACHE = {}       # {base_url: [(url, kind), ...]}


class EmbedNotConfigured(RuntimeError):
    """未配置 embedding provider。"""


def _candidates(cfg: dict) -> list:
    """候选 (url, kind)。OpenAI 兼容优先, 再 DashScope 原生。"""
    base = (cfg.get('base_url') or '').rstrip('/')
    if not base:
        raise EmbedNotConfigured('embedding provider 缺少 base_url')
    if base in _EP_CACHE:
        return _EP_CACHE[base]
    if base.endswith('/embeddings'):
        out = [(base, 'openai')]
    elif base.endswith('/api/v1'):
        # 用户填了百炼原生 base: 先试 OpenAI 兼容的同主机路径, 再原生
        host = base[:-len('/api/v1')]
        out = [(host + '/compatible-mode/v1/embeddings', 'openai'),
               (base + _NATIVE_SUFFIX, 'native')]
    else:
        out = [(base + '/embeddings', 'openai')]
    _EP_CACHE[base] = out
    return out


def _payload(texts: list, model: str, dimensions: int, kind: str) -> dict:
    body = {'model': model}
    if kind == 'native':
        body['input'] = {'texts': texts}
    else:
        body['input'] = texts
    if dimensions:
        body['dimensions'] = int(dimensions)
    return body


def _parse(data: dict, kind: str, n: int) -> list:
    if kind == 'native':
        items = ((data.get('output') or {}).get('embeddings')) or []
        items = sorted(items, key=lambda d: d.get('text_index', 0))
    else:
        items = data.get('data') or []
        items = sorted(items, key=lambda d: d.get('index', 0))
    if len(items) != n:
        raise RuntimeError(
            f'embedding 返回条数不符: 期望 {n}, 实得 {len(items)}')
    return [d['embedding'] for d in items]


def embed_texts(texts: list[str], provider_id: str = None,
                cfg: dict = None, dimensions: int = None,
                timeout: float = 120.0, retries: int = 3) -> list[list[float]]:
    """批量取向量。返回顺序与输入一致; 失败抛异常。

    cfg 显式给出时跳过 provider 解析 (测试/自定义端点用)。
    """
    if not texts:
        return []
    if cfg is None:
        try:
            cfg = get_embed_provider_cfg(provider_id)
        except RuntimeError as e:
            raise EmbedNotConfigured(str(e))
    model = cfg.get('model') or 'qwen3.7-text-embedding-flash'
    clean = [str(t or '')[:8000] or ' ' for t in texts]
    headers = {'Content-Type': 'application/json'}
    if cfg.get('api_key'):
        headers['Authorization'] = f"Bearer {cfg['api_key']}"

    cands = _candidates(cfg)
    last_err = None
    for ci, (url, kind) in enumerate(cands):
        body = _payload(clean, model, dimensions, kind)
        for attempt in range(max(1, retries)):
            try:
                resp = requests.post(url, json=body, headers=headers,
                                     timeout=timeout)
            except requests.RequestException as e:
                last_err = e
                time.sleep(min(2 ** attempt, 8))
                continue
            if resp.status_code in (404, 405) and ci + 1 < len(cands):
                last_err = RuntimeError(
                    f'{url} HTTP {resp.status_code} (试下一协议)')
                break            # 换协议, 不在同一 URL 重试
            if resp.status_code in (429, 500, 502, 503, 504):
                last_err = RuntimeError(
                    f'embedding HTTP {resp.status_code}: {resp.text[:200]}')
                time.sleep(min(2 ** attempt, 8))
                continue
            if resp.status_code != 200:
                detail = resp.text[:400]
                try:
                    err = resp.json()
                    detail = ((err.get('error') or {}).get('message')
                              or detail)
                except (ValueError, AttributeError):
                    pass
                raise RuntimeError(
                    f'embedding 请求失败 HTTP {resp.status_code}: {detail} '
                    f'(model={model}; url={url})')
            data = resp.json()
            out = _parse(data, kind, len(clean))
            # 命中的协议置顶, 后续调用免探测
            _EP_CACHE[(cfg.get('base_url') or '').rstrip('/')] = (
                [(url, kind)] + [c for c in cands if c[0] != url])
            return out
    raise RuntimeError(f'embedding 调用失败 (已试 {len(cands)} 个端点): '
                       f'{last_err}')