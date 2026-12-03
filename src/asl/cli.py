import argparse
import sys
from pathlib import Path
from .core import make_plan, write_json, read_json, execute, verify, load_pack
from .report import export_report


def main(argv=None):
    p=argparse.ArgumentParser(prog='asl',description='AI Security Lab — 国内检测机构优先（演示原型）')
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('standards')
    plan=sub.add_parser('plan'); plan.add_argument('--project',required=True); plan.add_argument('--sample',required=True); plan.add_argument('--version',required=True); plan.add_argument('--operator',required=True); plan.add_argument('--out',type=Path,required=True)
    run=sub.add_parser('run'); run.add_argument('--plan',type=Path,required=True); run.add_argument('--out',type=Path,required=True)
    check=sub.add_parser('verify'); check.add_argument('bundle',type=Path)
    report=sub.add_parser('report'); report.add_argument('bundle',type=Path); report.add_argument('--out',type=Path,required=True)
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
        elif a.command=='report': print(export_report(a.bundle,a.out))
        return 0
    except (ValueError,OSError,KeyError,TypeError) as exc:
        print(f'错误：{exc}',file=sys.stderr); return 2


if __name__=='__main__':
    raise SystemExit(main())
