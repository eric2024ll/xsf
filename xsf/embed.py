"""OpenAI 兼容 embedding 调用 (2026-12-02, 目录树语义路 P2)。

只做一件事: texts → vectors。批量、重试、按 index 对齐。
provider 解析走 config.get_embed_provider_cfg (embed_api 优先, 回退 llm_chat)。

实测可用模型: qwen3.7-text-embedding-flash (阿里云百炼, 1024 维默认,
¥0.125/M token, OpenAI 兼容 /embeddings)。
"""

import time

import requests

from .config import get_embed_provider_cfg


class EmbedNotConfigured(RuntimeError):
    """未配置 embedding provider。"""


def _endpoint(cfg: dict) -> str:
    url = (cfg.get('base_url') or '').rstrip('/')
    if not url:
        raise EmbedNotConfigured('embedding provider 缺少 base_url')
    if url.endswith('/embeddings'):
        return url
    return url + '/embeddings'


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
    url = _endpoint(cfg)
    headers = {'Content-Type': 'application/json'}
    if cfg.get('api_key'):
        headers['Authorization'] = f"Bearer {cfg['api_key']}"
    body = {
        'model': cfg.get('model') or 'qwen3.7-text-embedding-flash',
        'input': [str(t or '')[:8000] or ' ' for t in texts],
    }
    if dimensions:
        body['dimensions'] = int(dimensions)

    last_err = None
    for attempt in range(max(1, retries)):
        try:
            resp = requests.post(url, json=body, headers=headers,
                                 timeout=timeout)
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
                    f'(model={body["model"]})')
            data = resp.json()
            items = data.get('data') or []
            if len(items) != len(texts):
                raise RuntimeError(
                    f'embedding 返回条数不符: 期望 {len(texts)}, '
                    f'实得 {len(items)}')
            items = sorted(items, key=lambda d: d.get('index', 0))
            return [d['embedding'] for d in items]
        except requests.RequestException as e:
            last_err = e
            time.sleep(min(2 ** attempt, 8))
    raise RuntimeError(f'embedding 调用失败 (重试 {retries} 次): {last_err}')