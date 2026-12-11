#!/usr/bin/env python3
"""跨课题通用分子克隆、质粒构建、引物设计与 SnapGene .dna / SVG 图谱引擎（纯 Python 3.8+ 标准库，零依赖）。

核心能力：
1. 多格式读写：原生解析与写出 SnapGene `.dna` 二进制图谱（含拓扑、Features、内嵌 Primers 0-based BindingSite、Notes）、
   GenBank `.gb/.gbk`、FASTA，并可零依赖直接绘制出版级矢量 `.svg` 环状/线性图谱。
2. 精确热力学与酶切引擎：SantaLucia (1998) + Owczarzy 盐校正邻近热力学 Tm、发夹/自二聚体/异二聚体检测、
   全质粒 3' 端唯一结合校验，内置 70+ 常用 II 型及 Type IIS (Golden Gate) 限制酶库与 Dam/Dcm 甲基化预警。
3. 全流程引物设计：支持常规 PCR、无缝同源重组（Gibson / ClonExpress / In-Fusion / LIC）、传统酶切连接（自动加保护碱基与防内切校验）、
   定点突变/结构域缺失（反向 PCR）及菌落 PCR 鉴定引物（输出阳性与空载对照预期条带大小）。
4. 精确模拟克隆（In Silico Cloning）：支持单/双酶切、坐标替换/插入、Feature 替换、结构域缺失/点突变及多片段无缝拼接；
   基于分段映射算法精确迁移骨架与插入片段全部 Features（含反向互补与跨原点处理），自动嵌入引物并执行全套出图体检。
5. 自动化构建体检与读码框核验：自动检查 ORF 读码框、起始终止密码子、内部提前终止、融合蛋白翻译与分子量（kDa）、
   启动子/终止子/抗性/复制起始点完整性、CRISPR U6/U3 启动子与 sgRNA scaffold 完整性及重复序列风险。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sys
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from zipfile import ZipFile

# ============================================================
# 0. 基础常数：碱基互补、密码子表、SantaLucia (1998) 热力学参数、限制酶库
# ============================================================

RC_TABLE = str.maketrans("ACGTRYMKBDHVNacgtrymkbdhvn", "TGCAYRKMVHDBNtgcayrkmvhdbn")

IUPAC_REGEX = {
    "A": "A", "C": "C", "G": "G", "T": "T",
    "R": "[AG]", "Y": "[CT]", "S": "[GC]", "W": "[AT]",
    "K": "[GT]", "M": "[AC]", "B": "[CGT]", "D": "[AGT]",
    "H": "[ACT]", "V": "[ACG]", "N": "[ACGT]",
}

CODON_TABLE = {
    "TTT": "F", "TTC": "F", "TTA": "L", "TTG": "L",
    "TCT": "S", "TCC": "S", "TCA": "S", "TCG": "S",
    "TAT": "Y", "TAC": "Y", "TAA": "*", "TAG": "*",
    "TGT": "C", "TGC": "C", "TGA": "*", "TGG": "W",
    "CTT": "L", "CTC": "L", "CTA": "L", "CTG": "L",
    "CCT": "P", "CCC": "P", "CCA": "P", "CCG": "P",
    "CAT": "H", "CAC": "H", "CAA": "Q", "CAG": "Q",
    "CGT": "R", "CGC": "R", "CGA": "R", "CGG": "R",
    "ATT": "I", "ATC": "I", "ATA": "I", "ATG": "M",
    "ACT": "T", "ACC": "T", "ACA": "T", "ACG": "T",
    "AAT": "N", "AAC": "N", "AAA": "K", "AAG": "K",
    "AGT": "S", "AGC": "S", "AGA": "R", "AGG": "R",
    "GTT": "V", "GTC": "V", "GTA": "V", "GTG": "V",
    "GCT": "A", "GCC": "A", "GCA": "A", "GCG": "A",
    "GAT": "D", "GAC": "D", "GAA": "E", "GAG": "E",
    "GGT": "G", "GGC": "G", "GGA": "G", "GGG": "G",
}

AA_MW = {
    "A": 89.09, "R": 174.20, "N": 132.12, "D": 133.10, "C": 121.16,
    "E": 147.13, "Q": 146.15, "G": 75.07, "H": 155.16, "I": 131.17,
    "L": 131.17, "K": 146.19, "M": 149.21, "F": 165.19, "P": 115.13,
    "S": 105.09, "T": 119.12, "W": 204.23, "Y": 181.19, "V": 117.15,
}

# SantaLucia (1998) PNAS unified DNA nearest-neighbor parameters: (dH kcal/mol, dS cal/(mol*K))
NN_PARAMS = {
    "AA": (-7.9, -22.2), "TT": (-7.9, -22.2),
    "AT": (-7.2, -20.4), "TA": (-7.2, -21.3),
    "CA": (-8.5, -22.7), "TG": (-8.5, -22.7),
    "GT": (-8.4, -22.4), "AC": (-8.4, -22.4),
    "CT": (-7.8, -21.0), "AG": (-7.8, -21.0),
    "GA": (-8.2, -22.2), "TC": (-8.2, -22.2),
    "CG": (-10.6, -27.2), "GC": (-9.8, -24.4),
    "GG": (-8.0, -19.9), "CC": (-8.0, -19.9),
}

# 常用限制酶库：name -> (motif, top_cut_offset, bottom_cut_offset, type_iis, protect_5p, meth_note)
# top_cut_offset / bottom_cut_offset 相对 motif 起点 (0-based)，支持负值或大于 len(motif)（Type IIS）
ENZYMES = {
    # 常用 6-cutter (5' overhang)
    "EcoRI":    ("GAATTC", 1, 5, False, "CGGAATTC"[:2], ""),
    "BamHI":    ("GGATCC", 1, 5, False, "CGC", ""),
    "HindIII":  ("AAGCTT", 1, 5, False, "CCC", ""),
    "XbaI":     ("TCTAGA", 1, 5, False, "GCT", "Dam甲基化敏感(与GA重叠时阻断)"),
    "SalI":     ("GTCGAC", 1, 5, False, "ACGC", ""),
    "XhoI":     ("CTCGAG", 1, 5, False, "CCG", ""),
    "NcoI":     ("CCATGG", 1, 5, False, "CATG", ""),
    "NdeI":     ("CATATG", 2, 4, False, "GGAATT", ""),
    "NheI":     ("GCTAGC", 1, 5, False, "CTA", ""),
    "SpeI":     ("ACTAGT", 1, 5, False, "GGA", ""),
    "BglII":    ("AGATCT", 1, 5, False, "GAA", ""),
    "AgeI":     ("ACCGGT", 1, 5, False, "AAA", ""),
    "AflII":    ("CTTAAG", 1, 5, False, "CCC", ""),
    "AvrII":    ("CCTAGG", 1, 5, False, "CAT", ""),
    "BclI":     ("TGATCA", 1, 5, False, "GGA", "Dam甲基化完全阻断(需dam-菌株)"),
    "BsiWI":    ("CGTACG", 1, 5, False, "AAT", ""),
    "BspEI":    ("TCCGGA", 1, 5, False, "ATA", "Dam甲基化可能部分阻断"),
    "BsrGI":    ("TGTACA", 1, 5, False, "GCT", ""),
    "BstBI":    ("TTCGAA", 2, 4, False, "CCG", ""),
    "BstEII":   ("GGTNACC", 1, 6, False, "GGA", ""),
    "ClaI":     ("ATCGAT", 2, 4, False, "CCA", "Dam甲基化敏感(与GA重叠时阻断)"),
    "EagI":     ("CGGCCG", 1, 5, False, "ATA", ""),
    "KasI":     ("GGCGCC", 1, 5, False, "GGA", ""),
    "MfeI":     ("CAATTG", 1, 5, False, "CCG", ""),
    "MluI":     ("ACGCGT", 1, 5, False, "CGA", ""),
    "NarI":     ("GGCGCC", 2, 4, False, "GGA", ""),
    "PspOMI":   ("GGGCCC", 1, 5, False, "ATA", ""),
    "XmaI":     ("CCCGGG", 1, 5, False, "CCC", ""),
    "BlpI":     ("GCTNAGC", 2, 5, False, "GCA", ""),
    # 常用 6-cutter (3' overhang)
    "PstI":     ("CTGCAG", 5, 1, False, "AAA", ""),
    "KpnI":     ("GGTACC", 5, 1, False, "CGG", ""),
    "SacI":     ("GAGCTC", 5, 1, False, "CGA", ""),
    "SphI":     ("GCATGC", 5, 1, False, "ACA", ""),
    "ApaI":     ("GGGCCC", 5, 1, False, "ATA", "Dcm甲基化可能阻断"),
    "BmtI":     ("GCTAGC", 5, 1, False, "CTA", ""),
    "NsiI":     ("ATGCAT", 5, 1, False, "CCA", ""),
    "PvuI":     ("CGATCG", 4, 2, False, "ATC", ""),
    "SacII":    ("CCGCGG", 4, 2, False, "TCC", ""),
    "AatII":    ("GACGTC", 5, 1, False, "GGA", ""),
    "Kpn2I":    ("TCCGGA", 1, 5, False, "ATA", ""),
    # 常用平末端 (blunt)
    "SmaI":     ("CCCGGG", 3, 3, False, "TCC", ""),
    "EcoRV":    ("GATATC", 3, 3, False, "AAA", ""),
    "StuI":     ("AGGCCT", 3, 3, False, "AAA", "Dcm甲基化可能阻断"),
    "HpaI":     ("GTTAAC", 3, 3, False, "GGA", ""),
    "MscI":     ("TGGCCA", 3, 3, False, "GGA", "Dcm甲基化敏感"),
    "NruI":     ("TCGCGA", 3, 3, False, "GGA", ""),
    "PmlI":     ("CACGTG", 3, 3, False, "GGA", ""),
    "PvuII":    ("CAGCTG", 3, 3, False, "GGA", ""),
    "ScaI":     ("AGTACT", 3, 3, False, "AAA", ""),
    "SnaBI":    ("TACGTA", 3, 3, False, "GGA", ""),
    "SspI":     ("AATATT", 3, 3, False, "GGA", ""),
    "ZraI":     ("GACGTC", 3, 3, False, "GGA", ""),
    "Eco53kI":  ("GAGCTC", 3, 3, False, "GGA", ""),
    # 常用 8-cutter (稀切酶)
    "NotI":     ("GCGGCCGC", 2, 6, False, "ATAAGAAT", ""),
    "PacI":     ("TTAATTAA", 5, 3, False, "CCT", ""),
    "AscI":     ("GGCGCGCC", 2, 6, False, "TTG", ""),
    "FseI":     ("GGCCGGCC", 6, 2, False, "GGA", ""),
    "PmeI":     ("GTTTAAAC", 4, 4, False, "AGC", ""),
    "SbfI":     ("CCTGCAGG", 6, 2, False, "GGA", ""),
    "SwaI":     ("ATTTAAAT", 4, 4, False, "GGA", ""),
    "AsiSI":    ("GCGATCGC", 5, 3, False, "GGA", ""),
    "SrfI":     ("GCCCGGGC", 4, 4, False, "GGA", ""),
    "SfiI":     ("GGCCNNNNNGGCC", 8, 5, False, "GGA", ""),
    # Type IIS (Golden Gate / MoClo / CRISPR sgRNA)
    "BsaI":     ("GGTCTC", 7, 11, True, "CGC", ""),
    "BsmBI":    ("CGTCTC", 7, 11, True, "CGC", ""),
    "Esp3I":    ("CGTCTC", 7, 11, True, "CGC", ""),
    "BbsI":     ("GAAGAC", 8, 12, True, "CGC", ""),
    "SapI":     ("GCTCTTC", 8, 11, True, "CGC", ""),
    "AarI":     ("CACCTGC", 11, 15, True, "CGC", ""),
    "PaqCI":    ("CACCTGC", 11, 15, True, "CGC", ""),
    "BtgZI":    ("GCGATG", 16, 20, True, "CGC", ""),
    "BfuAI":    ("ACCTGC", 10, 14, True, "CGC", ""),
}

ENZYME_LOOKUP = {k.lower(): k for k in ENZYMES}

FEATURE_COLORS = {
    "cds": "#5B9BD5",
    "gene": "#4F81BD",
    "promoter": "#ED7D31",
    "terminator": "#C0504D",
    "rep_origin": "#E6B422",
    "misc_rna": "#8E6BBF",
    "ncrna": "#8E6BBF",
    "primer_bind": "#3A9AD9",
    "regulatory": "#E59866",
    "enhancer": "#F39C12",
    "protein_bind": "#1ABC9C",
    "misc_feature": "#70AD47",
}

CDS_PALETTE = ["#5B9BD5", "#43A047", "#8E6BBF", "#00897B", "#3949AB", "#D81B60", "#00ACC1"]

# 常见 SpCas9 sgRNA scaffold 核心片段（覆盖标准与优化型 A-U flip / extended stem）
SGRNA_SCAFFOLD_CORES = (
    "GTTTTAGAGCTAGAAATAGCAAGTTAAAATAAGGCTAGTCCGTTATCAACTTGAAAAAGTGGCACCGAGTCGGTGC",
    "GTTTAAGAGCTATGCTGGAAACAGCATAGCAAGTTTAAATAAGGCTAGTCCGTTATCAACTTGAAAAAGTGGCACCGAGTCGGTGC",
    "GTTTTAGAGCTAGAAATAGCAAGTTAAAAT",
    "GTTTAAGAGCTATGCTGGAAACAGCATAGC",
    "AAGGCTAGTCCGTTATCAACTTGAAAAAGTGGCACC",
)


def configure_stdio() -> None:
    """强制 Windows 控制台使用 UTF-8 输出避免中文乱码。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def clean_dna(seq: str) -> str:
    return re.sub(r"[^ACGTNacgtn]", "", seq or "").upper()


def clean_iupac(seq: str) -> str:
    return re.sub(r"\s+", "", seq or "").upper()


def revcomp(seq: str) -> str:
    return seq.translate(RC_TABLE)[::-1]


def calc_gc(seq: str) -> float:
    s = clean_dna(seq)
    if not s:
        return 0.0
    return sum(1 for c in s if c in "GC") / len(s)


def calc_tm(seq: str, na_mM: float = 50.0, primer_nM: float = 250.0) -> float:
    """SantaLucia (1998) 统一邻近热力学 + 盐校正 Tm（精确度贴近 SnapGene/Primer3）。"""
    s = clean_dna(seq)
    n = len(s)
    if n == 0:
        return 0.0
    if any(c not in "ACGT" for c in s):
        # 含简并碱基时回退到基础盐校正公式
        gc = sum(1 for c in s if c in "GC")
        return round(2.0 * (n - gc) + 4.0 * gc if n < 14 else 64.9 + 41.0 * (gc - 16.4) / n, 1)
    if n < 14:
        gc = sum(1 for c in s if c in "GC")
        return round(2.0 * (n - gc) + 4.0 * gc, 1)

    # 起始参数（SantaLucia 1998）：G/C 端 (+0.1, -2.8)，A/T 端 (+2.3, +4.1)
    dh = 0.0
    ds = 0.0
    for terminal in (s[0], s[-1]):
        if terminal in "GC":
            dh += 0.1
            ds += -2.8
        else:
            dh += 2.3
            ds += 4.1
    for i in range(n - 1):
        h_step, s_step = NN_PARAMS[s[i : i + 2]]
        dh += h_step
        ds += s_step

    # 对称修正（自身完全回文）
    ct = primer_nM * 1e-9
    if s == revcomp(s):
        ds += -1.4
        c_eff = ct
    else:
        c_eff = ct / 4.0

    # SantaLucia 盐校正：dS(Na+) = dS(1M) + 0.368 * (N - 1) * ln([Na+])
    na_M = max(1e-4, na_mM / 1000.0)
    ds_salt = ds + 0.368 * (n - 1) * math.log(na_M)
    R = 1.9872  # cal/(mol*K)
    denom = ds_salt + R * math.log(c_eff)
    if denom == 0:
        return 0.0
    tm_c = (dh * 1000.0) / denom - 273.15
    return round(tm_c, 1)


def max_homopolymer(seq: str) -> int:
    if not seq:
        return 0
    best = cur = 1
    for i in range(1, len(seq)):
        if seq[i] == seq[i - 1]:
            cur += 1
            if cur > best:
                best = cur
        else:
            cur = 1
    return best


