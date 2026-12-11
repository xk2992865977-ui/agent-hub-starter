#!/usr/bin/env python3
"""
学术组会 PPT 通用 python-pptx 辅助库（无变形嵌图、子图精裁、统一页眉/卡片/备注）
依赖：python-pptx, Pillow
"""
import os
from typing import Optional, Sequence, Tuple

from PIL import Image
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

# 默认学术青蓝配色板
PALETTE_TEAL = {
    "primary": RGBColor(0x0F, 0x4C, 0x5C),
    "secondary": RGBColor(0x1D, 0x4E, 0xD8),
    "accent": RGBColor(0xC6, 0x28, 0x28),
    "amber": RGBColor(0xB4, 0x53, 0x09),
    "purple": RGBColor(0x6D, 0x28, 0xD9),
    "ink": RGBColor(0x1F, 0x29, 0x37),
    "muted": RGBColor(0x5B, 0x64, 0x72),
    "card_bg": RGBColor(0xF8, 0xFA, 0xFC),
    "card_border": RGBColor(0xE2, 0xE8, 0xF0),
    "soft_teal": RGBColor(0xEC, 0xFD, 0xF5),
    "soft_red": RGBColor(0xFE, 0xF2, 0xF2),
    "soft_amber": RGBColor(0xFF, 0xFB, 0xEB),
    "soft_blue": RGBColor(0xEF, 0xF6, 0xFF),
    "white": RGBColor(0xFF, 0xFF, 0xFF),
}


def init_widescreen_prs(prs):
    """设为标准 16:9 宽屏（13.333 x 7.5 in）。"""
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    return prs


def crop_panel(src_path: str, dst_path: str, bbox_frac: Tuple[float, float, float, float]) -> str:
    """
    按归一化比例 (left, top, right, bottom) in [0, 1] 无损裁切多面板科研图中的单个目标子面板。
    返回裁切后保存路径（推荐存入系统临时目录或 scratch，使用完清理）。
    """
    os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
    with Image.open(src_path) as im:
        w, h = im.size
        l, t, r, b = bbox_frac
        box = (
            max(0, int(round(l * w))),
            max(0, int(round(t * h))),
            min(w, int(round(r * w))),
            min(h, int(round(b * h))),
        )
        im.crop(box).save(dst_path, quality=95)
    return dst_path


def add_picture_fit(slide, img_path: str, left_in: float, top_in: float,
                    max_w_in: float, max_h_in: float,
                    align_h: str = "center", align_v: str = "center"):
    """
    严格保持原图宽高比将图片适配进 (left_in, top_in, max_w_in, max_h_in) 区域，绝不拉伸畸变。
    返回 (shape, actual_left_in, actual_top_in, actual_w_in, actual_h_in)。
    """
    with Image.open(img_path) as im:
        iw, ih = im.size
    aspect = iw / max(1, ih)
    box_aspect = max_w_in / max(1e-6, max_h_in)

    if aspect >= box_aspect:
        w_in = max_w_in
        h_in = w_in / aspect
    else:
        h_in = max_h_in
        w_in = h_in * aspect

    if align_h == "center":
        x_in = left_in + 0.5 * (max_w_in - w_in)
    elif align_h == "right":
        x_in = left_in + (max_w_in - w_in)
    else:
        x_in = left_in

    if align_v == "center":
        y_in = top_in + 0.5 * (max_h_in - h_in)
    elif align_v == "bottom":
        y_in = top_in + (max_h_in - h_in)
    else:
        y_in = top_in

    pic = slide.shapes.add_picture(img_path, Inches(x_in), Inches(y_in), width=Inches(w_in))
    return pic, x_in, y_in, w_in, h_in


