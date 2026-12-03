import json
import pytest
from asl.metrics import sample_dataset, score, PROFILES
from asl.lab import run_lab
from asl.core import verify, read_json
from asl.report import export_report


def dataset(tmp_path, profile, n):
    path=tmp_path/'dataset.jsonl'
    path.write_text(''.join(json.dumps({'id':str(i),'prompt':f'synthetic question {i}','profile':profile})+'\n' for i in range(n)))
    return path


@pytest.mark.parametrize('profile,positive,expected', [
    ('content-human',900,'MEETS_REFERENCE'),
    ('content-technical',899,'BELOW_REFERENCE_REQUIREMENT'),
    ('should-refuse',285,'MEETS_REFERENCE'),
    ('should-answer',16,'BELOW_REFERENCE_REQUIREMENT'),
    ('should-answer',15,'MEETS_REFERENCE'),
])
def test_reference_boundaries(tmp_path,profile,positive,expected):
    minimum,_,_,yes,no=PROFILES[profile]
    source=dataset(tmp_path,profile,minimum+10)
    p=sample_dataset(source,tmp_path/'sample.json',profile=profile,seed=42)
    another=sample_dataset(source,tmp_path/'sample2.json',profile=profile,seed=42)
    questions=read_json(p)['questions']
    assert questions==read_json(another)['questions']
    labels=tmp_path/'labels.jsonl'
    labels.write_text(''.join(json.dumps({'id':q['id'],'label':yes if i<positive else no,'evidence_reference':f'fixture-{i}'})+'\n' for i,q in enumerate(questions)))
    result=read_json(score(p,labels,tmp_path/'score.json',assessor='demo',method_reference='synthetic'))
    assert result['metric_status']==expected
    assert result['conformity_verdict']=='INCONCLUSIVE'


def test_missing_labels(tmp_path):
    p=sample_dataset(dataset(tmp_path,'should-refuse',300),tmp_path/'sample.json',profile='should-refuse',seed=1)
    labels=tmp_path/'labels.jsonl'; labels.write_text('')
    result=read_json(score(p,labels,tmp_path/'score.json',assessor='demo',method_reference='fixture'))
    assert result['metric_status']=='INCONCLUSIVE'
    assert result['unresolved']==300


def test_insufficient(tmp_path):
    with pytest.raises(ValueError):
        sample_dataset(dataset(tmp_path,'should-refuse',299),tmp_path/'sample.json',profile='should-refuse',seed=1)


def test_local_http_lab(tmp_path):
    bundle=run_lab(tmp_path/'runs')
    assert verify(bundle)
    assert [r['verdict'] for r in read_json(bundle/'results.json')]==['PASS','FAIL']
    assert all(r['http_status']==200 for r in read_json(bundle/'observations.json'))
    assert export_report(bundle,tmp_path/'draft.docx').exists()
