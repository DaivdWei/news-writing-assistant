"""
系统配置模块
负责路径、环境变量、密钥读取等全局配置。
复用老站 config.py 的思路（仅保留通义千问 Key 一项环境变量）。
密钥只在后端读取，前端永不接触明文 Key。
"""
import os
from pathlib import Path

# ===== 项目根目录（backend 的上一级）=====
BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv():
    """
    读取项目根目录的 .env 文件，把其中的键值写入环境变量。
    读取顺序：优先使用系统环境变量（已存在的 env 不被覆盖），其次用 .env 文件补全。
    优先尝试 python-dotenv；若未安装则退化成自带的简易解析（零依赖，保证沙箱可跑）。
    注意：.env 仅在后端读取，Key 永不出现在前端或文档中。
    """
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    # 方式一：python-dotenv（若已安装）
    try:
        from dotenv import load_dotenv
        load_dotenv(env_path)
        return
    except Exception:
        pass
    # 方式二：自带解析（不依赖任何第三方库）
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key, val = key.strip(), val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    except Exception:
        pass


# 在读取任何密钥前先加载 .env
_load_dotenv()

# ===== 数据目录 =====
DATA_DIR = BASE_DIR / "data"
# 范文目录：优先使用本项目自带的 data/examples（已随系统复制 41 份 docx），
# 若本地为空且老站路径仍存在，则可选回退到老站（仅作兼容，非必需依赖）。
_LOCAL_EXAMPLES = DATA_DIR / "examples"
# 老站范文目录：优先读取可选环境变量 LEGACY_EXAMPLES_DIR，缺省回退到原硬编码路径。
# 若对应路径不存在，下方仍走「不存在则跳过」的安全逻辑，不依赖老站。
_LEGACY_EXAMPLES = Path(os.getenv("LEGACY_EXAMPLES_DIR", r"D:/灵码/news_summary_system2.0/examples"))
if _LOCAL_EXAMPLES.exists() and any(_LOCAL_EXAMPLES.glob("*.docx")):
    EXAMPLES_DIR = _LOCAL_EXAMPLES
elif _LEGACY_EXAMPLES.exists():
    EXAMPLES_DIR = _LEGACY_EXAMPLES
else:
    EXAMPLES_DIR = _LOCAL_EXAMPLES              # 范文 docx 存放处
CACHE_DIR = DATA_DIR / "cache"                 # 风格档案 / 反馈历史 JSON 缓存
OUTPUT_DIR = DATA_DIR / "output"               # 生成的 docx 简报
FORMAT_EXAMPLES_DIR = DATA_DIR / "format_examples"   # 报告「固定格式」样例（括号/字体/换行），与行文逻辑范文区分

for _d in (DATA_DIR, EXAMPLES_DIR, CACHE_DIR, OUTPUT_DIR, FORMAT_EXAMPLES_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ===== 环境变量 / 密钥 =====
# 通义千问 Key：优先读 DASHSCOPE_API_KEY，未配置则进入模板模式
DASHSCOPE_API_KEY = os.environ.get("DASHSCOPE_API_KEY", "")
# 通义千问模型名。
# 2026-12-02 实测（同一提示词、同一条 v3-10，三模型对比）：
#   qwen-max      18 个数字，从数据起手，无骨架
#   qwen3.8-max    3 个数字但 degraded（超时降级，输出=原文截取，不可用）
#   qwen4-max     12 个数字，**首句即"两头难"+ 对立关系**（"…仅约200~300人，而毕业生门槛同时在抬高"）
# → 只有 qwen4-max 抓到了"两头难"这个结构性骨架，故设为默认。
QWEN_MODEL = os.environ.get("QWEN_MODEL", "qwen4-max")

# ===== OpenAI 兼容端点（2026-12-02 新增）=====
# 背景：百炼工作空间专属 MaaS 端点（key 形态 sk-ws-xxx）只提供 OpenAI 兼容协议，
# 不兼容 dashscope SDK 的私有调用签名。所以统一走 /compatible-mode/v1/chat/completions。
# 配置优先级：显式环境变量 > .bailian/config.json（bl CLI 写入）> 空（回退 dashscope SDK）。
# 为什么统一而不是两套并存：原来 5 处 Generation.call 分散在生成/重写/风格分析里，
# 两套并存迟早有一处漏改，导致"部分走新端点、部分走旧的"却看不出差异。
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
_BAILIAN_CONFIG = Path.home() / ".bailian" / "config.json"


def _load_bailian_config() -> dict:
    """读 bl CLI 写入的工作空间配置（存在才读，解析失败当没有）。"""
    try:
        if _BAILIAN_CONFIG.exists():
            import json as _json
            with open(_BAILIAN_CONFIG, encoding="utf-8") as f:
                return _json.load(f) or {}
    except Exception:
        pass
    return {}


_BL_CFG = _load_bailian_config()
if not LLM_BASE_URL:
    LLM_BASE_URL = (_BL_CFG.get("base_url") or "").rstrip("/")
if not LLM_API_KEY:
    LLM_API_KEY = _BL_CFG.get("api_key") or ""

# 传 temperature 的目的（2026-11-30 新增，关键）。
# 此前代码从未传 temperature，等于用服务端默认值（高随机性）——实测同一提示词
# 连跑 3 次输出全不同，同一篇文章时而"提炼判断"、时而"复述论据"，
# 导致此前所有基于单轮评测的对比都带额外噪声。
# 设为 0.01 后实测同一篇连跑 5 次，"是否复述论据"这个关键行为稳定
# （5/5 提炼判断；设为默认时出现过复述"1770-1910 工业革命"的坏版本）。
# 注：百炼侧不保证完全可复现（文字仍有差异），但关键行为已稳定。
QWEN_TEMPERATURE = float(os.environ.get("QWEN_TEMPERATURE", "0.01"))

# 单次请求超时（秒）。qwen4-max 带思考，比 qwen-max 慢，留足余量。
LLM_TIMEOUT = int(os.environ.get("LLM_TIMEOUT", "120"))


# 可选：DuckDuckGo 搜索失败时回退的搜索区域
SEARCH_REGION = os.environ.get("SEARCH_REGION", "cn-zh")

# ===== 缓存文件名 =====
EXAMPLES_CACHE = CACHE_DIR / "examples_cache.json"      # 范文提取结果（双分类）
CORPUS_DIR = DATA_DIR / "corpus"                        # 全量语料库（原文→标准摘要对）
CORPUS_FILE = CORPUS_DIR / "corpus.json"                # 2330 条带原文的语料
FEWSHOT_INDEX = CORPUS_DIR / "fewshot_index.json"       # few-shot 检索索引（倒排+权重）
REPORT_STYLE_FILE = CACHE_DIR / "report_style.json"     # 报道类风格档案
COMMENT_STYLE_FILE = CACHE_DIR / "comment_style.json"   # 评述类风格档案
FEEDBACK_REPORT_FILE = CACHE_DIR / "report_feedback.json"   # 报道类反馈档案
FEEDBACK_COMMENT_FILE = CACHE_DIR / "comment_feedback.json" # 评述类反馈档案
MEMORY_FILE = CACHE_DIR / "memory.json"                     # 近一周内容记忆（采集/生成历史）


def is_qwen_available() -> bool:
    """判断是否可以使用通义千问（同时需要 Key 和 SDK）"""
    if not DASHSCOPE_API_KEY:
        return False
    try:
        import dashscope  # noqa: F401
        return True
    except Exception:
        return False