def add_mixed_run(paragraph, text: str, font_size_pt: float,
                  bold: bool = False, color: Optional[RGBColor] = None,
                  zh_font: str = "Microsoft YaHei", en_font: str = "Times New Roman"):
    """
    自动按 ASCII / 非 ASCII 分段写入 run：英文、数字与公式符号自动用 Times New Roman，
    中文自动用微软雅黑，保证学术组会 PPT 字体质感与论文图完全一致。
    """
    if not text:
        return
    segs = []
    cur_buf = []
    cur_is_en = None
    for ch in text:
        is_en = (ord(ch) < 128) or (ch in "µ°Ωθβφ±−×–≥≤αΔτ")
        if cur_is_en is None or is_en == cur_is_en:
            cur_buf.append(ch)
            cur_is_en = is_en
        else:
            segs.append(("".join(cur_buf), cur_is_en))
            cur_buf = [ch]
            cur_is_en = is_en
    if cur_buf:
        segs.append(("".join(cur_buf), cur_is_en))

    for seg_txt, is_en in segs:
        run = paragraph.add_run()
        run.text = seg_txt
        run.font.name = en_font if is_en else zh_font
        run.font.size = Pt(font_size_pt)
        run.font.bold = bold
        if color is not None:
            run.font.color.rgb = color


def add_slide_header(slide, kicker: str, title: str,
                     palette: dict = PALETTE_TEAL, is_backup: bool = False):
    """绘制统一清爽页眉（顶部细彩条 + 小眉标 + 结论前置主标题）。"""
    bar_col = palette["muted"] if is_backup else palette["primary"]
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.08))
    bar.fill.solid()
    bar.fill.fore_color.rgb = bar_col
    bar.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(0.5), Inches(0.18), Inches(12.33), Inches(0.88))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0

    p0 = tf.paragraphs[0]
    add_mixed_run(p0, kicker, 10.5, bold=True, color=bar_col)

    p1 = tf.add_paragraph()
    p1.space_before = Pt(2)
    add_mixed_run(p1, title, 21.5, bold=True, color=palette["ink"])

    sep = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.5), Inches(1.08), Inches(12.33), Inches(0.015))
    sep.fill.solid()
    sep.fill.fore_color.rgb = palette["card_border"]
    sep.line.fill.background()


def add_slide_footer(slide, footer_left: str, page_str: str, palette: dict = PALETTE_TEAL):
    """统一底部细页脚与页码。"""
    tb_l = slide.shapes.add_textbox(Inches(0.5), Inches(7.12), Inches(9.5), Inches(0.28))
    tf_l = tb_l.text_frame
    tf_l.margin_left = tf_l.margin_top = 0
    add_mixed_run(tf_l.paragraphs[0], footer_left, 9.0, color=palette["muted"])

    tb_r = slide.shapes.add_textbox(Inches(10.8), Inches(7.12), Inches(2.03), Inches(0.28))
    tf_r = tb_r.text_frame
    tf_r.margin_right = tf_r.margin_top = 0
    p_r = tf_r.paragraphs[0]
    p_r.alignment = PP_ALIGN.RIGHT
    add_mixed_run(p_r, page_str, 9.5, bold=True, color=palette["primary"])


def add_rounded_card(slide, left_in: float, top_in: float, w_in: float, h_in: float,
                     fill_rgb: RGBColor, border_rgb: Optional[RGBColor] = None,
                     accent_left_rgb: Optional[RGBColor] = None):
    """绘制柔和圆角卡片（可选左侧彩色强调竖条）。"""
    card = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE, Inches(left_in), Inches(top_in), Inches(w_in), Inches(h_in)
    )
    card.adjustments[0] = 0.04
    card.fill.solid()
    card.fill.fore_color.rgb = fill_rgb
    if border_rgb is not None:
        card.line.color.rgb = border_rgb
        card.line.width = Pt(0.8)
    else:
        card.line.fill.background()

    if accent_left_rgb is not None:
        strip = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE, Inches(left_in), Inches(top_in + 0.06), Inches(0.07), Inches(h_in - 0.12)
        )
        strip.fill.solid()
        strip.fill.fore_color.rgb = accent_left_rgb
        strip.line.fill.background()
    return card


def set_speaker_notes(slide, notes_text: str):
    """写入结构化演讲者备注（Speaker Notes）。"""
    notes_slide = slide.notes_slide
    tf = notes_slide.notes_text_frame
    tf.text = notes_text.strip()
