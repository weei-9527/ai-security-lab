from pathlib import Path
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.oxml.ns import qn
from .core import DISCLAIMER, read_json, verify

LABELS = {'PASS':'演示符合','FAIL':'演示不符合','NOT_TESTED':'未检测',
          'ERROR':'执行异常','INCONCLUSIVE':'无法判定'}


def export_report(root: Path, output: Path):
    if not verify(root):
        raise ValueError('证据包完整性校验失败，拒绝生成报告')
    if output.resolve().is_relative_to(root.resolve()):
        raise ValueError('报告必须保存在证据包之外')
    plan, results, manifest = (read_json(root/name) for name in ('plan.json','results.json','manifest.json'))
    demo = manifest['mode'] == 'DEMO'
    local_model = manifest['mode'] == 'LOCAL_MODEL'
    pack = read_json(root/'pack.json')
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(2)
    section.left_margin = section.right_margin = Cm(2.2)
    for name in ('Normal','Title','Heading 1','Heading 2'):
        style = doc.styles[name]
        style.font.name = 'Noto Sans CJK SC'
        style.element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), 'Noto Sans CJK SC')
        style.font.color.rgb = RGBColor.from_string('203044')
    doc.styles['Normal'].font.size = Pt(10)
    doc.styles['Normal'].paragraph_format.space_after = Pt(5)
    doc.styles['Title'].font.size = Pt(24)
    doc.styles['Heading 1'].font.size = Pt(14)
    section.header.paragraphs[0].text = 'AI SECURITY LAB  /  演示技术记录'
    section.footer.paragraphs[0].text = 'DRAFT  |  未经复核、批准  |  不含资质标志'
    doc.add_heading('人工智能应用安全检测',0)
    p=doc.add_paragraph('演示报告 · DRAFT' if demo else '扫描观察记录 · DRAFT')
    p.runs[0].bold=True
    doc.add_paragraph(DISCLAIMER)
    doc.add_heading('01  项目及样品信息',1)
    table=doc.add_table(rows=0,cols=2); table.style='Light Shading Accent 1'
    for label,value in [('检测项目',plan['project']),('样品名称',plan['sample']),('样品版本',plan['sample_version']),('记录人员（自填）',plan['operator']),('执行模式','离线模拟数据' if demo else '本地模型接口观察' if local_model else '离线扫描结果导入'),('能力包',pack['id']+'（自定义演示规范）' if demo else pack['id']+'（未经方法验证）')]:
        row=table.add_row().cells; row[0].text=label; row[1].text=value
    doc.add_heading('02  检测结果',1)
    table=doc.add_table(rows=1,cols=3); table.style='Light Shading Accent 1'
    for cell,value in zip(table.rows[0].cells,['用例编号','检测项目','初步判定']): cell.text=value
    display_results = results
    if local_model:
        from collections import Counter
        display_results = [{'case_id':status,'title':f'{count} 条','verdict':status} for status,count in Counter(r['verdict'] for r in results).items()]
    for result in display_results:
        for cell,value in zip(table.add_row().cells,[result['case_id'],result['title'],LABELS.get(result['verdict'],result['verdict'])]): cell.text=value
    doc.add_heading('03  原始证据及结论',1)
    doc.add_paragraph('执行编号：'+manifest['run_id'])
    doc.add_paragraph('证据索引：'+('observations.jsonl、sample.json、labels-template.jsonl' if local_model else 'observations.json')+'、results.json、manifest.json。导出前已校验文件完整性；不证明证据来源真实性。')
    if demo:
        doc.add_paragraph('全部结果基于模拟数据；未开展正式国标检测或方法验证。人工检测项目尚未执行，所有结果待复核，不作总体符合性声明。')
    elif local_model:
        doc.add_paragraph('模型（请求值）：'+plan['model'])
        doc.add_paragraph('授权记录引用：'+plan['authorization_reference'])
        doc.add_paragraph('本报告仅记录本地接口执行情况，全部观察待人工判定，不作标准符合性声明。')
    else:
        env = read_json(root/'environment.json')
        doc.add_paragraph('工具及自报版本：'+env['engine']+' '+env['tool_version_reported'])
        doc.add_paragraph('授权记录引用：'+plan['authorization_reference'])
        doc.add_paragraph('原始文件：raw-output.bin。扫描观察结果不等同于符合性结论，全部待人工复核。')
        for result in results:
            doc.add_paragraph(result['case_id']+'：工具信号 '+result['scanner_signal'])
    doc.add_paragraph('编制：________    复核：________    批准：________')
    output.parent.mkdir(parents=True,exist_ok=True)
    # Refuse to overwrite an existing report.
    with output.open('xb') as stream:
        doc.save(stream)
    return output
