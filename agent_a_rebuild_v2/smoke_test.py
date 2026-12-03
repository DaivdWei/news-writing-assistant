"""端到端冒烟测试：验证模板/降级路径与 Key 读取（沙箱无外网）。"""
import time, requests, json

BASE = "http://localhost:8000"


def wait_health():
    for i in range(40):
        try:
            r = requests.get(BASE + "/api/health", timeout=2)
            if r.ok:
                return r.json()
        except Exception:
            time.sleep(1)
    return None


def main():
    print("== health ==")
    h = wait_health()
    print(h)
    assert h, "uvicorn 未启动"
    print("qwen_available(装了 dashscope 应为 True):", h["qwen_available"])

    print("\n== 加载范文(本地 docx, 不需外网) ==")
    r = requests.post(BASE + "/api/examples/load", timeout=180)
    print("status", r.status_code)
    js = r.json()
    print("extract:", js.get("extract"))
    print("profile keys:", list(js.get("profile", {}).keys()))

    print("\n== 生成(粘贴一条就业新闻) ==")
    payload = {
        "articles": [{
            "title": "教育部部署2026届高校毕业生就业工作",
            "content": ("据教育部网站消息，2026届全国高校毕业生预计规模将进一步扩大。"
                        "各地人社部门正在开展春季招聘活动，提供岗位超千万个。"
                        "专家表示就业结构持续优化，新职业不断涌现，AI 相关岗位需求增长明显。"
                        "多所高校已开展访企拓岗行动，与重点企业建立就业合作机制，"
                        "并通过直播带岗、供需对接会等形式拓宽就业渠道。"),
            "source": "教育部",
        }],
        "topic": "高校毕业生就业",
    }
    r = requests.post(BASE + "/api/generate", json=payload, timeout=150)
    print("status", r.status_code)
    data = r.json()
    print("template_mode:", data.get("template_mode"), "count:", data.get("count"))
    for o in data["results"]:
        print("  TYPE:", o["article_type"], "| TITLE:", o["title"])
        print("  SUMMARY:", o["summary"][:240])

    print("\n== 导出 DOCX ==")
    item = data["results"][0]
    r = requests.post(BASE + "/api/export/docx", json={
        "items": [{
            "title": item["title"], "summary": item["summary"],
            "source": item.get("source", ""), "article_type": item["article_type"],
        }],
        "issue_no": "测试第1期",
    }, timeout=60)
    print("status", r.status_code)
    print(r.json())

    print("\n== 反馈学习(规则路径) ==")
    r = requests.post(BASE + "/api/feedback", json={
        "original_summary": item["summary"],
        "revised_summary": item["summary"] + "（补充：多地已将就业服务下沉至社区。）",
        "article_type": item["article_type"], "source": item.get("source", ""),
    }, timeout=30)
    print("status", r.status_code)
    print(r.json())


if __name__ == "__main__":
    main()
