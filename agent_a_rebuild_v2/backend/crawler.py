"""
网页正文爬取模块（增强版 · 反爬优化 · 对齐老站 D:\\灵码\\news_summary_system2.0）

汲取老站已验证可靠的能力，并修补其缺点：
  优点（已吸收）：
    1. 今日头条官方 API（/api/article/detail/）多端点 + 多策略 ID 提取
       —— 「头条号稳定抓取」的关键，纯 API 不依赖浏览器渲染。
    2. 各媒体专属内容选择器（新华社/人民网/中青网/央视/新浪/搜狐/网易/腾讯/澎湃/微信…）
    3. 随机 UA 池（桌面+移动）+ 完整浏览器头，模拟真实访问。
    4. 移动端 SSR 兜底：头条移动页内联 window._SSR_HYDRATED_DATA，纯 requests 即可拿到正文。
    5. 错误页检测 + 搜索引擎快照兜底（最后手段）。
  修补（相对老站）：
    A. 解析统一用内置 html.parser（不依赖 lxml，避免 parser 缺失导致整条链路崩）。
    B. 新增「Playwright 可选层」：装了 playwright 就启用无头浏览器渲染 JS 动态页
       （头条/中青网这类页面靠它兜底），没装则静默跳过 —— 绝不报「驱动没装」崩溃。
    C. 短链接重定向预解析（m.toutiao.com/is/xxx 等），先拿真实 URL 再提取 ID。

设计原则（用户明确要求）：
  - 装 Playwright 就更强、没装也不崩（不强制依赖浏览器自动化）。
  - 每个兜底仅上一层失败后才尝试，超时收紧，不反复死磕。
  - 任何一层异常都被吞掉优雅返回 None，不阻塞主流程。
"""
import re
import json
import random
from typing import Optional, Dict, Tuple
from urllib.parse import urlparse, parse_qs

import requests
from bs4 import BeautifulSoup
import logging

logger = logging.getLogger(__name__)

from backend.source_resolver import detect_media_source

# ============ UA 池（桌面 + 移动，轮换）============
UA_POOL = [
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36 Edg/121.0.0.0',
    # 移动端（很多媒体对移动端限制更松，中青网/头条移动 SSR 靠此抓到）
    'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1',
    'Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Mobile Safari/537.36',
    'Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1',
]
MOBILE_UA = UA_POOL[5]  # iPhone，作为移动端 SSR/兜底固定 UA

REFERER_POOL = [
    'https://www.baidu.com/', 'https://www.google.com/', 'https://cn.bing.com/',
    'https://www.sogou.com/', 'https://weibo.com/', '',
]

# 错误页关键词（命中则视为抓取失败，不当正文）
ERROR_KEYWORDS = [
    '页面不存在', '访问错误', '页面未找到', '404 Not Found', '404页面',
    '您访问的页面不存在', '访问过于频繁', '请求频率过高', '服务不可用',
    '系统繁忙', '请稍后再试', '该内容已被删除', '文章不存在',
    '用户反馈渠道', '内容已被作者删除',
]

