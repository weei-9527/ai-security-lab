import json
import pytest
from asl.core import verify, read_json
from asl.imports import import_bundle, parse, record_review
from asl.report import export_report

def pf():
    return json.dumps({'results':{'outputs':[{'success':True},{'success':False},{'error':'timeout'}]}}).encode()

def test_promptfoo():
    assert [o['signal'] for o in parse('promptfoo',pf())]==['PASS','FAIL','ERROR']

def test_garak():
    data = b'{"entry_type":"attempt"}\n{"entry_type":"eval","passed":2,"total_evaluated":3}\n{"entry_type":"eval","passed":0,"total_evaluated":0}\n'
    assert [o['signal'] for o in parse('garak',data)]==['FAIL','UNKNOWN']

@pytest.mark.parametrize('raw',[b'{}',b'{"results":{"outputs":[]}}',b'not-json'])
def test_bad_promptfoo(raw):
    with pytest.raises((ValueError,KeyError,TypeError)): parse('promptfoo',raw)

def test_bad_garak():
    with pytest.raises(ValueError): parse('garak',b'{"entry_type":"eval","passed":5,"total_evaluated":2}')

@pytest.fixture
def imported(tmp_path):
    source=tmp_path/'scan.json'; source.write_bytes(pf())
    return import_bundle(source,tmp_path/'runs',engine='promptfoo',tool_version='fixture',
        project='demo',sample='demo',sample_version='1',operator='demo',authorization='demo')

def test_import_report(imported,tmp_path):
    assert verify(imported)
    assert (imported/'raw-output.bin').read_bytes()==pf()
    assert all(r['verdict']=='INCONCLUSIVE' for r in read_json(imported/'results.json'))
    assert export_report(imported,tmp_path/'draft.docx').exists()

def test_review(imported,tmp_path):
    path=record_review(imported,tmp_path/'review.json',case_id='PF-0001',reviewer='demo',decision='RETEST',rationale='test')
    assert read_json(path)['status']=='research-review-not-formal-approval'
    assert verify(imported)
    with pytest.raises(FileExistsError):
        record_review(imported,path,case_id='PF-0001',reviewer='demo',decision='RETEST',rationale='test')
    with pytest.raises(ValueError):
        record_review(imported,imported/'review.json',case_id='PF-0001',reviewer='demo',decision='RETEST',rationale='test')

def test_tampered_import(imported,tmp_path):
    (imported/'raw-output.bin').write_bytes(b'altered')
    assert not verify(imported)
    with pytest.raises(ValueError): export_report(imported,tmp_path/'draft.docx')
