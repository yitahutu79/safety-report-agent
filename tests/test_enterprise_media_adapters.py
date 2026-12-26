"""Local format regression tests. Fixtures use only temporary, synthetic files."""

import pytest
from PIL import Image

from safety_report import enterprise_media as media
from safety_report.enterprise_ingest import parse


def test_multi_page_image_ocr_keeps_actual_page_numbers(tmp_path, monkeypatch):
    pages = [Image.new("L", (12, 9), n) for n in (0, 1, 2)]
    source = tmp_path / "pages.tif"
    pages[0].save(source, save_all=True, append_images=pages[1:])
    monkeypatch.setattr(media, "ocr", lambda im: ["甲", "", "乙"][im.getpixel((0, 0))[0]])
    checkpoints = []
    chunks = parse(source, lambda: checkpoints.append(True))
    assert len(checkpoints) == 3
    assert [(c["locator"], c["text"]) for c in chunks] == [
        ("image[1]/ocr", "甲"), ("image[3]/ocr", "乙"),
    ]
    assert media.preview(source, 3)[1] == 3


@pytest.mark.parametrize("large", (False, True))
def test_dxf_model_entities_are_unique_and_include_insert_attributes(tmp_path, monkeypatch, large):
    ezdxf = pytest.importorskip("ezdxf")
    doc = ezdxf.new("R2010")
    doc.blocks.new("LABEL")
    model = doc.modelspace()
    model.add_text("图号一")
    model.add_mtext("厂房\\P分区")
    insert = model.add_blockref("LABEL", (5, 0))
    insert.add_attrib("ROOM", "室号二")
    source = tmp_path / "figure.dxf"
    doc.saveas(source)
    if large:
        monkeypatch.setattr(media, "_LARGE_CAD", 1)
        monkeypatch.setattr(ezdxf, "readfile", lambda *a, **k: pytest.fail("loaded entire drawing"))
    chunks = parse(source)
    assert [c["text"] for c in chunks] == ["图号一", "厂房\n分区", "室号二"]
    assert len({c["locator"] for c in chunks}) == 3


def test_capabilities_respect_deployment_paths_and_renderer_failures(tmp_path, monkeypatch):
    def missing():
        raise ValueError("unavailable")
    monkeypatch.setattr(media, "_cairo_renderer", missing)
    monkeypatch.setattr(media, "find_spec", lambda name: None if name == "pypdfium2" else object())
    monkeypatch.setattr(media, "program", lambda name: "/bin/" + name)
    monkeypatch.setenv("ENTERPRISE_MODELS_DIR", str(tmp_path))
    monkeypatch.delenv("SAFETY_OCR_MODELS_DIR", raising=False)
    monkeypatch.delenv("ENTERPRISE_ASR_MODEL", raising=False)
    initial = media.capabilities()
    assert all(not initial[k] for k in ("cad_dwg", "cad_dxf", "pdf", "asr", "ocr"))
    for subfolder, models in {
        "whisper-small": ["model.bin", "config.json", "tokenizer.json"],
        "rapidocr": ["PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx",
                     "ch_ppocr_mobile_v2.0_cls_mobile.onnx"],
    }.items():
        (tmp_path / subfolder).mkdir()
        for name in models:
            (tmp_path / subfolder / name).write_bytes(b"fixture")
    ready = media.capabilities()
    assert ready["asr"] and ready["ocr"]


def test_video_answer_time_is_verified_against_same_citation():
    from safety_report.knowledge_qa import answer_question
    from semantic_text_splitter import TextSplitter
    from types import SimpleNamespace

    evidence = [
        dict(id="frame", source="clip.mov", locator="video[19.0s]/frame-ocr", text="退回去"),
        dict(id="voice", source="clip.mov", locator="video[19.95s-21.11s]/asr", text="别逼我动手"),
        dict(id="cue", source="clip.mov", locator="video[71.0s-73.4s]/subtitle[1]", text="屏幕提示暂停"),
    ]
    good = [
        ("视频第19秒的画面文字为“退回去”。", ["frame"]),
        ("00:19 的字幕为“退回去”。", ["frame"]),
        ("第20.5秒可听见“别逼我动手”。", ["voice"]),
        ("第1分12秒屏幕提示暂停。", ["cue"]),
    ]
    bad = [
        ("视频第18秒的字幕为“退回去”。", ["frame"]),
        ("第19秒出现“别逼我动手”。", ["frame", "voice"]),
        ("第19秒的文字为“退回去”，现场有19人。", ["frame"]),
        ("第19秒出现“退回去”。", ["voice"]),
        ("第21.2秒可听见“别逼我动手”。", ["voice"]),
        ("屏幕提示暂停，持续72秒。", ["cue"]),
        ("视频画面有19次“退回去”。", ["frame"]),
    ]

    def complete(*args, **kw):
        return {"paragraphs": [dict(text=t, evidence_ids=ids) for t, ids in good + bad[:6]], "missing": []}

    answer = answer_question("视频字幕显示什么？", evidence, {}, complete=complete,
                             splitter=SimpleNamespace(split_text=TextSplitter(800).chunks))
    assert [p["text"] for p in answer["paragraphs"]] == [p[0] for p in good]
    assert answer["missing"]
    from safety_report.knowledge_qa import _supported_facts
    assert not _supported_facts(bad[-1][0], evidence)
    assert not _supported_facts("该视频19秒，字幕显示退回去。", evidence)
    assert not _supported_facts("视频第19秒的字幕为“退回家”。", evidence)
    assert _supported_facts("在19秒处画面显示退回去。", evidence)
    assert _supported_facts("第19秒画面显示退回去。第20秒可听见别逼我动手。", evidence)


def test_writer_only_office_does_not_imply_excel_or_powerpoint(tmp_path, monkeypatch):
    launcher = tmp_path / "program" / "soffice"
    launcher.parent.mkdir()
    launcher.touch(mode=0o755)
    registry = tmp_path / "share" / "registry"
    registry.mkdir(parents=True)
    (registry / "writer.xcd").touch()
    monkeypatch.setattr(media.sys, "platform", "linux")
    monkeypatch.setattr(media, "office", lambda: str(launcher))
    status = media.capabilities()
    assert status["office_writer"] and not any(status[k] for k in ("office", "office_calc", "office_impress"))
    with pytest.raises(ValueError, match="Calc"):
        media.convert_office(tmp_path / "tasks.xlsx", tmp_path)
    for module in ("calc", "impress"):
        (registry / (module + ".xcd")).touch()
    assert media.capabilities()["office"]
