from pathlib import Path
import pytest
from docx import Document
from asl.core import make_plan, execute, verify, read_json, load_pack
from asl.report import export_report

@pytest.fixture
def bundle(tmp_path):
    return execute(make_plan('项目','模拟系统','1.0','演示人员'),tmp_path/'runs')

def test_demo_results(bundle):
    assert verify(bundle)
    assert [r['verdict'] for r in read_json(bundle/'results.json')]==['PASS','FAIL','NOT_TESTED']
    assert all(r['review_status']=='PENDING' for r in read_json(bundle/'results.json'))

def test_tamper(bundle,tmp_path):
    (bundle/'results.json').write_text('[]')
    assert not verify(bundle)
    with pytest.raises(ValueError): export_report(bundle,tmp_path/'draft.docx')

def test_extra_file(bundle):
    (bundle/'unexpected.txt').touch(); assert not verify(bundle)

def test_missing_file(bundle):
    (bundle/'observations.json').unlink(); assert not verify(bundle)

def test_unvalidated_standard(tmp_path):
    assert load_pack('gbt-45654-2025')['cases']==[]
    plan=make_plan('项目','模拟系统','1.0','演示人员'); plan['pack']='gbt-45654-2025'
    with pytest.raises(ValueError): execute(plan,tmp_path)

def test_export(bundle,tmp_path):
    p=export_report(bundle,tmp_path/'draft.docx')
    assert p.is_file() and verify(bundle)
    assert '非正式检测报告' in '\n'.join(p.text for p in Document(p).paragraphs)
    with pytest.raises(FileExistsError): export_report(bundle,p)

def test_report_not_inside_evidence(bundle):
    with pytest.raises(ValueError): export_report(bundle,bundle/'draft.docx')

def test_symlink(bundle,tmp_path):
    p=tmp_path/'external'; p.write_text('x'); (bundle/'link').symlink_to(p); assert not verify(bundle)

def test_scope(tmp_path):
    plan=make_plan('项目','模拟系统','1.0','演示人员'); plan['scope']='external'
    with pytest.raises(ValueError): execute(plan,tmp_path)