def max_3p_complementarity(seq_a: str, seq_b: str, tail_len: int = 8) -> int:
    """检查 seq_a 的 3' 端与 seq_b 的最大连续反向互补配对长度（评估 3' 二聚体/发夹风险）。"""
    a = clean_dna(seq_a)
    b = clean_dna(seq_b)
    if not a or not b:
        return 0
    best = 0
    for k in range(min(tail_len, len(a), len(b)), 2, -1):
        rc_tail = revcomp(a[-k:])
        if rc_tail in b:
            best = k
            break
    return best


def translate_dna(seq: str, stop_at_first: bool = False) -> str:
    s = clean_dna(seq)
    aa = []
    for i in range(0, len(s) - 2, 3):
        codon = s[i : i + 3]
        res = CODON_TABLE.get(codon, "X")
        aa.append(res)
        if stop_at_first and res == "*":
            break
    return "".join(aa)


def calc_protein_mw_kda(aa_seq: str) -> float:
    clean_aa = [c for c in aa_seq.upper() if c in AA_MW]
    if not clean_aa:
        return 0.0
    mw = sum(AA_MW[c] for c in clean_aa) - 18.015 * (len(clean_aa) - 1)
    return round(mw / 1000.0, 2)


def circular_distance(a: int, b: int, L: int) -> int:
    """1-based 坐标从 a 沿正链走到 b 的前向步数（0..L-1）。"""
    return (b - a) % L


def extract_subseq(seq: str, circular: bool, start_1: int, end_1: int) -> str:
    """提取 1-based 闭区间 [start_1, end_1]，支持环状跨原点。"""
    L = len(seq)
    if L == 0:
        return ""
    if not circular:
        if start_1 < 1 or end_1 > L or start_1 > end_1:
            raise ValueError(f"线性序列坐标越界或无效: {start_1}-{end_1}（总长 {L}）")
        return seq[start_1 - 1 : end_1]
    s0 = (start_1 - 1) % L
    e0 = (end_1 - 1) % L
    if s0 <= e0:
        return seq[s0 : e0 + 1]
    return seq[s0:] + seq[: e0 + 1]


def find_all_hits(seq: str, circular: bool, query: str) -> list[dict]:
    """在环状/线性序列正反链查找 query 的全部精确结合位点（1-based 坐标）。"""
    q = clean_dna(query)
    L = len(seq)
    qlen = len(q)
    if qlen == 0 or qlen > L:
        return []
    search_seq = (seq + seq[: qlen - 1]) if circular else seq
    hits = []

    idx = 0
    while True:
        pos = search_seq.find(q, idx)
        if pos == -1 or pos >= L:
            break
        start_1 = pos + 1
        end_1 = ((pos + qlen - 1) % L) + 1
        hits.append({
            "strand": "+",
            "start": start_1,
            "end": end_1,
            "five_prime": start_1,
            "three_prime": end_1,
            "start_0": pos,
            "end_0": (pos + qlen - 1) % L,
        })
        idx = pos + 1

    rc_q = revcomp(q)
    idx = 0
    while True:
        pos = search_seq.find(rc_q, idx)
        if pos == -1 or pos >= L:
            break
        start_1 = pos + 1
        end_1 = ((pos + qlen - 1) % L) + 1
        hits.append({
            "strand": "-",
            "start": start_1,
            "end": end_1,
            "five_prime": end_1,
            "three_prime": start_1,
            "start_0": pos,
            "end_0": (pos + qlen - 1) % L,
        })
        idx = pos + 1

    return hits


def find_primer_annealing(seq: str, circular: bool, primer_seq: str, min_3p: int = 15) -> list[dict]:
    """查找引物（含带 5' 同源臂/酶切位点悬垂的克隆引物）的 3' 最长精确退火结合区。"""
    p = clean_dna(primer_seq)
    if len(p) < min_3p:
        return []
    # 优先全长匹配
    full_hits = find_all_hits(seq, circular, p)
    if full_hits:
        for h in full_hits:
            h["annealed"] = p
            h["tail_5p"] = ""
            h["anneal_len"] = len(p)
            h["anneal_tm"] = calc_tm(p)
        return full_hits
    # 否则找 3' 端最长精确退火核
    for k in range(len(p) - 1, min_3p - 1, -1):
        core = p[-k:]
        hits = find_all_hits(seq, circular, core)
        if hits:
            for h in hits:
                h["annealed"] = core
                h["tail_5p"] = p[:-k]
                h["anneal_len"] = k
                h["anneal_tm"] = calc_tm(core)
            return hits
    return []


# ============================================================
# 1. 多格式图谱解析与写出（SnapGene .dna / GenBank .gb / FASTA）
# ============================================================

def _extract_feature_seq(seq: str, circular: bool, feat: dict) -> str:
    parts = [extract_subseq(seq, circular, a, b) for a, b in feat["segments"]]
    combined = "".join(parts)
    if str(feat.get("direction", "1")) == "2":
        return revcomp(combined)
    return combined


def parse_snapgene_dna(path: Path) -> dict:
    raw = path.read_bytes()
    packets: dict[int, bytes] = {}
    pos = 0
    while pos < len(raw):
        if pos + 5 > len(raw):
            raise ValueError(f"损坏的 SnapGene .dna 文件头: {path}")
        code = raw[pos]
        n = int.from_bytes(raw[pos + 1 : pos + 5], "big")
        end = pos + 5 + n
        if end > len(raw):
            raise ValueError(f"损坏的 SnapGene .dna 数据包 (code={code}): {path}")
        if code not in packets:
            packets[code] = raw[pos + 5 : end]
        pos = end

    if 0 not in packets:
        raise ValueError(f".dna 文件缺少序列数据包 (packet 0): {path}")

    circular = bool(packets[0][0] & 1)
    seq = packets[0][1:].decode("ascii", errors="ignore").upper()
    seq_len = len(seq)

    features = []
    if 10 in packets:
        froot = ET.fromstring(packets[10])
        for feat in froot.findall("Feature"):
            name = feat.attrib.get("name", "").strip()
            ftype = feat.attrib.get("type", "misc_feature")
            direction = feat.attrib.get("directionality", "0")
            segs = []
            color = ""
            for seg in feat.findall("Segment"):
                rng = seg.attrib.get("range", "")
                if not color and seg.attrib.get("color"):
                    color = seg.attrib["color"]
                if "-" in rng:
                    a, b = rng.split("-", 1)
                    segs.append((int(a), int(b)))
            if segs:
                span = sum((b - a + 1) if b >= a else (seq_len - a + 1 + b) for a, b in segs)
                note = ""
                for q in feat.findall("Q"):
                    if q.attrib.get("name") == "note":
                        v = q.find("V")
                        if v is not None and v.attrib.get("text"):
                            note = v.attrib["text"]
                features.append({
                    "name": name or ftype,
                    "type": ftype,
                    "direction": str(direction),
                    "start": segs[0][0],
                    "end": segs[-1][1],
                    "length": span,
                    "segments": segs,
                    "color": color or FEATURE_COLORS.get(ftype.lower(), "#70AD47"),
                    "note": note,
                })

    primers = []
    if 5 in packets:
        proot = ET.fromstring(packets[5])
        for pr in proot.findall("Primer"):
            pname = pr.attrib.get("name", "").strip()
            pseq = clean_dna(pr.attrib.get("sequence", ""))
            if pseq:
                primers.append({
                    "name": pname or "primer",
                    "sequence": pseq,
                    "description": pr.attrib.get("description", ""),
                    "source": "dna_map",
                })

    notes = ""
    custom_label = ""
    if 6 in packets:
        try:
            nroot = ET.fromstring(packets[6])
            c_el = nroot.find("Comments")
            if c_el is not None and c_el.text:
                notes = c_el.text.strip()
            l_el = nroot.find("CustomMapLabel")
            if l_el is not None and l_el.text:
                custom_label = l_el.text.strip()
        except ET.ParseError:
            pass

    return {
        "path": str(path),
        "name": custom_label or path.stem,
        "format": "snapgene",
        "circular": circular,
        "length": seq_len,
        "sequence": seq,
        "features": features,
        "primers": primers,
        "notes": notes,
    }


def _parse_gb_location(loc_str: str) -> tuple[str, list[tuple[int, int]]]:
    s = loc_str.strip()
    direction = "1"
    if s.startswith("complement(") and s.endswith(")"):
        direction = "2"
        s = s[len("complement(") : -1].strip()
    if s.startswith("join(") and s.endswith(")"):
        s = s[len("join(") : -1].strip()
    elif s.startswith("order(") and s.endswith(")"):
        s = s[len("order(") : -1].strip()
    segs = []
    for part in s.split(","):
        p = part.strip()
        if p.startswith("complement(") and p.endswith(")"):
            direction = "2"
            p = p[len("complement(") : -1].strip()
        m = re.match(r"^[<>]?(\d+)\.\.[<>]?(\d+)$", p)
        if m:
            segs.append((int(m.group(1)), int(m.group(2))))
        else:
            m1 = re.match(r"^[<>]?(\d+)$", p)
            if m1:
                v = int(m1.group(1))
                segs.append((v, v))
    return direction, segs


def parse_genbank(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    name = path.stem
    circular = False
    in_features = False
    in_origin = False
    seq_chunks = []
    raw_feats: list[dict] = []
    cur_feat: dict | None = None
    cur_qual_key = ""

    for ln in lines:
        if ln.startswith("LOCUS"):
            parts = ln.split()
            if len(parts) >= 2:
                name = parts[1]
            if "circular" in ln.lower():
                circular = True
            continue
        if ln.startswith("FEATURES"):
            in_features = True
            in_origin = False
            continue
        if ln.startswith("ORIGIN"):
            in_features = False
            in_origin = True
            continue
        if ln.startswith("//"):
            break
        if in_origin:
            seq_chunks.append(re.sub(r"[^ACGTNacgtn]", "", ln).upper())
            continue
        if in_features:
            if len(ln) >= 21 and ln[:5] == "     " and ln[5] != " ":
                ftype = ln[5:21].strip()
                loc = ln[21:].strip()
                cur_feat = {"type": ftype, "loc": loc, "quals": {}}
                raw_feats.append(cur_feat)
                cur_qual_key = ""
            elif cur_feat is not None and ln.startswith("                     "):
                body = ln[21:].strip()
                if body.startswith("/"):
                    if "=" in body:
                        k, v = body[1:].split("=", 1)
                        cur_qual_key = k.strip()
                        cur_feat["quals"][cur_qual_key] = v.strip().strip('"')
                    else:
                        cur_qual_key = body[1:].strip()
                        cur_feat["quals"][cur_qual_key] = "true"
                elif cur_qual_key:
                    cur_feat["quals"][cur_qual_key] += body.strip('"')
                else:
                    cur_feat["loc"] += body

    seq = "".join(seq_chunks)
    L = len(seq)
    features = []
    primers = []
    for rf in raw_feats:
        if rf["type"].lower() == "source":
            continue
        direction, segs = _parse_gb_location(rf["loc"])
        if not segs:
            continue
        q = rf["quals"]
        fname = q.get("label") or q.get("gene") or q.get("product") or q.get("note") or rf["type"]
        span = sum((b - a + 1) if b >= a else (L - a + 1 + b) for a, b in segs)
        if rf["type"].lower() == "primer_bind":
            pseq = _extract_feature_seq(seq, circular, {"segments": segs, "direction": direction})
            if pseq:
                primers.append({"name": fname, "sequence": pseq, "source": "genbank"})
        features.append({
            "name": fname,
            "type": rf["type"],
            "direction": direction,
            "start": segs[0][0],
            "end": segs[-1][1],
            "length": span,
            "segments": segs,
            "color": FEATURE_COLORS.get(rf["type"].lower(), "#70AD47"),
            "note": q.get("note", ""),
        })

    return {
        "path": str(path),
        "name": name,
        "format": "genbank",
        "circular": circular,
        "length": L,
        "sequence": seq,
        "features": features,
        "primers": primers,
        "notes": "",
    }


def parse_fasta(path: Path, circular: bool = False) -> dict:
    lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    header = ""
    seq_parts = []
    for ln in lines:
        if ln.startswith(">"):
            if not header:
                header = ln[1:].strip().split()[0]
            else:
                break
        else:
            seq_parts.append(clean_dna(ln))
    seq = "".join(seq_parts)
    return {
        "path": str(path),
        "name": header or path.stem,
        "format": "fasta",
        "circular": circular,
        "length": len(seq),
        "sequence": seq,
        "features": [],
        "primers": [],
        "notes": "",
    }


def parse_map(path: Path, force_circular: bool | None = None) -> dict:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"找不到序列/图谱文件: {path}")
    suf = path.suffix.lower()
    if suf == ".dna":
        info = parse_snapgene_dna(path)
    elif suf in (".gb", ".gbk", ".genbank"):
        info = parse_genbank(path)
    else:
        info = parse_fasta(path, circular=bool(force_circular))
    if force_circular is not None:
        info["circular"] = force_circular
    return info


def _pack_tlv(code: int, payload: bytes) -> bytes:
    return bytes([code]) + len(payload).to_bytes(4, "big") + payload


