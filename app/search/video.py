"""Public video identity, evidence and fallback rules shared by the API and exports."""
import hashlib
import json
import math
import re
from urllib.parse import parse_qs, urlencode, urlparse

def object_json(value: object) -> dict:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return {}
    value = value.strip()
    if value.startswith('```'):
        value = re.sub(r'^```(?:json)?\s*|\s*```$', '', value)
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}

def integer(value: object, default: int, low: int, high: int) -> int:
    try:
        n = float(value)
        if not math.isfinite(n):
            return default
        return max(low, min(int(n), high))
    except (ValueError, TypeError, OverflowError):
        return default

def clean(value: object, limit: int = 1000) -> str:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ''
    return re.sub(r'<[^>]*>', '', str(value)).strip()[:limit]

def web_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 3000:
        return ''
    try:
        p = urlparse(value.strip())
        if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password:
            return ''
        if any(c in value for c in ('\n', '\r', '\t', ' ', '<', '>')):
            return ''
        return value.strip()
    except ValueError:
        return ''

def envelope(code: str = "", message: str = "", results: list[dict] | None = None,
             data: dict | None = None, warnings: list[str] | None = None) -> dict:
    payload = {'results': results or []}
    if data:
        payload.update(data)
    return {'status': 'error' if code and code not in ('NO_RESULT', 'DISABLED') else 'success',
            'error_code': code or None, 'message': message, 'data': payload,
            'meta': {'found': bool(payload['results']), 'returned': len(payload['results']),
                     'warnings': warnings or []}}

def http_error(status_code: int, body: object) -> tuple[str, str]:
    code = integer(status_code, 0, 0, 599)
    if code == 0:
        return 'UPSTREAM_UNAVAILABLE', '网络请求失败或超时，请稍后重试。'
    if code in (401, 403):
        return 'AUTH_ERROR', '上游鉴权失败，请检查工具凭据和访问范围。'
    if code == 429:
        return 'RATE_LIMITED', '上游请求额度或频率受限，请稍后重试。'
    if code != 200:
        return 'UPSTREAM_ERROR', '上游返回 HTTP ' + str(code) + '。'
    parsed = object_json(body)
    if not parsed:
        return 'INVALID_RESPONSE', '上游未返回有效 JSON 对象。'
    if parsed.get('error') or parsed.get('errors'):
        return 'UPSTREAM_ERROR', '上游返回业务错误；未将错误当作检索资料。'
    return '', ''

PLATFORMS = {'bilibili': 'bilibili.com', 'douyin': 'douyin.com', 'ixigua': 'ixigua.com', 'youtube': 'youtube.com'}

def video_identity(raw_url: object) -> dict[str, str] | None:
    url = web_url(raw_url)
    if not url:
        return None
    p = urlparse(url)
    host = p.hostname.lower()
    # Unwrap visible Google destination parameters without following a redirect.
    if host in ('www.google.com', 'google.com') and p.path == '/url':
        qs = parse_qs(p.query)
        url = web_url((qs.get('q') or qs.get('url') or [''])[0])
        if not url:
            return None
        p = urlparse(url)
        host = p.hostname.lower()
    def matches(domain: str) -> bool:
        return host == domain or host.endswith('.' + domain)
    platform, vid, embed, canonical = '', '', '', ''
    if matches('bilibili.com'):
        match = re.fullmatch(r'/video/(BV[0-9A-Za-z]{10}|av[0-9]+)(?:/)?', p.path)
        if not match:
            return None
        platform, vid = 'bilibili', match.group(1)
        page = integer((parse_qs(p.query).get('p') or [1])[0], 1, 1, 999)
        canonical = 'https://www.bilibili.com/video/' + vid + ('?p=' + str(page) if page > 1 else '')
        embed = 'https://player.bilibili.com/player.html?' + urlencode({'bvid' if vid.startswith('BV') else 'aid': vid if vid.startswith('BV') else vid[2:], 'page': page, 'autoplay': 0})
    elif matches('douyin.com'):
        match = re.fullmatch(r'/video/([0-9]+)(?:/)?', p.path)
        if not match:
            return None
        platform, vid = 'douyin', match.group(1)
        canonical = 'https://www.douyin.com/video/' + vid
    elif matches('ixigua.com'):
        match = re.fullmatch(r'/(?:video/)?([0-9]+)(?:/)?', p.path)
        if not match:
            return None
        platform, vid = 'ixigua', match.group(1)
        canonical = 'https://www.ixigua.com/' + vid
    elif matches('youtube.com') or host == 'youtu.be':
        if host == 'youtu.be':
            candidate = p.path.strip('/')
        elif p.path == '/watch':
            candidate = (parse_qs(p.query).get('v') or [''])[0]
        else:
            match = re.fullmatch(r'/(?:shorts|embed)/([A-Za-z0-9_-]{11})/?', p.path)
            candidate = match.group(1) if match else ''
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}', candidate):
            return None
        platform, vid = 'youtube', candidate
        canonical = 'https://www.youtube.com/watch?v=' + vid
        embed = 'https://www.youtube.com/embed/' + vid
    else:
        return None
    return {'platform': platform, 'video_id': vid, 'url': canonical, 'embed_url': embed}

