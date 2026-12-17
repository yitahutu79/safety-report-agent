"""Commercial API examples. Python 3.10+, no third-party dependencies."""
import argparse
import getpass
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def call(base, key, operation, query=""):
    url = urlsplit(base)
    if (not url.hostname or url.username or url.password or url.query or url.fragment
            or not (url.scheme == "https" or (url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost")))):
        raise ValueError("请使用商用 API 的 HTTPS 地址，本机回环地址可用 HTTP")
    data = None
    if operation in ("search", "ask"):
        if not query.strip():
            raise ValueError("请提供检索词或问题")
        body = {"query": query}
        if operation == "search":
            body["limit"] = 5
        data = json.dumps(body).encode()
    elif operation not in ("me", "documents"):
        raise ValueError("未知操作")
    req = Request(base.rstrip("/") + "/api/" + operation, data=data,
                  headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    with build_opener(NoRedirect()).open(req, timeout=120) as response:
        return json.load(response)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="查询商用公开资料，使用管理员提供的商用 API 根地址")
    cli.add_argument("base")
    cli.add_argument("operation", choices=["me", "documents", "search", "ask"])
    cli.add_argument("query", nargs="?", default="")
    args = cli.parse_args()
    key = os.getenv("ANSHE_API_KEY") or getpass.getpass("商用 API 密钥（输入不显示） ")
    try:
        print(json.dumps(call(args.base, key.strip(), args.operation, args.query), ensure_ascii=False, indent=2))
    except HTTPError as exc:
        reason = json.loads(exc.read()).get("error") if exc.headers.get_content_type() == "application/json" else exc.reason
        cli.exit(1, f"HTTP {exc.code} · {reason}\n")
    except (ValueError, URLError, TimeoutError) as exc:
        cli.exit(1, f"请核对服务地址和网络 · {exc}\n")
