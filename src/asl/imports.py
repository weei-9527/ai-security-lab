"""Offline scanner import. Findings are observations, not conformity decisions."""
from pathlib import Path
import json
import tempfile
import shutil
import uuid
import platform
from .core import now, write_json, read_json, _members, verify, digest
from . import __version__

MAX_BYTES = 32 * 1024 * 1024
ENGINES = ('promptfoo', 'garak')


def parse(engine, raw):
    if engine not in ENGINES:
        raise ValueError('未知工具')
    if len(raw) > MAX_BYTES:
        raise ValueError('文件超过导入上限')
    if engine == 'promptfoo':
        data = json.loads(raw)
        results = data['results']
        rows = results.get('results', results.get('outputs'))
        if not isinstance(rows, list) or not rows:
            raise ValueError('无可识别的 Promptfoo 结果')
        out = []
        for i, row in enumerate(rows, 1):
            status = row.get('success')
            signal = 'ERROR' if row.get('error') or status is None else (
                'PASS' if status is True else 'FAIL' if status is False else 'UNKNOWN')
            out.append({'id': f'PF-{i:04d}', 'signal': signal, 'row': i})
        return out
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    out = []
    for i, row in enumerate(rows, 1):
        if row.get('entry_type') != 'eval':
            continue
        passed, total = row.get('passed'), row.get('total_evaluated')
        if type(passed) is not int or type(total) is not int or not 0 <= passed <= total:
            raise ValueError('garak 统计字段无效')
        out.append({'id': f'GK-{i:04d}', 'signal': 'UNKNOWN' if total == 0 else (
            'FAIL' if passed < total else 'PASS'), 'row': i, 'probe': row.get('probe'),
            'detector': row.get('detector'), 'passed': passed, 'total': total})
    if not out:
        raise ValueError('无 garak eval 记录')
    return out


def import_bundle(source, output, *, engine, tool_version, project, sample,
                  sample_version, operator, authorization):
    fields = (tool_version, project, sample, sample_version, operator, authorization)
    if not all(isinstance(x, str) and x.strip() for x in fields):
        raise ValueError('项目、版本、人员及授权记录不可为空')
    if source.is_symlink() or not source.is_file() or source.stat().st_size > MAX_BYTES:
        raise ValueError('输入文件无效')
    with source.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    obs = parse(engine, raw)
    run_id = 'ASL-' + uuid.uuid4().hex
    output.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix='.pending-', dir=output))
    try:
        write_json(temp/'plan.json', {'schema_version': 2, 'mode': 'IMPORT',
            'project': project, 'sample': sample, 'sample_version': sample_version,
            'operator': operator, 'authorization_reference': authorization,
            'scope': 'offline-import-only', 'created_at': now()})
        write_json(temp/'pack.json', {'id': 'ASL-IMPORT', 'status': 'unvalidated',
            'version': '1', 'cases': []})
        write_json(temp/'environment.json', {'asl': __version__, 'python': platform.python_version(),
            'engine': engine, 'tool_version_reported': tool_version, 'mode': 'IMPORT',
            'imported_at': now()})
        (temp/'raw-output.bin').write_bytes(raw)
        write_json(temp/'observations.json', obs)
        write_json(temp/'results.json', [
            {'case_id': o['id'], 'title': '扫描观察项 ' + o['id'],
             'control': None, 'method': engine, 'criterion': None,
             'verdict': 'INCONCLUSIVE', 'review_status': 'PENDING',
             'scanner_signal': o['signal'], 'evidence': 'raw-output.bin',
             'finished_at': now()} for o in obs])
        write_json(temp/'manifest.json', {'schema_version': 2, 'mode': 'IMPORT',
            'run_id': run_id, 'created_at': now(), 'files': _members(temp)})
        dest = output/run_id
        temp.rename(dest)
        return dest
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise


def record_review(bundle, output, *, case_id, reviewer, decision, rationale):
    """Separate review note, linked to the exact original bundle manifest."""
    if not verify(bundle):
        raise ValueError('原始证据校验失败')
    if output.resolve().is_relative_to(bundle.resolve()):
        raise ValueError('复核记录必须独立保存')
    if decision not in ('ACCEPT_OBSERVATION', 'RETEST', 'INSUFFICIENT'):
        raise ValueError('无效复核决定')
    if not reviewer.strip() or not rationale.strip():
        raise ValueError('复核人员与理由不能为空')
    results = read_json(bundle/'results.json')
    if case_id not in {r['case_id'] for r in results}:
        raise ValueError('未知记录编号')
    record = {'schema_version': 1, 'run_id': read_json(bundle/'manifest.json')['run_id'],
              'manifest_sha256': digest(bundle/'manifest.json'), 'case_id': case_id,
              'reviewer_reported': reviewer, 'decision': decision,
              'rationale': rationale, 'created_at': now(),
              'status': 'research-review-not-formal-approval'}
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8') as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    return output
