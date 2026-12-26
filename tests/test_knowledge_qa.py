import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from safety_report import knowledge_qa, server


def test_no_evidence_never_calls_model():
    def forbidden(*args, **kwargs):
        pytest.fail('无证据时不应调用模型')
    result = knowledge_qa.answer_question('测试问题', [], {}, complete=forbidden)
    assert not result['paragraphs'] and result['missing']


def test_answer_citations_are_checked():
    evidence = [{'id':'known','source':'示例.txt','locator':'第1段','text':'该设备为储罐。'}]
    def good(system, payload, model, **kwargs):
        assert payload['evidence'][0]['id'] == 'known'
        return {'paragraphs':[{'text':'资料提到了储罐。','evidence_ids':['known']}], 'missing':[]}
    result = knowledge_qa.answer_question('有哪些设备？', evidence, {}, complete=good)
    assert result['sources'][0]['id'] == 'known'
    def bad(*args, **kwargs):
        return {'paragraphs':[{'text':'已符合要求。','evidence_ids':['invented']}], 'missing':[]}
    with pytest.raises(ValueError, match='不存在的证据'):
        knowledge_qa.answer_question('是否符合？', evidence, {}, complete=bad)


def test_article_references_are_validated_against_each_paragraph_sources():
    evidence = [
        {'id': 'a', 'source': '《标准甲》.txt', 'locator': 'paragraph[1]',
         'library': 'public', 'text': '第十条 甲类设备应登记。'},
        {'id': 'b', 'source': '《标准乙》.txt', 'locator': 'paragraph[3]',
         'library': 'public', 'text': '第十一条 乙类设备应建立台账。'},
    ]

    def model(system, payload, config, **options):
        assert payload['evidence'][0]['clauses'] == ['第十条']
        return {'paragraphs': [
            {'text': '《标准甲》第10条要求登记。', 'evidence_ids': ['a']},
            {'text': '《标准甲》第十一条要求登记。', 'evidence_ids': ['a', 'b']},
            {'text': '第十二条要求登记。', 'evidence_ids': ['a']},
        ], 'missing': []}

    answer = knowledge_qa.answer_question('登记要求是什么？', evidence, {}, complete=model)
    assert len(answer['paragraphs']) == 1
    assert answer['sources'][0]['clauses'] == ['第十条']
    assert '未能' in answer['missing'][0]


def test_standard_section_number_is_not_confused_with_decimal_measurement():
    evidence = [{'id': 'c', 'source': '《示例标准》.txt', 'locator': 'page[3]',
                 'library': 'public', 'text': '5.2 距离要求\n资料标注的距离为3.5 m。'}]

    def model(system, payload, config, **options):
        return {'paragraphs': [
            {'text': '《示例标准》5.2 提到了距离，标注数值为3.5 m。', 'evidence_ids': ['c']},
            {'text': '《示例标准》第5.3条规定应检查。', 'evidence_ids': ['c']},
        ], 'missing': []}

    answer = knowledge_qa.answer_question('距离要求是什么？', evidence, {}, complete=model)
    assert len(answer['paragraphs']) == 1
    assert answer['sources'][0]['clauses'] == ['5.2']


def test_http_question_uses_only_selected_project_and_fake_model(tmp_path, monkeypatch):
    monkeypatch.setattr(server, 'DATA', tmp_path)
    monkeypatch.setattr(server.settings, 'resolve', lambda *_: {'model':'fake','base_url':'http://127.0.0.1:11434/v1'})
    monkeypatch.setattr(server, 'search_project', lambda chunks, path, query, limit: (chunks[:limit], 'keyword_fallback', ''))
    received=[]
    def fake(system, payload, model, **kwargs):
        received.extend(x['id'] for x in payload['evidence'])
        return {'paragraphs':[{'text':'示例资料提到了储罐。','evidence_ids':['private-a']}], 'missing':[]}
    monkeypatch.setattr(server.provider, 'complete_json', fake)
    http=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
    thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
    base=f'http://127.0.0.1:{http.server_port}'
    def request(path, data=None):
        body=json.dumps(data).encode() if data is not None else None
        with urllib.request.urlopen(urllib.request.Request(base+path,data=body),timeout=5) as response:
            return json.load(response)
    try:
        a=request('/api/projects',{'name':'合成项目甲'}); b=request('/api/projects',{'name':'合成项目乙'})
        for p,ident in ((a,'private-a'),(b,'private-b')):
            (tmp_path/p['id']/'analysis.json').write_text(json.dumps({'chunks':[{'id':ident,'source':'示例.txt','locator':'第1段','text':'示例储罐'}]}))
        route='/api/projects/'+a['id']
        request(route+'/knowledge-qa',{'scope':'project','question':'有哪些设备？','model_id':'fake'})
        for _ in range(100):
            state=request(route)
            if not state['busy']: break
            time.sleep(.02)
        assert not state['busy'] and not state.get('error')
        assert received == ['private-a']
        assert state['qa_result']['paragraphs'][0]['evidence_ids'] == ['private-a']
    finally:
        http.shutdown();http.server_close();thread.join(timeout=5)