# ============ 各媒体专属选择器（domain 子串匹配）============
MEDIA_SELECTORS = {
    'xinhuanet.com': {'title': ['h1', '.title', '#title', '.article-title'],
                      'content': ['#detail', '.article', '.main-content', '.text-body', '.article-content'],
                      'author': ['.editor', '.author', '.source']},
    'people.com.cn': {'title': ['h1', '.title', '#p_title', '.box_title'],
                      'content': ['#rwb_zw', '.box_con', '.show_text', '.article', '#content'],
                      'author': ['.editor', '.source', '.author']},
    'ce.cn': {'title': ['h1', '.title', '#title'],
              'content': ['#Main_Content_Val', '.main_content', '.article', '.text', '.ep-content'],
              'author': ['.editor', '.source', '.author']},
    'cctv.com': {'title': ['h1', '.title', '#title', '.article-title'],
                 'content': ['.article_content', '#content_body', '.main_content', '.text', '.cnt_bd'],
                 'author': ['.editor', '.source', '.author']},
    'chinanews.com': {'title': ['h1', '.title', '#title'],
                      'content': ['.left_zw', '.content', '#cont_1_2', '.article', '.con_left'],
                      'author': ['.editor', '.source', '.author']},
    'gmw.cn': {'title': ['h1', '.title', '#articleTitle'],
               'content': ['.content', '#contentMain', '.article', '.article-text', '.u-detail'],
               'author': ['.editor', '.source', '.author']},
    'gov.cn': {'title': ['h1', '.title', '#title'],
               'content': ['#UCAP-CONTENT', '.article', '.content', '.main-content', '.pages_content'],
               'author': ['.editor', '.source']},
    # 中青网 / 中国青年报（用户重点点名：原系统抓不到）
    'cyol.com': {'title': ['h1', '.title', '.article-title', '#title'],
                 'content': ['.article-content', '.TRS_Editor', '.con_txt', '#content', '.text_c',
                             '.content-box', '.article-text', '.s-content', '.article'],
                 'author': ['.source', '.author', '.editor', '.article-src']},
    'youth.cn': {'title': ['h1', '.title', '.article-title'],
                 'content': ['.article-content', '.content', '#content', '.text_c', '.TRS_Editor',
                             '.article-text', '.content-box', '.article'],
                 'author': ['.source', '.author', '.editor']},
    'sina.com.cn': {'title': ['h1', '.title', '.main-title'],
                    'content': ['.article', '.article-content', '#artibody', '.content', '.article__content'],
                    'author': ['.source', '.author', '.show_author', '.date-source']},
    'sohu.com': {'title': ['h1', '.title', '.article-title'],
                 'content': ['.article', '.article-content', '#contentText', '.text', '.article__content'],
                 'author': ['.source', '.author', '.name']},
    '163.com': {'title': ['h1', '.title', '.post_title'],
                'content': ['.post_body', '.article', '.content', '#content', '.post_content'],
                'author': ['.source', '.author', '.post_author']},
    'qq.com': {'title': ['h1', '.title', '#title', '.article-title'],
               'content': ['.article', '.article-content', '#content', '.content-article', '.rich_media_content'],
               'author': ['.source', '.author', '.article-src']},
    'thepaper.cn': {'title': ['h1', '.title', '.article_title'],
                    'content': ['.article-content', '.news-content', '.content', '.rich-text'],
                    'author': ['.source', '.author']},
    'toutiao.com': {'title': ['h1', '.article-title', '.title'],
                    'content': ['.article-content', '.article__content', '[class*="article-content"]',
                                '.pgc-content', '.rich-text', '.article-detail'],
                    'author': ['.author-name', '.user-name', '.source-content', '.article-author']},
    'zhihu.com': {'title': ['h1', '.ArticleItem-title'],
                  'content': ['.RichText', '.Post-RichTextContainer', '.ContentItem-title', '.article-content'],
                  'author': ['.AuthorInfo-name']},
    'mp.weixin.qq.com': {'title': ['#activity-name', 'h1'],
                         'content': ['#js_content', '.rich_media_content', '.article-content'],
                         'author': ['#js_name', '.rich_media_meta_text']},
    'ifeng.com': {'title': ['h1', '.title'],
                  'content': ['.article_content', '#main_content', '.article', '.text', '.news-content'],
                  'author': ['.source', '.author', '.ss_author']},
    'huanqiu.com': {'title': ['h1', '.title', '.article-title'],
                    'content': ['.article-content', '.content', '.article', '.l-context', '.show_text'],
                    'author': ['.source', '.author', '.editor']},
}

# 通用兜底选择器（无专属配置时使用）
CONTENT_SELECTORS = [
    'article', '.article-content', '.post-content', '.news-content', '.content',
    '.main-content', '#content', '.article-body', '.story-body', '.entry-content',
    '.article-detail', '[role="article"]', '.article', '.show_text', '.text-body',
    '#detail', '#rwb_zw', '.left_zw',
]


# ============ 视频链接识别 ============
def is_video_url(url: str) -> bool:
    """判断一个 URL 是否指向视频，抓取时自动走视频处理流程。"""
    u = (url or '').lower()
    for d in ('bilibili.com', 'b23.tv', 'youtube.com', 'youtu.be', 'douyin.com',
              'ixigua.com', 'weibo.com/tv', 'v.qq.com', 'v.youku.com', 'iqiyi.com',
              'mgtv.com', 'haokan.baidu.com', 't.cn'):
        if d in u:
            return True
    if re.search(r'(/video/|/tv/|/shipin/|/v/|/live/|/play/|/vod/)', u):
        return True
    if 'cctv' in u and ('video' in u or '/v_' in u or 'm-live' in u):
        return True
    return False


def is_valid_url(url: str) -> bool:
    """校验 URL 格式"""
    return bool(re.match(r'^https?://[^\s/$.?#].[^\s]*$', url or ''))


# ============ 请求头 ============
def _random_headers(mobile: bool = False) -> Dict[str, str]:
    """生成随机浏览器请求头；mobile=True 时优先用移动端 UA。"""
    if mobile:
        ua = MOBILE_UA
    else:
        ua = random.choice(UA_POOL)
    ref = random.choice(REFERER_POOL)
    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip, deflate",
        "Referer": ref,
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "Cache-Control": "max-age=0",
    }
    if 'Chrome' in ua or 'Edg' in ua:
        if 'Edg' in ua:
            headers['Sec-Ch-Ua'] = '"Not A(Brand";v="8", "Chromium";v="121", "Microsoft Edge";v="121"'
        else:
            headers['Sec-Ch-Ua'] = '"Not A(Brand";v="8", "Chromium";v="121"'
        headers['Sec-Ch-Ua-Mobile'] = '?1' if 'Mobile' in ua else '?0'
        headers['Sec-Ch-Ua-Platform'] = '"Android"' if 'Android' in ua else (
            '"macOS"' if 'Mac' in ua else '"Windows"')
    return headers