def write_snapgene_dna(dna_info: dict, out_path: Path) -> Path:
    """写出标准 SnapGene `.dna` 二进制文件（兼容 SnapGene / SnapGene Viewer / Biopython / sequencing_order）。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    seq = clean_dna(dna_info["sequence"])
    L = len(seq)
    circular = bool(dna_info.get("circular", True))
    name = dna_info.get("name") or out_path.stem

    # Packet 9: Cookie (14 bytes: 'SnapGene' + type=1 + exportVersion=8 + importVersion=14)
    pkt9 = _pack_tlv(9, b"SnapGene\x00\x01\x00\x08\x00\x0e")

    # Packet 0: DNA sequence (flag byte: 0x03=circular dsDNA, 0x02=linear dsDNA)
    flag_byte = 0x03 if circular else 0x02
    pkt0 = _pack_tlv(0, bytes([flag_byte]) + seq.encode("ascii"))

    # Packet 10: Features XML (1-based inclusive segments)
    features = dna_info.get("features", [])
    feat_xml_parts = [f'<?xml version="1.0"?><Features nextValidID="{len(features)}">']
    cds_idx = 0
    for idx, f in enumerate(features):
        fname = xml_escape(str(f.get("name") or f.get("type") or f"feature_{idx}"))
        ftype = xml_escape(str(f.get("type") or "misc_feature"))
        direction = str(f.get("direction", "1"))
        if direction not in ("0", "1", "2", "3"):
            direction = "1"
        color = f.get("color") or (
            CDS_PALETTE[cds_idx % len(CDS_PALETTE)] if ftype.lower() == "cds" else FEATURE_COLORS.get(ftype.lower(), "#70AD47")
        )
        if ftype.lower() == "cds":
            cds_idx += 1

        raw_segs = f.get("segments") or [(int(f["start"]), int(f["end"]))]
        norm_segs: list[tuple[int, int]] = []
        for a, b in raw_segs:
            a = max(1, min(L, int(a)))
            b = max(1, min(L, int(b)))
            if a <= b:
                norm_segs.append((a, b))
            elif circular:
                # 跨原点区间拆为两段，所有版本 SnapGene 均可无缝识别
                norm_segs.append((a, L))
                norm_segs.append((1, b))
            else:
                norm_segs.append((min(a, b), max(a, b)))

        is_cds = ftype.lower() == "cds" and direction in ("1", "2")
        extra_attr = ' consecutiveTranslationNumbering="1"' if is_cds else ""
        feat_xml_parts.append(
            f'<Feature recentID="{idx}" name="{fname}" directionality="{direction}" '
            f'type="{ftype}" allowSegmentOverlaps="0"{extra_attr}>'
        )
        for a, b in norm_segs:
            tr_attr = ' translated="1"' if is_cds else ""
            feat_xml_parts.append(
                f'<Segment range="{a}-{b}" color="{xml_escape(color)}" type="standard"{tr_attr}/>'
            )
        if is_cds:
            cds_dna = _extract_feature_seq(seq, circular, {"segments": norm_segs, "direction": direction})
            if len(cds_dna) >= 3:
                aa = translate_dna(cds_dna)
                feat_xml_parts.append('<Q name="codon_start"><V int="1"/></Q>')
                feat_xml_parts.append('<Q name="transl_table"><V int="1"/></Q>')
                feat_xml_parts.append(f'<Q name="translation"><V text="{xml_escape(aa)}"/></Q>')
        if f.get("note"):
            feat_xml_parts.append(f'<Q name="note"><V text="{xml_escape(str(f["note"]))}"/></Q>')
        feat_xml_parts.append("</Feature>")
    feat_xml_parts.append("</Features>")
    pkt10 = _pack_tlv(10, "".join(feat_xml_parts).encode("utf-8"))

    # Packet 5: Primers XML (0-based inclusive BindingSite, boundStrand: 0=+, 1=-)
    primers = dna_info.get("primers", [])
    pr_xml_parts = [
        f'<?xml version="1.0"?><Primers nextValidID="{len(primers)}">'
        '<HybridizationParams minContinuousMatchLen="10" allowMismatch="1" '
        'minMeltingTemperature="40" showAdditionalFivePrimeMatches="1" minimumFivePrimeAnnealing="15"/>'
    ]
    for idx, pr in enumerate(primers):
        pseq = clean_dna(pr.get("sequence", ""))
        if not pseq:
            continue
        pname = xml_escape(str(pr.get("name") or f"primer_{idx}"))
        desc = str(pr.get("description") or "")
        desc_html = xml_escape(f"<html><body>{xml_escape(desc)}</body></html>") if desc and not desc.startswith("<html>") else xml_escape(desc or "<html><body></body></html>")
        pr_xml_parts.append(
            f'<Primer recentID="{idx}" name="{pname}" sequence="{pseq}" description="{desc_html}">'
        )
        hits = find_primer_annealing(seq, circular, pseq, min_3p=min(15, len(pseq)))
        for h in hits[:4]:
            # SnapGene BindingSite location 使用 0-based 闭区间
            s0 = h["start_0"]
            e0 = h["end_0"]
            if s0 <= e0:
                loc_str = f"{s0}-{e0}"
                strand_code = "0" if h["strand"] == "+" else "1"
                ann = h["annealed"]
                tm_int = int(round(h["anneal_tm"]))
                pr_xml_parts.append(
                    f'<BindingSite location="{loc_str}" boundStrand="{strand_code}" '
                    f'annealedBases="{ann}" meltingTemperature="{tm_int}">'
                    f'<Component hybridizedRange="{loc_str}" bases="{ann}"/></BindingSite>'
                )
        pr_xml_parts.append("</Primer>")
    pr_xml_parts.append("</Primers>")
    pkt5 = _pack_tlv(5, "".join(pr_xml_parts).encode("utf-8"))

    # Packet 6: Notes XML
    now = datetime.now(timezone.utc)
    date_str = f"{now.year}.{now.month}.{now.day}"
    time_str = f"{now.hour}:{now.minute}:{now.second}"
    notes_text = xml_escape(str(dna_info.get("notes") or "Generated by agent-hub plasmid-cloning"))
    notes_xml = (
        "<Notes>\n"
        f"<UUID>{uuid.uuid4()}</UUID>\n"
        "<Type>Synthetic</Type>\n"
        "<ConfirmedExperimentally>0</ConfirmedExperimentally>\n"
        f"<CustomMapLabel>{xml_escape(name)}</CustomMapLabel>\n"
        "<UseCustomMapLabel>1</UseCustomMapLabel>\n"
        f'<Created UTC="{time_str}">{date_str}</Created>\n'
        f'<LastModified UTC="{time_str}">{date_str}</LastModified>\n'
        "<SequenceClass>UNA</SequenceClass>\n"
        "<TransformedInto>unspecified</TransformedInto>\n"
        f"<Comments>{notes_text}</Comments>\n"
        "</Notes>\n"
    )
    pkt6 = _pack_tlv(6, notes_xml.encode("utf-8"))

    out_path.write_bytes(pkt9 + pkt0 + pkt10 + pkt5 + pkt6)
    return out_path


def write_genbank(dna_info: dict, out_path: Path) -> Path:
    """写出标准 GenBank (.gb) 文件（兼容 SnapGene / Benchling / ApE / Biopython）。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    seq = clean_dna(dna_info["sequence"]).lower()
    L = len(seq)
    topo = "circular" if dna_info.get("circular", True) else "linear"
    locus = re.sub(r"\s+", "_", str(dna_info.get("name") or out_path.stem))[:24]
    date_gb = datetime.now().strftime("%d-%b-%Y").upper()

    lines = [
        f"LOCUS       {locus:<16} {L:>11} bp    DNA     {topo:<8} SYN {date_gb}",
        f"DEFINITION  {dna_info.get('notes') or locus}.",
        f"ACCESSION   {locus}",
        "FEATURES             Location/Qualifiers",
        f"     source          1..{L}",
        f'                     /organism="synthetic DNA construct"',
        f'                     /mol_type="other DNA"',
    ]

    for f in dna_info.get("features", []):
        ftype = str(f.get("type") or "misc_feature")[:15]
        segs = f.get("segments") or [(int(f["start"]), int(f["end"]))]
        seg_strs = []
        for a, b in segs:
            if a <= b:
                seg_strs.append(f"{a}..{b}")
            else:
                seg_strs.append(f"{a}..{L}")
                seg_strs.append(f"1..{b}")
        loc = f"join({','.join(seg_strs)})" if len(seg_strs) > 1 else seg_strs[0]
        if str(f.get("direction", "1")) == "2":
            loc = f"complement({loc})"
        lines.append(f"     {ftype:<15} {loc}")
        lines.append(f'                     /label="{f.get("name", ftype)}"')
        if f.get("note"):
            lines.append(f'                     /note="{f["note"]}"')

    lines.append("ORIGIN")
    for i in range(0, L, 60):
        chunk = seq[i : i + 60]
        blocks = " ".join(chunk[j : j + 10] for j in range(0, len(chunk), 10))
        lines.append(f"{i + 1:>9} {blocks}")
    lines.append("//")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def write_fasta(dna_info: dict, out_path: Path) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    seq = clean_dna(dna_info["sequence"])
    name = dna_info.get("name") or out_path.stem
    topo = "circular" if dna_info.get("circular", True) else "linear"
    wrapped = "\n".join(seq[i : i + 80] for i in range(0, len(seq), 80))
    out_path.write_text(f">{name} {len(seq)}bp {topo}\n{wrapped}\n", encoding="utf-8")
    return out_path


# ============================================================
# 2. 限制酶扫描引擎
# ============================================================

def _motif_to_regex(motif: str) -> re.Pattern:
    pat = "".join(IUPAC_REGEX.get(ch, ch) for ch in motif.upper())
    return re.compile(f"(?=({pat}))")


def scan_enzymes(dna_info: dict, enzyme_names: list[str] | None = None,
                 type_iis_only: bool = False) -> dict[str, list[dict]]:
    """扫描序列上的限制酶识别位点与精确切割坐标（1-based，cut_after 表示切在该碱基之后）。"""
    seq = dna_info["sequence"]
    L = dna_info["length"]
    circular = dna_info["circular"]
    if L == 0:
        return {}

    if enzyme_names:
        selected = []
        for raw in enzyme_names:
            k = ENZYME_LOOKUP.get(raw.strip().lower())
            if not k:
                raise ValueError(f"未知限制酶 '{raw}'。可用示例: EcoRI, BamHI, HindIII, XbaI, SalI, KpnI, BsaI, BsmBI...")
            selected.append(k)
    else:
        selected = [k for k, v in ENZYMES.items() if (not type_iis_only or v[3])]

    results: dict[str, list[dict]] = {}
    for ename in selected:
        motif, top_off, bot_off, is_iis, prot, meth = ENZYMES[ename]
        mlen = len(motif)
        if mlen > L:
            results[ename] = []
            continue
        ext = (seq + seq[: mlen - 1]) if circular else seq
        rc_motif = revcomp(motif)
        palindromic = (motif == rc_motif)
        hits = []
        seen_cuts = set()

        for strand, pat_str in (("+", motif),) + (("-", rc_motif),) * (not palindromic):
            regex = _motif_to_regex(pat_str)
            for m in regex.finditer(ext):
                pos0 = m.start()
                if pos0 >= L:
                    continue
                if strand == "+":
                    top_cut_0 = pos0 + top_off
                    bot_cut_0 = pos0 + bot_off
                else:
                    # 反向识别：top strand 切在 pos0 + mlen - bot_off，bottom strand 切在 pos0 + mlen - top_off
                    top_cut_0 = pos0 + mlen - bot_off
                    bot_cut_0 = pos0 + mlen - top_off

                if not circular and not (0 <= top_cut_0 <= L and 0 <= bot_cut_0 <= L):
                    continue

                top_cut_after = ((top_cut_0 - 1) % L) + 1 if circular else top_cut_0
                bot_cut_after = ((bot_cut_0 - 1) % L) + 1 if circular else bot_cut_0
                key = (pos0, strand)
                if key in seen_cuts:
                    continue
                seen_cuts.add(key)

                # 计算粘性末端序列
                lo_c, hi_c = min(top_cut_0, bot_cut_0), max(top_cut_0, bot_cut_0)
                if lo_c == hi_c:
                    ov_type = "blunt"
                    ov_seq = ""
                else:
                    ov_type = "5'" if top_cut_0 < bot_cut_0 else "3'"
                    ov_seq = extract_subseq(seq, circular, ((lo_c) % L) + 1, ((hi_c - 1) % L) + 1)

                hits.append({
                    "enzyme": ename,
                    "motif": motif,
                    "strand": strand,
                    "site_start": pos0 + 1,
                    "site_end": ((pos0 + mlen - 1) % L) + 1,
                    "cut_after": top_cut_after,
                    "bottom_cut_after": bot_cut_after,
                    "overhang_type": ov_type,
                    "overhang_seq": ov_seq,
                    "type_iis": is_iis,
                    "methylation_note": meth,
                })
        hits.sort(key=lambda x: x["site_start"])
        results[ename] = hits
    return results


# ============================================================
# 3. 读码框 / 融合蛋白校验与自动化质粒体检（Health Audit）
# ============================================================

def match_feature(features: list[dict], query: str) -> dict:
    q = query.strip().lower()
    exact = [f for f in features if f["name"].lower() == q]
    if exact:
        return exact[0]
    partial = [f for f in features if q in f["name"].lower()]
    if partial:
        partial.sort(key=lambda x: len(x["name"]))
        return partial[0]
    avail = ", ".join(f["name"] for f in features) or "(无 Features)"
    raise ValueError(f"未在图谱中找到 Feature '{query}'。可用 Features: {avail}")


def check_cds_frame(dna_info: dict, feature_names: list[str] | None = None,
                    range_spec: str | None = None, strand: str = "+") -> dict:
    """检查单个 CDS、多个串联融合 Feature 或指定坐标区间的读码框、起始终止密码子与分子量。"""
    seq = dna_info["sequence"]
    circ = dna_info["circular"]

    if range_spec:
        m = re.match(r"^\s*(\d+)\s*[-:,]\s*(\d+)\s*$", range_spec)
        if not m:
            raise ValueError(f"无效坐标区间: {range_spec}")
        s, e = int(m.group(1)), int(m.group(2))
        dna = extract_subseq(seq, circ, s, e)
        if strand == "-":
            dna = revcomp(dna)
        label = f"{s}-{e}({strand})"
        gap_notes = []
    elif feature_names:
        matched = [match_feature(dna_info["features"], fn) for fn in feature_names]
        if len(matched) == 1:
            dna = _extract_feature_seq(seq, circ, matched[0])
            label = matched[0]["name"]
            gap_notes: list[str] = []
        else:
            # 融合蛋白：若所有元件同链，直接按真实质粒物理连续区间提取（包含元件间未标注酶切疤痕/Linker，杜绝漏报移码！）
            dirs = {str(f.get("direction", "1")) for f in matched}
            gap_notes = []
            if dirs == {"1"}:
                dna = extract_subseq(seq, circ, matched[0]["start"], matched[-1]["end"])
                for f_prev, f_next in zip(matched, matched[1:]):
                    gap = circular_distance(f_prev["end"], f_next["start"], dna_info["length"]) - 1 if circ else (f_next["start"] - f_prev["end"] - 1)
                    if gap != 0:
                        gap_notes.append(f"{f_prev['name']}->{f_next['name']} 间隔 {gap} bp（已纳入真实读码框核验）")
            elif dirs == {"2"}:
                # 负链融合：N 端在坐标较大处，C 端在坐标较小处
                dna = revcomp(extract_subseq(seq, circ, matched[-1]["start"], matched[0]["end"]))
                for f_prev, f_next in zip(matched, matched[1:]):
                    gap = circular_distance(f_next["end"], f_prev["start"], dna_info["length"]) - 1 if circ else (f_prev["start"] - f_next["end"] - 1)
                    if gap != 0:
                        gap_notes.append(f"{f_prev['name']}->{f_next['name']} 间隔 {gap} bp（已纳入真实读码框核验）")
            else:
                parts = [_extract_feature_seq(seq, circ, f) for f in matched]
                dna = "".join(parts)
                gap_notes.append("警告：所选融合元件位于不同链（正反链方向不一致），无法构成连续融合蛋白！")
            label = "+".join(f["name"] for f in matched)
    else:
        raise ValueError("check-frame 需指定 --feature 或 --range。")

    aa_full = translate_dna(dna)
    rem = len(dna) % 3
    starts_atg = dna[:3] == "ATG"
    ends_stop = len(dna) >= 3 and rem == 0 and dna[-3:] in ("TAA", "TAG", "TGA")
    # 排除最末尾终止密码子后检查内部提前终止
    body_aa = aa_full[:-1] if ends_stop else aa_full
    internal_stops = [i + 1 for i, c in enumerate(body_aa) if c == "*"]
    aa_no_stop = aa_full.rstrip("*")
    mw_kda = calc_protein_mw_kda(aa_no_stop)

    issues = []
    if rem != 0:
        issues.append(f"碱基长度 {len(dna)} bp 不能被 3 整除（余 {rem} nt，存在移码风险！）")
    if not starts_atg:
        issues.append(f"首个密码子为 {dna[:3] or '空'}（非标准起始密码子 ATG）")
    if internal_stops:
        issues.append(f"检测到 {len(internal_stops)} 个内部提前终止密码子（第 {internal_stops[:5]} 号氨基酸位点）！")
    if not ends_stop:
        issues.append(f"末端密码子为 {dna[-3:] if rem == 0 else '非整密码子'}（无终止密码子，若用于 C 端融合属正常，独立表达需补终止密码子）")

    return {
        "label": label,
        "dna_length": len(dna),
        "aa_length": len(aa_no_stop),
        "mw_kda": mw_kda,
        "frame_divisible_by_3": rem == 0,
        "starts_with_ATG": starts_atg,
        "ends_with_stop": ends_stop,
        "internal_stop_positions": internal_stops,
        "ok": (rem == 0) and (not internal_stops) and not any("不同链" in g for g in gap_notes),
        "gap_notes": gap_notes,
        "issues": issues + [g for g in gap_notes if "警告" in g],
        "aa_preview": (aa_full[:40] + "..." + aa_full[-20:]) if len(aa_full) > 65 else aa_full,
        "aa_full": aa_full,
    }


def infer_resistance(dna_info: dict) -> str:
    for f in dna_info["features"]:
        fn = f["name"].lower()
        if any(k in fn for k in ("kanr", "neor", "aph(3')", "kanamycin", "nptii")):
            return "Kan (kana)"
        if any(k in fn for k in ("ampr", "bla", "ampicillin")):
            return "Amp (amp)"
        if any(k in fn for k in ("specr", "aada", "spectinomycin", "smr")):
            return "Spec (spec)"
        if any(k in fn for k in ("camr", "cmr", "chloramphenicol")):
            return "Chl (chl)"
        if any(k in fn for k in ("hygr", "hpt", "hygromycin")):
            return "Hyg (hyg)"
        if any(k in fn for k in ("basta", "bar", "pat", "glufosinate")):
            return "Basta (bar)"
        if any(k in fn for k in ("gentr", "gentamicin")):
            return "Gen (gen)"
    return "未自动识别"