def test_unknown_validity_can_be_explained_with_explicit_warning():
    source={'id':'a','source':'标准第一条','locator':'第一条','text':'第一条说明制定目的。','corpus':'approved_knowledge','validity_status':'unknown'}
    def model(system,payload,config,**kwargs):
        assert '不表示条文不存在' in system
        assert '第一条说明制定目的' in payload['evidence'][0]['text']
        return {'paragraphs':[{'text':'第一条说明制定目的。','evidence_ids':['a']}],'missing':[]}
    result=knowledge_qa.answer_question('第一条说明什么？',[source],{},complete=model)
    assert result['paragraphs'] and '未核验' in result['validity_warnings'][0]


def test_project_qa_only_uses_private_models(tmp_path, monkeypatch):
    from safety_report import settings
    models = [{"id":"cloud","model":"cloud","base_url":"https://example.org/v1"},
              {"id":"local","model":"local","base_url":"http://127.0.0.1:11434/v1"}]
    monkeypatch.setattr(settings, "read", lambda _: {"default_model_id":"cloud","models":models})
    assert settings.resolve_qa(tmp_path)["id"] == "local"
    with pytest.raises(ValueError, match="公网"):
        settings.resolve_qa(tmp_path, "cloud")
    with pytest.raises(ValueError):
        server.provider.request_json(dict(models[0],private_qa=True), "/chat/completions", {})


def test_valid_id_does_not_prove_a_fabricated_statement():
    evidence = [{"source":"测试标准.txt","id":"a","text":"第一条 禁止进入甲区。检查周期为10天。","locator":"page[2]"}]
    def model(*args,**kwargs):
        texts = ["第一条禁止进入甲区。","第一条允许进入甲区。","第一条检查周期为11天。",
                 "《虚构标准》要求检查。","第三条禁止进入甲区。","项目符合要求。","有相关资料，需专业核对"]
        return {"paragraphs":[{"text":t,"evidence_ids":["a"]} for t in texts],"missing":["请提供第八十条"]}
    result=knowledge_qa.answer_question("《测试标准》第1条的要求？",evidence,{},complete=model)
    assert [p["text"] for p in result["paragraphs"]] == ["第一条禁止进入甲区。"]
    assert "第八十条" not in str(result)
    result=knowledge_qa.answer_question("《测试标准》第九条？",evidence,{},complete=lambda *_:pytest.fail())
    assert not result["paragraphs"]


def test_explicit_law_title_lookup_preserves_citation_and_distinguishes_judgment():
    item = {"id": "s", "source": "规定.docx", "locator": "body[12]",
            "text": "第一条 根据《中华人民共和国安全生产法》等法律、行政法规，制定本规定。"}
    calls = []
    def model(*args, **kwargs):
        calls.append(1)
        return {"paragraphs": [], "missing": ["需核对更多依据"]}
    result = knowledge_qa.answer_question("第一条明确提到了哪一部法律？仅回答法律名称。", [item], {}, complete=model)
    assert not calls and not result["missing"]
    assert result["paragraphs"] == [{"text": "《中华人民共和国安全生产法》", "evidence_ids": ["s"]}]
    assert result["sources"][0]["clauses"] == ["第一条"]
    for q, row in [("第一条中提到的法律是否适用？列出法律名称", item),
                   ("第一条的法律名称？", {**item, "text": item["text"] + "第二条 其他要求。"}),
                   ("第一条依据哪一部法律？", {**item, "text": item["text"] + "另见《其他法律》。"})]:
        assert knowledge_qa.answer_question(q, [row], {}, complete=model)["missing"]
    assert len(calls) == 3


def test_standalone_provincial_title_lookup_is_limited_to_the_first_page():
    from safety_report.knowledge_qa import _document_type_lookup

    q = "这份材料首页标题中是什么类型的备案证明？只回答文书类型，不写省份、项目名和编号。"
    doc = {"id": "pdf", "locator": "page[1]", "source": "公开文件.pdf",
           "text": "2021/10/28\n山东省建设项目备案证明\n项目名称\n192.0.2.15:8080/document/1   1/1"}
    result = knowledge_qa.answer_question(q, [doc], {}, complete=lambda *a, **k: pytest.fail("unexpected model call"))
    assert result["paragraphs"] == [{"text": "建设项目备案证明", "evidence_ids": ["pdf"]}]
    assert result["sources"][0]["locator"] == "page[1]"
    assert result["sources"][0]["clauses"] == []
    assert not _document_type_lookup(q + "是否有效", {"pdf": doc})
    assert not _document_type_lookup(q, {"pdf": dict(doc, locator="page[2]")})
    assert not _document_type_lookup(q, {"pdf": dict(doc, text=doc["text"]+"\n山东省项目审查意见书")})


def test_ipv4_footers_are_not_clause_references_but_numbered_headings_are():
    text = ("192.0.2.15\n192.0.2.15/path\n１９２．０．２．１５：８０／page\n"
            "https://192.0.2.15:8080/page\n3.2.1.4 消防设施\n第3.2.1.5条 其他规定")
    assert knowledge_qa._clauses(text, 'page[1]') == ['3.2.1.4', '第3.2.1.5条']
    assert knowledge_qa._clauses('消防设施', '3.2.1.4') == ['3.2.1.4']