def _get(url: str, headers: Dict[str, str], timeout: int):
    """单次 GET；遇 SSL 证书异常时谨慎回退 verify=False（仅在 SSL 错误时）。"""
    try:
        return requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
    except requests.exceptions.SSLError:
        return requests.get(url, headers=headers, timeout=timeout,
                            allow_redirects=True, verify=False)


def _parse_html(text: str) -> BeautifulSoup:
    """统一用内置 html.parser，避免 lxml 缺失导致整条链路崩溃。"""
    return BeautifulSoup(text, 'html.parser')


# ============ 今日头条 API（核心）============
def _extract_toutiao_id(url: str) -> Optional[str]:
    """从各种头条 URL 格式中提取文章 ID：
       /article/xxxx/  /a7xxxxx/  /is/iXXXX/  ?item_id=  ?id=  兜底正则长数字串"""
    try:
        parsed = urlparse(url)
        path = parsed.path.strip('/')
        parts = path.split('/')

        # /article/xxxx/
        if len(parts) >= 2 and parts[0] == 'article':
            pid = parts[1].rstrip('/')
            if pid.isdigit():
                return pid
        # /a7xxxxxxxxx/
        if path.startswith('a') and len(path) > 1:
            pid = path.rstrip('/').lstrip('a')
            if pid.isdigit():
                return pid
        # 查询参数
        q = parse_qs(parsed.query)
        for k in ('item_id', 'id'):
            if k in q and q[k][0].isdigit():
                return q[k][0]
        # 正则兜底：15 位以上数字串（头条 ID 通常 19 位）
        m = re.search(r'(\d{15,})', url)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def _resolve_short_link(url: str, timeout: int) -> str:
    """头条短链（m.toutiao.com/is/xxx）先跟随重定向拿到真实 URL，便于提取 ID。"""
    try:
        resp = requests.head(url, timeout=min(timeout, 5), allow_redirects=False, verify=False)
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get('Location', '')
            if loc:
                return loc
    except Exception:
        pass
    return url


def _extract_toutiao_author(node: dict) -> str:
    """从头条文章 JSON 节点中提取真实作者/媒体名（多字段候选回退）。

    头条 API / SSR 返回结构中，媒体名可能藏在多个字段：
      - source / media_name（最常见）
      - media_user.screen_name / user_info.screen_name（头条号/评论号真实账号名）
    仅当以上全部为空才返回 ''，交由上层兜底为 '今日头条'（大幅降低误兜底概率）。
    """
    if not isinstance(node, dict):
        return ''
    cands = [
        node.get('source', ''),
        node.get('media_name', ''),
    ]
    for key in ('media_user', 'user_info', 'media_info'):
        sub = node.get(key)
        if isinstance(sub, dict):
            cands.append(sub.get('screen_name', '') or sub.get('name', ''))
    for raw in cands:
        a = re.sub(r'记者.*', '', (raw or '')).replace('本报记者', '').strip()
        if a and a not in ('今日头条',):
            return a
    return ''


def _parse_toutiao_json(article_id: str, data: dict) -> Optional[Dict[str, str]]:
    """从头条 API 的 JSON 中提取结构化正文。"""
    art = None
    try:
        if isinstance(data, dict):
            if data.get('message') == 'success' and data.get('data'):
                art = data['data']
            elif isinstance(data.get('data'), dict):
                art = data['data']
            elif 'itemInfo' in data:
                art = data['itemInfo'].get('item', {})
    except Exception:
        return None
    if not isinstance(art, dict):
        return None

    title = art.get('title', '')
    html = art.get('content', '') or art.get('content_html', '')
    content = ''
    if html:
        content = _parse_html(html).get_text(separator='\n', strip=True)
    content = _strip_page_footer(content)
    if not title or not content:
        return None

    author = _extract_toutiao_author(art)
    source = f'头条号"{author}"' if author else '今日头条'
    return {
        'title': title,
        'content': f"{title}\n\n{content}",
        'source': source,
        'publish_time': art.get('publish_time', '') or '',
        'url': '',
    }