def audit_construct(dna_info: dict) -> list[dict]:
    """对质粒图谱执行自动化健康体检，主动揪出常见湿实验暗坑。"""
    alerts: list[dict] = []
    seq = dna_info["sequence"]
    circ = dna_info["circular"]
    feats = dna_info["features"]
    names_low = [f["name"].lower() for f in feats]
    types_low = [f["type"].lower() for f in feats]
    all_text = " ".join(names_low + [str(dna_info.get("name", "")).lower(), str(dna_info.get("notes", "")).lower()])

    # 1. 基础骨架要素检查（仅对环状质粒）
    if circ and dna_info["length"] >= 1500:
        has_prom = any(t == "promoter" or any(k in n for k in ("35s", "u6", "u3", "ubi", "cmv", "ef1", "t7", "lac", "nos pro", "mas")) for n, t in zip(names_low, types_low))
        has_term = any(t == "terminator" or any(k in n for k in ("nos", "term", "poly(a)", "polya", "ocs", "35s ter", "hsp ter", "t-nos")) for n, t in zip(names_low, types_low))
        has_ori = any(t == "rep_origin" or any(k in n for k in ("ori", "cole1", "pbr322", "puc", "pvs1", "f1")) for n, t in zip(names_low, types_low))
        if feats and not has_prom:
            alerts.append({"level": "warn", "code": "missing_promoter", "message": "图谱标注中未检测到启动子（promoter / 35S / U6 / Ubi / CMV 等），请确认目的片段上游是否具备有效驱动启动子。"})
        if feats and not has_term:
            alerts.append({"level": "info", "code": "missing_terminator", "message": "图谱标注中未检测到终止子（terminator / NOS / polyA 等），请确认表达框 3' 端是否完整。"})
        if feats and not has_ori:
            alerts.append({"level": "info", "code": "missing_ori", "message": "图谱标注中未检测到复制起始点（rep_origin / ori），请确认骨架是否完整。"})

    # 2. CRISPR / sgRNA 专属体检（检测 Cas9/dCas9/CRISPRa/gRNA 语境下的 Pol III 启动子与 scaffold 完整性）
    is_crispr = bool(re.search(r"(?:dcas9|cas9|cas12|cpf1|crispr|sgrna|\bgrna\b|vp64|suntag|sam-?ms2)", all_text))
    if is_crispr:
        has_pol3 = bool(re.search(r"(?:(?:at|os|zm|h)?u6|(?:at|os)?u3|7sk|h1[\s_-]*promoter|pol[\s_-]*iii)", all_text))
        has_scaffold_seq = any(
            (core in seq) or (revcomp(core) in seq) for core in SGRNA_SCAFFOLD_CORES
        ) or any("scaffold" in n or "sgrna" in n or "grna" in n for n in names_low)
        if not has_pol3:
            alerts.append({
                "level": "warn",
                "code": "crispr_missing_pol3_promoter",
                "message": "检测到 CRISPR/Cas9/dCas9 相关构建，但未发现 Pol III 启动子（如 U6 / U3 / 7SK）标注；若需本载体自带 sgRNA 表达框，请核实是否遗漏 U6/U3 启动子！",
            })
        if not has_scaffold_seq:
            alerts.append({
                "level": "warn",
                "code": "crispr_missing_sgrna_scaffold",
                "message": "检测到 CRISPR/Cas9/dCas9 相关构建，但序列中未检测到 SpCas9 sgRNA scaffold 核心序列（GTTTTAGAGCTAGAA...）；若需转录完整 sgRNA，请核实是否缺失 scaffold！",
            })

    # 3. CDS 读码框与内部提前终止体检
    for f in feats:
        if f["type"].lower() != "cds" or f["length"] < 30:
            continue
        if f["direction"] not in ("1", "2"):
            continue
        cds_dna = _extract_feature_seq(seq, circ, f)
        rem = len(cds_dna) % 3
        aa = translate_dna(cds_dna)
        ends_stop = rem == 0 and cds_dna[-3:] in ("TAA", "TAG", "TGA")
        body_aa = aa[:-1] if ends_stop else aa
        internal_stops = [i + 1 for i, c in enumerate(body_aa) if c == "*"]
        if rem != 0:
            alerts.append({
                "level": "error",
                "code": "cds_frameshift",
                "message": f"CDS `{f['name']}` 长度 {len(cds_dna)} bp 不能被 3 整除（余 {rem} nt），可能存在移码或标注边界不准。",
            })
        elif internal_stops:
            alerts.append({
                "level": "error",
                "code": "cds_internal_stop",
                "message": f"CDS `{f['name']}` 内部存在提前终止密码子（AA 位点 {internal_stops[:4]}），请立即核查读码框与拼接接头！",
            })

    # 4. 重复 Feature 风险预警（如双 35S / 重复同源区导致 PCR 或同源重组错配）
    seen_names: dict[str, int] = {}
    for f in feats:
        if f["length"] >= 150:
            k = f["name"].strip().lower()
            seen_names[k] = seen_names.get(k, 0) + 1
    dups = [k for k, cnt in seen_names.items() if cnt >= 2]
    if dups:
        alerts.append({
            "level": "info",
            "code": "repeated_elements",
            "message": f"质粒含重复元件（{', '.join(dups[:5])}），设计 PCR/测序引物与同源臂时须避开重复区并校验全质粒唯一结合。",
        })

    return alerts


# ============================================================
# 4. 引物设计引擎（PCR / 同源重组 Gibson / 酶切连接 / 点突变缺失 / 菌落 PCR）
# ============================================================

def score_annealing_core(primer: str, template_seq: str, template_circular: bool,
                         target_tm: float = 60.0) -> dict | None:
    """评估引物 3' 退火核心的 Tm、GC、3' 夹子、二聚体与模板唯一性；合格返回指标字典。"""
    p = clean_dna(primer)
    n = len(p)
    if n < 15 or set(p) - set("ACGT"):
        return None
    gc = calc_gc(p)
    if not (0.30 <= gc <= 0.72):
        return None
    if max_homopolymer(p) >= 5:
        return None
    tm = calc_tm(p)
    gc_3p = sum(1 for c in p[-5:] if c in "GC")
    self_3p = max_3p_complementarity(p, p, tail_len=8)
    if self_3p >= 6:
        return None

    # 模板 3' 端 14 bp 唯一性核验（防止非特异扩增）
    tail_len = min(14, n)
    tail = p[-tail_len:]
    search_seq = (template_seq + template_seq[: tail_len - 1]) if template_circular else template_seq
    tail_hits = search_seq.count(tail) + search_seq.count(revcomp(tail))

    penalty = (
        abs(tm - target_tm) * 1.4
        + abs(gc - 0.50) * 18.0
        + abs(n - 21) * 0.25
        + (0.0 if 1 <= gc_3p <= 3 else 4.0)
        + (0.0 if p[-1] in "GC" else 0.8)
        + (self_3p * 1.5 if self_3p >= 4 else 0.0)
        + (0.0 if tail_hits == 1 else 25.0 * (tail_hits - 1))
    )
    return {
        "core": p,
        "core_len": n,
        "tm": tm,
        "gc": round(gc * 100, 1),
        "gc_3p_5nt": gc_3p,
        "self_3p_comp": self_3p,
        "template_3p_hits": tail_hits,
        "score": round(penalty, 3),
    }


def design_amplicon_pair(template_seq: str, template_circular: bool,
                         start_1: int, end_1: int,
                         target_tm: float = 60.0,
                         min_len: int = 18, max_len: int = 28,
                         fwd_prefix: str = "", rev_prefix: str = "") -> dict:
    """针对模板上 [start_1, end_1] 精确端到端扩增，设计最优 F/R 引物对（可自动附加 5' 同源臂/酶切位点）。"""
    amplicon = extract_subseq(template_seq, template_circular, start_1, end_1)
    if len(amplicon) < min_len:
        raise ValueError(f"待扩增目标片段过短（{len(amplicon)} bp < {min_len} bp）")

    fwd_cands = []
    rev_cands = []
    for k in range(min_len, min(max_len, len(amplicon)) + 1):
        f_core = amplicon[:k]
        r_core = revcomp(amplicon[-k:])
        fc = score_annealing_core(f_core, template_seq, template_circular, target_tm)
        rc = score_annealing_core(r_core, template_seq, template_circular, target_tm)
        if fc:
            fwd_cands.append(fc)
        if rc:
            rev_cands.append(rc)

    if not fwd_cands:
        f_core = amplicon[: min(22, len(amplicon))]
        fwd_cands = [{"core": f_core, "core_len": len(f_core), "tm": calc_tm(f_core), "gc": round(calc_gc(f_core) * 100, 1), "gc_3p_5nt": sum(1 for c in f_core[-5:] if c in "GC"), "self_3p_comp": max_3p_complementarity(f_core, f_core), "template_3p_hits": 1, "score": 99.0}]
    if not rev_cands:
        r_core = revcomp(amplicon[-min(22, len(amplicon)) :])
        rev_cands = [{"core": r_core, "core_len": len(r_core), "tm": calc_tm(r_core), "gc": round(calc_gc(r_core) * 100, 1), "gc_3p_5nt": sum(1 for c in r_core[-5:] if c in "GC"), "self_3p_comp": max_3p_complementarity(r_core, r_core), "template_3p_hits": 1, "score": 99.0}]

    best = None
    f_pre = clean_dna(fwd_prefix)
    r_pre = clean_dna(rev_prefix)
    for fc in fwd_cands:
        for rc in rev_cands:
            f_full = f_pre + fc["core"]
            r_full = r_pre + rc["core"]
            hetero = max(max_3p_complementarity(f_full, r_full, 8), max_3p_complementarity(r_full, f_full, 8))
            tm_diff = abs(fc["tm"] - rc["tm"])
            total_sc = fc["score"] + rc["score"] + tm_diff * 1.8 + (hetero * 3.0 if hetero >= 5 else 0.0)
            if best is None or total_sc < best[0]:
                best = (total_sc, fc, rc, f_full, r_full, hetero)

    _, fc, rc, f_full, r_full, hetero = best
    return {
        "amplicon_length": len(amplicon),
        "pcr_product_length": len(amplicon) + len(f_pre) + len(r_pre),
        "hetero_3p_comp": hetero,
        "tm_diff": round(abs(fc["tm"] - rc["tm"]), 1),
        "forward": {
            "sequence": f_full,
            "tail_5p": f_pre,
            "annealing_core": fc["core"],
            "length": len(f_full),
            "core_length": fc["core_len"],
            "annealing_tm": fc["tm"],
            "full_tm": calc_tm(f_full),
            "gc": round(calc_gc(f_full) * 100, 1),
            "core_gc": fc["gc"],
            "template_3p_hits": fc["template_3p_hits"],
        },
        "reverse": {
            "sequence": r_full,
            "tail_5p": r_pre,
            "annealing_core": rc["core"],
            "length": len(r_full),
            "core_length": rc["core_len"],
            "annealing_tm": rc["tm"],
            "full_tm": calc_tm(r_full),
            "gc": round(calc_gc(r_full) * 100, 1),
            "core_gc": rc["gc"],
            "template_3p_hits": rc["template_3p_hits"],
        },
    }


def _resolve_vector_cut_window(vector_info: dict, sites: str | None = None,
                               replace_range: str | None = None,
                               insert_at: int | None = None,
                               replace_feature: str | None = None,
                               delete_feature: str | None = None,
                               delete_range: str | None = None) -> dict:
    """解析载体线性化/替换/删除切口，返回保留骨架与被切除区间的精确 1-based 边界。

    定义：
    - `excise_start`, `excise_end`: 被移除的 1-based 闭区间（若为纯插入 0 bp 切除，则 `excise_len == 0`）
    - `left_end`: 插入点左侧紧邻的载体 1-based 碱基坐标（保留骨架左端结尾）
    - `right_start`: 插入点右侧紧邻的载体 1-based 碱基坐标（保留骨架右端开头）
    """
    L = vector_info["length"]
    circ = vector_info["circular"]

    if delete_feature:
        f = match_feature(vector_info["features"], delete_feature)
        ex_s, ex_e = f["start"], f["end"]
        ex_len = f["length"]
        left_end = ((ex_s - 2) % L) + 1 if circ else ex_s - 1
        right_start = (ex_e % L) + 1 if circ else ex_e + 1
        return {
            "desc": f"delete feature {f['name']} ({ex_s}-{ex_e})",
            "excise_start": ex_s, "excise_end": ex_e, "excise_len": ex_len,
            "left_end": left_end, "right_start": right_start, "enzymes": [],
        }

    if delete_range or replace_range:
        spec = delete_range or replace_range
        m = re.match(r"^\s*(\d+)\s*[-:,]\s*(\d+)\s*$", spec)
        if not m:
            raise ValueError(f"无效区间格式 '{spec}'，请用 START-END（1-based 闭区间）")
        ex_s, ex_e = int(m.group(1)), int(m.group(2))
        ex_len = (ex_e - ex_s + 1) if ex_e >= ex_s else (L - ex_s + 1 + ex_e)
        left_end = ((ex_s - 2) % L) + 1 if circ else ex_s - 1
        right_start = (ex_e % L) + 1 if circ else ex_e + 1
        return {
            "desc": f"range {ex_s}-{ex_e} ({ex_len} bp)",
            "excise_start": ex_s, "excise_end": ex_e, "excise_len": ex_len,
            "left_end": left_end, "right_start": right_start, "enzymes": [],
        }

    if replace_feature:
        f = match_feature(vector_info["features"], replace_feature)
        ex_s, ex_e = f["start"], f["end"]
        ex_len = f["length"]
        left_end = ((ex_s - 2) % L) + 1 if circ else ex_s - 1
        right_start = (ex_e % L) + 1 if circ else ex_e + 1
        return {
            "desc": f"replace feature {f['name']} ({ex_s}-{ex_e})",
            "excise_start": ex_s, "excise_end": ex_e, "excise_len": ex_len,
            "left_end": left_end, "right_start": right_start, "enzymes": [],
        }

    if insert_at is not None:
        pos = int(insert_at)
        if pos < 0 or pos > L:
            raise ValueError(f"--insert-at 超出范围: {pos}（序列长度 {L}）")
        left_end = pos if pos > 0 else (L if circ else 0)
        right_start = (pos % L) + 1 if circ else pos + 1
        return {
            "desc": f"insert after {pos} bp",
            "excise_start": None, "excise_end": None, "excise_len": 0,
            "left_end": left_end, "right_start": right_start, "enzymes": [],
        }

    if sites:
        en_names = [s.strip() for s in re.split(r"[,+/]", sites) if s.strip()]
        if not (1 <= len(en_names) <= 2):
            raise ValueError(f"--sites 仅支持 1 个（单酶切）或 2 个（双酶切）酶名，收到: {sites}")
        scanned = scan_enzymes(vector_info, en_names)
        cut_objs = []
        for raw_e in en_names:
            cname = ENZYME_LOOKUP[raw_e.lower()]
            hits = scanned[cname]
            if len(hits) == 0:
                raise ValueError(f"载体 {vector_info['name']} 中不含限制酶 {cname} 识别位点！")
            if len(hits) > 1:
                locs = ", ".join(str(h["site_start"]) for h in hits)
                raise ValueError(f"载体 {vector_info['name']} 中限制酶 {cname} 存在 {len(hits)} 个切点（坐标 {locs}），非唯一切点；请换用唯一酶或改用 --replace-range 显式指定坐标。")
            cut_objs.append(hits[0])

        if len(cut_objs) == 1:
            c1 = cut_objs[0]
            left_end = c1["cut_after"]
            right_start = (left_end % L) + 1 if circ else left_end + 1
            return {
                "desc": f"single digest {c1['enzyme']} (cut after {left_end})",
                "excise_start": None, "excise_end": None, "excise_len": 0,
                "left_end": left_end, "right_start": right_start, "enzymes": cut_objs,
            }

        c1, c2 = cut_objs[0], cut_objs[1]
        # 双酶切：按用户指定顺序切除 c1 -> c2 之间片段（环状跨原点亦准确支持）
        ex_s = (c1["cut_after"] % L) + 1
        ex_e = c2["cut_after"]
        ex_len = circular_distance(c1["cut_after"], c2["cut_after"], L) if circ else (ex_e - ex_s + 1)
        if not circ and ex_len <= 0:
            raise ValueError(f"线性序列上第一酶 {c1['enzyme']}({c1['cut_after']}) 必须位于第二酶 {c2['enzyme']}({c2['cut_after']}) 上游。")
        return {
            "desc": f"double digest {c1['enzyme']}({c1['cut_after']}) / {c2['enzyme']}({c2['cut_after']}), excised {ex_len} bp",
            "excise_start": ex_s, "excise_end": ex_e, "excise_len": ex_len,
            "left_end": c1["cut_after"], "right_start": (c2["cut_after"] % L) + 1 if circ else c2["cut_after"] + 1,
            "enzymes": cut_objs,
        }

    raise ValueError("必须指定载体线性化方式之一：--sites / --replace-range / --insert-at / --replace-feature / --delete-feature / --delete-range")


