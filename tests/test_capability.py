from pathlib import Path
import copy
import csv
import json
import pytest
import yaml
from asl.capability import load_registry, validate_registry, prepare_contract, export_matrix

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'capabilities.demo.yaml'

def kwargs():
    return dict(project='P',client='C',sample='S',sample_version='1',
        authorization='AUTH-001',operator='O',requested=['ASL-DEMO-RAG-001'])

def test_registry():
    data, digest = load_registry(EXAMPLE)
    assert len(data['capabilities']) == 2
    assert len(digest) == 64

def test_block_unverified(tmp_path):
    p=prepare_contract(EXAMPLE,tmp_path/'contract.json',**kwargs())
    record=json.loads(p.read_text())
    assert record['status']=='BLOCKED'
    assert record['items'][0]['blockers']==['METHOD_NOT_READY','SCOPE_NOT_DECLARED']
    assert record['items'][0]['capability_snapshot']['method_version']=='0.1.0'
    with pytest.raises(FileExistsError):
        prepare_contract(EXAMPLE,p,**kwargs())

def test_unknown(tmp_path):
    args=kwargs(); args['requested']=['MISSING']
    p=prepare_contract(EXAMPLE,tmp_path/'contract.json',**args)
    assert json.loads(p.read_text())['items'][0]['blockers']==['CAPABILITY_NOT_REGISTERED']

def test_declared_not_approved(tmp_path):
    data,_=load_registry(EXAMPLE)
    row=data['capabilities'][0]
    row.update(method_status='METHOD_CONFIRMED',scope_status='DECLARED_IN_SCOPE',
        method_record_reference='M-1',method_authorizer='A',
        scope_reference='S-1',scope_reviewer='B')
    source=tmp_path/'registry.yaml'; source.write_text(yaml.safe_dump(data))
    p=prepare_contract(source,tmp_path/'contract.json',**kwargs())
    record=json.loads(p.read_text())
    assert record['status']=='REVIEW_REQUIRED'
    assert record['items'][0]['blockers']==[]

def test_incomplete_declaration():
    data,_=load_registry(EXAMPLE)
    data['capabilities'][0]['scope_status']='DECLARED_IN_SCOPE'
    with pytest.raises(ValueError): validate_registry(data)

def test_duplicate():
    data,_=load_registry(EXAMPLE)
    data['capabilities'].append(copy.deepcopy(data['capabilities'][0]))
    with pytest.raises(ValueError): validate_registry(data)

def test_bad_method():
    data,_=load_registry(EXAMPLE)
    data['capabilities'][0]['method_type']='SHELL'
    with pytest.raises(ValueError): validate_registry(data)

def test_csv_formula(tmp_path):
    data,_=load_registry(EXAMPLE)
    data['capabilities'][0]['parameter']='=1+1'
    src=tmp_path/'registry.yaml'; src.write_text(yaml.safe_dump(data))
    dst=export_matrix(src,tmp_path/'matrix.csv')
    with dst.open(encoding='utf-8-sig') as f:
        assert next(csv.DictReader(f))['parameter']=="'=1+1"

def test_symlink(tmp_path):
    p=tmp_path/'link.yaml'; p.symlink_to(EXAMPLE)
    with pytest.raises(ValueError): load_registry(p)

def test_duplicate_requested(tmp_path):
    args=kwargs(); args['requested']*=2
    with pytest.raises(ValueError): prepare_contract(EXAMPLE,tmp_path/'contract.json',**args)