def _fetch_toutiao_api(url: str, timeout: int = 10) -> Optional[Dict[str, str]]:
    """调用今日头条官方 API 获取结构化正文（多端点 + 多 ID 策略）。"""
    article_id = _extract_toutiao_id(url)
    if not article_id:
        return None

    api_urls = [
        f"https://www.toutiao.com/api/article/detail/?article_id={article_id}",
        f"https://m.toutiao.com/api/article/detail/?article_id={article_id}",
        f"https://m.toutiao.com/i{article_id}/info/",
    ]
    headers = {
        'User-Agent': MOBILE_UA,
        'Referer': url,
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9',
    }
    for api_url in api_urls:
        try:
            r = _get(api_url, headers, timeout)
            if r.status_code != 200:
                continue
            data = r.json()
            res = _parse_toutiao_json(article_id, data)
            if res:
                res['url'] = url
                return res
        except Exception:
            continue
    return None


def _fetch_toutiao_mobile_ssr(url: str, timeout: int = 10) -> Optional[Dict[str, str]]:
    """移动端 SSR 兜底：抓 m.toutiao.com/i{id}/，从内联 window._SSR_HYDRATED_DATA 取正文。
       老站验证有效，纯 requests，无需浏览器。"""
    article_id = _extract_toutiao_id(url)
    if not article_id:
        return None
    murl = f"https://m.toutiao.com/i{article_id}/"
    headers = {
        'User-Agent': MOBILE_UA,
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9',
        'Referer': url,
    }
    try:
        r = _get(murl, headers, timeout)
        if r.status_code != 200:
            return None
        r.encoding = r.apparent_encoding or 'utf-8'
        m = re.search(r'window\._SSR_HYDRATED_DATA\s*=\s*(\{.*?\});', r.text, re.DOTALL)
        if not m:
            return None
        try:
            data = json.loads(m.group(1))
        except Exception:
            return None

        info = None
        if isinstance(data, dict):
            if 'articleInfo' in data:
                info = data['articleInfo']
            elif 'data' in data and isinstance(data['data'], dict) and 'articleInfo' in data['data']:
                info = data['data']['articleInfo']

        if not isinstance(info, dict):
            return None
        title = info.get('title', '')
        content = info.get('content', '')
        if not title or not content:
            return None
        content = _parse_html(content).get_text(separator='\n', strip=True)
        content = _strip_page_footer(content)
        author = _extract_toutiao_author(info)
        source = f'头条号"{author}"' if author else '今日头条'
        return {
            'title': title,
            'content': f"{title}\n\n{content}",
            'source': source,
            'publish_time': info.get('publishTime', '') or info.get('publish_time', '') or '',
            'url': url,
        }
    except Exception:
        return None


# ============ 解析辅助 ============
def _extract_title(soup: BeautifulSoup) -> str:
    h1 = soup.find('h1')
    if h1 and h1.get_text(strip=True):
        return h1.get_text(strip=True)
    t = soup.find('title')
    if t and t.get_text(strip=True):
        return t.get_text(strip=True).replace('_', ' ').split('-')[0].strip()
    og = soup.find('meta', property='og:title')
    if og and og.get('content'):
        return og.get('content', '').strip()
    return ''


def _extract_publish_time(soup: BeautifulSoup, cfg: dict) -> str:
    for sel in cfg.get('publish_time', ['.time', '.pub-time', '.date', '.source-time']):
        el = soup.select_one(sel)
        if el and el.get_text(strip=True):
            return el.get_text(strip=True)
    # 常见 meta
    for prop in ('article:published_time', 'publishdate', 'publishDate'):
        m = soup.find('meta', attrs={'property': prop}) or soup.find('meta', attrs={'name': prop})
        if m and m.get('content'):
            return m.get('content', '').strip()
    return ''


def _detect_error_page(soup: BeautifulSoup) -> bool:
    """命中错误关键词则视为抓取失败。"""
    h = soup.find('h1') or soup.find('title')
    if h:
        txt = h.get_text(strip=True)
        if any(k in txt for k in ('页面不存在', '404', '访问错误', '未找到', '已删除')):
            return True
    body = soup.find('body')
    if body:
        bt = body.get_text(strip=True)[:500]
        if any(k in bt for k in ERROR_KEYWORDS):
            return True
    return False


def _domain_key(url: str) -> str:
    domain = urlparse(url).netloc.lower()
    for key in MEDIA_SELECTORS:
        if key in domain:
            return key
    return ''