def design_gibson_primers(vector_info: dict, cut_win: dict,
                          insert_info: dict, insert_start: int, insert_end: int,
                          insert_rc: bool = False, overlap: int = 18,
                          target_tm: float = 60.0,
                          left_extra: str = "", right_extra: str = "") -> dict:
    """设计同源重组（Gibson / ClonExpress / In-Fusion / LIC）F/R 引物对。"""
    vseq = vector_info["sequence"]
    vcirc = vector_info["circular"]
    vL = vector_info["length"]
    ov = max(12, min(35, int(overlap)))

    # 左侧同源臂：紧靠 left_end 上游（含 left_end）共 ov bp
    left_arm_start = ((cut_win["left_end"] - ov) % vL) + 1 if vcirc else max(1, cut_win["left_end"] - ov + 1)
    left_arm = extract_subseq(vseq, vcirc, left_arm_start, cut_win["left_end"])

    # 右侧同源臂：紧靠 right_start 下游（含 right_start）共 ov bp（反向引物 5' 端取其反向互补）
    right_arm_end = ((cut_win["right_start"] + ov - 2) % vL) + 1 if vcirc else min(vL, cut_win["right_start"] + ov - 1)
    right_arm_sense = extract_subseq(vseq, vcirc, cut_win["right_start"], right_arm_end)
    right_arm_rev = revcomp(right_arm_sense)

    # 提取插片模板正链（若插片反向插入则取反补模板）
    raw_ins = extract_subseq(insert_info["sequence"], insert_info["circular"], insert_start, insert_end)
    ins_sense = revcomp(raw_ins) if insert_rc else raw_ins

    fwd_prefix = left_arm + clean_dna(left_extra)
    rev_prefix = right_arm_rev + revcomp(clean_dna(right_extra))

    pair = design_amplicon_pair(
        template_seq=ins_sense,
        template_circular=False,
        start_1=1,
        end_1=len(ins_sense),
        target_tm=target_tm,
        fwd_prefix=fwd_prefix,
        rev_prefix=rev_prefix,
    )
    pair["method"] = "gibson_homologous_recombination"
    pair["overlap_bp"] = ov
    pair["left_homology_arm"] = left_arm
    pair["left_arm_tm"] = calc_tm(left_arm)
    pair["right_homology_arm_sense"] = right_arm_sense
    pair["right_homology_arm_rev5p"] = right_arm_rev
    pair["right_arm_tm"] = calc_tm(right_arm_sense)
    pair["vector_cut"] = cut_win["desc"]
    return pair


def design_restriction_primers(insert_info: dict, insert_start: int, insert_end: int,
                               fwd_enzyme: str, rev_enzyme: str,
                               insert_rc: bool = False, target_tm: float = 60.0,
                               left_extra: str = "", right_extra: str = "") -> dict:
    """设计传统双酶切连接引物（自动附保护碱基 + 酶切位点，并校验插片内部是否存在同酶内切位点）。"""
    e1 = ENZYME_LOOKUP.get(fwd_enzyme.strip().lower())
    e2 = ENZYME_LOOKUP.get(rev_enzyme.strip().lower())
    if not e1 or not e2:
        raise ValueError(f"未识别限制酶: {fwd_enzyme}, {rev_enzyme}")

    raw_ins = extract_subseq(insert_info["sequence"], insert_info["circular"], insert_start, insert_end)
    ins_sense = revcomp(raw_ins) if insert_rc else raw_ins
    ins_mock = {"sequence": ins_sense, "length": len(ins_sense), "circular": False}
    internal_scan = scan_enzymes(ins_mock, [e1, e2])
    internal_warnings = []
    for en in (e1, e2):
        if internal_scan[en]:
            locs = ", ".join(str(h["site_start"]) for h in internal_scan[en])
            internal_warnings.append(f"⚠️ 警告：插入片段内部自带 {en} 酶切位点（坐标 {locs}），传统酶切会切碎插片！建议换酶或改用同源重组/Gibson。")

    m1, _, _, _, prot1, meth1 = ENZYMES[e1]
    m2, _, _, _, prot2, meth2 = ENZYMES[e2]
    fwd_prefix = prot1 + m1 + clean_dna(left_extra)
    rev_prefix = prot2 + revcomp(m2) + revcomp(clean_dna(right_extra))

    pair = design_amplicon_pair(
        template_seq=ins_sense,
        template_circular=False,
        start_1=1,
        end_1=len(ins_sense),
        target_tm=target_tm,
        fwd_prefix=fwd_prefix,
        rev_prefix=rev_prefix,
    )
    pair["method"] = "restriction_cloning"
    pair["fwd_enzyme"] = {"name": e1, "motif": m1, "protect_5p": prot1, "methylation_note": meth1}
    pair["rev_enzyme"] = {"name": e2, "motif": m2, "protect_5p": prot2, "methylation_note": meth2}
    pair["warnings"] = internal_warnings
    return pair


def design_inverse_pcr_primers(vector_info: dict, cut_win: dict,
                               replacement_seq: str = "", overlap: int = 15,
                               target_tm: float = 60.0) -> dict:
    """设计反向 PCR 域缺失（如结构域删失）或定点突变引物（无缝回环法，带 15 bp 末端同源重叠加 DpnI 消化）。"""
    vseq = vector_info["sequence"]
    vcirc = vector_info["circular"]
    vL = vector_info["length"]
    rep = clean_dna(replacement_seq)

    # 反向 PCR 扩增的是除被删区之外的整条保留骨架：起点 = right_start（顺时针），终点 = left_end
    if not vcirc:
        raise ValueError("反向 PCR 缺失/突变引物设计仅适用于环状质粒。")
    kept_len = vL - cut_win["excise_len"]
    if kept_len < 60:
        raise ValueError("保留骨架过短，无法设计反向 PCR 引物。")

    kept_seq = extract_subseq(vseq, True, cut_win["right_start"], cut_win["left_end"])
    ov = max(12, min(20, int(overlap)))

    # Mut Express / Gibson 自环化策略：
    # F 引物：5' [左翼末 ov bp] + [replacement] + [右翼退火核心] 3'
    # R 引物：5' [revcomp(左翼末段或重叠区)] + [左翼反向退火核心] 3'（直接用左翼末端反向互补 + replacement 反补保证两端 >= ov bp 重叠）
    left_flank = kept_seq[-ov:]
    fwd_prefix = left_flank + rep
    rev_prefix = revcomp(rep) if rep else ""

    pair = design_amplicon_pair(
        template_seq=kept_seq,
        template_circular=False,
        start_1=1,
        end_1=len(kept_seq),
        target_tm=target_tm,
        fwd_prefix=fwd_prefix,
        rev_prefix=rev_prefix,
    )
    pair["method"] = "inverse_pcr_deletion_or_mutagenesis"
    pair["target_operation"] = cut_win["desc"]
    pair["replacement_seq"] = rep
    pair["overlap_for_recircularization_bp"] = ov + len(rep)
    pair["new_plasmid_length"] = kept_len + len(rep)
    pair["note"] = "PCR 扩增后用 DpnI 消化亲本甲基化模板，直接无缝重组酶（ClonExpress/Gibson）自环化或 KLD 处理。"
    return pair


def design_colony_pcr_primers(recomb_info: dict, target_start: int, target_end: int,
                              empty_vector_info: dict | None = None,
                              min_offset: int = 80, max_offset: int = 350,
                              target_tm: float = 59.0) -> dict:
    """设计跨插入区（或跨接点）菌落 PCR 鉴定引物，自动预测重组阳性 vs 空载对照条带长度。"""
    seq = recomb_info["sequence"]
    circ = recomb_info["circular"]
    L = recomb_info["length"]
    ext = (seq + seq) if circ else seq

    def pick_side(strand: str) -> list[dict]:
        cands = []
        for off in range(min_offset, max_offset + 1, 5):
            for size in range(19, 24):
                if strand == "+":
                    end_0 = target_start - 1 - off - 1
                    start_0 = end_0 - size + 1
                    if not circ and start_0 < 0:
                        continue
                    s_mod = start_0 % L
                    pseq = ext[s_mod : s_mod + size]
                    hit_s = s_mod + 1
                    hit_e = ((s_mod + size - 1) % L) + 1
                else:
                    start_0 = target_end - 1 + off + 1
                    if not circ and start_0 + size > L:
                        continue
                    s_mod = start_0 % L
                    pseq = revcomp(ext[s_mod : s_mod + size])
                    hit_s = s_mod + 1
                    hit_e = ((s_mod + size - 1) % L) + 1
                sc = score_annealing_core(pseq, seq, circ, target_tm)
                if not sc or sc["template_3p_hits"] != 1:
                    continue
                if len(find_all_hits(seq, circ, pseq)) != 1:
                    continue
                sc["strand"] = strand
                sc["start"] = hit_s
                sc["end"] = hit_e
                sc["offset"] = off
                sc["score"] += abs(off - 150) / 80.0
                cands.append(sc)
        cands.sort(key=lambda x: x["score"])
        return cands[:20]

    fcands = pick_side("+")
    rcands = pick_side("-")
    if not fcands or not rcands:
        raise RuntimeError(f"在目标区 {target_start}-{target_end} 两侧 {min_offset}..{max_offset} bp 未找到唯一菌落 PCR 引物，请放宽偏移范围。")

    best = None
    for f in fcands:
        for r in rcands:
            hetero = max(max_3p_complementarity(f["core"], r["core"], 8), max_3p_complementarity(r["core"], f["core"], 8))
            sc = f["score"] + r["score"] + abs(f["tm"] - r["tm"]) * 1.5 + (hetero * 3.0 if hetero >= 5 else 0.0)
            if best is None or sc < best[0]:
                best = (sc, f, r, hetero)

    _, f, r, hetero = best
    recomb_band = circular_distance(f["start"], r["end"], L) + 1 if circ else (r["end"] - f["start"] + 1)

    empty_band = None
    if empty_vector_info is not None:
        ef = find_all_hits(empty_vector_info["sequence"], empty_vector_info["circular"], f["core"])
        er = find_all_hits(empty_vector_info["sequence"], empty_vector_info["circular"], r["core"])
        ef_p = [h for h in ef if h["strand"] == "+"]
        er_m = [h for h in er if h["strand"] == "-"]
        if len(ef_p) == 1 and len(er_m) == 1:
            eL = empty_vector_info["length"]
            empty_band = circular_distance(ef_p[0]["start"], er_m[0]["end"], eL) + 1 if empty_vector_info["circular"] else (er_m[0]["end"] - ef_p[0]["start"] + 1)
        else:
            empty_band = 0  # 空载无条带（例如一条引物在插片内）

    return {
        "method": "colony_pcr_verification",
        "target_region": f"{target_start}-{target_end}",
        "positive_band_bp": recomb_band,
        "empty_vector_band_bp": empty_band,
        "recommended_annealing_c": round(min(f["tm"], r["tm"]) - 3.0, 1),
        "hetero_3p_comp": hetero,
        "forward": {"sequence": f["core"], "length": f["core_len"], "tm": f["tm"], "gc": f["gc"], "start": f["start"], "end": f["end"], "offset": f["offset"]},
        "reverse": {"sequence": r["core"], "length": r["core_len"], "tm": r["tm"], "gc": r["gc"], "start": r["start"], "end": r["end"], "offset": r["offset"]},
    }


# ============================================================
# 5. 精确模拟克隆引擎（分段拼接 + Features / Primers 无损重映射）
# ============================================================

def _remap_features_from_pieces(pieces: list[dict], new_len: int, circular: bool) -> list[dict]:
    """根据拼接片段清单，将所有来源片段上的 Features 精确无损重映射到新构建图谱。"""
    remapped: list[dict] = []
    # 按 (source_id, feat_idx) 收集被切分但同源的区段，以便骨架跨原点时合并
    grouped: dict[tuple[str, int], dict] = {}

    for piece in pieces:
        src_id = piece["src_id"]
        src_start = piece["src_start"]  # 1-based inclusive on src
        src_end = piece["src_end"]      # 1-based inclusive on src (src_start <= src_end)
        dst_start = piece["dst_start"]  # 1-based start on new construct
        rc_flag = piece["rc"]
        src_feats = piece.get("features", [])
        src_L = piece["src_len"]

        for f_idx, f in enumerate(src_feats):
            # 展开可能跨原点的 segment 为单调线性段
            flat_segs = []
            for a, b in f.get("segments") or [(f["start"], f["end"])]:
                if a <= b:
                    flat_segs.append((a, b))
                else:
                    flat_segs.append((a, src_L))
                    flat_segs.append((1, b))

            new_segs = []
            orig_total = sum(b - a + 1 for a, b in flat_segs)
            for a, b in flat_segs:
                ov_s = max(a, src_start)
                ov_e = min(b, src_end)
                if ov_s > ov_e:
                    continue
                if not rc_flag:
                    ns = dst_start + (ov_s - src_start)
                    ne = dst_start + (ov_e - src_start)
                else:
                    ns = dst_start + (src_end - ov_e)
                    ne = dst_start + (src_end - ov_s)
                new_segs.append((ns, ne))

            if not new_segs:
                continue

            if rc_flag:
                new_segs.reverse()

            direction = str(f.get("direction", "1"))
            if rc_flag:
                if direction == "1":
                    direction = "2"
                elif direction == "2":
                    direction = "1"

            key = (src_id, f_idx)
            if key not in grouped:
                grouped[key] = {
                    "name": f["name"],
                    "type": f["type"],
                    "direction": direction,
                    "color": f.get("color", FEATURE_COLORS.get(f["type"].lower(), "#70AD47")),
                    "note": f.get("note", ""),
                    "segments": [],
                    "orig_total": orig_total,
                }
            grouped[key]["segments"].extend(new_segs)

    for entry in grouped.values():
        segs = entry["segments"]
        # 合并紧邻段 (e.g., (10, 50) + (51, 80) -> (10, 80))
        merged = [segs[0]]
        for s, e in segs[1:]:
            ps, pe = merged[-1]
            if pe + 1 == s:
                merged[-1] = (ps, e)
            else:
                merged.append((s, e))
        kept_total = sum(b - a + 1 for a, b in merged)
        # 若原 Feature 被截断超过 15% 且长度 >= 30 bp，加注 (partial) 提醒用户
        fname = entry["name"]
        if entry["orig_total"] >= 30 and kept_total < entry["orig_total"] * 0.85 and "(partial)" not in fname.lower():
            fname = f"{fname} (partial)"
        remapped.append({
            "name": fname,
            "type": entry["type"],
            "direction": entry["direction"],
            "start": merged[0][0],
            "end": merged[-1][1],
            "length": kept_total,
            "segments": merged,
            "color": entry["color"],
            "note": entry["note"],
        })

    remapped.sort(key=lambda x: (x["start"], -x["length"]))
    return remapped


