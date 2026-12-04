"""SQLite project records for manual assessment and independent review."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from .capability import ID, MAX_BYTES, build_contract, read_small, required_text
from .core import now
from .run_archive import CHUNK, read_archive

SCHEMA_VERSION = 2
DECISIONS = ("PASS", "FAIL", "INCONCLUSIVE", "NOT_TESTED", "ERROR")
OBSERVATIONS = ("OBSERVED", "NOT_TESTED", "ERROR", "UNKNOWN")
ROLES = ("analyst", "reviewer", "approver")
SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE projects (
    id TEXT PRIMARY KEY, contract TEXT NOT NULL, state TEXT NOT NULL,
    CHECK (state IN ('REQUESTED','CONTRACT_REVIEWED','IN_PROGRESS','REVIEWED','APPROVED'))
);
CREATE TABLE memberships (
    project_id TEXT NOT NULL REFERENCES projects(id),
    actor TEXT NOT NULL, role TEXT NOT NULL,
    PRIMARY KEY(project_id, actor), UNIQUE(project_id, role),
    CHECK (role IN ('analyst','reviewer','approver'))
);
CREATE TABLE cases (
    project_id TEXT NOT NULL REFERENCES projects(id),
    id TEXT NOT NULL, capability_id TEXT NOT NULL, procedure TEXT NOT NULL,
    PRIMARY KEY(project_id, id)
);
CREATE TABLE evidence (
    project_id TEXT NOT NULL, case_id TEXT NOT NULL, id TEXT NOT NULL,
    actor TEXT NOT NULL, recorded_at TEXT NOT NULL,
    source TEXT NOT NULL, observation TEXT NOT NULL, sha256 TEXT NOT NULL, content BLOB NOT NULL,
    PRIMARY KEY(project_id, case_id, id),
    FOREIGN KEY(project_id, case_id) REFERENCES cases(project_id, id),
    FOREIGN KEY(project_id, actor) REFERENCES memberships(project_id, actor)
);
CREATE TABLE decisions (
    project_id TEXT NOT NULL, case_id TEXT NOT NULL, revision INTEGER NOT NULL,
    evidence_id TEXT NOT NULL, verdict TEXT NOT NULL, rationale TEXT NOT NULL,
    actor TEXT NOT NULL, recorded_at TEXT NOT NULL,
    PRIMARY KEY(project_id, case_id, revision),
    FOREIGN KEY(project_id, case_id, evidence_id) REFERENCES evidence(project_id, case_id, id),
    FOREIGN KEY(project_id, actor) REFERENCES memberships(project_id, actor)
);
CREATE TABLE events (
    seq INTEGER PRIMARY KEY, project_id TEXT NOT NULL,
    actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL, recorded_at TEXT NOT NULL,
    FOREIGN KEY(project_id, actor) REFERENCES memberships(project_id, actor)
);
CREATE INDEX events_project_seq ON events(project_id, seq);
PRAGMA user_version = 1;
COMMIT;
"""
RUN_SCHEMA = (
    "ALTER TABLE evidence ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'MANUAL' CHECK(source_kind IN ('MANUAL','RUN'))",
    """CREATE TABLE execution_runs (
        project_id TEXT NOT NULL REFERENCES projects(id), id TEXT NOT NULL, mode TEXT NOT NULL,
        manifest_sha256 TEXT NOT NULL, archive_sha256 TEXT NOT NULL, bytes INTEGER NOT NULL,
        actor TEXT NOT NULL, recorded_at TEXT NOT NULL,
        PRIMARY KEY(project_id, id), FOREIGN KEY(project_id, actor) REFERENCES memberships(project_id, actor)
    )""",
    """CREATE TABLE execution_chunks (
        project_id TEXT NOT NULL, run_id TEXT NOT NULL, position INTEGER NOT NULL, payload BLOB NOT NULL,
        PRIMARY KEY(project_id, run_id, position),
        FOREIGN KEY(project_id, run_id) REFERENCES execution_runs(project_id, id)
    )""",
    """CREATE TABLE evidence_links (
        project_id TEXT NOT NULL, case_id TEXT NOT NULL, evidence_id TEXT NOT NULL,
        run_id TEXT NOT NULL, observation_id TEXT NOT NULL, reference TEXT NOT NULL,
        PRIMARY KEY(project_id, case_id, run_id, observation_id), UNIQUE(project_id, case_id, evidence_id),
        FOREIGN KEY(project_id, run_id) REFERENCES execution_runs(project_id, id),
        FOREIGN KEY(project_id, case_id, evidence_id) REFERENCES evidence(project_id, case_id, id)
    )""",
    "PRAGMA user_version = 2",
)


