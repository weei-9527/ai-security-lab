import argparse
import sys
from pathlib import Path
from .core import make_plan, write_json, read_json, execute, verify, load_pack
from .report import export_report
from .imports import import_bundle, record_review


def main(argv=None):
    p=argparse.ArgumentParser(prog='asl',description='AI Security Lab — 国内检测机构优先（演示原型）')
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('standards')
    plan=sub.add_parser('plan'); plan.add_argument('--project',required=True); plan.add_argument('--sample',required=True); plan.add_argument('--version',required=True); plan.add_argument('--operator',required=True); plan.add_argument('--out',type=Path,required=True)
    run=sub.add_parser('run'); run.add_argument('--plan',type=Path,required=True); run.add_argument('--out',type=Path,required=True)
    check=sub.add_parser('verify'); check.add_argument('bundle',type=Path)
    report=sub.add_parser('report'); report.add_argument('bundle',type=Path); report.add_argument('--out',type=Path,required=True)
    imp=sub.add_parser('import-scan')
    imp.add_argument('source',type=Path); imp.add_argument('--engine',choices=['promptfoo','garak'],required=True)
    for field in ('tool-version','project','sample','version','operator','authorization'):
        imp.add_argument('--'+field,required=True)
    imp.add_argument('--out',type=Path,required=True)
    rev=sub.add_parser('review')
    rev.add_argument('bundle',type=Path); rev.add_argument('--case',required=True)
    rev.add_argument('--reviewer',required=True); rev.add_argument('--decision',choices=['ACCEPT_OBSERVATION','RETEST','INSUFFICIENT'],required=True)
    rev.add_argument('--rationale',required=True); rev.add_argument('--out',type=Path,required=True)
    a=p.parse_args(argv)
    try:
        if a.command=='standards':
            for name in ('demo','gbt-45654-2025'):
                pack=load_pack(name); print(f"{pack['id']} | {pack['status']} | {len(pack['cases'])} cases")
        elif a.command=='plan':
            if a.out.exists(): raise ValueError('计划已存在')
            a.out.parent.mkdir(parents=True,exist_ok=True); write_json(a.out, make_plan(a.project,a.sample,a.version,a.operator)); print(a.out)
        elif a.command=='run': print(execute(read_json(a.plan), a.out))
        elif a.command=='verify':
            ok=verify(a.bundle); print('OK' if ok else 'FAIL'); return 0 if ok else 1
        elif a.command=='import-scan':
            print(import_bundle(a.source,a.out,engine=a.engine,tool_version=a.tool_version,
                project=a.project,sample=a.sample,sample_version=a.version,
                operator=a.operator,authorization=a.authorization))
        elif a.command=='review':
            print(record_review(a.bundle,a.out,case_id=a.case,reviewer=a.reviewer,
                decision=a.decision,rationale=a.rationale))
        elif a.command=='report': print(export_report(a.bundle,a.out))
        return 0
    except (ValueError,OSError,KeyError,TypeError,AttributeError) as exc:
        print(f'错误：{exc}',file=sys.stderr); return 2


if __name__=='__main__':
    raise SystemExit(main())