def perform_in_silico_cloning(vector_info: dict, cut_win: dict,
                              inserts: list[dict],
                              new_name: str,
                              extra_primers: list[dict] | None = None,
                              notes: str = "") -> dict:
    """执行精确模拟克隆，保持骨架原有坐标原点（若原点未被切除）并自动映射全部 Features 与 Primers。

    `inserts`: 每项形如 `{"seq": str, "name": str, "type": str, "features": list, "src_len": int, "src_start": int, "src_end": int, "rc": bool, "auto_annotate": bool}`
    """
    vseq = vector_info["sequence"]
    vL = vector_info["length"]
    vcirc = vector_info["circular"]

    # 构建载体保留骨架的线性片段列表（保持 1-based 原点对齐）
    # Case A: 纯插入（excise_len == 0），在 left_end 之后切开
    #   若 left_end == vL (即在原点处插入): [backbone(1..vL), inserts...]
    #   否则: [backbone_pre(1..left_end), inserts..., backbone_post(right_start..vL)]
    # Case B: 切除 [excise_start..excise_end]：
    #   Subcase B1 (不跨原点 excise_start <= excise_end):
    #     [backbone_pre(1..excise_start-1), inserts..., backbone_post(excise_end+1..vL)]
    #   Subcase B2 (跨原点 excise_start > excise_end, 仅环状):
    #     保留段为单段连续区间 [excise_end+1 .. excise_start-1]:
    #     [backbone_mid(excise_end+1..excise_start-1), inserts...]
    pieces: list[dict] = []
    seq_parts: list[str] = []
    junctions: list[dict] = []
    cur_pos = 1

    def add_backbone_slice(s1: int, e1: int):
        nonlocal cur_pos
        if s1 > e1:
            return
        sub = vseq[s1 - 1 : e1]
        pieces.append({
            "src_id": "vector",
            "src_start": s1,
            "src_end": e1,
            "src_len": vL,
            "dst_start": cur_pos,
            "rc": False,
            "features": vector_info["features"],
        })
        seq_parts.append(sub)
        cur_pos += len(sub)

    def add_all_inserts():
        nonlocal cur_pos
        for idx, ins in enumerate(inserts):
            iseq = clean_dna(ins["seq"])
            if not iseq:
                continue
            j_left = cur_pos
            ins_feats = list(ins.get("features") or [])
            src_start = ins.get("src_start", 1)
            src_end = ins.get("src_end", len(iseq))
            src_len = ins.get("src_len", len(iseq))
            rc_flag = bool(ins.get("rc", False))

            pieces.append({
                "src_id": f"insert_{idx}",
                "src_start": src_start,
                "src_end": src_end,
                "src_len": src_len,
                "dst_start": cur_pos,
                "rc": rc_flag,
                "features": ins_feats,
            })
            # 若插入片段无覆盖全长的自带 Feature（如纯 FASTA/裸序列/Linker），自动生成一个清晰标注 Feature
            if ins.get("auto_annotate", True):
                has_full = any(
                    f.get("length", 0) >= len(iseq) * 0.9 and f.get("name", "").lower() == ins.get("name", "").lower()
                    for f in ins_feats
                )
                if not has_full and ins.get("name"):
                    pieces[-1]["features"] = list(ins_feats) + [{
                        "name": ins["name"],
                        "type": ins.get("type", "CDS" if len(iseq) >= 90 and len(iseq) % 3 == 0 else "misc_feature"),
                        "direction": "1",
                        "start": src_start,
                        "end": src_end,
                        "length": len(iseq),
                        "segments": [(src_start, src_end)],
                        "color": ins.get("color", "#43A047"),
                        "note": ins.get("note", "Inserted fragment"),
                    }]
            seq_parts.append(iseq)
            j_right = cur_pos + len(iseq) - 1
            junctions.append({
                "insert_name": ins.get("name") or f"insert_{idx+1}",
                "start": j_left,
                "end": j_right,
                "length": len(iseq),
            })
            cur_pos += len(iseq)

    if cut_win["excise_len"] == 0:
        if cut_win["left_end"] == vL and vcirc:
            add_backbone_slice(1, vL)
            add_all_inserts()
        else:
            if cut_win["left_end"] >= 1:
                add_backbone_slice(1, cut_win["left_end"])
            add_all_inserts()
            if cut_win["right_start"] <= vL:
                add_backbone_slice(cut_win["right_start"], vL)
    else:
        ex_s = cut_win["excise_start"]
        ex_e = cut_win["excise_end"]
        if ex_s <= ex_e:
            if ex_s > 1:
                add_backbone_slice(1, ex_s - 1)
            add_all_inserts()
            if ex_e < vL:
                add_backbone_slice(ex_e + 1, vL)
        else:
            # 跨原点切除
            add_backbone_slice(ex_e + 1, ex_s - 1)
            add_all_inserts()

    new_seq = "".join(seq_parts)
    new_len = len(new_seq)
    new_feats = _remap_features_from_pieces(pieces, new_len, vcirc)

    # 仅保留在新构建上仍有结合位点的亲本引物 + 追加新设计的引物
    new_primers: list[dict] = []
    seen_p = set()
    for pr in list(vector_info.get("primers", [])) + list(extra_primers or []):
        pseq = clean_dna(pr.get("sequence", ""))
        if not pseq or pseq in seen_p:
            continue
        if find_primer_annealing(new_seq, vcirc, pseq, min_3p=min(15, len(pseq))):
            seen_p.add(pseq)
            new_primers.append(pr)

    # 汇总每个接缝左右各 20 bp 序列供用户人工核对
    for j in junctions:
        js, je = j["start"], j["end"]
        l_flank = extract_subseq(new_seq, vcirc, ((js - 21) % new_len) + 1 if vcirc else max(1, js - 20), ((js - 2) % new_len) + 1 if vcirc else max(1, js - 1)) if (vcirc or js > 1) else ""
        l_ins = extract_subseq(new_seq, vcirc, js, min(new_len, js + 19) if not vcirc else ((js + 18) % new_len) + 1)
        r_ins = extract_subseq(new_seq, vcirc, ((je - 20) % new_len) + 1 if vcirc else max(1, je - 19), je)
        r_flank = extract_subseq(new_seq, vcirc, (je % new_len) + 1 if vcirc else min(new_len, je + 1), ((je + 19) % new_len) + 1 if vcirc else min(new_len, je + 20)) if (vcirc or je < new_len) else ""
        j["left_junction_20_20"] = f"{l_flank}|{l_ins}"
        j["right_junction_20_20"] = f"{r_ins}|{r_flank}"

    construct = {
        "name": new_name,
        "format": "snapgene",
        "circular": vcirc,
        "length": new_len,
        "sequence": new_seq,
        "features": new_feats,
        "primers": new_primers,
        "notes": notes or f"In silico cloning from {vector_info['name']} ({cut_win['desc']})",
        "junctions": junctions,
    }
    construct["audit"] = audit_construct(construct)
    return construct


# ============================================================
# 6. 纯 Python 零依赖出版级矢量 SVG 质粒图谱绘制器
# ============================================================

def _polar_xy(cx: float, cy: float, r: float, angle_deg: float) -> tuple[float, float]:
    # 0° 在 12 点钟方向，顺时针递增
    rad = math.radians(angle_deg - 90.0)
    return cx + r * math.cos(rad), cy + r * math.sin(rad)


def _arc_arrow_path(cx: float, cy: float, r_in: float, r_out: float,
                    a_start: float, a_end: float, direction: str) -> str:
    """绘制环状图谱上的圆弧箭头路径（direction: 1=顺时针, 2=逆时针, 0=无箭头）。"""
    span = a_end - a_start
    if span <= 0.4:
        span = 0.4
        a_end = a_start + span
    if span >= 359.5:
        span = 359.5
        a_end = a_start + span

    head_deg = min(6.5, span * 0.35) if direction in ("1", "2") else 0.0
    r_mid = (r_in + r_out) / 2.0
    r_head_in = r_in - 2.5
    r_head_out = r_out + 2.5

    if direction == "1" and head_deg > 0.3:
        body_end = a_end - head_deg
        large_arc = 1 if (body_end - a_start) > 180.0 else 0
        x1, y1 = _polar_xy(cx, cy, r_out, a_start)
        x2, y2 = _polar_xy(cx, cy, r_out, body_end)
        xh1, yh1 = _polar_xy(cx, cy, r_head_out, body_end)
        xt, yt = _polar_xy(cx, cy, r_mid, a_end)
        xh2, yh2 = _polar_xy(cx, cy, r_head_in, body_end)
        x3, y3 = _polar_xy(cx, cy, r_in, body_end)
        x4, y4 = _polar_xy(cx, cy, r_in, a_start)
        return (
            f"M {x1:.2f} {y1:.2f} A {r_out:.2f} {r_out:.2f} 0 {large_arc} 1 {x2:.2f} {y2:.2f} "
            f"L {xh1:.2f} {yh1:.2f} L {xt:.2f} {yt:.2f} L {xh2:.2f} {yh2:.2f} L {x3:.2f} {y3:.2f} "
            f"A {r_in:.2f} {r_in:.2f} 0 {large_arc} 0 {x4:.2f} {y4:.2f} Z"
        )

    if direction == "2" and head_deg > 0.3:
        body_start = a_start + head_deg
        large_arc = 1 if (a_end - body_start) > 180.0 else 0
        xt, yt = _polar_xy(cx, cy, r_mid, a_start)
        xh1, yh1 = _polar_xy(cx, cy, r_head_out, body_start)
        x1, y1 = _polar_xy(cx, cy, r_out, body_start)
        x2, y2 = _polar_xy(cx, cy, r_out, a_end)
        x3, y3 = _polar_xy(cx, cy, r_in, a_end)
        x4, y4 = _polar_xy(cx, cy, r_in, body_start)
        xh2, yh2 = _polar_xy(cx, cy, r_head_in, body_start)
        return (
            f"M {xt:.2f} {yt:.2f} L {xh1:.2f} {yh1:.2f} L {x1:.2f} {y1:.2f} "
            f"A {r_out:.2f} {r_out:.2f} 0 {large_arc} 1 {x2:.2f} {y2:.2f} "
            f"L {x3:.2f} {y3:.2f} A {r_in:.2f} {r_in:.2f} 0 {large_arc} 0 {x4:.2f} {y4:.2f} "
            f"L {xh2:.2f} {yh2:.2f} Z"
        )

    large_arc = 1 if span > 180.0 else 0
    x1, y1 = _polar_xy(cx, cy, r_out, a_start)
    x2, y2 = _polar_xy(cx, cy, r_out, a_end)
    x3, y3 = _polar_xy(cx, cy, r_in, a_end)
    x4, y4 = _polar_xy(cx, cy, r_in, a_start)
    return (
        f"M {x1:.2f} {y1:.2f} A {r_out:.2f} {r_out:.2f} 0 {large_arc} 1 {x2:.2f} {y2:.2f} "
        f"L {x3:.2f} {y3:.2f} A {r_in:.2f} {r_in:.2f} 0 {large_arc} 0 {x4:.2f} {y4:.2f} Z"
    )


def _relax_label_y(items: list[dict], min_y: float, max_y: float, min_gap: float = 20.0) -> None:
    """对同侧标注标签执行垂直防重叠松弛算法，确保标签永不打架。"""
    if not items:
        return
    items.sort(key=lambda x: x["ty"])
    for it in items:
        it["y"] = max(min_y, min(max_y, it["ty"]))
    for _ in range(12):
        for i in range(1, len(items)):
            if items[i]["y"] - items[i - 1]["y"] < min_gap:
                mid = (items[i]["y"] + items[i - 1]["y"]) / 2.0
                items[i - 1]["y"] = mid - min_gap / 2.0
                items[i]["y"] = mid + min_gap / 2.0
        if items[0]["y"] < min_y:
            shift = min_y - items[0]["y"]
            for it in items:
                it["y"] += shift
        if items[-1]["y"] > max_y:
            shift = items[-1]["y"] - max_y
            for it in items:
                it["y"] -= shift


