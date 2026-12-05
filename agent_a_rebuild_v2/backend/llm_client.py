"""统一 LLM 调用层（OpenAI 兼容协议）。

为什么要有这一层（2026-12-02）：
原来 5 处 `dashscope.Generation.call()` 分散在生成、纠错重写、风格分析里，
各自处理状态码与异常。换成百炼工作空间专属端点后，协议变成 OpenAI 兼容
（`/compatible-mode/v1/chat/completions`），dashscope SDK 的私有签名用不了。
若只在其中几处改，会出现"部分走新端点、部分走旧的"，而且从外部看不出差异。

设计原则：
- **零三方依赖**：只用标准库 urllib，不引入 openai / requests（项目一贯约束）。
- **返回统一结构**：`LLMResult(ok, text, status, error)`，调用方不必再关心协议差异。
- **失败必须可见**：绝不再 `except: pass`。欠费/限流/超时都要带出原因，
  因为历史上"欠费静默降级模板模式"把整批评测结论都带偏过。
- **可回退**：未配置 base_url 时返回 ok=False，上层可回退 dashscope 或模板模式。
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import List, Optional

logger = logging.getLogger(__name__)


@dataclass
class LLMResult:
    """统一返回结构。ok=False 时 error 一定非空。"""
    ok: bool
    text: str = ""
    status: int = 0
    error: str = ""
    usage: dict = field(default_factory=dict)


class LLMClient:
    """OpenAI 兼容协议的极简客户端（标准库实现）。"""

    def __init__(self, base_url: str, api_key: str, model: str,
                 timeout: int = 120):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.model = model
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def chat(self, messages: List[dict], temperature: float = 0.01,
             timeout: Optional[int] = None, model: Optional[str] = None) -> LLMResult:
        """发一次 chat completion。

        messages: [{"role": "system"|"user"|"assistant", "content": str}]
        """
        if not self.configured:
            return LLMResult(False, error="未配置 base_url / api_key")

        url = f"{self.base_url}/compatible-mode/v1/chat/completions"
        payload = {
            "model": model or self.model,
            "messages": messages,
            "temperature": temperature,
            # 2026-12-04 加：**必须显式给 max_tokens**，不能依赖服务端默认。
            # 实测 qwen4-max 是推理模型，推理过程先消耗 completion 额度：
            #   max_tokens=1024 → 推理吃掉全部 1024，**答案输出 0 字**（静默空返回）
            #   max_tokens=2048 → 推理 1072，答案 716 字 ✅
            #   不传（默认）  → 推理 601，答案 702 字（当前够用，但长文/复杂任务有风险）
            # 生成摘要的场景推理约 100 token，给 4096 有 40 倍余量，不会因额度被截断。
            "max_tokens": int(__import__('os').environ.get('LLM_MAX_TOKENS', '4096')),
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        try:
            # 超时取"调用方要求"与"客户端默认"的较大值：
            # qwen4-max 带思考（reasoning_tokens 数十到数百），60 秒会超时；
            # 而调用方历史代码到处写 timeout=60，不能逐处改，这里统一兜住。
            _to = max(int(timeout or 0), int(self.timeout or 0)) or 120
            with urllib.request.urlopen(req, timeout=_to) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                body = json.loads(raw)
                choices = body.get("choices") or []
                if not choices:
                    return LLMResult(False, status=getattr(resp, "status", 200),
                                     error=f"响应无 choices: {raw[:160]}")
                msg = choices[0].get("message") or {}
                text = msg.get("content") or ""
                return LLMResult(True, text=text, status=getattr(resp, "status", 200),
                                 usage=body.get("usage") or {})
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            logger.error("[LLM] HTTP %s %s", e.code, detail)
            return LLMResult(False, status=e.code, error=f"HTTP {e.code}: {detail}")
        except Exception as e:  # noqa: BLE001
            logger.error("[LLM] 调用异常 %s: %s", type(e).__name__, str(e)[:200])
            return LLMResult(False, error=f"{type(e).__name__}: {str(e)[:200]}")


def build_client_from_config() -> LLMClient:
    """按 config 里的优先级建客户端（env > .bailian/config.json）。"""
    from backend.config import LLM_BASE_URL, LLM_API_KEY, QWEN_MODEL, LLM_TIMEOUT
    return LLMClient(LLM_BASE_URL, LLM_API_KEY, QWEN_MODEL, timeout=LLM_TIMEOUT)
