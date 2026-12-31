"""Opt-in DeepSeek experiment on independently sealed synthetic Word projects only.

Run outside the enterprise service. No endpoints, prompts or credentials can be
overridden by the corpus. The manifest pin must come from the dataset author.
"""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from safety_report import settings
from tools.blind_enterprise_qa import run, validate
from tools.qa_online_reader import build_reader


def _digest(blob):
    return hashlib.sha256(blob).hexdigest()


def inputs(path, pin):
    manifest = (path / "SHA256SUMS").read_bytes()
    if _digest(manifest) != pin:
        raise ValueError("合成项目清单指纹不符")
    files = {}
    for line in manifest.decode().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
        if not match or match[2] in files:
            raise ValueError("封存清单格式错误")
        files[match[2]] = match[1]

    def read(name):
        target = path / name
        if target.is_symlink() or not target.resolve().is_relative_to(path.resolve()):
            raise ValueError("拒绝清单外文件")
        b = target.read_bytes()
        if _digest(b) != files.get(name):
            raise ValueError("测试输入与清单不一致")
        return json.loads(b)

    docs, qs = read("documents.json"), read("questions.json")
    if len(docs) != 4 or len(qs) != 12:
        raise ValueError("超出本次基准范围")
    root = path / "corpus"
    if root.is_symlink():
        raise ValueError("测试目录不应为链接")
    for doc in docs:
        name = doc.get("file", "")
        if (
            not re.fullmatch(r"[^/\\]+[.]docx", name)
            or not doc.get("sha256")
            or files.get("corpus/" + name) != doc["sha256"]
            or (root / name).is_symlink()
        ):
            raise ValueError("原件不在已授权的清单内")
    if len({d["file"] for d in docs}) != len(docs):
        raise ValueError("原件名称重复")
    validate(root.resolve(), docs, qs)
    return root, docs, qs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--synthetic", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--project-scope", action="store_true", help="Select the four sealed files as a project")
    effort = parser.add_mutually_exclusive_group()
    effort.add_argument("--reasoning", action="store_true", help="Use the provider's high reasoning mode (more tokens)")
    effort.add_argument("--review-reasoning", action="store_true", help="Use high reasoning only for an existing project review pass")
    args = parser.parse_args()
    os.umask(0o077)
    root, docs, qs = inputs(args.synthetic, args.manifest_sha256)
    if args.output.exists() or args.output.resolve().is_relative_to(
        args.synthetic.resolve()
    ):
        raise ValueError("请指定新的独立输出目录")
    cfg = settings.resolve(Path("data"))
    complete = build_reader(
        cfg,
        {q["question"] for q in qs},
        {d["file"] for d in docs},
        timeout=300,
        max_calls=36,
        full_context=args.project_scope,
        reasoning=args.reasoning,
        review_reasoning=args.review_reasoning,
    )
    run(
        root,
        docs,
        qs,
        args.output,
        cfg["model"],
        stage_retrieval=True,
        model_timeout=300,
        reader=complete,
        project_scope=args.project_scope,
    )
    audit = complete.audit
    with (args.output / "reader-audit.json").open("x") as f:
        json.dump(
            {
                "manifest_sha256": args.manifest_sha256,
                "reasoning": "review" if args.review_reasoning else ("high" if args.reasoning else "disabled"),
                "reader_sha256": _digest(
                    Path(__file__).with_name("qa_online_reader.py").read_bytes()
                ),
                "calls": audit,
            },
            f,
            indent=2,
        )
    if not any(a["status"] == "ok" for a in audit):
        raise SystemExit("没有有效的在线模型回复，详见脱敏调用记录。")


if __name__ == "__main__":
    main()