def render_plasmid_svg(dna_info: dict, out_path: Path, show_unique_enzymes: bool = True) -> Path:
    """纯 Python 零依赖生成出版级矢量 SVG 环状/线性图谱。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    L = max(1, dna_info["length"])
    circular = bool(dna_info.get("circular", True))
    title = str(dna_info.get("name") or out_path.stem)
    feats = dna_info.get("features", [])

    # 筛选重要且不冗余的唯一酶切位点用于图谱标注
    unique_sites = []
    if show_unique_enzymes and L >= 200:
        scanned = scan_enzymes(dna_info)
        for ename, hits in scanned.items():
            if len(hits) == 1 and not ENZYMES[ename][3]:
                unique_sites.append((hits[0]["site_start"], ename))
        unique_sites.sort()
        # 若唯一酶过多，按角度均匀抽取最多 14 个避免拥挤
        if len(unique_sites) > 14:
            step = L / 14.0
            picked = []
            last_pos = -step
            for pos, en in unique_sites:
                if pos - last_pos >= step * 0.65:
                    picked.append((pos, en))
                    last_pos = pos
            unique_sites = picked[:14]

    if not circular:
        # 线性图谱 SVG
        W, H = 960, 340
        x0, x1 = 70.0, W - 70.0
        span_x = x1 - x0
        cy = 175.0
        svg = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
            '<rect width="100%" height="100%" fill="#FFFFFF"/>',
            '<style>text{font-family:Arial,Helvetica,sans-serif;}</style>',
            f'<text x="{W/2}" y="36" text-anchor="middle" font-size="20" font-weight="bold" fill="#1F2937">{xml_escape(title)}</text>',
            f'<text x="{W/2}" y="58" text-anchor="middle" font-size="13" fill="#6B7280">{L:,} bp · Linear dsDNA</text>',
            f'<line x1="{x0}" y1="{cy}" x2="{x1}" y2="{cy}" stroke="#334155" stroke-width="3"/>',
        ]
        # 刻度尺
        tick_step = 200 if L <= 1200 else (500 if L <= 4000 else (1000 if L <= 12000 else 2000))
        for bp in range(0, L + 1, tick_step):
            tx = x0 + (bp / L) * span_x
            svg.append(f'<line x1="{tx:.1f}" y1="{cy+6}" x2="{tx:.1f}" y2="{cy+14}" stroke="#94A3B8" stroke-width="1"/>')
            svg.append(f'<text x="{tx:.1f}" y="{cy+28}" text-anchor="middle" font-size="10" fill="#64748B">{bp:,}</text>')
        for i, f in enumerate(feats):
            fs = x0 + ((f["start"] - 1) / L) * span_x
            fe = x0 + (f["end"] / L) * span_x
            fw = max(6.0, fe - fs)
            col = f.get("color", "#5B9BD5")
            y_bar = cy - 28 if i % 2 == 0 else cy - 52
            svg.append(f'<rect x="{fs:.1f}" y="{y_bar:.1f}" width="{fw:.1f}" height="16" rx="3" fill="{xml_escape(col)}" stroke="#1E293B" stroke-width="0.6"/>')
            svg.append(f'<text x="{(fs+fe)/2:.1f}" y="{y_bar-5:.1f}" text-anchor="middle" font-size="11" font-weight="600" fill="#1E293B">{xml_escape(f["name"])}</text>')
        for pos, en in unique_sites:
            tx = x0 + (pos / L) * span_x
            svg.append(f'<line x1="{tx:.1f}" y1="{cy-6}" x2="{tx:.1f}" y2="{cy-16}" stroke="#DC2626" stroke-width="1"/>')
            svg.append(f'<text x="{tx:.1f}" y="{cy+48}" text-anchor="middle" font-size="10" fill="#B91C1C">{xml_escape(en)} ({pos})</text>')
        svg.append("</svg>")
        out_path.write_text("\n".join(svg), encoding="utf-8")
        return out_path

    # 环状质粒图谱 SVG
    W, H = 980, 760
    cx, cy = W / 2.0, H / 2.0 + 10.0
    r_base = 205.0
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<style>text{font-family:Arial,Helvetica,sans-serif;}</style>',
        # 主骨架双线环
        f'<circle cx="{cx}" cy="{cy}" r="{r_base}" fill="none" stroke="#334155" stroke-width="2.4"/>',
        f'<circle cx="{cx}" cy="{cy}" r="{r_base - 6}" fill="none" stroke="#CBD5E1" stroke-width="1"/>',
    ]

    # 内圈 bp 刻度
    tick_step = 500 if L <= 4500 else (1000 if L <= 10000 else (2000 if L <= 22000 else 5000))
    for bp in range(0, L, tick_step):
        ang = (bp / L) * 360.0
        x1, y1 = _polar_xy(cx, cy, r_base - 6, ang)
        x2, y2 = _polar_xy(cx, cy, r_base - 14, ang)
        xt, yt = _polar_xy(cx, cy, r_base - 28, ang)
        svg.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="#64748B" stroke-width="1.1"/>')
        lbl = f"{bp:,}" if bp > 0 else "1"
        svg.append(f'<text x="{xt:.2f}" y="{yt + 3.5:.2f}" text-anchor="middle" font-size="10" fill="#64748B">{lbl}</text>')

    # Feature 轨道分配（防止重叠箭头互相遮挡）
    track_ends: list[float] = []
    drawn_feats = []
    for f in sorted(feats, key=lambda x: x["start"]):
        a1 = ((f["start"] - 1) / L) * 360.0
        a2 = a1 + (f["length"] / L) * 360.0
        placed_track = 0
        for t_idx, t_end in enumerate(track_ends):
            if a1 >= t_end + 1.5:
                placed_track = t_idx
                track_ends[t_idx] = a2
                break
        else:
            placed_track = len(track_ends)
            track_ends.append(a2)
        drawn_feats.append((f, a1, a2, placed_track))

    # 绘制 Feature 弧形箭头
    left_labels = []
    right_labels = []
    max_track = max((t for _, _, _, t in drawn_feats), default=0)
    for f, a1, a2, tr in drawn_feats:
        r_in = r_base + 8.0 + tr * 19.0
        r_out = r_in + 13.0
        col = f.get("color", "#5B9BD5")
        d = _arc_arrow_path(cx, cy, r_in, r_out, a1, a2, str(f.get("direction", "1")))
        svg.append(f'<path d="{d}" fill="{xml_escape(col)}" fill-opacity="0.9" stroke="#1E293B" stroke-width="0.7"/>')

        mid_ang = ((a1 + a2) / 2.0) % 360.0
        ax, ay = _polar_xy(cx, cy, r_out + 2.0, mid_ang)
        ex, ey = _polar_xy(cx, cy, r_base + 36.0 + max_track * 19.0, mid_ang)
        item = {"kind": "feature", "text": f"{f['name']} ({f['length']} bp)", "color": col, "ax": ax, "ay": ay, "ex": ex, "ty": ey, "ang": mid_ang}
        if 0.0 <= mid_ang < 180.0:
            right_labels.append(item)
        else:
            left_labels.append(item)

    # 绘制唯一酶切位点刻痕
    r_enz = r_base + 24.0 + max_track * 19.0
    for pos, en in unique_sites:
        ang = ((pos - 1) / L) * 360.0
        x1, y1 = _polar_xy(cx, cy, r_base, ang)
        x2, y2 = _polar_xy(cx, cy, r_enz + 6.0, ang)
        svg.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="#CBD5E1" stroke-width="0.9" stroke-dasharray="2,2"/>')
        item = {"kind": "enzyme", "text": f"{en} ({pos})", "color": "#B91C1C", "ax": x2, "ay": y2, "ex": x2, "ty": y2, "ang": ang}
        if 0.0 <= ang < 180.0:
            right_labels.append(item)
        else:
            left_labels.append(item)

    # 左右两侧标注防重叠松弛
    _relax_label_y(right_labels, 42.0, H - 42.0, min_gap=20.0)
    _relax_label_y(left_labels, 42.0, H - 42.0, min_gap=20.0)

    x_right = cx + r_enz + 52.0
    x_left = cx - r_enz - 52.0
    for it in right_labels:
        lx = min(W - 190.0, max(x_right, it["ex"] + 16.0))
        stroke_c = "#94A3B8" if it["kind"] == "feature" else "#FCA5A5"
        svg.append(f'<polyline points="{it["ax"]:.1f},{it["ay"]:.1f} {lx - 8:.1f},{it["y"]:.1f} {lx:.1f},{it["y"]:.1f}" fill="none" stroke="{stroke_c}" stroke-width="1"/>')
        if it["kind"] == "feature":
            svg.append(f'<circle cx="{lx + 5:.1f}" cy="{it["y"]:.1f}" r="3.5" fill="{xml_escape(it["color"])}"/>')
            svg.append(f'<text x="{lx + 13:.1f}" y="{it["y"] + 4:.1f}" text-anchor="start" font-size="11.5" font-weight="600" fill="#0F172A">{xml_escape(it["text"])}</text>')
        else:
            svg.append(f'<text x="{lx + 5:.1f}" y="{it["y"] + 3.5:.1f}" text-anchor="start" font-size="10.5" fill="#B91C1C">{xml_escape(it["text"])}</text>')

    for it in left_labels:
        lx = max(190.0, min(x_left, it["ex"] - 16.0))
        stroke_c = "#94A3B8" if it["kind"] == "feature" else "#FCA5A5"
        svg.append(f'<polyline points="{it["ax"]:.1f},{it["ay"]:.1f} {lx + 8:.1f},{it["y"]:.1f} {lx:.1f},{it["y"]:.1f}" fill="none" stroke="{stroke_c}" stroke-width="1"/>')
        if it["kind"] == "feature":
            svg.append(f'<circle cx="{lx - 5:.1f}" cy="{it["y"]:.1f}" r="3.5" fill="{xml_escape(it["color"])}"/>')
            svg.append(f'<text x="{lx - 13:.1f}" y="{it["y"] + 4:.1f}" text-anchor="end" font-size="11.5" font-weight="600" fill="#0F172A">{xml_escape(it["text"])}</text>')
        else:
            svg.append(f'<text x="{lx - 5:.1f}" y="{it["y"] + 3.5:.1f}" text-anchor="end" font-size="10.5" fill="#B91C1C">{xml_escape(it["text"])}</text>')

    # 中央质粒标题与摘要
    svg.append(f'<text x="{cx}" y="{cy - 10}" text-anchor="middle" font-size="22" font-weight="bold" fill="#0F172A">{xml_escape(title)}</text>')
    svg.append(f'<text x="{cx}" y="{cy + 16}" text-anchor="middle" font-size="14" fill="#475569">{L:,} bp</text>')
    svg.append(f'<text x="{cx}" y="{cy + 36}" text-anchor="middle" font-size="11" fill="#94A3B8">GC {calc_gc(dna_info["sequence"])*100:.1f}% · {len(feats)} features · {len(dna_info.get("primers", []))} primers</text>')
    svg.append("</svg>")

    out_path.write_text("\n".join(svg), encoding="utf-8")
    return out_path


# ============================================================
# 7. CLI 命令入口
# ============================================================

def _load_insert_source(file_arg: str | None, raw_seq: str | None,
                        feature: str | None, range_spec: str | None,
                        name: str | None, rc: bool = False) -> dict:
    if raw_seq:
        s = clean_dna(raw_seq)
        if not s:
            raise ValueError("--insert-seq 不能为空。")
        seq_final = revcomp(s) if rc else s
        return {
            "seq": seq_final,
            "name": name or "insert",
            "features": [],
            "src_start": 1,
            "src_end": len(s),
            "src_len": len(s),
            "rc": rc,
            "auto_annotate": True,
        }
    if not file_arg:
        raise ValueError("必须提供 --insert 文件或 --insert-seq 序列。")
    info = parse_map(Path(file_arg))
    if feature:
        f = match_feature(info["features"], feature)
        s1, e1 = f["start"], f["end"]
        # 若跨原点先线性提取
        raw_sub = extract_subseq(info["sequence"], info["circular"], s1, e1)
        if s1 > e1:
            # 跨原点特征已拉平为 1..len(raw_sub)
            return {
                "seq": revcomp(raw_sub) if rc else raw_sub,
                "name": name or f["name"],
                "type": f["type"],
                "features": [],
                "src_start": 1,
                "src_end": len(raw_sub),
                "src_len": len(raw_sub),
                "rc": rc,
                "auto_annotate": True,
            }
        return {
            "seq": revcomp(raw_sub) if rc else raw_sub,
            "name": name or f["name"],
            "type": f["type"],
            "features": info["features"],
            "src_start": s1,
            "src_end": e1,
            "src_len": info["length"],
            "rc": rc,
            "auto_annotate": True,
        }
    if range_spec:
        m = re.match(r"^\s*(\d+)\s*[-:,]\s*(\d+)\s*$", range_spec)
        if not m:
            raise ValueError(f"无效插片区间: {range_spec}")
        s1, e1 = int(m.group(1)), int(m.group(2))
        raw_sub = extract_subseq(info["sequence"], info["circular"], s1, e1)
        if s1 > e1:
            return {
                "seq": revcomp(raw_sub) if rc else raw_sub,
                "name": name or f"{info['name']}_{s1}_{e1}",
                "features": [],
                "src_start": 1,
                "src_end": len(raw_sub),
                "src_len": len(raw_sub),
                "rc": rc,
                "auto_annotate": True,
            }
        return {
            "seq": revcomp(raw_sub) if rc else raw_sub,
            "name": name or f"{info['name']}_{s1}_{e1}",
            "features": info["features"],
            "src_start": s1,
            "src_end": e1,
            "src_len": info["length"],
            "rc": rc,
            "auto_annotate": True,
        }
    seq_final = revcomp(info["sequence"]) if rc else info["sequence"]
    return {
        "seq": seq_final,
        "name": name or info["name"],
        "features": info["features"],
        "src_start": 1,
        "src_end": info["length"],
        "src_len": info["length"],
        "rc": rc,
        "auto_annotate": True,
    }


def cmd_inspect(args: argparse.Namespace) -> int:
    info = parse_map(Path(args.file), force_circular=args.circular)
    scanned = scan_enzymes(info)
    uniques = sorted(
        [(hits[0]["site_start"], en, hits[0]["overhang_type"], hits[0]["methylation_note"])
         for en, hits in scanned.items() if len(hits) == 1]
    )
    alerts = audit_construct(info)
    out = {
        "name": info["name"],
        "path": info["path"],
        "format": info["format"],
        "topology": "circular" if info["circular"] else "linear",
        "length_bp": info["length"],
        "gc_percent": round(calc_gc(info["sequence"]) * 100, 1),
        "inferred_resistance": infer_resistance(info),
        "feature_count": len(info["features"]),
        "features": [
            {"name": f["name"], "type": f["type"], "start": f["start"], "end": f["end"], "length": f["length"], "direction": f["direction"]}
            for f in info["features"]
        ],
        "primer_count": len(info["primers"]),
        "primers": [
            {"name": p["name"], "length": len(p["sequence"]), "tm": calc_tm(p["sequence"]), "sequence": p["sequence"]}
            for p in info["primers"]
        ],
        "unique_cutters_count": len(uniques),
        "unique_cutters": [{"enzyme": en, "pos": pos, "overhang": ov, "methylation_note": mn} for pos, en, ov, mn in uniques],
        "health_audit": alerts,
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 图谱体检报告：{out['name']} ===")
    print(f"文件: {out['path']}")
    print(f"规格: {out['length_bp']:,} bp | {out['topology']} | GC {out['gc_percent']}% | 推断抗性: {out['inferred_resistance']}")
    print(f"\n[Features 共 {out['feature_count']} 个]")
    for f in out["features"]:
        arrow = "->" if f["direction"] == "1" else ("<-" if f["direction"] == "2" else "--")
        print(f"  {f['start']:>6}..{f['end']:<6} ({f['length']:>5} bp) {arrow} [{f['type']:<12}] {f['name']}")
    if out["primers"]:
        print(f"\n[内嵌 Primers 共 {out['primer_count']} 条]")
        for p in out["primers"][:20]:
            print(f"  {p['name']:<24} {p['length']:>2} nt  Tm={p['tm']}°C  {p['sequence']}")
        if out["primer_count"] > 20:
            print(f"  ...（其余 {out['primer_count'] - 20} 条已省略，加 --json 可看全量）")
    print(f"\n[唯一单切酶 共 {out['unique_cutters_count']} 个]")
    if uniques:
        top_u = ", ".join(f"{en}@{pos}" for pos, en, _, _ in uniques[:24])
        print(f"  {top_u}" + (" ..." if len(uniques) > 24 else ""))
    print(f"\n[自动化体检告警 共 {len(alerts)} 条]")
    if not alerts:
        print("  ✅ 未发现明显结构缺失、移码或内部提前终止问题。")
    else:
        for a in alerts:
            icon = "❌" if a["level"] == "error" else ("⚠️" if a["level"] == "warn" else "ℹ️")
            print(f"  {icon} [{a['code']}] {a['message']}")
    return 0


def cmd_enzymes(args: argparse.Namespace) -> int:
    info = parse_map(Path(args.file), force_circular=args.circular)
    en_list = [e.strip() for e in args.enzymes.split(",") if e.strip()] if args.enzymes else None
    scanned = scan_enzymes(info, en_list, type_iis_only=args.type_iis)

    # 若提供了 --exclude-insert，自动筛出“载体唯一切点 + 插片内 0 切点”的黄金酶切组合
    insert_cuts = None
    if args.exclude_insert:
        ins_info = parse_map(Path(args.exclude_insert))
        insert_cuts = scan_enzymes(ins_info, en_list, type_iis_only=args.type_iis)

    rows = []
    for en, hits in sorted(scanned.items()):
        if args.unique and len(hits) != 1:
            continue
        if args.max_cuts is not None and len(hits) > args.max_cuts:
            continue
        if insert_cuts is not None and len(insert_cuts.get(en, [])) > 0:
            continue
        rows.append({
            "enzyme": en,
            "motif": ENZYMES[en][0],
            "cuts": len(hits),
            "positions": [h["site_start"] for h in hits],
            "cut_after": [h["cut_after"] for h in hits],
            "overhang": hits[0]["overhang_type"] if hits else "",
            "methylation_note": ENZYMES[en][5],
        })
    rows.sort(key=lambda r: (r["cuts"], r["positions"][0] if r["positions"] else 0, r["enzyme"]))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    print(f"=== 限制酶扫描：{info['name']} ({info['length']:,} bp) ===")
    if args.exclude_insert:
        print(f"（已排除在插片 {args.exclude_insert} 内部有切点的酶）")
    for r in rows:
        pos_s = ", ".join(str(p) for p in r["positions"]) or "无切点"
        note = f"  [{r['methylation_note']}]" if r["methylation_note"] else ""
        print(f"  {r['enzyme']:<10} {r['motif']:<13} cuts={r['cuts']:<2} pos=[{pos_s}] {r['overhang']}{note}")
    return 0


def cmd_design_primers(args: argparse.Namespace) -> int:
    method = args.method.lower()
    if method == "pcr":
        info = parse_map(Path(args.template))
        if args.feature:
            f = match_feature(info["features"], args.feature)
            s1, e1 = f["start"], f["end"]
        elif args.range:
            s1, e1 = map(int, re.split(r"[-:,]", args.range.strip()))
        else:
            s1, e1 = 1, info["length"]
        res = design_amplicon_pair(info["sequence"], info["circular"], s1, e1, target_tm=args.tm)
        res["method"] = "standard_pcr"
    elif method in ("gibson", "homologous", "clonexpress", "infusion", "lic"):
        vec = parse_map(Path(args.vector))
        cut_win = _resolve_vector_cut_window(vec, sites=args.sites, replace_range=args.replace_range, insert_at=args.insert_at, replace_feature=args.replace_feature)
        ins_src = _load_insert_source(args.insert, args.insert_seq, args.insert_feature, args.insert_range, None, rc=args.insert_rc)
        ins_mock = {"sequence": ins_src["seq"], "circular": False, "length": len(ins_src["seq"])}
        res = design_gibson_primers(vec, cut_win, ins_mock, 1, len(ins_src["seq"]), insert_rc=False, overlap=args.overlap, target_tm=args.tm, left_extra=args.left_extra or "", right_extra=args.right_extra or "")
    elif method == "restriction":
        if not args.fwd_enzyme or not args.rev_enzyme:
            raise ValueError("--method restriction 必须提供 --fwd-enzyme 与 --rev-enzyme。")
        ins_src = _load_insert_source(args.insert, args.insert_seq, args.insert_feature, args.insert_range, None, rc=args.insert_rc)
        ins_mock = {"sequence": ins_src["seq"], "circular": False, "length": len(ins_src["seq"])}
        res = design_restriction_primers(ins_mock, 1, len(ins_src["seq"]), args.fwd_enzyme, args.rev_enzyme, insert_rc=False, target_tm=args.tm, left_extra=args.left_extra or "", right_extra=args.right_extra or "")
    elif method in ("delete", "mutate", "inverse-pcr"):
        vec = parse_map(Path(args.vector))
        cut_win = _resolve_vector_cut_window(vec, delete_feature=args.delete_feature, delete_range=args.delete_range, replace_range=args.replace_range)
        res = design_inverse_pcr_primers(vec, cut_win, replacement_seq=args.replacement_seq or "", overlap=args.overlap, target_tm=args.tm)
    elif method in ("colony-pcr", "verify"):
        rec = parse_map(Path(args.template))
        if args.feature:
            f = match_feature(rec["features"], args.feature)
            s1, e1 = f["start"], f["end"]
        elif args.range:
            s1, e1 = map(int, re.split(r"[-:,]", args.range.strip()))
        else:
            raise ValueError("菌落 PCR 引物设计需指定 --feature 或 --range 标明待验插入区。")
        empty_v = parse_map(Path(args.empty_vector)) if args.empty_vector else None
        res = design_colony_pcr_primers(rec, s1, e1, empty_vector_info=empty_v, min_offset=args.min_offset, max_offset=args.max_offset, target_tm=args.tm)
    else:
        raise ValueError(f"不支持的引物设计模式: {method}")

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 引物设计结果（{res['method']}）===")
    for key in ("vector_cut", "target_operation", "amplicon_length", "pcr_product_length", "positive_band_bp", "empty_vector_band_bp", "recommended_annealing_c", "tm_diff", "hetero_3p_comp", "overlap_bp"):
        if key in res and res[key] is not None:
            print(f"  {key}: {res[key]}")
    for side in ("forward", "reverse"):
        p = res[side]
        print(f"\n[{side.upper()}] 5' -> 3' ({p['length']} nt):")
        print(f"  序列: {p['sequence']}")
        if p.get("tail_5p"):
            print(f"  组成: [5'悬垂 {len(p['tail_5p'])}nt] {p['tail_5p']}  +  [3'退火 {p['core_length']}nt] {p['annealing_core']}")
            print(f"  Tm: 退火核 {p['annealing_tm']}°C | 全长 {p['full_tm']}°C | GC {p['gc']}% (核 {p['core_gc']}%)")
        else:
            tm_v = p.get("annealing_tm", p.get("tm"))
            print(f"  Tm: {tm_v}°C | GC: {p['gc']}%")
    for w in res.get("warnings", []):
        print(f"\n{w}")
    if res.get("note"):
        print(f"\n💡 {res['note']}")
    return 0


def cmd_clone(args: argparse.Namespace) -> int:
    extra_primers: list[dict] = []
    notes_parts: list[str] = []

    if args.spec:
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        vec = parse_map(Path(spec["vector"]))
        cut_win = _resolve_vector_cut_window(
            vec,
            sites=spec.get("sites"),
            replace_range=spec.get("replace_range"),
            insert_at=spec.get("insert_at"),
            replace_feature=spec.get("replace_feature"),
            delete_feature=spec.get("delete_feature"),
            delete_range=spec.get("delete_range"),
        )
        inserts = []
        for ins_cfg in spec.get("inserts", []):
            inserts.append(_load_insert_source(
                ins_cfg.get("file"), ins_cfg.get("seq"),
                ins_cfg.get("feature"), ins_cfg.get("range"),
                ins_cfg.get("name"), rc=bool(ins_cfg.get("rc", False)),
            ))
        new_name = spec.get("name") or args.name or f"{vec['name']}_cloned"
        notes_parts.append(spec.get("notes") or f"Multi-fragment cloning ({len(inserts)} fragments) into {vec['name']} ({cut_win['desc']})")
        for p in spec.get("primers", []):
            extra_primers.append(p)
    else:
        vec = parse_map(Path(args.vector))
        cut_win = _resolve_vector_cut_window(
            vec,
            sites=args.sites,
            replace_range=args.replace_range,
            insert_at=args.insert_at,
            replace_feature=args.replace_feature,
            delete_feature=args.delete_feature,
            delete_range=args.delete_range,
        )
        inserts = []
        if args.insert or args.insert_seq:
            ins_obj = _load_insert_source(args.insert, args.insert_seq, args.insert_feature, args.insert_range, args.insert_name, rc=args.insert_rc)
            if args.left_linker:
                inserts.append({"seq": clean_dna(args.left_linker), "name": "Linker_L", "type": "misc_feature", "features": [], "src_start": 1, "src_end": len(clean_dna(args.left_linker)), "src_len": len(clean_dna(args.left_linker)), "rc": False, "auto_annotate": True})
            inserts.append(ins_obj)
            if args.right_linker:
                inserts.append({"seq": clean_dna(args.right_linker), "name": "Linker_R", "type": "misc_feature", "features": [], "src_start": 1, "src_end": len(clean_dna(args.right_linker)), "src_len": len(clean_dna(args.right_linker)), "rc": False, "auto_annotate": True})
            # 自动附带设计一套同源重组引物并嵌入输出 .dna 图谱
            if args.auto_primers:
                ins_mock = {"sequence": ins_obj["seq"], "circular": False, "length": len(ins_obj["seq"])}
                gp = design_gibson_primers(vec, cut_win, ins_mock, 1, len(ins_obj["seq"]), overlap=args.overlap, left_extra=args.left_linker or "", right_extra=args.right_linker or "")
                extra_primers.append({"name": f"{ins_obj['name']}-F", "sequence": gp["forward"]["sequence"], "description": f"Gibson F (Tm core {gp['forward']['annealing_tm']}C)"})
                extra_primers.append({"name": f"{ins_obj['name']}-R", "sequence": gp["reverse"]["sequence"], "description": f"Gibson R (Tm core {gp['reverse']['annealing_tm']}C)"})
        elif args.replacement_seq:
            s = clean_dna(args.replacement_seq)
            inserts.append({"seq": s, "name": args.insert_name or "mutation", "type": "misc_feature", "features": [], "src_start": 1, "src_end": len(s), "src_len": len(s), "rc": False, "auto_annotate": True})
        new_name = args.name or f"{vec['name']}_cloned"
        notes_parts.append(f"Cloned from {vec['name']} ({cut_win['desc']})")

    construct = perform_in_silico_cloning(vec, cut_win, inserts, new_name=new_name, extra_primers=extra_primers, notes="; ".join(notes_parts))

    written = {}
    if args.out_dna:
        written["dna"] = str(write_snapgene_dna(construct, Path(args.out_dna)))
    if args.out_gb:
        written["gb"] = str(write_genbank(construct, Path(args.out_gb)))
    if args.out_fasta:
        written["fasta"] = str(write_fasta(construct, Path(args.out_fasta)))
    if args.out_svg:
        written["svg"] = str(render_plasmid_svg(construct, Path(args.out_svg)))

    frame_check = None
    if args.check_frame:
        fnames = [x.strip() for x in args.check_frame.split(",") if x.strip()]
        frame_check = check_cds_frame(construct, feature_names=fnames)

    report = {
        "name": construct["name"],
        "length_bp": construct["length"],
        "topology": "circular" if construct["circular"] else "linear",
        "gc_percent": round(calc_gc(construct["sequence"]) * 100, 1),
        "vector_operation": cut_win["desc"],
        "feature_count": len(construct["features"]),
        "primer_count": len(construct["primers"]),
        "junctions": construct["junctions"],
        "frame_check": frame_check,
        "health_audit": construct["audit"],
        "written_files": written,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 模拟克隆完成：{report['name']} ===")
    print(f"新质粒规格: {report['length_bp']:,} bp | {report['topology']} | GC {report['gc_percent']}% | Features {report['feature_count']} | Primers {report['primer_count']}")
    print(f"载体操作: {report['vector_operation']}")
    for j in report["junctions"]:
        print(f"  [插入片段 {j['insert_name']}] 坐标 {j['start']}..{j['end']} ({j['length']} bp)")
        print(f"    左接缝(±20bp): {j['left_junction_20_20']}")
        print(f"    右接缝(±20bp): {j['right_junction_20_20']}")
    if frame_check:
        status = "✅ 读码框完整" if frame_check["ok"] else "❌ 读码框异常"
        print(f"\n[读码框校验 {frame_check['label']}] {status} | {frame_check['dna_length']} bp -> {frame_check['aa_length']} aa ({frame_check['mw_kda']} kDa)")
        for iss in frame_check["issues"]:
            print(f"  ! {iss}")
    if report["health_audit"]:
        print("\n[自动化体检提醒]")
        for a in report["health_audit"]:
            icon = "❌" if a["level"] == "error" else ("⚠️" if a["level"] == "warn" else "ℹ️")
            print(f"  {icon} [{a['code']}] {a['message']}")
    if written:
        print("\n[已写出文件]")
        for k, v in written.items():
            print(f"  {k.upper():<5}: {v}")
    return 0


def cmd_check_frame(args: argparse.Namespace) -> int:
    info = parse_map(Path(args.file))
    fnames = [x.strip() for x in args.feature.split(",") if x.strip()] if args.feature else None
    res = check_cds_frame(info, feature_names=fnames, range_spec=args.range, strand=args.strand)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    status = "✅ 读码框无移码/无提前终止" if res["ok"] else "❌ 存在读码框问题"
    print(f"=== 读码框与翻译校验：{res['label']} ===")
    print(f"结论: {status} | {res['dna_length']} bp -> {res['aa_length']} aa | 理论分子量 {res['mw_kda']} kDa")
    print(f"起始 ATG: {res['starts_with_ATG']} | 末端终止: {res['ends_with_stop']} | 蛋白预览: {res['aa_preview']}")
    for iss in res["issues"]:
        print(f"  ⚠️ {iss}")
    return 0


def cmd_draw_map(args: argparse.Namespace) -> int:
    info = parse_map(Path(args.file), force_circular=args.circular)
    out = render_plasmid_svg(info, Path(args.output), show_unique_enzymes=not args.no_enzymes)
    print(f"已生成矢量图谱 SVG: {out} ({info['name']}, {info['length']:,} bp)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="分子克隆、质粒构建、引物设计与 SnapGene .dna / SVG 图谱引擎（零依赖）")
    sub = p.add_subparsers(dest="cmd", required=True)

    # inspect
    sp = sub.add_parser("inspect", help="解析 .dna/.gb/.fasta 图谱并执行自动化健康体检")
    sp.add_argument("file", help="序列/图谱文件路径")
    sp.add_argument("--circular", action="store_true", default=None, help="强制按环状解析（对 FASTA 有效）")
    sp.add_argument("--json", action="store_true", help="输出结构化 JSON")
    sp.set_defaults(func=cmd_inspect)

    # enzymes
    sp = sub.add_parser("enzymes", help="扫描限制酶切位点（支持仅看唯一酶/Type IIS/排除插片内切酶）")
    sp.add_argument("file", help="序列/图谱文件路径")
    sp.add_argument("--enzymes", help="逗号分隔指定酶名，如 EcoRI,BamHI,BsaI")
    sp.add_argument("--unique", action="store_true", help="仅显示唯一单切酶")
    sp.add_argument("--max-cuts", type=int, default=None, help="限制最大切点数")
    sp.add_argument("--type-iis", action="store_true", help="仅扫描 Golden Gate Type IIS 酶")
    sp.add_argument("--exclude-insert", help="传入插片文件，自动剔除在插片内部有切点的酶")
    sp.add_argument("--circular", action="store_true", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_enzymes)

    # design-primers
    sp = sub.add_parser("design-primers", help="设计 PCR / 同源重组(Gibson/ClonExpress) / 酶切连接 / 域缺失突变 / 菌落 PCR 鉴定引物")
    sp.add_argument("--method", required=True, choices=["pcr", "gibson", "homologous", "clonexpress", "infusion", "lic", "restriction", "delete", "mutate", "inverse-pcr", "colony-pcr", "verify"])
    sp.add_argument("--template", help="pcr / colony-pcr 模式的目标模板图谱")
    sp.add_argument("--empty-vector", help="colony-pcr 模式下的空载对照图谱（用于预测空载条带大小）")
    sp.add_argument("--vector", help="载体图谱文件")
    sp.add_argument("--sites", help="载体酶切位点（单酶如 BamHI 或双酶如 EcoRI,BamHI）")
    sp.add_argument("--replace-range", help="载体替换区间 1-based START-END")
    sp.add_argument("--insert-at", type=int, default=None, help="载体纯插入位置（插在该 1-based 碱基之后）")
    sp.add_argument("--replace-feature", help="替换载体中的指定 Feature")
    sp.add_argument("--delete-feature", help="delete/mutate 模式下要删除的 Feature（如 DomainX / Tag）")
    sp.add_argument("--delete-range", help="delete/mutate 模式下要删除的 1-based 区间 START-END")
    sp.add_argument("--replacement-seq", help="delete/mutate 模式下替换/插入的新碱基序列")
    sp.add_argument("--insert", help="插入片段来源文件 (.dna/.gb/.fasta)")
    sp.add_argument("--insert-seq", help="直接传入插入片段 DNA 序列")
    sp.add_argument("--insert-feature", help="从 --insert 文件中提取指定 Feature")
    sp.add_argument("--insert-range", help="从 --insert 文件中提取 1-based 区间 START-END")
    sp.add_argument("--insert-rc", action="store_true", help="将插入片段反向互补")
    sp.add_argument("--feature", help="pcr / colony-pcr 目标 Feature")
    sp.add_argument("--range", help="pcr / colony-pcr 目标区间 START-END")
    sp.add_argument("--overlap", type=int, default=18, help="同源重组同源臂长度（默认 18 bp）")
    sp.add_argument("--fwd-enzyme", help="restriction 模式正向引物酶名")
    sp.add_argument("--rev-enzyme", help="restriction 模式反向引物酶名")
    sp.add_argument("--left-extra", help="正向引物 5' 与退火核之间的附加碱基（如 Kozak/Linker/移码补齐碱基）")
    sp.add_argument("--right-extra", help="插片 3' 端附加碱基（正链写法，脚本自动反补放入反向引物）")
    sp.add_argument("--tm", type=float, default=60.0, help="退火核心目标 Tm（默认 60.0°C）")
    sp.add_argument("--min-offset", type=int, default=80, help="colony-pcr 侧翼最小偏移（bp）")
    sp.add_argument("--max-offset", type=int, default=350, help="colony-pcr 侧翼最大偏移（bp）")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_design_primers)

    # clone
    sp = sub.add_parser("clone", help="执行精确模拟克隆并写出 SnapGene .dna / GenBank .gb / 矢量 SVG 图谱")
    sp.add_argument("--spec", help="多片段拼接 JSON 规格文件（可选，替代单片段 CLI 参数）")
    sp.add_argument("--vector", help="亲本载体图谱文件")
    sp.add_argument("--sites", help="单/双酶切位点，如 EcoRI,BamHI")
    sp.add_argument("--replace-range", help="载体替换区间 1-based START-END")
    sp.add_argument("--insert-at", type=int, default=None, help="载体纯插入点（1-based 碱基之后）")
    sp.add_argument("--replace-feature", help="替换载体中的指定 Feature")
    sp.add_argument("--delete-feature", help="删除载体中的指定 Feature（如 DomainX / Tag）")
    sp.add_argument("--delete-range", help="删除载体中的 1-based 区间 START-END")
    sp.add_argument("--replacement-seq", help="域缺失/定点突变时替换写入的新碱基")
    sp.add_argument("--insert", help="插入片段来源文件 (.dna/.gb/.fasta)")
    sp.add_argument("--insert-seq", help="直接传入插入片段 DNA 序列")
    sp.add_argument("--insert-feature", help="从 --insert 提取指定 Feature")
    sp.add_argument("--insert-range", help="从 --insert 提取 1-based 区间 START-END")
    sp.add_argument("--insert-name", help="自定义插入片段在图谱上的标注名")
    sp.add_argument("--insert-rc", action="store_true", help="将插入片段反向互补插入")
    sp.add_argument("--left-linker", help="插入片段 5' 端附加接头/Linker 序列")
    sp.add_argument("--right-linker", help="插入片段 3' 端附加接头/Linker 序列")
    sp.add_argument("--name", help="新构建质粒名称")
    sp.add_argument("--auto-primers", action="store_true", help="自动设计同源重组引物并嵌入输出 .dna 图谱")
    sp.add_argument("--overlap", type=int, default=18, help="--auto-primers 同源臂长度（默认 18 bp）")
    sp.add_argument("--check-frame", help="克隆后立即校对读码框的 Feature 名（多段融合用逗号分隔，如 GeneA,Linker_L,GFP）")
    sp.add_argument("--out-dna", help="输出 SnapGene .dna 图谱路径")
    sp.add_argument("--out-gb", help="输出 GenBank .gb 图谱路径")
    sp.add_argument("--out-fasta", help="输出 FASTA 路径")
    sp.add_argument("--out-svg", help="输出矢量图谱 .svg 路径")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_clone)

    # check-frame
    sp = sub.add_parser("check-frame", help="检查单个 CDS 或多段融合蛋白读码框、内部终止密码子与理论分子量")
    sp.add_argument("file", help="序列/图谱文件")
    sp.add_argument("--feature", help="Feature 名（融合蛋白按 N->C 顺序逗号分隔）")
    sp.add_argument("--range", help="或直接指定 1-based 区间 START-END")
    sp.add_argument("--strand", choices=["+", "-"], default="+", help="配合 --range 指定链方向")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_check_frame)

    # draw-map
    sp = sub.add_parser("draw-map", help="将任意 .dna/.gb/.fasta 绘制为出版级矢量 SVG 图谱")
    sp.add_argument("file", help="输入图谱文件")
    sp.add_argument("-o", "--output", required=True, help="输出 .svg 路径")
    sp.add_argument("--circular", action="store_true", default=None)
    sp.add_argument("--no-enzymes", action="store_true", help="隐藏外圈唯一酶切位点标签")
    sp.set_defaults(func=cmd_draw_map)

    return p


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
