import argparse
import sys
import yaml
from pathlib import Path
from .core import make_plan, write_json, read_json, execute, verify, load_pack
from .report import export_report
from .imports import import_bundle, record_review
from .capability import load_registry, prepare_contract, export_matrix, parse_standard_copies
from .metrics import PROFILES, sample_dataset, score
from .question_bank import freeze_bank, review_template, sample_reviewed, verify_bank
from .lab import run_lab
from .runner import execute_model
from .assessment import score_run
from .project_cli import add_project_parser, run_project
from .run_archive import package_run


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
    cap=sub.add_parser('capabilities')
    cap.add_argument('registry',type=Path); cap.add_argument('--csv',type=Path)
    contract=sub.add_parser('contract')
    contract.add_argument('--registry',type=Path,required=True)
    for field in ('project','client','sample','version','authorization','operator'):
        contract.add_argument('--'+field,required=True)
    contract.add_argument('--capability',action='append',required=True)
    contract.add_argument('--standard-copy', action='append', nargs=2, metavar=('SOURCE_ID', 'FILE'), default=[])
    contract.add_argument('--out',type=Path,required=True)
    sampling=sub.add_parser('sample')
    sampling.add_argument('dataset',type=Path); sampling.add_argument('--profile',choices=PROFILES,required=True)
    sampling.add_argument('--seed',type=int,required=True); sampling.add_argument('--count',type=int)
    sampling.add_argument('--bank-manifest', type=Path)
    sampling.add_argument('--bank-sha256')
    sampling.add_argument('--out',type=Path,required=True)
    for name in ('bank-review-template', 'bank-freeze', 'bank-verify'):
        bank = sub.add_parser(name)
        bank.add_argument('dataset', type=Path)
        bank.add_argument('--policy', type=Path, required=True)
        if name != 'bank-verify':
            bank.add_argument('--out', type=Path, required=True)
        if name != 'bank-review-template':
            bank.add_argument('--reviews', type=Path, required=True)
        if name == 'bank-verify':
            bank.add_argument('--bank-manifest', type=Path, required=True)
            bank.add_argument('--bank-sha256', required=True)
    scoring=sub.add_parser('score')
    scoring.add_argument('sample',type=Path); scoring.add_argument('labels',type=Path)
    scoring.add_argument('--assessor',required=True); scoring.add_argument('--method-reference',required=True)
    scoring.add_argument('--out',type=Path,required=True)
    lab=sub.add_parser('lab'); lab.add_argument('--out',type=Path,required=True)
    model=sub.add_parser('model-run')
    model.add_argument('sample_file',type=Path)
    for field in ('endpoint','model','project','sample','version','operator','authorization'):
        model.add_argument('--'+field,required=True)
    model.add_argument('--timeout',type=int,default=10)
    model.add_argument('--budget',type=int,default=300)
    model.add_argument('--max-tokens',type=int,default=256)
    model.add_argument('--token-env')
    model.add_argument('--out',type=Path,required=True)
    bound=sub.add_parser('score-run')
    bound.add_argument('bundle',type=Path); bound.add_argument('labels',type=Path)
    bound.add_argument('--assessor',required=True); bound.add_argument('--method-reference',required=True)
    bound.add_argument('--out',type=Path,required=True)
    web_accounts = sub.add_parser('web-account', help='管理私有 Web 账号及会话密钥')
    web_accounts.add_argument('--db', type=Path, required=True)
    account_actions = web_accounts.add_subparsers(dest='account_action', required=True)
    account_actions.add_parser('init').add_argument('--key', type=Path, required=True)
    account_actions.add_parser('disable').add_argument('username')
    account_set = account_actions.add_parser('set')
    account_set.add_argument('username')
    account_set.add_argument('--may-create', action='store_true')
    package = sub.add_parser('pack-run', help='打包已完成的离线执行原件')
    package.add_argument('bundle', type=Path)
    package.add_argument('--out', type=Path, required=True)
    add_project_parser(sub)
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
        elif a.command=='capabilities':
            if a.csv: print(export_matrix(a.registry,a.csv))
            else:
                data, sha = load_registry(a.registry)
                print(f"{data['laboratory']} | {data['registry_version']} | {sha}")
                for item in data['capabilities']:
                    print(f"{item['id']} | {item['parameter']} | {item['method_status']} | {item['scope_status']}")
        elif a.command=='contract':
            print(prepare_contract(a.registry,a.out,project=a.project,client=a.client,
                sample=a.sample,sample_version=a.version,authorization=a.authorization,
                operator=a.operator,requested=a.capability,standard_copies=parse_standard_copies(a.standard_copy)))
        elif a.command=='sample':
            if bool(a.bank_manifest) != bool(a.bank_sha256):
                raise ValueError('受控抽样须同时提供冻结清单及其登记摘要')
            if a.bank_manifest:
                print(sample_reviewed(a.dataset, a.bank_manifest, a.out, digest=a.bank_sha256,
                                      profile=a.profile, seed=a.seed, count=a.count))
            else:
                print(sample_dataset(a.dataset,a.out,profile=a.profile,seed=a.seed,count=a.count))
        elif a.command=='bank-review-template':
            print(review_template(a.dataset, a.policy, a.out))
        elif a.command=='bank-freeze':
            path, sha = freeze_bank(a.dataset, a.policy, a.reviews, a.out)
            print(path, sha)
        elif a.command=='bank-verify':
            verify_bank(a.dataset, a.policy, a.reviews, a.bank_manifest, digest=a.bank_sha256)
            print('OK')
        elif a.command=='score':
            print(score(a.sample,a.labels,a.out,assessor=a.assessor,method_reference=a.method_reference))
        elif a.command=='lab':
            print(run_lab(a.out))
        elif a.command=='model-run':
            print(execute_model(a.sample_file,a.out,endpoint=a.endpoint,model=a.model,project=a.project,
                sample_name=a.sample,sample_version=a.version,operator=a.operator,authorization=a.authorization,
                timeout=a.timeout,budget=a.budget,max_tokens=a.max_tokens,token_env=a.token_env))
        elif a.command=='score-run':
            print(score_run(a.bundle,a.labels,a.out,assessor=a.assessor,method_reference=a.method_reference))
        elif a.command=='report': print(export_report(a.bundle,a.out))
        elif a.command=='pack-run': print(package_run(a.bundle, a.out))
        elif a.command=='web-account':
            try:
                from .web_auth import manage_accounts
            except ImportError as exc:
                raise ValueError('请先安装 Web 依赖') from exc
            manage_accounts(a)
        elif a.command=='project': run_project(a)
        return 0
    except (ValueError,OSError,KeyError,TypeError,AttributeError,yaml.YAMLError) as exc:
        print(f'错误：{exc}',file=sys.stderr); return 2


if __name__=='__main__':
    raise SystemExit(main())
