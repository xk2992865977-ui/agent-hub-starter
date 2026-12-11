#!/usr/bin/env python3
"""sequencing_order.py 全面单元测试（纯标准库，零外部依赖）。"""

from __future__ import annotations

import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from zipfile import ZipFile

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import sequencing_order as so  # noqa: E402


def _make_random_dna(length: int, seed: int) -> str:
    rng = random.Random(seed)
    bases = "ACGT"
    seq = []
    for _ in range(length):
        c = rng.choice(bases)
        # 避开长均聚物便于引物设计测试稳定
        if len(seq) >= 3 and seq[-1] == seq[-2] == seq[-3] == c:
            c = bases[(bases.index(c) + 1) % 4]
        seq.append(c)
    return "".join(seq)


def _write_synthetic_genbank(path: Path, seq: str, features: list[tuple[str, str, int, int]]) -> None:
    lines = [
        f"LOCUS       pTestVec                {len(seq)} bp    DNA     circular SYN 11-DEC-2026",
        "FEATURES             Location/Qualifiers",
    ]
    for ftype, label, s, e in features:
        lines.append(f"     {ftype:<16}{s}..{e}")
        lines.append(f'                     /label="{label}"')
    lines.append("ORIGIN")
    for i in range(0, len(seq), 60):
        chunk = seq[i : i + 60].lower()
        grouped = " ".join(chunk[j : j + 10] for j in range(0, len(chunk), 10))
        lines.append(f"{i + 1:>9d} {grouped}")
    lines.append("//")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _make_third_party_sanger_xlsx(path: Path) -> None:
    """构造带多工作表 + 跨表 x14 下拉验证 + 示例行的模拟第三方（如擎科）Sanger 空白模板。"""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )
    rels_root = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>"
        '<sheet name="送样单" sheetId="1" r:id="rId1"/>'
        '<sheet name="字典" sheetId="2" r:id="rId2" state="hidden"/>'
        "</sheets></workbook>"
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        "</Relationships>"
    )
    strings = [
        "XX生物测序送样模板",
        "样品名称", "样品类型", "抗性", "载体名称", "插入片段长度", "引物名称", "引物来源", "引物序列", "测序要求", "备注",
        "填写示例：Sample1", "菌液", "Kan", "pET28a", "800", "T7", "通用引物", "", "双向", "",
        "质粒", "PCR产物", "Amp", "Spec", "自带引物", "合成引物",
    ]
    si_xml = "".join(f"<si><t>{s}</t></si>" for s in strings)
    ss_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(strings)}" uniqueCount="{len(strings)}">'
        f"{si_xml}</sst>"
    )
    # Row 1: title, Row 2: header, Row 3: example row, Row 4+: data
    s1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main" '
        'xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main">'
        '<dimension ref="A1:J3"/>'
        "<sheetData>"
        '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
        '<row r="2">'
        '<c r="A2" t="s"><v>1</v></c><c r="B2" t="s"><v>2</v></c><c r="C2" t="s"><v>3</v></c>'
        '<c r="D2" t="s"><v>4</v></c><c r="E2" t="s"><v>5</v></c><c r="F2" t="s"><v>6</v></c>'
        '<c r="G2" t="s"><v>7</v></c><c r="H2" t="s"><v>8</v></c><c r="I2" t="s"><v>9</v></c>'
        '<c r="J2" t="s"><v>10</v></c>'
        "</row>"
        '<row r="3">'
        '<c r="A3" t="s"><v>11</v></c><c r="B3" t="s"><v>12</v></c><c r="C3" t="s"><v>13</v></c>'
        '<c r="D3" t="s"><v>14</v></c><c r="E3" t="s"><v>15</v></c><c r="F3" t="s"><v>16</v></c>'
        '<c r="G3" t="s"><v>17</v></c><c r="I3" t="s"><v>19</v></c>'
        "</row>"
        "</sheetData>"
        '<dataValidations count="1">'
        '<dataValidation type="list" allowBlank="1" sqref="I4:I500"><formula1>"单向,双向,测通"</formula1></dataValidation>'
        "</dataValidations>"
        "<extLst><ext><x14:dataValidations count=\"3\">"
        '<x14:dataValidation type="list"><x14:formula1><xm:f>字典!$A$1:$A$3</xm:f></x14:formula1><xm:sqref>B4:B500</xm:sqref></x14:dataValidation>'
        '<x14:dataValidation type="list"><x14:formula1><xm:f>字典!$B$1:$B$3</xm:f></x14:formula1><xm:sqref>C4:C500</xm:sqref></x14:dataValidation>'
        '<x14:dataValidation type="list"><x14:formula1><xm:f>字典!$C$1:$C$3</xm:f></x14:formula1><xm:sqref>G4:G500</xm:sqref></x14:dataValidation>'
        "</x14:dataValidations></ext></extLst>"
        "</worksheet>"
    )
    # Sheet2: 字典 (A: 菌液/质粒/PCR产物, B: Kan/Amp/Spec, C: 通用引物/自带引物/合成引物)
    s2_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<dimension ref="A1:C3"/><sheetData>'
        '<row r="1"><c r="A1" t="s"><v>12</v></c><c r="B1" t="s"><v>13</v></c><c r="C1" t="s"><v>17</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>21</v></c><c r="B2" t="s"><v>23</v></c><c r="C2" t="s"><v>25</v></c></row>'
        '<row r="3"><c r="A3" t="s"><v>22</v></c><c r="B3" t="s"><v>24</v></c><c r="C3" t="s"><v>26</v></c></row>'
        "</sheetData></worksheet>"
    )
    with ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels_root)
        z.writestr("xl/workbook.xml", wb_xml)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/sharedStrings.xml", ss_xml)
        z.writestr("xl/worksheets/sheet1.xml", s1_xml)
        z.writestr("xl/worksheets/sheet2.xml", s2_xml)


