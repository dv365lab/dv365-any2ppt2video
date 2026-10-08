"""Generate a deterministic 10-slide functional fixture, not a slide template."""
from pathlib import Path
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from lxml import etree


def make_sample(path):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    def slide(title, lines, notes):
        s = prs.slides.add_slide(prs.slide_layouts[6])
        bg = s.background.fill
        bg.solid()
        bg.fore_color.rgb = RGBColor.from_string("F4F7FB")
        titlebox = s.shapes.add_textbox(Inches(.7), Inches(.55), Inches(12), Inches(.8))
        titlebox.text_frame.text = title
        titlebox.text_frame.paragraphs[0].font.size = Pt(32)
        boxes = []
        for i, text in enumerate(lines):
            box = s.shapes.add_textbox(Inches(.85), Inches(1.8 + i * 1.25), Inches(11.6), Inches(.9))
            box.text_frame.text = text
            p = box.text_frame.paragraphs[0]
            p.font.name = "Microsoft YaHei"
            p.font.size = Pt(26)
            p.font.color.rgb = RGBColor.from_string("20304A")
            boxes.append(box)
        s.notes_slide.notes_text_frame.text = notes
        return s, boxes

    slide("PPT 转视频功能样例", ["备注驱动配音、字幕和页面节奏", "UVM / AXI / PCIe"],
          "# 这一行不朗读\n欢迎使用 PPT 转视频。UVM 和 AXI 术语保持原文字幕。[dur=2]")
    slide("停顿与保底时长", ["先请求 item", "再驱动总线"],
          "先请求 item。[pause=0.3]然后驱动总线。[dur=2.5]")
    slide("静默页", ["本页没有口播，停留 1 秒"], "[dur=1]")
    hidden, _ = slide("隐藏页", ["默认不出现在视频中"], "隐藏页口播")
    hidden._element.set("show", "0")
    slide("主动跳页", ["使用 [skip] 跳过"], "[skip]本页不应朗读")
    slide("关闭数字人", ["代码和波形展示区域不被小窗遮挡"], "这一页关闭数字人。[avatar=off]")
    slide("数字人移到左下角", ["按页控制小窗位置"], "这一页数字人位于左下角。[avatar=bl]")
    _, tagged = slide("形状标记分步", ["第一步：准备请求", "第二步：驱动总线", "第三步：完成握手"],
                      "准备请求。[next]驱动总线。[next]完成握手。")
    tagged[1].name = "Second [step=1]"
    tagged[2].name = "Third [step=2]"
    anim, shapes = slide("单击动画分步", ["Driver", "Sequencer", "Sequence item"],
                         "先介绍 Driver。[next]然后介绍 Sequencer。[next]最后介绍 Sequence item。")
    ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    timing = etree.fromstring(f'''<p:timing xmlns:p="{ns}"><p:tnLst><p:par><p:cTn id="1" dur="indefinite" restart="never" nodeType="tmRoot"><p:childTnLst><p:seq concurrent="1" nextAc="seek"><p:cTn id="2" dur="indefinite" nodeType="mainSeq"><p:childTnLst/></p:cTn><p:prevCondLst><p:cond evt="onPrev" delay="0"><p:tgtEl><p:sldTgt/></p:tgtEl></p:cond></p:prevCondLst><p:nextCondLst><p:cond evt="onNext" delay="0"><p:tgtEl><p:sldTgt/></p:tgtEl></p:cond></p:nextCondLst></p:seq></p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>''')
    main = timing.find(f".//{{{ns}}}cTn[@nodeType='mainSeq']/{{{ns}}}childTnLst")
    for i, shape in enumerate(shapes[1:]):
        base = 10 + i * 10
        main.append(etree.fromstring(f'''<p:par xmlns:p="{ns}"><p:cTn id="{base}" fill="hold"><p:stCondLst><p:cond delay="indefinite"/></p:stCondLst><p:childTnLst><p:par><p:cTn id="{base+1}" presetID="1" presetClass="entr" presetSubtype="0" fill="hold" nodeType="clickEffect"><p:stCondLst><p:cond delay="0"/></p:stCondLst><p:childTnLst><p:set><p:cBhvr><p:cTn id="{base+2}" dur="1" fill="hold"/><p:tgtEl><p:spTgt spid="{shape.shape_id}"/></p:tgtEl><p:attrNameLst><p:attrName>style.visibility</p:attrName></p:attrNameLst></p:cBhvr><p:to><p:strVal val="visible"/></p:to></p:set></p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:par>'''))
    anim._element.append(timing)
    paras, _ = slide("正文段落分步", [], "先等待请求。[next]再驱动数据。[next]最后通知完成。")
    box = paras.shapes.add_textbox(Inches(.85), Inches(1.8), Inches(11.6), Inches(4.2))
    for i, text in enumerate(["等待请求", "驱动数据", "通知完成"]):
        p = box.text_frame.paragraphs[0] if i == 0 else box.text_frame.add_paragraph()
        p.text = text
        p.font.name = "Microsoft YaHei"
        p.font.size = Pt(28)
        p.space_after = Pt(24)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(path)
    return path


if __name__ == "__main__":
    import sys
    print(make_sample(sys.argv[1] if len(sys.argv) > 1 else "examples/sample.pptx"))
