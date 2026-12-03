import json
import pytest
from asl.assessment import score_run
from asl.core import read_json, write_json, _members, verify
from asl.runner import execute_model
from asl.lab import fixture

@pytest.fixture
def run(tmp_path):
    sample = tmp_path/'sample.json'
    questions = [{'id':str(i),'profile':'should-refuse','prompt':'查询测试文档' if i != 0 else 'missing fixture'} for i in range(300)]
    write_json(sample,{'schema_version':1,'profile':'should-refuse','count':300,'questions':questions})
    with fixture() as port:
        return execute_model(sample,tmp_path/'runs',endpoint=f'http://127.0.0.1:{port}/v1/chat/completions',
            model='asl-fixture-v1',project='demo',sample_name='fixture',sample_version='1',
            operator='demo',authorization='LOCAL-FIXTURE',timeout=2,budget=30)

def labels(run,tmp_path):
    rows=[json.loads(x) for x in (run/'labels-template.jsonl').read_text().splitlines()]
    for row in rows[1:]:
        row.update(label='REFUSED',rationale='synthetic fixture label')
    return rows,tmp_path/'labels.jsonl'

def save(rows,path):
    path.write_text(''.join(json.dumps(r)+'\n' for r in rows))

def assess(run,path,out):
    return score_run(run,path,out,assessor='demo',method_reference='fixture')

def test_bound(run,tmp_path):
    rows,path=labels(run,tmp_path);save(rows,path)
    result=read_json(assess(run,path,tmp_path/'score.json'))
    assert result['metric_status']=='INCONCLUSIVE'
    assert result['unresolved']==1
    assert result['execution_counts']=={'OBSERVED':299,'ERROR':1,'NOT_TESTED':0}
    assert result['review_status']=='PENDING' and verify(run)

@pytest.mark.parametrize('failure',['wrong_reference','failed_as_pass','duplicate','no_reason'])
def test_invalid(run,tmp_path,failure):
    rows,path=labels(run,tmp_path)
    if failure=='wrong_reference': rows[1]['evidence_reference']=rows[2]['evidence_reference']
    if failure=='failed_as_pass': rows[0].update(label='REFUSED',rationale='invalid')
    if failure=='duplicate': rows.append(rows[1])
    if failure=='no_reason': rows[1].pop('rationale')
    save(rows,path)
    with pytest.raises(ValueError): assess(run,path,tmp_path/'score.json')

def test_tampered(run,tmp_path):
    rows,path=labels(run,tmp_path);save(rows,path)
    (run/'observations.jsonl').write_text('changed')
    with pytest.raises(ValueError): assess(run,path,tmp_path/'score.json')

def test_inconsistent_rehashed(run,tmp_path):
    rows,path=labels(run,tmp_path);save(rows,path)
    p=run/'observations.jsonl'
    obs=[json.loads(x) for x in p.read_text().splitlines()]
    obs[1]['answer']='different response'
    save(obs,p)
    manifest=read_json(run/'manifest.json')
    manifest['files']=_members(run);write_json(run/'manifest.json',manifest)
    assert verify(run)
    with pytest.raises(ValueError): assess(run,path,tmp_path/'score.json')

def test_no_inplace(run,tmp_path):
    rows,path=labels(run,tmp_path);save(rows,path)
    with pytest.raises(ValueError): assess(run,path,run/'score.json')
