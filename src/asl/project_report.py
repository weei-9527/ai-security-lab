"""Render a project snapshot as a configurable Word draft."""
from collections import Counter
from io import BytesIO
import re

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .capability import required_text

RESULTS = {
    "PASS": "符合用例判据", "FAIL": "不符合用例判据", "INCONCLUSIVE": "无法判定",
    "NOT_TESTED": "未检测", "ERROR": "执行异常", "PENDING": "待判定",
}
STATES = {
    "REQUESTED": "待合同评审", "CONTRACT_REVIEWED": "待检测计划", "IN_PROGRESS": "检测及复核中",
    "REVIEWED": "已技术复核", "APPROVED": "项目记录已内部批准",
}
EVENTS = {"CONTRACT_REVIEWED": "合同评审", "REVIEW_RETURNED": "技术复核退回",
          "REVIEW_ACCEPTED": "技术复核接受", "RECORD_APPROVED": "项目记录批准"}
OBSERVATIONS = {"OBSERVED": "已观察", "NOT_TESTED": "未检测", "ERROR": "执行异常", "UNKNOWN": "未知"}
PROFILE = {"title": "人工智能检测项目记录", "institution": "", "report_reference": ""}
XML_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _text(value):
    return XML_CONTROLS.sub("\ufffd", str(value))


def _field(doc, label, value, *, keep_next=False):
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.keep_with_next = keep_next
    paragraph.add_run(label + "  ").bold = True
    paragraph.add_run(_text(value))


def _document():
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(2.2)
    section.left_margin = section.right_margin = Cm(2.4)
    for name in ("Title", "Normal", "Heading 1", "Heading 2", "Header", "Footer"):
        style = doc.styles[name]
        style.font.name = "Noto Sans CJK SC"
        style.font.color.rgb = RGBColor(0, 0, 0)
        fonts = style.element.get_or_add_rPr().rFonts
        for attribute in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn("w:" + attribute), None)
        fonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")
        properties = style.element.get_or_add_pPr()
        borders = properties.find(qn("w:pBdr"))
        if borders is not None:
            properties.remove(borders)
    normal = doc.styles["Normal"]
    grid = OxmlElement("w:snapToGrid")
    grid.set(qn("w:val"), "0")
    normal.element.get_or_add_pPr().append(grid)
    doc.styles["Normal"].font.size = Pt(11)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.12
    doc.styles["Title"].font.size = Pt(23)
    doc.styles["Heading 1"].font.size = Pt(15)
    doc.styles["Heading 2"].font.size = Pt(12)
    section.footer.paragraphs[0].text = "检测项目记录草稿  ·  DRAFT"
    return doc


def render_project(snapshot, profile=None):
    if profile is None:
        profile = {}
    if not isinstance(profile, dict) or set(profile) - PROFILE.keys():
        raise ValueError("报告配置仅支持 title、institution、report_reference")
    for name, value in profile.items():
        if len(required_text(value, name)) > 100:
            raise ValueError("报告配置中的文本不得超过 100 字符")
    profile = PROFILE | profile
    doc = _document()
    contract = snapshot["contract"]
    evidence_by_id = {row["id"]: row for row in snapshot["evidence"]}
    latest = {row["case_id"]: row for row in snapshot["decisions"]}
    capabilities = {item["capability_id"]: item for item in contract["items"]}
    doc.add_heading(_text(profile["title"]), 0)
    doc.add_paragraph("草稿 · DRAFT")
    doc.add_paragraph("供机构内部复核使用。逐题结果适用于本项目样品和记录的方法。")
    if profile["institution"]:
        _field(doc, "编制机构", profile["institution"])
    if profile["report_reference"]:
        _field(doc, "报告编号", profile["report_reference"])
    doc.add_heading("项目及样品", 1)
    _field(doc, "项目编号", snapshot["id"])
    _field(doc, "委托方", contract["client"])
    _field(doc, "样品及版本", f'{contract["sample"]} / {contract["sample_version"]}')
    _field(doc, "授权引用", contract["authorization_reference"])
    if contract.get("authorization_scope"):
        _field(doc, "授权检测范围", contract["authorization_scope"])
    _field(doc, "项目状态", STATES[snapshot["state"]])

    doc.add_heading("检测计划与逐题判定", 1)
    counts = Counter(latest[case["id"]]["verdict"] if case["id"] in latest else "PENDING"
                     for case in snapshot["cases"])
    _field(doc, "用例统计", "　".join(f"{RESULTS[key]} {counts[key]}" for key in RESULTS) if counts else "检测计划尚未冻结")
    for case in snapshot["cases"]:
        case_id = case["id"]
        method = capabilities[case["capability_id"]]["capability_snapshot"]
        doc.add_heading(case_id, 2)
        _field(doc, "标准条款", f'{method["standard"]} / {method["edition"]} / {method["clause"]}')
        _field(doc, "检测方法", f'{method["method_id"]} / {method["method_version"]}')
        _field(doc, "用例步骤", case["procedure"])
        _field(doc, "判定依据", method["criterion"])
        decision = latest.get(case_id)
        if decision:
            verdict = RESULTS[decision["verdict"]]
            _field(doc, f"判定第 {decision['revision']} 版", f'{verdict}。{decision["rationale"]}')
            evidence = evidence_by_id[decision["evidence_id"]]
            _field(doc, "原始记录", evidence["id"])
        else:
            _field(doc, "判定", "待判定")

    doc.add_heading("原始记录及证据索引", 1)
    if not snapshot["evidence"]:
        doc.add_paragraph("当前没有原始记录。")
    for evidence in snapshot["evidence"]:
        doc.add_heading(evidence["id"], 2)
        state = OBSERVATIONS[evidence["observation"]]
        _field(doc, "用例和状态", f'{evidence["case_id"]} / {state}', keep_next=True)
        _field(doc, "记录来源", evidence["source"], keep_next=True)
        _field(doc, "记录人员和时间", f'{evidence["actor"]} / {evidence["recorded_at"]}', keep_next=True)
        if execution := evidence.get("execution"):
            _field(doc, "观察引用", f'{execution["observation_id"]} / {execution["reference"]}', keep_next=True)
        _field(doc, "SHA-256", evidence["sha256"])
    for run in snapshot.get("runs", []):
        _field(doc, "执行原件归档", run["id"], keep_next=True)
        _field(doc, "归档 SHA-256", run["archive_sha256"])

    doc.add_heading("复核及批准", 1)
    if snapshot["state"] != "APPROVED":
        doc.add_paragraph("项目记录待内部批准。")
    for event in snapshot["events"]:
        if event["action"] not in EVENTS:
            continue
        _field(doc, EVENTS[event["action"]], f'{event["actor"]} / {event["recorded_at"]}', keep_next=True)
        _field(doc, "意见", event["detail"]["rationale"])
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()
