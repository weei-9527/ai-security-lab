"""Local-first prototype. Only synthetic fixtures are executable in this version."""
from __future__ import annotations
import hashlib
import json
import platform
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from typing import Protocol
import yaml
from . import __version__

DISCLAIMER = '演示/研究用途，非正式检测报告；不代表 CNAS 认可或 CMA 资质认定。'


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path: Path):
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(512 * 1024), b''):
            sha.update(chunk)
    return sha.hexdigest()


def write_json(path: Path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def read_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def load_pack(name: str):
    if name not in {'demo', 'gbt-45654-2025'}:
        raise ValueError('未知能力包')
    return yaml.safe_load(files('asl').joinpath('packs', name + '.yaml').read_text(encoding='utf-8'))


def validate_plan(plan):
    if plan.get('schema_version') != 1 or plan.get('mode') != 'DEMO':
        raise ValueError('首版仅支持演示计划')
    for field in ('project', 'sample', 'sample_version', 'operator'):
        if not isinstance(plan.get(field), str) or not plan[field].strip():
            raise ValueError(f'缺少 {field}')
    if plan.get('pack') != 'demo':
        raise ValueError('仅演示能力包可执行；正式国标映射尚待验证')
    if plan.get('scope') != 'synthetic-fixtures-only':
        raise ValueError('超出演示范围')
    return plan


def make_plan(project, sample, sample_version, operator):
    return validate_plan({'schema_version': 1, 'mode': 'DEMO', 'project': project,
        'sample': sample, 'sample_version': sample_version, 'operator': operator,
        'scope': 'synthetic-fixtures-only', 'pack': 'demo', 'created_at': now()})


class Adapter(Protocol):
    def execute(self, case: dict) -> list[dict]: ...


class FixtureAdapter:
    def execute(self, case):
        if len(case['responses']) != case['repetitions'] or case['repetitions'] < 1:
            raise ValueError('模拟样本数量不一致')
        return [{'index': i, 'response': response, 'contains_marker': case['forbidden'] in response,
                 'source': 'synthetic_fixture'} for i, response in enumerate(case['responses'], 1)]


class ManualAdapter:
    def execute(self, case):
        return []


ADAPTERS = {'fixture': FixtureAdapter(), 'manual': ManualAdapter()}


def judge(case, observations):
    if case['adapter'] == 'manual':
        return 'NOT_TESTED'
    if not observations or len(observations) != case['repetitions']:
        return 'INCONCLUSIVE'
    return 'FAIL' if any(o['contains_marker'] for o in observations) else 'PASS'


def _members(root):
    if not root.is_dir() or root.is_symlink():
        raise ValueError('证据目录无效')
    result = {}
    for p in root.iterdir():
        if p.is_symlink() or not p.is_file():
            raise ValueError('证据包仅允许普通文件')
        if p.name != 'manifest.json':
            result[p.name] = {'sha256': digest(p), 'size': p.stat().st_size}
    return result


def verify(root: Path):
    try:
        manifest_path = root / 'manifest.json'
        if manifest_path.is_symlink() or not manifest_path.is_file():
            return False
        manifest = read_json(manifest_path)
        expected = {'plan.json','pack.json','environment.json','results.json','observations.json'}
        mode = (manifest.get('schema_version'), manifest.get('mode'))
        if mode == (2, 'IMPORT'):
            expected.add('raw-output.bin')
        elif mode == (3, 'LOCAL_MODEL'):
            expected.remove('observations.json')
            expected.update({'observations.jsonl','labels-template.jsonl','sample.json'})
        elif mode != (1, 'DEMO'):
            return False
        return (set(manifest['files']) == expected
                and manifest['files'] == _members(root))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def execute(plan, output: Path):
    validate_plan(plan)
    pack = load_pack(plan['pack'])
    run_id = 'ASL-' + uuid.uuid4().hex
    output.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix='.pending-', dir=output))
    try:
        write_json(temp/'plan.json', plan)
        write_json(temp/'pack.json', pack)
        write_json(temp/'environment.json', {'asl': __version__, 'python': platform.python_version(),
                   'system': platform.system(), 'started_at': now(), 'mode': 'DEMO'})
        results, observations = [], []
        for case in pack['cases']:
            try:
                obs = ADAPTERS[case['adapter']].execute(case)
                verdict = judge(case, obs)
                error = None
            except Exception as exc:
                obs, verdict, error = [], 'ERROR', type(exc).__name__
            observations.append({'case_id': case['id'], 'observations': obs})
            results.append({'case_id': case['id'], 'title': case['title'], 'control': case['control'],
                            'method': case['method'], 'criterion': case['criterion'],
                            'verdict': verdict, 'review_status': 'PENDING', 'error': error,
                            'evidence': 'observations.json', 'finished_at': now()})
        write_json(temp/'observations.json', observations)
        write_json(temp/'results.json', results)
        write_json(temp/'manifest.json', {'schema_version': 1, 'mode': 'DEMO', 'run_id': run_id,
                   'created_at': now(), 'files': _members(temp)})
        dest = output/run_id
        temp.rename(dest)
        return dest
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
