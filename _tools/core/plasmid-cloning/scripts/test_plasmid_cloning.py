#!/usr/bin/env python3
"""plasmid_cloning.py 全覆盖单元测试（纯标准库，零外部数据依赖）。"""

from __future__ import annotations

import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import plasmid_cloning as pc  # noqa: E402


def make_random_dna(length: int, seed: int, avoid: tuple[str, ...] = ("GAATTC", "GGATCC", "AAGCTT", "TCTAGA", "GGTACC", "GGTCTC", "GAGACC")) -> str:
    rng = random.Random(seed)
    bases = "ACGT"
    seq = "".join(rng.choice(bases) for _ in range(length))
    for motif in avoid:
        rc = pc.revcomp(motif)
        for m in (motif, rc):
            while m in seq:
                idx = seq.find(m)
                # 破坏该识别位点同时保持随机性
                seq = seq[: idx + 2] + ("A" if seq[idx + 2] != "A" else "C") + seq[idx + 3 :]
    return seq


def make_coding_orf(codons: int, seed: int, with_stop: bool = True, avoid: tuple[str, ...] = ("GAATTC", "GGATCC", "AAGCTT")) -> str:
    rng = random.Random(seed)
    sense_codons = [c for c, aa in pc.CODON_TABLE.items() if aa != "*" and c not in ("ATG",)]
    body = ["ATG"] + [rng.choice(sense_codons) for _ in range(codons - (2 if with_stop else 1))]
    if with_stop:
        body.append("TAA")
    seq = "".join(body)
    for m in avoid:
        for pat in (m, pc.revcomp(m)):
            while pat in seq:
                idx = seq.find(pat)
                codon_start = (idx // 3) * 3
                if codon_start == 0 or (with_stop and codon_start >= len(seq) - 3):
                    break
                seq = seq[:codon_start] + "GCT" + seq[codon_start + 3 :]
    return seq


def build_synthetic_vector(tmp: Path) -> Path:
    """构造一个结构完整的合成环状测试载体（含 35S 启动子、EcoRI-MCS-BamHI、GFP 标签、NOS 终止子、KanR、pUC ori）。"""
    p_35s = make_random_dna(320, seed=101)
    spacer1 = make_random_dna(40, seed=102)
    # EcoRI (GAATTC) + 30 bp MCS + BamHI (GGATCC) -> 切后插入位点在 EcoRI+1 与 BamHI+1 之间
    mcs = "GAATTC" + make_random_dna(30, seed=103) + "GGATCC"
    # 下游 C 端 mGFP（从 GGATCC 的 GATCC 后接 1 nt 补齐读码框以便融合测试）
    # BamHI 切在 G^GATCC -> 保留右端从 GATCC 开始 (5 bp)，加上 1 bp 'A' 构成 6 bp (2 codons) 后接 GFP (不含 ATG)
    gfp_core = make_coding_orf(120, seed=104, with_stop=True)  # 360 bp
    gfp_seq = "A" + gfp_core  # 1 + 360 bp，使 right_start("GATCC") + "A" = 6 bp = 2 codons
    t_nos = make_random_dna(260, seed=105)
    kanr = make_coding_orf(260, seed=106, with_stop=True)  # 780 bp
    ori = make_random_dna(400, seed=107)
    tail = make_random_dna(300, seed=108)

    seq = p_35s + spacer1 + mcs + gfp_seq + t_nos + kanr + ori + tail
    p35s_s, p35s_e = 1, len(p_35s)
    mcs_s = len(p_35s) + len(spacer1) + 1
    mcs_e = mcs_s + len(mcs) - 1
    gfp_s = mcs_e + 2  # skip the 1-bp 'A' pad so GFP starts at ATG
    gfp_e = gfp_s + len(gfp_core) - 1
    nos_s = gfp_e + 1
    nos_e = nos_s + len(t_nos) - 1
    kan_s = nos_e + 1
    kan_e = kan_s + len(kanr) - 1
    ori_s = kan_e + 1
    ori_e = ori_s + len(ori) - 1

    vec_info = {
        "name": "pTestVec",
        "circular": True,
        "length": len(seq),
        "sequence": seq,
        "features": [
            {"name": "35S_promoter", "type": "promoter", "direction": "1", "start": p35s_s, "end": p35s_e, "length": len(p_35s), "segments": [(p35s_s, p35s_e)]},
            {"name": "MCS", "type": "misc_feature", "direction": "0", "start": mcs_s, "end": mcs_e, "length": len(mcs), "segments": [(mcs_s, mcs_e)]},
            {"name": "mGFP", "type": "CDS", "direction": "1", "start": gfp_s, "end": gfp_e, "length": len(gfp_core), "segments": [(gfp_s, gfp_e)]},
            {"name": "NOS_terminator", "type": "terminator", "direction": "1", "start": nos_s, "end": nos_e, "length": len(t_nos), "segments": [(nos_s, nos_e)]},
            {"name": "KanR", "type": "CDS", "direction": "1", "start": kan_s, "end": kan_e, "length": len(kanr), "segments": [(kan_s, kan_e)]},
            {"name": "pUC_ori", "type": "rep_origin", "direction": "1", "start": ori_s, "end": ori_e, "length": len(ori), "segments": [(ori_s, ori_e)]},
        ],
        "primers": [
            {"name": "35S-check-F", "sequence": p_35s[-22:], "description": "Forward primer in 35S"},
        ],
        "notes": "Synthetic vector for unit test",
    }
    out_dna = tmp / "pTestVec.dna"
    pc.write_snapgene_dna(vec_info, out_dna)
    return out_dna


class TestPlasmidCloning(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.vec_path = build_synthetic_vector(self.tmp)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_01_snapgene_dna_roundtrip_and_sequencing_interop(self) -> None:
        """测试 SnapGene .dna 写出、回读（含 0-based BindingSite）、以及与 sequencing_order.py 的直接互通。"""
        parsed = pc.parse_map(self.vec_path)
        self.assertTrue(parsed["circular"])
        self.assertEqual(parsed["name"], "pTestVec")
        self.assertEqual(len(parsed["features"]), 6)
        self.assertEqual(len(parsed["primers"]), 1)
        self.assertEqual(pc.infer_resistance(parsed), "Kan (kana)")

        # 验证写出文件中的 Primer BindingSite 精确为 0-based 闭区间
        raw = self.vec_path.read_bytes()
        self.assertEqual(raw[0], 9)
        pos, pkts = 0, {}
        while pos < len(raw):
            code = raw[pos]
            n = int.from_bytes(raw[pos + 1 : pos + 5], "big")
            pkts[code] = raw[pos + 5 : pos + 5 + n]
            pos += 5 + n
        proot = ET.fromstring(pkts[5])
        bs = proot.find(".//BindingSite")
        self.assertIsNotNone(bs)
        s0, e0 = map(int, bs.attrib["location"].split("-"))
        self.assertEqual(parsed["sequence"][s0 : e0 + 1], parsed["primers"][0]["sequence"])
        self.assertEqual(bs.attrib["boundStrand"], "0")

        # 与同级技能 sequencing_order.py 互通校验
        seq_dir = SCRIPT_DIR.parent.parent / "sequencing-order" / "scripts"
        if (seq_dir / "sequencing_order.py").is_file():
            sys.path.insert(0, str(seq_dir))
            import sequencing_order as so
            so_info = so.parse_dna_file(self.vec_path)
            self.assertEqual(so_info["length"], parsed["length"])
            self.assertTrue(so_info["circular"])
            self.assertEqual(so.infer_resistance_from_features(so_info), "kana")

    def test_02_genbank_and_fasta_roundtrip(self) -> None:
        """测试 GenBank .gb 与 FASTA 写出与回读一致性。"""
        parsed = pc.parse_map(self.vec_path)
        gb_path = self.tmp / "pTestVec.gb"
        fa_path = self.tmp / "pTestVec.fasta"
        pc.write_genbank(parsed, gb_path)
        pc.write_fasta(parsed, fa_path)

        gb_back = pc.parse_map(gb_path)
        self.assertTrue(gb_back["circular"])
        self.assertEqual(gb_back["sequence"], parsed["sequence"])
        self.assertEqual(len(gb_back["features"]), len(parsed["features"]))

        fa_back = pc.parse_map(fa_path, force_circular=True)
        self.assertEqual(fa_back["sequence"], parsed["sequence"])
        self.assertTrue(fa_back["circular"])

    def test_03_thermodynamics_and_enzymes(self) -> None:
        """测试 SantaLucia 邻近热力学 Tm 合理性与限制酶扫描（含 Type IIS 与排除插片内切）。"""
        tm_20 = pc.calc_tm("ATGCGTACGATCGATCGCTA")  # 20 nt, 50% GC
        self.assertTrue(52.0 <= tm_20 <= 64.0, f"Unexpected NN Tm: {tm_20}")
        tm_gc = pc.calc_tm("GCGCGCGCGCGCGCGCGCGC")
        tm_at = pc.calc_tm("ATATATATATATATATATAT")
        self.assertGreater(tm_gc, tm_at + 20.0)

        vec = pc.parse_map(self.vec_path)
        scanned = pc.scan_enzymes(vec, ["EcoRI", "BamHI", "BsaI"])
        self.assertEqual(len(scanned["EcoRI"]), 1)
        self.assertEqual(len(scanned["BamHI"]), 1)
        self.assertEqual(scanned["EcoRI"][0]["overhang_type"], "5'")
        self.assertEqual(scanned["EcoRI"][0]["overhang_seq"], "AATT")

    def test_04_gibson_cloning_primers_frame_and_svg(self) -> None:
        """测试 EcoRI/BamHI 双酶切同源重组模拟克隆、融合读码框校验、自动嵌入引物及 SVG 图谱生成。"""
        vec = pc.parse_map(self.vec_path)
        # 构造无终止密码子的 150-codon 目的基因（450 bp），加上 2 bp 左侧凑齐 EcoRI 留下的 'G' -> 3 bp?
        # 校验真实融合框：EcoRI 在 361..366 (G^AATTC) -> left_end = 361 ('G')，right_start = 403 ('GATCC' + 'A' = 6 bp 后接 mGFP)
        # 若插片自身以 ATG 开头（长度 450 bp，无终止密码子），则 EcoRI 后直接接 ATG...mGFP:
        # 插片长度 450 bp + 'GATCC' + 'A' (6 bp) -> 456 bp，完全整除 3，与 mGFP 严格同框！
        gene_seq = make_coding_orf(150, seed=201, with_stop=False)
        ins_fa = self.tmp / "TargetGene.fasta"
        ins_fa.write_text(f">TargetGene\n{gene_seq}\n", encoding="utf-8")

        out_dna = self.tmp / "pTestVec_TargetGene.dna"
        out_svg = self.tmp / "pTestVec_TargetGene.svg"

        rc_code = pc.main([
            "clone",
            "--vector", str(self.vec_path),
            "--sites", "EcoRI,BamHI",
            "--insert", str(ins_fa),
            "--insert-name", "TargetGene",
            "--name", "pTestVec-TargetGene-mGFP",
            "--auto-primers",
            "--check-frame", "TargetGene,mGFP",
            "--out-dna", str(out_dna),
            "--out-svg", str(out_svg),
        ])
        self.assertEqual(rc_code, 0)
        self.assertTrue(out_dna.is_file())
        self.assertTrue(out_svg.is_file())

        # 验证新图谱回读、融合读码框、引物嵌入及 SVG 结构
        recomb = pc.parse_map(out_dna)
        self.assertEqual(recomb["name"], "pTestVec-TargetGene-mGFP")
        frame = pc.check_cds_frame(recomb, feature_names=["TargetGene", "mGFP"])
        self.assertTrue(frame["ok"], f"Fusion frame failed: {frame}")
        self.assertTrue(frame["starts_with_ATG"])
        self.assertTrue(frame["ends_with_stop"])
        self.assertEqual(frame["aa_length"], 150 + 2 + 119)  # Target(150) + GATCC+A(2) + mGFP(119 aa + *)
        self.assertGreaterEqual(len(recomb["primers"]), 3)  # 35S-check-F + TargetGene-F + TargetGene-R

        # 验证非 CRISPR 载体（含 pTestVec 子串 tv）不误报 CRISPR 告警
        recomb_alert_codes = {a["code"] for a in pc.audit_construct(recomb)}
        self.assertNotIn("crispr_missing_pol3_promoter", recomb_alert_codes)
        self.assertNotIn("crispr_missing_sgrna_scaffold", recomb_alert_codes)

        # 验证生成的同源重组引物与重组质粒 100% 精确匹配
        for p in recomb["primers"]:
            hits = pc.find_all_hits(recomb["sequence"], True, p["sequence"])
            self.assertEqual(len(hits), 1, f"Primer {p['name']} should match recombinant plasmid uniquely")

        # 验证 SVG 合法 XML 且含质粒名
        svg_root = ET.fromstring(out_svg.read_text(encoding="utf-8"))
        self.assertTrue(svg_root.tag.endswith("svg"))
        self.assertIn("pTestVec-TargetGene-mGFP", out_svg.read_text(encoding="utf-8"))

        # 验证菌落 PCR 鉴定引物：阳性条带应比空载大 ~414 bp（450 insert - 36 excised）
        t_feat = pc.match_feature(recomb["features"], "TargetGene")
        cpcr = pc.design_colony_pcr_primers(recomb, t_feat["start"], t_feat["end"], empty_vector_info=vec)
        self.assertIsNotNone(cpcr["empty_vector_band_bp"])
        self.assertEqual(cpcr["positive_band_bp"] - cpcr["empty_vector_band_bp"], 450 - 36)

    def test_05_unannotated_frameshift_detection(self) -> None:
        """测试融合元件之间若存在未标注 1 bp 移码疤痕，check-frame 必须准确抓出移码！"""
        gene_seq = make_coding_orf(100, seed=205, with_stop=False)
        out_dna = self.tmp / "pFrameshift.dna"
        # 在 TargetGene 右侧故意多加 1 bp 'C' 造成与 mGFP 移码
        pc.main([
            "clone",
            "--vector", str(self.vec_path),
            "--sites", "EcoRI,BamHI",
            "--insert-seq", gene_seq,
            "--insert-name", "GeneBad",
            "--right-linker", "C",
            "--name", "pFrameshift",
            "--out-dna", str(out_dna),
        ])
        recomb = pc.parse_map(out_dna)
        frame = pc.check_cds_frame(recomb, feature_names=["GeneBad", "mGFP"])
        self.assertFalse(frame["ok"])
        self.assertFalse(frame["frame_divisible_by_3"])

    def test_06_domain_deletion_and_inverse_pcr(self) -> None:
        """测试结构域精准缺失模拟克隆与反向 PCR 引物设计。"""
        vec = pc.parse_map(self.vec_path)
        cut_win = pc._resolve_vector_cut_window(vec, delete_feature="mGFP")
        inv = pc.design_inverse_pcr_primers(vec, cut_win, overlap=15)
        self.assertEqual(inv["new_plasmid_length"], vec["length"] - 360)

        del_dna = self.tmp / "pDeltaGFP.dna"
        rc = pc.main([
            "clone",
            "--vector", str(self.vec_path),
            "--delete-feature", "mGFP",
            "--name", "pTestVec-deltaGFP",
            "--out-dna", str(del_dna),
        ])
        self.assertEqual(rc, 0)
        deleted = pc.parse_map(del_dna)
        self.assertEqual(deleted["length"], vec["length"] - 360)
        self.assertFalse(any(f["name"] == "mGFP" for f in deleted["features"]))
        # 新构建中 KanR 应完整保留且无移码
        kan_check = pc.check_cds_frame(deleted, feature_names=["KanR"])
        self.assertTrue(kan_check["ok"])

    def test_07_restriction_primer_internal_cut_warning(self) -> None:
        """测试传统酶切引物设计在插片内部自带同酶位点时发出显式警告。"""
        bad_ins = make_coding_orf(80, seed=301)
        bad_ins = bad_ins[:90] + "GAATTC" + bad_ins[96:]
        ins_info = {"sequence": bad_ins, "circular": False, "length": len(bad_ins)}
        res = pc.design_restriction_primers(ins_info, 1, len(bad_ins), "EcoRI", "BamHI")
        self.assertTrue(any("EcoRI" in w for w in res["warnings"]))
        self.assertIn("GAATTC", res["forward"]["sequence"])
        self.assertIn("GGATCC", res["reverse"]["sequence"])

    def test_08_crispr_missing_promoter_and_scaffold_audit(self) -> None:
        """测试 CRISPR/dCas9 构建缺失 Pol III 启动子或 sgRNA scaffold 时自动化体检精准报警。"""
        seq = make_random_dna(2400, seed=401)
        cas_orf = make_coding_orf(200, seed=402)
        full = seq[:300] + cas_orf + seq[300:]
        crispr_vec = {
            "name": "pCAMBIA-dCas9-TV-test",
            "circular": True,
            "length": len(full),
            "sequence": full,
            "features": [
                {"name": "35S_promoter", "type": "promoter", "direction": "1", "start": 1, "end": 280, "length": 280, "segments": [(1, 280)]},
                {"name": "dCas9-TV", "type": "CDS", "direction": "1", "start": 301, "end": 300 + len(cas_orf), "length": len(cas_orf), "segments": [(301, 300 + len(cas_orf))]},
                {"name": "NOS_term", "type": "terminator", "direction": "1", "start": 1000, "end": 1200, "length": 200, "segments": [(1000, 1200)]},
            ],
            "primers": [],
            "notes": "",
        }
        alerts = pc.audit_construct(crispr_vec)
        codes = {a["code"] for a in alerts}
        self.assertIn("crispr_missing_pol3_promoter", codes)
        self.assertIn("crispr_missing_sgrna_scaffold", codes)

        # 补上 AtU6 启动子与 sgRNA scaffold 核心序列后，告警应自动消失
        scaf = pc.SGRNA_SCAFFOLD_CORES[0]
        fixed = dict(crispr_vec)
        fixed["sequence"] = full + scaf
        fixed["length"] = len(fixed["sequence"])
        fixed["features"] = list(crispr_vec["features"]) + [
            {"name": "AtU6-26_promoter", "type": "promoter", "direction": "1", "start": 1300, "end": 1500, "length": 200, "segments": [(1300, 1500)]},
        ]
        fixed_codes = {a["code"] for a in pc.audit_construct(fixed)}
        self.assertNotIn("crispr_missing_pol3_promoter", fixed_codes)
        self.assertNotIn("crispr_missing_sgrna_scaffold", fixed_codes)

    def test_09_multifragment_spec_and_rc_feature_remap(self) -> None:
        """测试 JSON --spec 多片段拼接与反向互补片段的 Feature 方向/坐标精确翻转。"""
        donor_seq = make_random_dna(100, seed=501) + make_coding_orf(80, seed=502) + make_random_dna(100, seed=503)
        donor_dna = self.tmp / "pDonor.dna"
        pc.write_snapgene_dna({
            "name": "pDonor",
            "circular": True,
            "length": len(donor_seq),
            "sequence": donor_seq,
            "features": [
                {"name": "InsertCDS", "type": "CDS", "direction": "1", "start": 101, "end": 340, "length": 240, "segments": [(101, 340)]},
            ],
            "primers": [],
        }, donor_dna)

        spec = {
            "name": "pMultiAssembly",
            "vector": str(self.vec_path),
            "sites": "EcoRI,BamHI",
            "inserts": [
                {"seq": "GGAGGCGGAGGAAGC", "name": "GS_Linker"},
                {"file": str(donor_dna), "feature": "InsertCDS", "name": "InsertCDS", "rc": True},
            ],
        }
        spec_path = self.tmp / "assembly.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        out_dna = self.tmp / "pMultiAssembly.dna"
        out_svg = self.tmp / "pMultiAssembly.svg"

        rc = pc.main(["clone", "--spec", str(spec_path), "--out-dna", str(out_dna), "--out-svg", str(out_svg)])
        self.assertEqual(rc, 0)
        assembled = pc.parse_map(out_dna)
        ins_feat = pc.match_feature(assembled["features"], "InsertCDS")
        # 原正链 CDS 经 rc=True 插入后，方向必须准确翻转为 "2"（负链）且提取序列仍翻译无误
        self.assertEqual(ins_feat["direction"], "2")
        f_check = pc.check_cds_frame(assembled, feature_names=["InsertCDS"])
        self.assertTrue(f_check["ok"])
        self.assertTrue(f_check["starts_with_ATG"])

    def test_10_linear_svg_map_rendering(self) -> None:
        """测试线性 PCR 片段矢量 SVG 渲染。"""
        fa = self.tmp / "amplicon.fasta"
        fa.write_text(">MyPCR\n" + make_coding_orf(150, seed=601) + "\n", encoding="utf-8")
        svg = self.tmp / "amplicon.svg"
        rc = pc.main(["draw-map", str(fa), "-o", str(svg)])
        self.assertEqual(rc, 0)
        root = ET.fromstring(svg.read_text(encoding="utf-8"))
        self.assertTrue(root.tag.endswith("svg"))
        self.assertIn("Linear dsDNA", svg.read_text(encoding="utf-8"))

    def test_11_cli_subprocess_utf8(self) -> None:
        """测试真实子进程 CLI 调用在 Windows 下 UTF-8 零乱码输出与 JSON 解析。"""
        res = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "plasmid_cloning.py"), "inspect", str(self.vec_path), "--json"],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["name"], "pTestVec")
        self.assertEqual(data["inferred_resistance"], "Kan (kana)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
