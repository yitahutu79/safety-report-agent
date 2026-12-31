"""Smoke-test the enterprise QA reader over a loopback-only SSH tunnel.

The service must be a trusted private backend. The test contains only
synthetic records and never accesses a project knowledge base.
"""

import argparse
import json
import re
import time

from safety_report.enterprise_server import local_completion
from safety_report.provider import request_json


def endpoint(port):
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("请选择有效的本地转发端口")
    return f"http://127.0.0.1:{port}/v1"


def models(port):
    response = request_json(
        {"base_url": endpoint(port)}, "/models", timeout=12, trust_environment=False
    )
    return [item["id"] for item in response["data"] if isinstance(item.get("id"), str)]


def smoke(port, model):
    if not model.strip() or "cloud" in model.casefold():
        raise ValueError("请选择私有部署的本地模型")
    ask = local_completion(endpoint(port), model)
    rows = [
        {
            "id": "one",
            "source": "虚构台账.docx",
            "locator": "body[1]",
            "text": "甲区共有61台仪器。",
        },
        {
            "id": "two",
            "source": "虚构台账.docx",
            "locator": "body[2]",
            "text": "乙区共有37台仪器。",
        },
    ]
    start = time.monotonic()
    answer = ask(
        "只根据给定证据回答。用阿拉伯数字，输出含 paragraphs、missing 的 JSON。每段须有 text 和 evidence_ids，只引直接证据。",
        {"question": "乙区共有多少台仪器？", "evidence": rows},
        {},
    )
    parts = answer.get("paragraphs")
    valid = bool(
        isinstance(parts, list)
        and len(parts) == 1
        and parts[0].get("evidence_ids") == ["two"]
        and isinstance(parts[0].get("text"), str)
        and re.findall(r"\d+", parts[0]["text"]) == ["37"]
        and answer.get("missing") == []
    )
    return {
        "model": model,
        "grounded": valid,
        "seconds": round(time.monotonic() - start, 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--model")
    args = parser.parse_args()
    if not args.model:
        print(json.dumps({"models": models(args.port)}, ensure_ascii=False))
        return
    result = smoke(args.port, args.model)
    print(json.dumps(result, ensure_ascii=False))
    if not result["grounded"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
