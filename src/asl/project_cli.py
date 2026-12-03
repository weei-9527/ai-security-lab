"""Trusted local CLI for project records. Web callers must authenticate separately."""
import json
import os
import sqlite3
import tempfile
from pathlib import Path

from .capability import parse_standard_copies, read_small
from .project_report import render_project
from .projects import DECISIONS, OBSERVATIONS, ProjectStore, initialize


def add_project_parser(commands):
    parser = commands.add_parser("project", help="管理本地检测项目与人工技术记录")
    parser.add_argument("--db", type=Path, required=True)
    actions = parser.add_subparsers(dest="project_action", required=True)
    actions.add_parser("init")
    actions.add_parser("verify-storage")
    for name in ("backup", "restore"):
        actions.add_parser(name).add_argument("--out", type=Path, required=True)
    create = actions.add_parser("create")
    create.add_argument("project_id")
    create.add_argument("--registry", type=Path, required=True)
    for option in ("client", "sample", "version", "authorization", "analyst", "reviewer", "approver"):
        create.add_argument("--" + option, required=True)
    create.add_argument("--capability", action="append", required=True)
    create.add_argument("--standard-copy", action="append", nargs=2, metavar=("SOURCE_ID", "FILE"), default=[])
    attach = actions.add_parser("attach-run")
    attach.add_argument("project_id")
    attach.add_argument("--actor", required=True)
    attach.add_argument("--bundle", type=Path, required=True)
    attach.add_argument("--link", action="append", nargs=2, metavar=("CASE", "OBSERVATION"), required=True)
    export = actions.add_parser("export-run")
    export.add_argument("project_id")
    export.add_argument("--actor", required=True)
    export.add_argument("--run-id", required=True)
    export.add_argument("--out", type=Path, required=True)

    for name in ("contract-review", "plan", "evidence", "decision", "review", "approve", "show",
                 "export-evidence", "report"):
        action = actions.add_parser(name)
        action.add_argument("project_id")
        action.add_argument("--actor", required=True)
        if name in ("contract-review", "decision", "review", "approve"):
            action.add_argument("--reason", required=True)
        if name in ("evidence", "decision", "export-evidence"):
            action.add_argument("--case", required=True)
        if name in ("decision", "export-evidence"):
            action.add_argument("--evidence-id", required=True)
        if name in ("export-evidence", "report"):
            action.add_argument("--out", type=Path, required=True)
        if name == "plan":
            action.add_argument("--cases", type=Path, required=True)
        if name == "evidence":
            action.add_argument("--file", required=True, type=Path)
            action.add_argument("--source", required=True)
            action.add_argument("--observation", choices=OBSERVATIONS, required=True)
        if name == "decision":
            action.add_argument("--verdict", choices=DECISIONS, required=True)
        if name == "review":
            action.add_argument("--decision", choices=("accept", "return"), required=True)
        if name == "report":
            action.add_argument("--profile", type=Path)


def _write_private(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(data)
    return path


def _execute_project(args):
    action = args.project_action
    if action == "init":
        return initialize(args.db)
    store = ProjectStore(args.db)
    if action == "verify-storage":
        store.verify_storage()
        return "OK"
    if action in ("backup", "restore"):
        return store.copy_verified(args.out)
    project = args.project_id
    if action == "create":
        return store.create(args.registry, project=project, client=args.client, sample=args.sample,
                            sample_version=args.version, authorization=args.authorization, requested=args.capability,
                            analyst=args.analyst, reviewer=args.reviewer, approver=args.approver,
                            standard_copies=parse_standard_copies(args.standard_copy))
    actor = args.actor
    if action == "attach-run":
        return json.dumps(store.attach_run(project, actor, args.link, source=args.bundle), ensure_ascii=False)
    if action == "export-run":
        with tempfile.TemporaryDirectory(prefix=".asl-export-", dir=args.out.parent) as directory:
            pending = Path(directory) / "bundle"
            fd = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as stream:
                store.export_run(project, actor, args.run_id, stream)
            os.link(pending, args.out)
        return args.out
    if action == "contract-review":
        store.review_contract(project, actor, args.reason)
    elif action == "plan":
        store.freeze_plan(project, actor, json.loads(read_small(args.cases)))
    elif action == "evidence":
        return store.add_evidence(project, actor, args.case, path=args.file, source=args.source,
                                  observation=args.observation)
    elif action == "decision":
        return store.decide(project, actor, args.case, evidence_id=args.evidence_id,
                            verdict=args.verdict, rationale=args.reason)
    elif action == "review":
        store.review(project, actor, rationale=args.reason, accept=args.decision == "accept")
    elif action == "approve":
        store.approve(project, actor, args.reason)
    elif action == "show":
        return json.dumps(store.snapshot(project, actor), ensure_ascii=False, indent=2)
    elif action == "export-evidence":
        content = store.evidence_bytes(project, actor, args.case, args.evidence_id)
        return _write_private(args.out, content)
    elif action == "report":
        record = store.snapshot(project, actor, verify_runs=True)
        profile = json.loads(read_small(args.profile)) if args.profile else None
        return _write_private(args.out, render_project(record, profile))
    return project


def run_project(args):
    try:
        print(_execute_project(args))
    except sqlite3.IntegrityError as exc:
        raise ValueError("项目记录已存在或关联不合法") from exc
    except sqlite3.DatabaseError as exc:
        raise ValueError("项目数据库不可用") from exc