def _make_inline_only_english_xlsx(path: Path) -> None:
    """构造无 sharedStrings.xml、纯 inlineStr 的英文全质粒测序第三方模板。"""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    rels_root = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Order" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    headers = ["Sample Name", "Sequencing Type", "Template Type", "Resistance", "Plasmid Size"]
    hcells = "".join(
        f'<c r="{so.idx_to_col(i + 1)}1" t="inlineStr"><is><t>{h}</t></is></c>' for i, h in enumerate(headers)
    )
    s1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<dimension ref="A1:E1"/><sheetData>'
        f'<row r="1">{hcells}</row>'
        "</sheetData>"
        '<dataValidations count="2">'
        '<dataValidation type="list" sqref="B2:B200"><formula1>"Whole Plasmid Nanopore,Standard Sanger"</formula1></dataValidation>'
        '<dataValidation type="list" sqref="C2:C200"><formula1>"Glycerol stock,Plasmid,PCR product"</formula1></dataValidation>'
        "</dataValidations></worksheet>"
    )
    with ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels_root)
        z.writestr("xl/workbook.xml", wb_xml)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/worksheets/sheet1.xml", s1_xml)


class TestSequencingOrder(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        # 构造带 T7 上游和 T7-TER 下游的合成环状质粒（含 800 bp 短基因 + 2500 bp 长基因 + KanR 抗性）
        t7 = "TAATACGACTCACTATAGG"
        t7_ter_rc = so.revcomp("GCTAGTTATTGCTCAGCGG")
        left_arm = _make_random_dna(400, 101)
        spacer_a = _make_random_dna(55, 102)
        short_gene = _make_random_dna(780, 103)
        spacer_b = _make_random_dna(55, 104)
        mid_arm = _make_random_dna(300, 105)
        long_gene = _make_random_dna(2500, 106)
        right_arm = _make_random_dna(600, 107)

        self.seq = left_arm + t7 + spacer_a + short_gene + spacer_b + t7_ter_rc + mid_arm + long_gene + right_arm
        sg_s = len(left_arm) + len(t7) + len(spacer_a) + 1
        sg_e = sg_s + len(short_gene) - 1
        lg_s = sg_e + len(spacer_b) + len(t7_ter_rc) + len(mid_arm) + 1
        lg_e = lg_s + len(long_gene) - 1
        kan_s = len(self.seq) - 450
        kan_e = len(self.seq) - 50

        self.gb_path = self.tmp / "pDemoVec.gb"
        _write_synthetic_genbank(
            self.gb_path,
            self.seq,
            [
                ("CDS", "ShortGFP", sg_s, sg_e),
                ("CDS", "LongEnzyme", lg_s, lg_e),
                ("CDS", "KanR", kan_s, kan_e),
            ],
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_01_builtin_templates_are_blank_and_clean(self) -> None:
        kb_tpl = so.default_template_path()
        sg_tpl = so.default_sanger_template_path()
        self.assertTrue(kb_tpl.is_file())
        self.assertTrue(sg_tpl.is_file())

        kb_info = so.inspect_xlsx_template(kb_tpl)
        self.assertTrue(kb_info["is_sangon_kbseq"])
        self.assertEqual(kb_info["existing_data_rows"], [])
        self.assertEqual(kb_info["row_layout"], "per_sample")
        self.assertIn("KBSeq全长测序（三代）", kb_info["dropdowns_by_field"]["seq_type"])

        sg_info = so.inspect_xlsx_template(sg_tpl)
        self.assertTrue(sg_info["is_sangon_sanger"])
        self.assertEqual(sg_info["existing_data_rows"], [])
        self.assertEqual(sg_info["row_layout"], "per_primer")
        self.assertTrue(sg_info["has_universal_primer_sheet"])
        self.assertEqual(sg_info["dropdowns_by_field"]["seq_req"], ["单向", "双向", "测通", "多向"])

        # 从生工 Sanger 模板第 2 页加载通用引物（应 >= 190 条精确 ACGT 引物）
        univ = so.load_template_universal_primers(sg_tpl)
        self.assertGreaterEqual(len(univ), 190)
        names = {p["name"] for p in univ}
        self.assertIn("T7", names)
        self.assertIn("T7-TER", names)
        self.assertIn("M13-47", names)

        # 严检两个内置模板不含本机绝对路径与非官方个人残留
        for tp in (kb_tpl, sg_tpl):
            with ZipFile(tp) as z:
                blob = "\n".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist() if n.endswith(".xml"))
                self.assertNotIn("absPath", blob)
                self.assertNotIn("E:\\", blob)
                self.assertNotIn("C:\\Users\\", blob)

    def test_02_sangon_kbseq_whole_plasmid_and_insert(self) -> None:
        tpl_info = so.inspect_xlsx_template(so.default_template_path())
        # 全质粒三代全长（免引物）
        recs, det = so.prepare_records(
            {"plasmid": str(self.gb_path), "sample_name": "pDemo-WP", "method": "whole-plasmid"},
            tpl_info, None, None, None,
        )
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["seq_type"], "KBSeq全长测序（三代）")
        self.assertEqual(recs[0]["resistance"], "kana")
        self.assertIsNone(recs[0]["fwd_primer"])
        self.assertIsNone(recs[0]["rev_primer"])
        self.assertEqual(recs[0]["target_len"], len(self.seq))

        # 三代插入片段（自动设计/复用双向分析引物）
        recs2, det2 = so.prepare_records(
            {"plasmid": str(self.gb_path), "sample_name": "pDemo-Ins", "method": "insert-3rd", "feature": "ShortGFP"},
            tpl_info, None, None, None,
        )
        self.assertEqual(len(recs2), 1)
        self.assertEqual(recs2[0]["seq_type"], "KBSeq插入片段测序（三代）")
        self.assertIsNotNone(recs2[0]["fwd_primer"])
        self.assertIsNotNone(recs2[0]["rev_primer"])

        out_xlsx = self.tmp / "sangon_kbseq_out.xlsx"
        so.write_xlsx_from_template(so.default_template_path(), out_xlsx, recs + recs2, tpl_info)
        rows = so.read_xlsx_sheet1_rows(out_xlsx)
        self.assertEqual(rows[-2]["B"], "pDemo-WP")
        self.assertEqual(rows[-2]["A"], "KBSeq全长测序（三代）")
        self.assertNotIn("J", rows[-2])
        self.assertEqual(rows[-1]["B"], "pDemo-Ins")
        self.assertIn("J", rows[-1])
        self.assertIn("K", rows[-1])

        # 防覆盖与备注长度 >10 校验
        with self.assertRaises(FileExistsError):
            so.write_xlsx_from_template(so.default_template_path(), out_xlsx, recs, tpl_info, overwrite=False)
        bad_rec = dict(recs[0], note="超过十个字符的非法备注测试")
        with self.assertRaises(ValueError):
            so.write_xlsx_from_template(so.default_template_path(), self.tmp / "bad.xlsx", [bad_rec], tpl_info)

    def test_03_sangon_sanger_universal_and_primer_walking(self) -> None:
        sg_tpl = so.default_sanger_template_path()
        tpl_info = so.inspect_xlsx_template(sg_tpl)

        # 1. 短片段两侧有 T7 / T7-TER 免费通用引物 → 自动选通用、双向拆 2 行、N/O/P 留空
        recs_short, det_short = so.prepare_records(
            {"plasmid": str(self.gb_path), "sample_name": "pDemo-S1", "method": "sanger", "feature": "ShortGFP"},
            tpl_info, None, None, None,
        )
        self.assertEqual(len(recs_short), 2)
        self.assertEqual([r["primer_name"] for r in recs_short], ["T7", "T7-TER"])
        self.assertEqual([r["primer_source"] for r in recs_short], ["通用", "通用"])
        self.assertEqual([r["seq_req"] for r in recs_short], ["双向", "双向"])
        self.assertTrue(all(r["primer_seq"] is None for r in recs_short))
        self.assertTrue(all(r["target_len"] is None for r in recs_short))  # P列仅 KBSeq
        self.assertEqual(recs_short[0]["frag_len_min"], 780)
        self.assertEqual(recs_short[0]["frag_len_max"], 780)

        # 2. 长片段 2500 bp → 自动启动 Primer Walking 步移（多向，>= 4 条引物，合成引物带 N 列序列）
        recs_long, det_long = so.prepare_records(
            {"plasmid": str(self.gb_path), "sample_name": "pDemo-Walk", "method": "sanger", "feature": "LongEnzyme"},
            tpl_info, None, None, None,
        )
        self.assertGreaterEqual(len(recs_long), 4)
        self.assertTrue(all(r["seq_req"] == "多向" for r in recs_long))
        self.assertTrue(all(r["primer_source"] == "合成" for r in recs_long))
        self.assertTrue(all(r["primer_seq"] and len(r["primer_seq"]) >= 20 for r in recs_long))

        # 写出到 5-sheet 官方 Sanger 模板并回读验证
        out_sg = self.tmp / "sangon_sanger_out.xlsx"
        so.write_xlsx_from_template(sg_tpl, out_sg, recs_short + recs_long, tpl_info)
        with ZipFile(out_sg) as z:
            self.assertEqual(len(so._list_workbook_sheets(z)), 5)
            # 确认第 2 页通用引物未损坏
            s2_rows = so._read_sheet_cells(z, "xl/worksheets/sheet2.xml", so._read_shared_strings(z))
            self.assertGreaterEqual(len(s2_rows), 200)
        rows = so.read_xlsx_sheet1_rows(out_sg)
        self.assertEqual(rows[2]["A"], "pDemo-S1")
        self.assertEqual(rows[2]["I"], "T7")
        self.assertEqual(rows[2]["K"], "通用")
        self.assertNotIn("N", rows[2])
        self.assertNotIn("O", rows[2])
        self.assertNotIn("P", rows[2])

    def test_04_third_party_cross_sheet_sanger_template(self) -> None:
        v_tpl = self.tmp / "tsingke_mock.xlsx"
        _make_third_party_sanger_xlsx(v_tpl)

        info = so.inspect_xlsx_template(v_tpl)
        self.assertEqual(info["selected_sheet"], "送样单")
        self.assertEqual(info["header_row"], 2)
        self.assertEqual(info["data_start_row"], 4)  # 自动跳过第 3 行填写示例！
        self.assertEqual(info["row_layout"], "per_primer")
        # 校验跨表 x14 下拉解析
        self.assertEqual(info["dropdowns_by_field"]["sample_type"], ["菌液", "质粒", "PCR产物"])
        self.assertEqual(info["dropdowns_by_field"]["resistance"], ["Kan", "Amp", "Spec"])
        self.assertEqual(info["dropdowns_by_field"]["primer_source"], ["通用引物", "自带引物", "合成引物"])
        self.assertEqual(info["dropdowns_by_field"]["seq_req"], ["单向", "双向", "测通"])

        recs, _ = so.prepare_records(
            {"plasmid": str(self.gb_path), "sample_name": "TK-1", "method": "sanger", "feature": "ShortGFP"},
            info, None, None, None,
        )
        # 语义对齐：菌株 -> 菌液，kana -> Kan，通用 -> 通用引物
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0]["sample_type"], "菌液")
        self.assertEqual(recs[0]["resistance"], "Kan")
        self.assertEqual(recs[0]["primer_source"], "通用引物")

        out_v = self.tmp / "tsingke_filled.xlsx"
        so.write_xlsx_from_template(v_tpl, out_v, recs, info)
        rows = so.read_xlsx_sheet1_rows(out_v)
        # Row 1 标题, Row 2 表头, Row 3 示例, Row 4..5 新数据
        self.assertEqual(rows[-2]["A"], "TK-1")
        self.assertEqual(rows[-2]["B"], "菌液")
        self.assertEqual(rows[-2]["C"], "Kan")
        self.assertEqual(rows[-2]["F"], "T7")
        self.assertEqual(rows[-1]["F"], "T7-TER")

    def test_05_inline_str_english_template_and_save_vendor_cli(self) -> None:
        en_tpl = self.tmp / "genewiz_en.xlsx"
        _make_inline_only_english_xlsx(en_tpl)
        cfg_file = self.tmp / "local_cfg.json"

        # 1. save-vendor CLI 登记第三方模板
        res_sv = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "sequencing_order.py"),
                "save-vendor", "--name", "genewiz", "--template", str(en_tpl),
                "--config", str(cfg_file),
            ],
            capture_output=True, text=True, check=True,
        )
        sv_data = json.loads(res_sv.stdout)
        self.assertTrue(sv_data["ok"])
        self.assertEqual(sv_data["saved"]["row_layout"], "per_sample")

        # 2. 按 --vendor genewiz 直接填全质粒三代测序（纯 inlineStr 无 sharedStrings.xml）
        out_en = self.tmp / "genewiz_out.xlsx"
        res_fill = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "sequencing_order.py"),
                "fill", "--vendor", "genewiz", "--method", "whole-plasmid",
                "--plasmid", str(self.gb_path), "--sample", "GW-01",
                "--config", str(cfg_file), "-o", str(out_en),
            ],
            capture_output=True, text=True, check=True,
        )
        fill_data = json.loads(res_fill.stdout)
        self.assertTrue(fill_data["ok"])
        self.assertEqual(fill_data["row_count"], 1)
        rows = so.read_xlsx_sheet1_rows(out_en)
        self.assertEqual(rows[-1]["A"], "GW-01")
        self.assertEqual(rows[-1]["B"], "Whole Plasmid Nanopore")
        self.assertEqual(rows[-1]["C"], "Glycerol stock")

    def test_06_old_binary_xls_gives_clear_error(self) -> None:
        fake_xls = self.tmp / "legacy.xls"
        fake_xls.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
        with self.assertRaises(ValueError) as ctx:
            so.inspect_xlsx_template(fake_xls)
        self.assertIn("另存为 .xlsx", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