def normalize(status_code: int, body: dict, query: str, top_k: int = 3, platform: str = "all",
              engine: str = "google_videos", previous: dict | None = None) -> dict:
    code, message = http_error(status_code, body)
    parsed = object_json(body)
    results, warnings, seen = [], [], set()
    if code:
        output = envelope(code, message)
        output['meta']['engine'] = engine
        return {'result': output, 'needs_fallback': engine == 'google_videos' and code in ('UPSTREAM_UNAVAILABLE', 'UPSTREAM_ERROR', 'INVALID_RESPONSE')}
    candidates = []
    expected = ('videos', 'videos_carousel', 'shorts') if engine == 'google_videos' else ('organic_results',)
    has_results_field = any(isinstance(parsed.get(key), list) for key in expected)
    for key in expected:
        if isinstance(parsed.get(key), list):
            candidates.extend(parsed[key])
    unresolved = 0
    for item in candidates[:100]:
        if not isinstance(item, dict):
            continue
        identity = video_identity(item.get('link') or item.get('url'))
        if not identity:
            if item.get('link_token'):
                unresolved += 1
            continue
        if platform != 'all' and identity['platform'] != platform:
            continue
        if identity['url'] in seen:
            continue
        seen.add(identity['url'])
        thumb = item.get('thumbnail')
        if isinstance(thumb, dict):
            thumb = thumb.get('static') or thumb.get('url')
        title = clean(item.get('title'), 250)
        if not title:
            continue
        results.append({**identity, 'source_id': 'video-' + hashlib.sha256(identity['url'].encode()).hexdigest()[:16],
                        'type': 'video', 'title': title, 'source': identity['platform'],
                        'snippet': clean(item.get('snippet') or item.get('description'), 1000),
                        'thumbnail_url': web_url(thumb), 'duration': clean(item.get('length') or item.get('duration'), 40),
                        'published_at': clean(item.get('date'), 80), 'query': query,
                        'evidence_level': 'search_metadata', 'playback_verified': False})
        if len(results) >= integer(top_k, 3, 1, 10):
            break
    if unresolved:
        warnings.append('部分搜索结果只有待解析的 link_token，已跳过，未生成或猜测目标链接。')
    if engine == 'google':
        warnings.append('使用限定站点的普通搜索作为视频搜索后备；仅保留已识别的视频详情页。')
    if previous and isinstance(previous, dict) and previous.get('error_code') not in (None, '', 'NO_RESULT'):
        warnings.append('首选视频搜索未完成：' + str(previous.get('error_code')))
    if not has_results_field and not parsed.get('search_information'):
        output = envelope('INVALID_RESPONSE', '搜索响应没有已知结果字段。', warnings=warnings)
    else:
        output = envelope('' if results else 'NO_RESULT', '' if results else '没有找到可识别的视频详情页。', results, warnings=warnings)
    output['meta']['engine'] = engine
    output['meta']['playback_checked'] = False
    return {'result': output, 'needs_fallback': engine == 'google_videos' and not results}

def prepare(query: str, top_k: int = 3, platform: str = "all", enabled: int = 1) -> dict:
    q = ' '.join(query.split()) if isinstance(query, str) else ''
    k = integer(top_k, 3, 1, 10)
    platform = platform or 'all'
    result = {'valid': False, 'search_query': '', 'top_k': k, 'platform': platform, 'error': envelope()}
    if str(enabled) not in ('1', '1.0'):
        result['error'] = envelope('DISABLED', '联网检索已关闭，未调用视频搜索服务。')
        return result
    if not q or len(q) > 250 or platform not in ('all', *PLATFORMS):
        result['error'] = envelope('INVALID_INPUT', 'query 需为 1 至 250 字，platform 仅支持 all/bilibili/douyin/ixigua/youtube。')
        return result
    domains = list(PLATFORMS.values()) if platform == 'all' else [PLATFORMS[platform]]
    result.update(valid=True, search_query=q + ' (' + ' OR '.join('site:' + h for h in domains) + ')')
    return result