def _version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def _migrate(db):
    if _version(db) == 1:
        for statement in RUN_SCHEMA:
            db.execute(statement)


def identifier(value, label):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError(f"{label} 须使用字母、数字、点、下划线或连字符，最多 80 字符")
    return value


def encode(record):
    return json.dumps(record, ensure_ascii=False, allow_nan=False)


def initialize(path: Path):
    """Create a new private database. Existing databases are opened by ProjectStore."""
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"):
        pass
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            _migrate(db)
    return path


class ProjectStore:
    """Project roles are checked here. The caller must authenticate the actor."""

    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def transaction(self, *, write=False):
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("项目数据库不存在或路径非法")
        uri = self.path.resolve().as_uri()
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(f"{uri}?mode={mode}", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if _version(db) not in (1, SCHEMA_VERSION):
                    raise ValueError("项目数据库版本不受支持")
                yield db

    def verify_storage(self):
        with self.transaction() as db:
            if (db.execute("PRAGMA integrity_check").fetchall()[0][0] != "ok"
                    or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
                raise ValueError("项目数据库完整性校验失败")
            for row in db.execute("SELECT * FROM evidence"):
                if hashlib.sha256(row["content"]).hexdigest() != row["sha256"]:
                    raise ValueError("原始记录完整性校验失败")
                self._execution_link(db, row)
            if _version(db) == SCHEMA_VERSION:
                for run in db.execute("SELECT * FROM execution_runs"):
                    self._check_run(db, run)

    def copy_verified(self, output: Path):
        """Back up or restore with SQLite's online snapshot, publishing only after verification."""
        fd, name = tempfile.mkstemp(prefix=".asl-copy-", dir=output.parent)
        os.close(fd)
        temporary = Path(name)
        try:
            with self.transaction() as source, closing(sqlite3.connect(temporary)) as destination:
                source.backup(destination)
            ProjectStore(temporary).verify_storage()
            with temporary.open("rb") as stream:
                os.fsync(stream.fileno())
            os.link(temporary, output)
        finally:
            temporary.unlink()
        return output

    def _project(self, db, project, actor, role=None):
        record = db.execute(
            """SELECT projects.* FROM projects JOIN memberships ON memberships.project_id = projects.id
               WHERE projects.id = ? AND memberships.actor = ? AND (? IS NULL OR memberships.role = ?)""",
            (project, actor, role, role),
        ).fetchone()
        if record is None:
            raise ValueError("项目不可访问或操作权限不足")
        return record

    def list_for(self, actor):
        with self.transaction() as db:
            rows = db.execute(
                """SELECT id, state, role FROM projects JOIN memberships ON memberships.project_id=projects.id
                   WHERE memberships.actor=? ORDER BY id""", (actor,),
            )
            return [dict(row) for row in rows]

    def role_for(self, project, actor):
        with self.transaction() as db:
            role = db.execute("SELECT role FROM memberships WHERE project_id=? AND actor=?", (project, actor)).fetchone()
            return role[0] if role else None

    def _event(self, db, project, actor, action, detail):
        db.execute(
            "INSERT INTO events(project_id, actor, action, detail, recorded_at) VALUES (?,?,?,?,?)",
            (project, actor, action, encode(detail), now()),
        )

    def _state(self, project, *allowed):
        if project["state"] not in allowed:
            raise ValueError("当前项目状态不允许此操作")

    def _transition(self, db, project, actor, state, action, detail):
        db.execute("UPDATE projects SET state = ? WHERE id = ?", (state, project))
        self._event(db, project, actor, action, detail)

    def _submission(self, db, project):
        return db.execute(
            """SELECT action, detail FROM events WHERE project_id=?
               AND action IN ('REVIEW_SUBMITTED','REVIEW_RETURNED','REVIEW_ACCEPTED')
               ORDER BY seq DESC LIMIT 1""", (project,),
        ).fetchone()

    def _editable(self, db, record):
        self._state(record, "IN_PROGRESS")
        submission = self._submission(db, record["id"])
        if submission and submission["action"] == "REVIEW_SUBMITTED":
            raise ValueError("项目已提交复核。请等待复核人员接受或退回后再修改。")

    def create(self, registry, *, project, client, sample, sample_version, authorization,
               requested, analyst, reviewer, approver, standard_copies=None, authorization_scope=None):
        identifier(project, "项目编号")
        actors = (analyst, reviewer, approver)
        for actor in actors:
            identifier(actor, "人员编号")
        if len(set(actors)) != len(ROLES):
            raise ValueError("检测、复核、批准人员必须各自独立")
        contract = build_contract(
            registry, project=project, client=client, sample=sample, sample_version=sample_version,
            authorization=authorization, operator=analyst, requested=requested, standard_copies=standard_copies,
        )
        if authorization_scope is not None:
            contract["authorization_scope"] = required_text(authorization_scope, "授权检测范围")
        with self.transaction(write=True) as db:
            db.execute("INSERT INTO projects VALUES (?,?,'REQUESTED')", (project, encode(contract)))
            db.executemany("INSERT INTO memberships VALUES (?,?,?)",
                           [(project, actor, role) for actor, role in zip(actors, ROLES)])
            self._event(db, project, analyst, "REQUEST_CREATED", {"contract_id": contract["contract_id"]})
        return project

    def review_contract(self, project, actor, rationale):
        required_text(rationale, "合同评审意见")
        with self.transaction(write=True) as db:
            record = self._project(db, project, actor, "reviewer")
            self._state(record, "REQUESTED")
            contract = json.loads(record["contract"])
            if contract["status"] != "REVIEW_REQUIRED":
                raise ValueError("合同存在未解决的能力、方法、范围或受控副本阻塞项")
            self._transition(db, project, actor, "CONTRACT_REVIEWED", "CONTRACT_REVIEWED",
                             {"rationale": rationale})

    def freeze_plan(self, project, actor, cases):
        if not isinstance(cases, list) or not 1 <= len(cases) <= 2000:
            raise ValueError("检测计划需要 1 至 2000 个用例")
        rows = []
        seen = set()
        for case in cases:
            if not isinstance(case, dict):
                raise ValueError("检测用例须为对象")
            case_id = identifier(case.get("id"), "用例编号")
            capability = identifier(case.get("capability_id"), "能力编号")
            procedure = required_text(case.get("procedure"), "用例方法和步骤")
            if case_id in seen:
                raise ValueError("用例编号重复")
            seen.add(case_id)
            rows.append((project, case_id, capability, procedure))
        with self.transaction(write=True) as db:
            record = self._project(db, project, actor, "analyst")
            self._state(record, "CONTRACT_REVIEWED")
            required = {item["capability_id"] for item in json.loads(record["contract"])["items"]}
            if {row[2] for row in rows} != required:
                raise ValueError("用例须覆盖全部且仅覆盖合同确认的能力")
            db.executemany("INSERT INTO cases VALUES (?,?,?,?)", rows)
            self._transition(db, project, actor, "IN_PROGRESS", "PLAN_FROZEN", {"cases": len(rows)})

    def add_evidence(self, project, actor, case_id, *, path=None, content=None, source, observation):
        required_text(source, "原始记录来源")
        if observation not in OBSERVATIONS:
            raise ValueError("无效的观察状态")
        with self.transaction(write=True) as db:
            record = self._project(db, project, actor, "analyst")
            self._editable(db, record)
            if not db.execute("SELECT 1 FROM cases WHERE project_id=? AND id=?", (project, case_id)).fetchone():
                raise ValueError("用例不存在")
            if (path is None) == (content is None):
                raise ValueError("须提供一个原始记录文件或字节内容")
            if path is not None:
                content = read_small(path)
            if not isinstance(content, bytes) or not 0 < len(content) <= MAX_BYTES:
                raise ValueError("原始记录不能为空或超过 2 MiB")
            evidence_id = "EV-" + uuid.uuid4().hex
            sha = hashlib.sha256(content).hexdigest()
            db.execute("""INSERT INTO evidence(project_id,case_id,id,actor,recorded_at,source,observation,sha256,content)
                          VALUES (?,?,?,?,?,?,?,?,?)""",
                       (project, case_id, evidence_id, actor, now(), source, observation, sha, content))
            self._event(db, project, actor, "EVIDENCE_ADDED",
                        {"case_id": case_id, "evidence_id": evidence_id, "sha256": sha})
        return evidence_id

    def _evidence(self, db, project, case_id, evidence_id):
        row = db.execute(
            "SELECT * FROM evidence WHERE project_id=? AND case_id=? AND id=?",
            (project, case_id, evidence_id),
        ).fetchone()
        if row is None or hashlib.sha256(row["content"]).hexdigest() != row["sha256"]:
            raise ValueError("原始记录缺失、跨用例或完整性校验失败")
        return row

    def _execution_link(self, db, evidence):
        if "source_kind" not in evidence.keys() or evidence["source_kind"] == "MANUAL":
            return None
        link = db.execute(
            """SELECT execution_runs.*, evidence_links.observation_id, evidence_links.reference
               FROM evidence_links JOIN execution_runs ON execution_runs.project_id=evidence_links.project_id
                    AND execution_runs.id=evidence_links.run_id
               WHERE evidence_links.project_id=? AND evidence_links.case_id=? AND evidence_links.evidence_id=?""",
            (evidence["project_id"], evidence["case_id"], evidence["id"]),
        ).fetchone()
        if link is None or json.loads(evidence["content"]) != {
            "run_id": link["id"], "archive_sha256": link["archive_sha256"],
            "manifest_sha256": link["manifest_sha256"], "observation_id": link["observation_id"],
            "reference": link["reference"], "status": evidence["observation"],
        }:
            raise ValueError("原始记录与执行原件关联不一致")
        return link

    def evidence_bytes(self, project, actor, case_id, evidence_id):
        with self.transaction() as db:
            self._project(db, project, actor)
            evidence = self._evidence(db, project, case_id, evidence_id)
            self._execution_link(db, evidence)
            return evidence["content"]

    def _check_run(self, db, run, output=None):
        sha = hashlib.sha256()
        size = 0
        rows = db.execute(
            """SELECT position, payload FROM execution_chunks WHERE project_id=? AND run_id=? ORDER BY position""",
            (run["project_id"], run["id"]),
        )
        for index, row in enumerate(rows):
            chunk = row["payload"]
            if row["position"] != index or not chunk or len(chunk) > CHUNK:
                raise ValueError("执行原件分段校验失败")
            sha.update(chunk)
            size += len(chunk)
            if size > run["bytes"]:
                raise ValueError("执行原件归档完整性校验失败")
            if output is not None:
                output.write(chunk)
        if size != run["bytes"] or sha.hexdigest() != run["archive_sha256"]:
            raise ValueError("执行原件归档完整性校验失败")

    def export_run(self, project, actor, run_id, output):
        with self.transaction() as db:
            self._project(db, project, actor)
            run = None if _version(db) == 1 else db.execute(
                "SELECT * FROM execution_runs WHERE project_id=? AND id=?", (project, run_id),
            ).fetchone()
            if run is None:
                raise ValueError("执行原件不可访问")
            self._check_run(db, run, output)

    def attach_run(self, project, actor, mappings, *, source=None, upload=None, select_observation=False):
        if not mappings:
            raise ValueError("须指定至少一项用例与观察的关联")
        with self.transaction() as db:
            self._editable(db, self._project(db, project, actor, "analyst"))
        with read_archive(source=source, upload=upload) as archive, self.transaction(write=True) as db:
            record = self._project(db, project, actor, "analyst")
            self._editable(db, record)
            contract = json.loads(record["contract"])
            for field in ("project", "sample", "sample_version", "authorization_reference"):
                if archive.plan.get(field) != contract[field]:
                    raise ValueError("执行范围与项目、样品、版本或授权记录不一致")
            links = {}
            for case, observation in mappings:
                if select_observation and not observation:
                    if case in archive.observations:
                        observation = case
                    elif len(archive.observations) == 1:
                        observation = next(iter(archive.observations))
                    else:
                        raise ValueError("原件包含多条观察且无法匹配当前用例。请联系记录提供者按用例交付，或上传该用例的人工原始记录。")
                required_text(observation, "观察编号")
                if observation not in archive.observations or not db.execute(
                        "SELECT 1 FROM cases WHERE project_id=? AND id=?", (project, case)).fetchone():
                    raise ValueError("选择的用例或观察不存在")
                links[case, observation] = archive.observations[observation]
            if len(links) != len(mappings):
                raise ValueError("用例和观察关联重复")
            _migrate(db)
            run = db.execute("SELECT * FROM execution_runs WHERE project_id=? AND id=?",
                             (project, archive.run_id)).fetchone()
            if run is None:
                archive_sha = archive.archive_sha256
                db.execute("INSERT INTO execution_runs VALUES (?,?,?,?,?,?,?,?)",
                           (project, archive.run_id, archive.mode, archive.manifest_sha256,
                            archive_sha, archive.path.stat().st_size, actor, now()))
                with archive.path.open("rb") as stream:
                    db.executemany("INSERT INTO execution_chunks VALUES (?,?,?,?)",
                                   ((project, archive.run_id, index, chunk) for index, chunk in
                                    enumerate(iter(lambda: stream.read(CHUNK), b""))))
            else:
                if run["manifest_sha256"] != archive.manifest_sha256:
                    raise ValueError("同一执行编号已登记为不同的原件")
                self._check_run(db, run)
                archive_sha = run["archive_sha256"]
            linked_ids = []
            for (case, observation), (reference, state) in links.items():
                existing = db.execute(
                    """SELECT evidence_id FROM evidence_links
                       WHERE project_id=? AND case_id=? AND run_id=? AND observation_id=?""",
                    (project, case, archive.run_id, observation),
                ).fetchone()
                if existing:
                    linked_ids.append(existing["evidence_id"])
                    continue
                provenance = {"run_id": archive.run_id, "archive_sha256": archive_sha,
                              "manifest_sha256": archive.manifest_sha256, "observation_id": observation,
                              "reference": reference, "status": state}
                evidence_id = "EV-" + uuid.uuid4().hex
                payload = encode(provenance).encode()
                db.execute("""INSERT INTO evidence(project_id,case_id,id,actor,recorded_at,source,observation,sha256,
                              content,source_kind) VALUES (?,?,?,?,?,?,?,?,?,'RUN')""",
                           (project, case, evidence_id, actor, now(), "执行原件 " + archive.run_id, state,
                            hashlib.sha256(payload).hexdigest(), payload))
                db.execute("INSERT INTO evidence_links VALUES (?,?,?,?,?,?)",
                           (project, case, evidence_id, archive.run_id, observation, reference))
                self._event(db, project, actor, "EXECUTION_EVIDENCE_LINKED",
                            {"case_id": case, "evidence_id": evidence_id, **provenance})
                linked_ids.append(evidence_id)
        return linked_ids

    def decide(self, project, actor, case_id, *, evidence_id, verdict, rationale):
        required_text(rationale, "判定理由")
        if verdict not in DECISIONS:
            raise ValueError("无效的判定")
        with self.transaction(write=True) as db:
            record = self._project(db, project, actor, "analyst")
            self._editable(db, record)
            evidence = self._evidence(db, project, case_id, evidence_id)
            self._execution_link(db, evidence)
            observation = evidence["observation"]
            allowed = {"OBSERVED": ("PASS", "FAIL", "INCONCLUSIVE"),
                       "NOT_TESTED": ("NOT_TESTED", "INCONCLUSIVE"), "ERROR": ("ERROR", "INCONCLUSIVE"),
                       "UNKNOWN": ("INCONCLUSIVE",)}
            if verdict not in allowed[observation]:
                raise ValueError("原始记录的执行状态与判定不一致")
            latest = db.execute("SELECT max(revision) FROM decisions WHERE project_id=? AND case_id=?",
                                (project, case_id)).fetchone()[0]
            revision = (latest or 0) + 1
            db.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?)",
                       (project, case_id, revision, evidence_id, verdict, rationale, actor, now()))
            self._event(db, project, actor, "DECISION_RECORDED", {"case_id": case_id, "revision": revision})
        return revision

    def _decision_set(self, db, project):
        rows = db.execute(
            """SELECT cases.id, max(decisions.revision) AS revision
               FROM cases LEFT JOIN decisions
                 ON decisions.project_id = cases.project_id AND decisions.case_id = cases.id
               WHERE cases.project_id = ? GROUP BY cases.id ORDER BY cases.id""", (project,)
        ).fetchall()
        if not rows or any(row["revision"] is None for row in rows):
            raise ValueError("仍有用例缺少逐题判定或原始记录")
        checked_runs = set()
        for row in rows:
            ref = db.execute(
                "SELECT evidence_id FROM decisions WHERE project_id=? AND case_id=? AND revision=?",
                (project, row["id"], row["revision"]),
            ).fetchone()
            evidence = self._evidence(db, project, row["id"], ref["evidence_id"])
            link = self._execution_link(db, evidence)
            if link is not None and link["id"] not in checked_runs:
                self._check_run(db, link)
                checked_runs.add(link["id"])
        return {row["id"]: row["revision"] for row in rows}

    def submit_review(self, project, actor):
        with self.transaction(write=True) as db:
            record = self._project(db, project, actor, "analyst")
            self._editable(db, record)
            revisions = self._decision_set(db, project)
            self._event(db, project, actor, "REVIEW_SUBMITTED", {"revisions": revisions})

    def review(self, project, actor, *, rationale, accept, require_submission=False):
        required_text(rationale, "技术复核意见")
        if type(accept) is not bool:
            raise ValueError("技术复核应明确接受或退回")
        with self.transaction(write=True) as db:
            record = self._project(db, project, actor, "reviewer")
            submission = self._submission(db, project)
            pending = submission and submission["action"] == "REVIEW_SUBMITTED"
            if require_submission and record["state"] == "IN_PROGRESS" and not pending:
                raise ValueError("请等待检测人员完成逐项判定并提交复核。")
            if accept:
                self._state(record, "IN_PROGRESS")
                revisions = self._decision_set(db, project)
                if pending and revisions != json.loads(submission["detail"])["revisions"]:
                    raise ValueError("提交后的判定版本已变化，请退回后重新提交。")
                self._transition(db, project, actor, "REVIEWED", "REVIEW_ACCEPTED",
                                 {"rationale": rationale, "revisions": revisions})
            else:
                self._state(record, "IN_PROGRESS", "REVIEWED")
                self._transition(db, project, actor, "IN_PROGRESS", "REVIEW_RETURNED",
                                 {"rationale": rationale})

    def approve(self, project, actor, rationale):
        required_text(rationale, "批准意见")
        with self.transaction(write=True) as db:
            record = self._project(db, project, actor, "approver")
            self._state(record, "REVIEWED")
            revisions = self._decision_set(db, project)
            review = db.execute(
                """SELECT seq, detail FROM events WHERE project_id=? AND action='REVIEW_ACCEPTED'
                   ORDER BY seq DESC LIMIT 1""", (project,),
            ).fetchone()
            if review is None or revisions != json.loads(review["detail"])["revisions"]:
                raise ValueError("缺少与当前判定版本一致的独立复核")
            self._transition(db, project, actor, "APPROVED", "RECORD_APPROVED",
                             {"rationale": rationale, "review_event": review["seq"],
                              "revisions": revisions})

    def snapshot(self, project, actor, *, verify_runs=False):
        with self.transaction() as db:
            record = dict(self._project(db, project, actor))
            record["contract"] = json.loads(record["contract"])
            queries = {
                "members": "SELECT actor, role FROM memberships WHERE project_id=? ORDER BY role",
                "cases": "SELECT id, capability_id, procedure FROM cases WHERE project_id=? ORDER BY id",
                "evidence": """SELECT case_id, id, actor, recorded_at, source, observation, sha256
                               FROM evidence WHERE project_id=? ORDER BY case_id, recorded_at, id""",
                "decisions": """SELECT case_id, revision, evidence_id, verdict, rationale, actor, recorded_at
                                FROM decisions WHERE project_id=? ORDER BY case_id, revision""",
                "events": """SELECT seq, actor, action, detail, recorded_at
                             FROM events WHERE project_id=? ORDER BY seq""",
            }
            for field, query in queries.items():
                record[field] = [dict(row) for row in db.execute(query, (project,))]
            for event in record["events"]:
                event["detail"] = json.loads(event["detail"])
            submission = self._submission(db, project)
            record["review_pending"] = bool(submission and submission["action"] == "REVIEW_SUBMITTED")
            if _version(db) == SCHEMA_VERSION:
                rows = db.execute("SELECT * FROM execution_runs WHERE project_id=? ORDER BY id", (project,))
                record["runs"] = [dict(row) for row in rows]
            else:
                record["runs"] = []
            if verify_runs:
                for run in record["runs"]:
                    self._check_run(db, run)
            for evidence in record["evidence"]:
                raw = self._evidence(db, project, evidence["case_id"], evidence["id"])
                link = self._execution_link(db, raw)
                if link is not None:
                    evidence["execution"] = json.loads(raw["content"])
        return record
