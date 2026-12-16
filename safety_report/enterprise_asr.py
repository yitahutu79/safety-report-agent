"""Isolated local Whisper process; numpy WAV input avoids PyAV/OpenCV ABI conflicts."""

import json, sys, wave
from pathlib import Path
import numpy as np


def transcribe(audio, model_path):
    from faster_whisper import WhisperModel

    with wave.open(str(audio), "rb") as f:
        if f.getnchannels() != 1 or f.getframerate() != 16000 or f.getsampwidth() != 2:
            raise ValueError("ASR输入必须为16kHz单声道PCM16")
        samples = (
            np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16).astype(
                np.float32
            )
            / 32768
        )
    model = WhisperModel(
        str(model_path),
        device="cpu",
        compute_type="int8",
        local_files_only=True,
        cpu_threads=4,
    )
    segments, _ = model.transcribe(samples, beam_size=3, vad_filter=True)
    return [
        {"text": s.text.strip(), "locator": f"video[{s.start:.2f}s-{s.end:.2f}s]/asr"}
        for s in segments
        if s.text.strip()
    ]


if __name__ == "__main__":
    model = Path(sys.argv[2])
    if not (model / "model.bin").is_file():
        raise ValueError("本地Whisper模型未安装")
    print(json.dumps(transcribe(Path(sys.argv[1]), model), ensure_ascii=False))