# ============ 网页页脚/噪声剥离（P1a）============
# 抓取正文末尾常被灌入的页脚噪声：责任编辑/版权/二维码/联系方式/作者简介固定块
# （如「西安邮电大学网络生态环境治理研究中心 / 负责人：李琳娜 / 联系电话…」）及模板残片
# （「七 学籍层面 / 暂无」）。命中即删整行，避免噪声被喂入生成链路。
_FOOTER_PATTERNS = [
    re.compile(r'责任编辑'), re.compile(r'责\s*编'), re.compile(r'审\s*校'),
    re.compile(r'校\s*对'), re.compile(r'编\s*辑\s*[:：]'),
    re.compile(r'版\s*权'), re.compile(r'©'), re.compile(r'\(c\)', re.I),
    re.compile(r'all rights reserved', re.I), re.compile(r'版权声明'), re.compile(r'版权所有'),
    re.compile(r'扫描[二二]维码'), re.compile(r'关注我们'), re.compile(r'点击关注'), re.compile(r'关注公众号'),
    re.compile(r'联系电话'), re.compile(r'邮箱地址'), re.compile(r'通信地址'),
    re.compile(r'手机号码'), re.compile(r'联系人[:：]'), re.compile(r'负责人[:：]'), re.compile(r'联系方式'),
    re.compile(r'本文[来源来]自'), re.compile(r'稿件来源'), re.compile(r'文章来源'),
    re.compile(r'西安邮电大学'), re.compile(r'网络生态环境治理研究中心'),
    re.compile(r'学籍层面'),
    re.compile(r'声明[:：].*(本网站|本网|转载)'),
]


# 常见中文姓氏——用于判定「记者 + 姓名」形态，避免把「记者注意到…」这类正文误当署名。
# 动机：实测「记者 + 任意2-4个汉字」的写法会误删正文（"记者注意到"被当成人名），
# 故改用「姓 + 名」的确定性判定。
_COMMON_SURNAMES = ('王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘'
                    '于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹'
                    '薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤柳柴瞿阎充慕连茹习宦艾鱼容'
                    '向古易慎戈廖庾终暨居衡步都耿满弘匡国文寇广禄阙东欧殳沃利蔚越夔隆师巩厍聂晁勾'
                    '敖融冷訾辛阚那简饶空曾毋沙乜养鞠须丰巢关蒯相查后荆红游竺权逯盖益桓公')
_NAME_RE = r'[' + _COMMON_SURNAMES + r'][\u4e00-\u9fa5]{1,2}(?:\s+[\u4e00-\u9fa5]{1,2}){0,2}'
# 行内署名：姓名后必须紧跟标点或行尾（否则是正文的一部分，不能删）
_NAME_INLINE = r'[' + _COMMON_SURNAMES + r'][\u4e00-\u9fa5]{1,2}(?=[，。；：、！？\s]|$)'


