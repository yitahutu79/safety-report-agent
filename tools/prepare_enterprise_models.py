"""Run on a connected preparation machine before offline deployment.
Downloads PUBLIC model weights only. Never reads or uploads company documents.
"""

import argparse, json, shutil, sys
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--output", type=Path, required=True)
p.add_argument("--skip-asr", action="store_true")
a = p.parse_args()
a.output.mkdir(parents=True, exist_ok=True)
from rapidocr import RapidOCR

RapidOCR()  # Official upstream downloader; this is an explicit preparation command.
import rapidocr

source = Path(rapidocr.__file__).parent / "models"
target = a.output / "rapidocr"
target.mkdir(exist_ok=True)
for path in source.glob("*.onnx"):
    shutil.copy2(path, target / path.name)
from fastembed import TextEmbedding

model = TextEmbedding("BAAI/bge-small-zh-v1.5", cache_dir=str(a.output / "embeddings"))
list(model.embed(["公开模型离线准备检查"]))
if not a.skip_asr:
    from faster_whisper.utils import download_model

    download_model("small", output_dir=str(a.output / "whisper-small"))
print(
    json.dumps(
        {"model_directory": str(a.output.resolve()), "public_weights_only": True},
        ensure_ascii=False,
    )
)
