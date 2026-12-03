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

SCHEMA_VERSION = 1
DECISIONS = ("PASS", "FAIL", "INCONCLUSIVE", "NOT_TESTED", "ERROR")
OBSERVATIONS = ("OBSERVED", "NOT_TESTED", "ERROR")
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
                if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                    raise ValueError("项目数据库版本不受支持")
                yield db

    def verify_storage(self):
        with self.transaction() as db:
            if (db.execute("PRAGMA integrity_check").fetchall()[0][0] != "ok"
                    or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
                raise ValueError("项目数据库完整性校验失败")
            for row in db.execute("SELECT content, sha256 FROM evidence"):
                if hashlib.sha256(row["content"]).hexdigest() != row["sha256"]:
                    raise ValueError("原始记录完整性校验失败")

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

    def create(self, registry, *, project, client, sample, sample_version, authorization,
               requested, analyst, reviewer, approver, standard_copies=None):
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
            self._state(record, "IN_PROGRESS")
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
            db.execute("INSERT INTO evidence VALUES (?,?,?,?,?,?,?,?,?)",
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

    def evidence_bytes(self, project, actor, case_id, evidence_id):
        with self.transaction() as db:
            self._project(db, project, actor)
            return self._evidence(db, project, case_id, evidence_id)["content"]

    def decide(self, project, actor, case_id, *, evidence_id, verdict, rationale):
        required_text(rationale, "判定理由")
        if verdict not in DECISIONS:
            raise ValueError("无效的判定")
        with self.transaction(write=True) as db:
            record = self._project(db, project, actor, "analyst")
            self._state(record, "IN_PROGRESS")
            observation = self._evidence(db, project, case_id, evidence_id)["observation"]
            allowed = {"OBSERVED": ("PASS", "FAIL", "INCONCLUSIVE"),
                       "NOT_TESTED": ("NOT_TESTED", "INCONCLUSIVE"), "ERROR": ("ERROR", "INCONCLUSIVE")}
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
        for row in rows:
            ref = db.execute(
                "SELECT evidence_id FROM decisions WHERE project_id=? AND case_id=? AND revision=?",
                (project, row["id"], row["revision"]),
            ).fetchone()
            self._evidence(db, project, row["id"], ref["evidence_id"])
        return {row["id"]: row["revision"] for row in rows}

    def review(self, project, actor, *, rationale, accept):
        required_text(rationale, "技术复核意见")
        if type(accept) is not bool:
            raise ValueError("技术复核应明确接受或退回")
        with self.transaction(write=True) as db:
            record = self._project(db, project, actor, "reviewer")
            if accept:
                self._state(record, "IN_PROGRESS")
                revisions = self._decision_set(db, project)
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

    def snapshot(self, project, actor):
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
            for evidence in record["evidence"]:
                self._evidence(db, project, evidence["case_id"], evidence["id"])
        return record