def _strip_paper_noise(content: str) -> str:
    """剥离「报纸版面 / 记者署名 / 网页导航」类噪声（2026-11-30 新增）。

    为什么单独做：实测 2330 条同源语料里，**48% 的原文带"来源署名行"、24% 带报纸名串、
    13% 带记者署名**，而这些噪声会直接被搬进摘要——生成结果含噪声的比例高达 **31%**
    （来源署名行 23%、报纸名串 5%、记者署名 4%、网页导航 1%）。
    与 `_strip_page_footer`（网站页脚）不同，这里处理的是**纸质报纸版面**与**新闻网站残片**。

    噪声常混在句子中间（如「…整个过程非常顺利首页|导航|电脑版。」），故除整行删除外
    还要做行内剥离。
    """
    if not content:
        return content

    # ① 整行删除
    line_pats = [
        re.compile(r'^《[^》]{2,20}》\s*\d{4}年\d{1,2}月\d{1,2}日\s*第?\s*\d{0,3}\s*版'),
        re.compile(r'^\s*[\u4e00-\u9fa5]{1,3}\s+[\u4e00-\u9fa5]{1,3}\s*《[^》]{2,20}》\s*[（(]?\d{4}年'),
        re.compile(r'^\s*(本报记者|记者|通讯员|全媒体记者|文/图|摄影|实习记者)\s*'
                   r'[\u4e00-\u9fa5]{2,4}(?:\s+[\u4e00-\u9fa5]{2,4}){0,2}\s*$'),
        re.compile(r'^\s*[\u4e00-\u9fa5]{2,8}(?:报|网|台|刊)全媒体记者\s*'
                   r'[\u4e00-\u9fa5]{2,4}(?:\s+[\u4e00-\u9fa5]{2,4}){0,2}\s*$'),
        re.compile(r'首页\s*[|｜/]\s*导航'),
        # 图片说明整行：「图片由AI生成。」「图片由视觉中国提供」「图为求职者」等。
        # 仅在整行（可带尾部标点）命中时删除，避免误伤正文里提到图片的句子。
        re.compile(r'^\s*图片由[\u4e00-\u9fa5A-Za-z0-9]{1,12}(?:生成|提供|拍摄|制作|供图)\s*[。.！!]?\s*$'),
        re.compile(r'^\s*(?:图为|图源|图片来源|供图)[：: ]?\s*[\u4e00-\u9fa5A-Za-z0-9]{1,20}\s*[。.！!]?\s*$'),
    ]
    kept = []
    for ln in content.split('\n'):
        s = ln.strip()
        if s and any(p.search(s) for p in line_pats):
            continue
        kept.append(ln)
    out = '\n'.join(kept)

    # ② 行内剥离（噪声夹在句子中间）
    inline_pats = [
        # 报纸版面： 《中国教育报》2025年01月09日 第02版
        (re.compile(r'《[^》]{2,20}》\s*\d{4}年\d{1,2}月\d{1,2}日\s*第?\s*\d{0,3}\s*版'), ''),
        (re.compile(r'《[^》]{2,20}》\s*[（(]\s*\d{4}年\d{1,2}月\d{1,2}日\s*第?\s*\d{0,3}\s*版\s*[）)]'), ''),
        # 作者署名形式： 晓 林《人民日报》  /  中国妇女报全媒体记者 茹希佳
        (re.compile(r'[\u4e00-\u9fa5]{1,3}\s+[\u4e00-\u9fa5]{1,3}\s*《[^》]{2,20}》'), ''),
        (re.compile(r'[\u4e00-\u9fa5]{2,8}(?:报|网|台|刊)全媒体记者\s*' + _NAME_INLINE), ''),
        (re.compile(r'本报记者\s*' + _NAME_INLINE), ''),
        (re.compile(r'(?<![角])记者\s+' + _NAME_INLINE), ''),
        (re.compile(r'(通讯员|全媒体记者|实习记者|摄影|文/图)\s*' + _NAME_INLINE), ''),
        # 网页导航残片
        (re.compile(r'首页\s*[|｜/]\s*导航\s*[|｜/]?\s*电脑版'), ''),
        (re.compile(r'首页\s*[|｜/]\s*导航'), ''),
        (re.compile(r'电脑版\s*[|｜/]?\s*手机版'), ''),
        # 来源标注行内形式
        (re.compile(r'来源[:：]\s*[\u4e00-\u9fa5A-Za-z]{2,12}(?=[，。；、\s]|$)'), ''),
        # 图片/图表署名：「供图/视觉中国」「图源：xxx」「制图：xxx」
        (re.compile(r'(供图|图源|制图|图片来源|新华社发)[/：: ]*[\u4e00-\u9fa5A-Za-z]{2,10}'), ''),
    ]
    for pat, rep in inline_pats:
        out = pat.sub(rep, out)

    # ③ 清理残留的孤立报纸名（《XX报》单独成串且不在句中）
    out = re.sub(r'\n\s*《[^》]{2,20}》\s*\n', '\n', out)
    return out.strip()


def _strip_page_footer(content: str) -> str:
    """剥离网页页脚/模板残片噪声。按行匹配，命中即删整行（保留空行维持段落）。"""
    if not content:
        return content
    content = _strip_paper_noise(content)
    lines = content.split('\n')
    kept = []
    for ln in lines:
        s = ln.strip()
        if not s:
            kept.append(ln)
            continue
        if any(p.search(s) for p in _FOOTER_PATTERNS):
            continue
        kept.append(ln)
    out = '\n'.join(kept)
    # 删后末尾或孤立的「暂无」模板残片行
    out = re.sub(r'\n*暂无\s*$', '', out)
    out = re.sub(r'\n暂无\n', '\n', out)
    return out.strip()


