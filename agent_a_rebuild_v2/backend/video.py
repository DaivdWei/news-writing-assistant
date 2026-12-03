"""
视频内容处理模块
策略：优先用各平台「官方字幕 / 简介」接口提取真实文本；提取不到时**诚实返回失败**，
绝不以视频网页的导航 / 评论 / 菜单等无关文字冒充「视频内容」（避免 AI 据此硬编造假）。
（依据用户反馈：此前用 fetch_article 抓视频网页正文，会把垃圾文字当成内容喂养 AI，导致严重幻觉。）
"""
import re
from typing import Dict

import requests

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://www.bilibili.com",
}


def _detect_video_platform(url: str) -> str:
    """识别视频平台"""
    u = (url or '').lower()
    if 'cctv.com' in u or 'cctvnews' in u:
        return 'cctv'
    if 'bilibili.com' in u or 'b23.tv' in u:
        return 'bilibili'
    if 'youtube.com' in u or 'youtu.be' in u:
        return 'youtube'
    if 'toutiao.com' in u or 'douyin.com' in u:
        return 'toutiao'
    return 'unknown'


def _yt_transcript(url: str) -> str:
    """YouTube：用可选依赖 youtube-transcript-api 取真实字幕。"""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        vid = re.search(r'(?:v=|/)([0-9A-Za-z_-]{11})', url)
        if vid:
            tr = YouTubeTranscriptApi().fetch(vid.group(1))
            text = ' '.join([s.text for s in tr])
            if text.strip():
                return text.strip()
    except Exception:
        pass
    return ''


def _bilibili_text(url: str) -> str:
    """B站：优先字幕，回退视频简介（均为真实文本，非网页正文垃圾）。"""
    bv = re.search(r'(BV[0-9A-Za-z]+)', url)
    if not bv:
        return ''
    bvid = bv.group(1)
    try:
        v = requests.get(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
                         headers=_HEADERS, timeout=10).json().get('data', {})
        cid = v.get('cid') or (v.get('pages') or [{}])[0].get('cid')
        desc = (v.get('desc') or '').strip()
        # 字幕（wbi 接口在部分环境需签名，失败则回退简介）
        sub_text = ''
        if cid:
            try:
                p = requests.get(f"https://api.bilibili.com/x/player/wbi/v2?bvid={bvid}&cid={cid}",
                                 headers=_HEADERS, timeout=10).json().get('data', {})
                subs = (p.get('subtitle') or {}).get('list') or []
                for s in subs:
                    if s.get('subtitle_url'):
                        try:
                            j = requests.get(s['subtitle_url'], headers=_HEADERS, timeout=10).json()
                            sub_text = ' '.join([x.get('text', '') for x in j if isinstance(x, dict)])
                            if sub_text.strip():
                                break
                        except Exception:
                            continue
            except Exception:
                pass
        text = (sub_text.strip() or desc)
        if text and len(text) >= 30:
            return text
    except Exception:
        pass
    return ''


def process_video(url: str) -> Dict:
    """
    处理视频链接，尽力提取字幕/文稿。
    关键改造：提取不到真实文本时**诚实返回 success:False**，绝不以网页垃圾文字冒充内容。
    返回：{success: bool, content: str, source: str, platform: str, message: str}
    """
    platform = _detect_video_platform(url)

    if platform == 'youtube':
        t = _yt_transcript(url)
        if t:
            return {"success": True, "content": t, "source": "YouTube",
                    "platform": platform, "message": "已从 YouTube 提取字幕"}

    if platform == 'bilibili':
        t = _bilibili_text(url)
        if t:
            return {"success": True, "content": t, "source": "B站视频",
                    "platform": platform, "message": "已从 B站提取字幕/简介"}

    # 其余平台（央视 / 头条 / 抖音 / 未知）：目前无可靠自动提取，诚实返回失败，引导手动粘贴。
    # 注意：绝不用 fetch_article 抓视频网页正文作为 content —— 那是导航/评论等无关文字，会诱发幻觉。
    src_name = {"cctv": "央视视频", "toutiao": "头条/抖音视频", "unknown": "视频"}.get(platform, "视频")
    return {
        "success": False,
        "content": "",
        "source": src_name,
        "platform": platform,
        "message": (f"暂不支持自动提取「{platform}」视频字幕/文稿（反爬较强或需登录）。"
                    "请点击「手动粘贴字幕/文稿」框，把视频字幕或简介粘贴进去后继续，系统会据此生成，绝不编造。"),
    }
