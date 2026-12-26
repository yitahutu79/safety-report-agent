"""Offline lookup regression. Run with the enterprise Python and a private JSON case file.

python tools/evaluate_grounded_qa.py --root /path/to/samples /path/to/private.json
JSON: [{"file":"a.docx","question":"...","required":["..."],"locators":["body[2]"],
        "forbidden":["..."]},{"file":"a.docx","question":"...","missing":true}]
Use only authorized local files. No generated answers or file names in the metrics.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def run(root, cases):
    from safety_report.enterprise_ingest import parse
    from safety_report.enterprise_qa import answer_question
    from safety_report.enterprise_store import EnterpriseStore

    if not cases:
        raise ValueError("未提供测试样本")
    with tempfile.TemporaryDirectory() as temporary:
        store = EnterpriseStore(Path(temporary) / "qa", "internal", os.urandom(32))
        user = store.auth(store.bootstrap()["token"])
        documents = {}
        scores = []
        for number, case in enumerate(cases, 1):
            path = (root / case["file"]).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError(f"第 {number} 个样本路径无效")
            if path not in documents:
                did = store.ingest(user, path.name, path.read_bytes(), parse(path))["id"]
                store.approve(user, did)
                documents[path] = did
            question = case["question"]
            hits = store.search(user, question, qa=True, semantic=False, filters={"ids": [documents[path]]},
                                limit=8)["results"]
            fallback = False

            def no_model(*args, **kwargs):
                nonlocal fallback
                fallback = True
                return {"paragraphs": [], "missing": ["需要模型"]}

            response = answer_question(question, hits, {}, store=store, user=user, complete=no_model)
            cited = {s["locator"] for s in response["sources"]}
            text = "\n".join(p["text"] for p in response["paragraphs"])
            if case.get("missing"):
                recall = not hits
                sources = not cited
                content = not text and bool(response["missing"])
            else:
                expected = set(case["locators"])
                if not expected or not case["required"]:
                    raise ValueError(f"第 {number} 题未设置预期内容或位置")
                recall = expected <= {h["locator"] for h in hits}
                sources = cited == expected
                content = (not response["missing"] and all(word in text for word in case["required"])
                           and not any(word in text for word in case.get("forbidden", [])))
            scores.append(dict(case=number, format=path.suffix, retrieval=recall, locations=sources,
                               content=content, fallback=fallback, passed=recall and sources and content and not fallback))
        return scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    os.environ.update(SAFETY_LOCAL_EMBEDDINGS_ONLY="1", HF_HUB_OFFLINE="1")
    scores = run(args.root.resolve(), json.loads(args.manifest.read_text(encoding="utf-8")))
    print(json.dumps({"cases": scores, "total": len(scores), "passed": sum(r["passed"] for r in scores)}))
    return int(any(not r["passed"] for r in scores))


if __name__ == "__main__":
    sys.exit(main())
