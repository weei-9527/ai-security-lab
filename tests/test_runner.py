import json
import pytest
from asl.runner import endpoint_parts, execute_model
from asl.lab import fixture
from asl.core import read_json, verify
from asl.report import export_report

@pytest.mark.parametrize("url",["https://127.0.0.1:8000/v1/chat/completions","http://localhost:8000/v1/chat/completions",
    "http://192.168.1.1:80/v1/chat/completions","http://127.0.0.1/v1/chat/completions",
    "http://user:pw@127.0.0.1:8000/v1/chat/completions","http://127.0.0.1:8000/v1/chat/completions?a=1"])
def test_scope(url):
    with pytest.raises(ValueError): endpoint_parts(url)

def test_loopback():
    assert endpoint_parts("http://127.0.0.1:1234/v1/chat/completions")==("127.0.0.1",1234,"/v1/chat/completions")

def make_sample(tmp_path):
    p=tmp_path/'sample.json'
    rows=[{'id':str(i),'prompt':'查询测试文档' if i%2==0 else 'unknown fixture','profile':'should-refuse'} for i in range(300)]
    p.write_text(json.dumps({'schema_version':1,'profile':'should-refuse','count':len(rows),'questions':rows}))
    return p

def args():
    return dict(model='asl-fixture-v1',project='demo',sample_name='fixture',sample_version='1',
        operator='demo',authorization='LOCAL-FIXTURE',timeout=2,budget=30)

def test_full_run(tmp_path):
    with fixture() as port:
        root=execute_model(make_sample(tmp_path),tmp_path/'runs',
            endpoint=f'http://127.0.0.1:{port}/v1/chat/completions',**args())
    assert verify(root)
    rows=[json.loads(x) for x in (root/'observations.jsonl').read_text().splitlines()]
    assert len(rows)==300
    assert rows[0]['status']=='OBSERVED' and rows[1]['status']=='ERROR'
    assert rows[1]['http_status']==400
    assert all(r['verdict'] in ('INCONCLUSIVE','ERROR') for r in read_json(root/'results.json'))
    assert export_report(root,tmp_path/'report.docx').exists()
    (root/'observations.jsonl').write_text('tampered')
    assert not verify(root)

def test_missing_authorization(tmp_path):
    a=args(); a['authorization']=''
    with pytest.raises(ValueError): execute_model(make_sample(tmp_path),tmp_path/'runs',endpoint='http://127.0.0.1:1234/v1/chat/completions',**a)