def _parse_content(soup: BeautifulSoup, url: str, media_key: str) -> Tuple[str, str, str, str]:
    """按专属选择器→通用选择器→<p>→body 逐级提取；返回 (title, content, source, publish_time)。"""
    title = _extract_title(soup)

    content = ''
    cfg = MEDIA_SELECTORS.get(media_key, {})
    # 1) 专属 content 选择器
    for sel in cfg.get('content', []):
        el = soup.select_one(sel)
        if el:
            paras = el.find_all('p')
            if paras:
                text = '\n'.join(p.get_text(strip=True) for p in paras if p.get_text(strip=True))
            else:
                text = el.get_text(separator='\n', strip=True)
            if len(text) > 80:
                content = text
                break
    # 2) 通用 content 选择器
    if not content:
        for sel in CONTENT_SELECTORS:
            el = soup.select_one(sel)
            if el:
                text = el.get_text(separator='\n', strip=True)
                if len(text) > 80:
                    content = text
                    break
    # 3) 全部 <p>
    if not content:
        paras = soup.find_all('p')
        if paras:
            content = '\n'.join(p.get_text(strip=True) for p in paras if p.get_text(strip=True))
    # 4) body 全文
    if not content:
        body = soup.find('body')
        if body:
            content = body.get_text(separator='\n', strip=True)

    # 来源识别：优先按域名识别权威媒体（避免把作者误当来源），
    # 仅当域名无法识别媒体时，才回退页面 meta author / og:site_name / author 选择器
    domain_src = detect_media_source(url, soup)
    if domain_src and domain_src != '未知来源' and '.' not in domain_src:
        # 命中已知媒体名（非裸域名、非未知）：如 paper.ce.cn → 经济日报
        source = domain_src
    else:
        source = ''
        meta_author = soup.find('meta', attrs={'name': 'author'})
        if meta_author and meta_author.get('content'):
            source = meta_author.get('content').strip()
        if not source:
            og_site = soup.find('meta', property='og:site_name')
            if og_site and og_site.get('content'):
                source = og_site.get('content').strip()
        if not source:
            for sel in cfg.get('author', []):
                el = soup.select_one(sel)
                if el and el.get_text(strip=True):
                    source = el.get_text(strip=True)
                    break
    # 头条号特殊 author 处理（兜底：域名识别未命中头条号具体账号时）
    if not source and 'toutiao.com' in (soup.find('meta', {'property': 'og:url'}) or {}).get('content', ''):
        for sel in ('.author-name', '.user-name', '[data-testid="author-name"]', '.source-content'):
            el = soup.select_one(sel)
            if el and el.get_text(strip=True):
                name = el.get_text(strip=True)
                if name not in ('关注', '分享', '收藏', '评论'):
                    source = f'头条号"{name}"'
                    break
    if not source:
        source = domain_src if domain_src else '未知来源'

    pub = _extract_publish_time(soup, cfg)
    content = _strip_page_footer(content)
    return title, content, source, pub


def _fetch_snapshot(url: str, timeout: int = 8) -> Optional[str]:
    """搜狗快照兜底（仅当直接请求整体失败时使用）。"""
    try:
        snap = f"https://snapshot.sogoucdn.com/v?&url={url}"
        r = _get(snap, _random_headers(), timeout)
        if r.status_code == 200 and len(r.text) > 1000:
            return r.text
    except Exception:
        pass
    return None


# ============ Playwright 可选层（装了启用，没装跳过，绝不崩）============
_PW_AVAILABLE: Optional[bool] = None
_PW_BROWSER = None


def is_playwright_available() -> bool:
    """检测 Playwright 是否可用（缓存结果，避免每次请求重复 import 开销）。"""
    global _PW_AVAILABLE
    if _PW_AVAILABLE is None:
        try:
            import importlib
            importlib.import_module('playwright')
            _PW_AVAILABLE = True
        except Exception:
            _PW_AVAILABLE = False
    return _PW_AVAILABLE


def _get_playwright_browser():
    """懒加载并复用 Playwright 无头浏览器（全局单例）。失败返回 None。"""
    global _PW_BROWSER
    if _PW_BROWSER is not None:
        return _PW_BROWSER
    try:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        _PW_BROWSER = pw.chromium.launch(
            headless=True,
            args=['--disable-blink-features=AutomationControlled',
                  '--disable-dev-shm-usage', '--no-sandbox', '--disable-gpu'],
        )
        return _PW_BROWSER
    except Exception:
        _PW_BROWSER = None
        return None


def _fetch_with_playwright(url: str, timeout: int = 15) -> Optional[Dict[str, str]]:
    """Playwright 无头浏览器渲染（JS 动态页兜底）。未安装则返回 None，不抛异常。"""
    if not is_playwright_available():
        return None
    browser = _get_playwright_browser()
    if browser is None:
        return None
    context = None
    try:
        context = browser.new_context(
            viewport={'width': 1280, 'height': 900},
            user_agent=random.choice(UA_POOL),
            locale='zh-CN',
            timezone_id='Asia/Shanghai',
        )
        context.add_init_script("Object.defineProperty(navigator, 'webdriver', { get: () => undefined });")
        page = context.new_page()
        page.goto(url, timeout=timeout * 1000, wait_until='domcontentloaded')
        try:
            page.wait_for_selector('body', timeout=3000)
        except Exception:
            pass
        html = page.content()
        if not html:
            return None
        soup = _parse_html(html)
        if _detect_error_page(soup):
            return None
        media_key = _domain_key(url)
        title, content, source, pub = _parse_content(soup, url, media_key)
        lines = [ln.strip() for ln in content.split('\n') if ln.strip() and len(ln.strip()) > 4]
        content = '\n'.join(lines)
        content = _strip_page_footer(content)
        if not title or len(content) < 100:
            return None
        return {
            'title': title,
            'content': f"{title}\n\n{content}",
            'source': source or '未知来源',
            'publish_time': pub,
            'url': url,
            'via_playwright': True,
        }
    except Exception:
        return None
    finally:
        if context:
            try:
                context.close()
            except Exception:
                pass


def close_playwright():
    """进程退出时释放 Playwright 资源（可选调用）。"""
    global _PW_BROWSER
    if _PW_BROWSER is not None:
        try:
            _PW_BROWSER.close()
        except Exception:
            pass
        _PW_BROWSER = None


# ============ 主入口 ============
def fetch_article(url: str, timeout: int = 10) -> Dict[str, str]:
    """
    从 URL 提取新闻正文。
    成功返回 {title, content, source, publish_time, url}；
    失败返回结构化错误字典 {"error": True, "stage": <卡住的阶段>, "reason": <可读原因>, "url": url}，
    便于前端/日志一眼看出「没抓到」到底是卡在哪一环（而非裸 None 让人分不清没搜到还是抓不下来）。

    策略链（仅上一层失败才尝试下一层，避免无谓重试）：
      头条 → 官方 API → 移动端 SSR 兜底
      直接请求（桌面 UA）→ 直接请求（移动 UA）
      Playwright 无头渲染兜底（若已安装）
      搜狗快照兜底 → 解析（专属/通用/<p>/body）
    """
    stage = "init"
    if not is_valid_url(url):
        logger.warning("[抓取] 失败 stage=url_invalid url=%s", url)
        return {"error": True, "stage": "url_invalid", "reason": "URL 格式无效", "url": url}

    # 1) 今日头条：官方 API 优先（这是「头条号稳定抓取」的关键）
    if 'toutiao.com' in url:
        original_url = url                                   # 保留用户原始链接（可能是 m.toutiao.com/is/ 短链）
        real_url = _resolve_short_link(url, timeout)         # 仅用于解析文章 ID，不拿它覆盖存储
        t = _fetch_toutiao_api(real_url, timeout)
        if t:
            t['url'] = original_url                          # 复制/导出输出短链，而非带追踪参数的长链
            return t
        stage = "toutiao_api"                                 # 记录：头条 API 未命中
        # 移动端 SSR 兜底（纯 requests，覆盖 API 失败场景）
        m = _fetch_toutiao_mobile_ssr(real_url, timeout)
        if m:
            m['url'] = original_url
            return m
        stage = "toutiao_ssr"                                 # 记录：头条 API+SSR 都未命中，落入下方通用兜底

    media_key = _domain_key(url)

    # 2) 直接请求：桌面 UA → 移动 UA（单步超时收紧，避免慢站点耗满）
    html = None
    _direct_timeout = min(timeout, 8)
    for mobile in (False, True):
        try:
            r = _get(url, _random_headers(mobile=mobile), _direct_timeout)
            if r.status_code == 200 and len(r.text) > 500:
                r.encoding = r.apparent_encoding or 'utf-8'
                soup = _parse_html(r.text)
                if not _detect_error_page(soup):
                    html = r.text
                    break
        except Exception as e:
            logger.debug("[抓取] 直接请求异常 mobile=%s url=%s err=%s", mobile, url, e)
            continue
    if not html:
        stage = "direct_request"                              # 记录：直连（桌面+移动 UA）都失败

    # 3) Playwright 无头渲染兜底（装了才启用，否则静默跳过；超时收紧）
    if not html:
        pw = _fetch_with_playwright(url, min(timeout, 12))
        if pw:
            return pw
        stage = "playwright"                                  # 记录：Playwright 兜底未命中（或未安装）

    # 4) 快照兜底
    if not html:
        html = _fetch_snapshot(url, min(timeout, 6))
        if not html:
            stage = "snapshot"                                # 记录：快照兜底也未命中

    if not html:
        logger.warning("[抓取] 失败 stage=%s url=%s（所有兜底链均失败）", stage, url)
        return {"error": True, "stage": stage,
                "reason": "所有抓取兜底链均失败（反爬较强 / 当前环境无外网 / 页面动态加载未被渲染）",
                "url": url}

    soup = _parse_html(html)
    if _detect_error_page(soup):
        logger.warning("[抓取] 失败 stage=error_page url=%s", url)
        return {"error": True, "stage": "error_page",
                "reason": "目标页返回错误页（404 / 反爬验证页 / 登录墙等）", "url": url}

    title, content, source, pub = _parse_content(soup, url, media_key)

    # 清理空行 / 过短行
    lines = [ln.strip() for ln in content.split('\n') if ln.strip() and len(ln.strip()) > 4]
    content = '\n'.join(lines)

    if not title or len(content) < 100:
        logger.warning("[抓取] 失败 stage=content_too_short url=%s title=%s len=%d", url, title, len(content))
        return {"error": True, "stage": "content_too_short",
                "reason": "正文解析过短或缺失（可能抓到列表页 / 频道页 / 登录页，而非文章正文）",
                "url": url}

    return {
        'title': title,
        'content': f"{title}\n\n{content}",
        'source': source or '未知来源',
        'publish_time': pub,
        'url': url,
    }
