#!/usr/bin/env python3
"""通用测序送样登记表自动填表与引物规划工具（纯 Python 3.8+ 标准库，零依赖）。

核心能力：
1. 原生解析 SnapGene `.dna` 二进制图谱（序列、拓扑、Features、内嵌 Primers）、GenBank `.gb/.gbk` 与 FASTA。
2. 内置已脱敏清空的生工生物 KBSeq20251126 官方空白模板，同时支持**任意测序公司 `.xlsx` 模板即插即用**：
   - `inspect-template` 自动探测工作表、表头行、数据起始行、宽表/长表布局、语义列映射及全部下拉枚举
     （支持 inline 列表、同表/跨表范围引用与 Excel `<x14:dataValidations>`）；
   - 字节级无损写入（完整保留原厂 Logo、样式、列宽、合并单元格、冻结窗格、隐藏字典页与全部 DataValidation），
     写入后自动回读校验；
   - `save-vendor` 将第三方公司模板一次登记至本地配置，后续永久免重复配置。
3. 清晰支持 4 类测序方式（`--method`）：
   - `whole-plasmid`：全质粒三代全长测序（免引物，自动留空引物列）；
   - `insert-3rd`：三代插入片段测序（如生工 KBSeq 插入片段测序，双向夹击或单向锚点分析引物）；
   - `sanger`：一代 Sanger 测序（单向 / 双向 / 长片段自动 Primer Walking 步移，优先复用常见通用测序引物、
     图谱内嵌引物与本地引物库，不足时自动设计全质粒唯一引物）；
   - `custom`：按 `--seq-type` 直接选用当前模板下拉列表中的任意测序服务类型。
"""

from __future__ import annotations

import argparse
from copy import copy
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from zipfile import ZipFile

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_REL_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_X14 = "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"
NS_XM = "http://schemas.microsoft.com/office/excel/2006/main"

SANGON_VALID_SEQ_TYPES = [
    "KBSeq全长测序（三代）",
    "KBSeq插入片段测序（三代）",
    "KBSeq全长测序（二代+三代）",
    "KBSeq全长测序（二代）",
    "混合PCR产物测序(三代)",
    "三代16S菌种鉴定(PCR产物)",
    "三代ITS菌种鉴定(PCR产物)",
]

SANGON_VALID_SAMPLE_TYPES = [
    "菌株",
    "质粒",
    "PCR产物(已纯化)",
    "PCR产物(未纯化)",
    "其他类型",
]

DEFAULT_SANGON_INSERT_TYPE = "KBSeq插入片段测序（三代）"
DEFAULT_SANGON_WHOLE_TYPE = "KBSeq全长测序（三代）"
DEFAULT_SAMPLE_TYPE = "菌株"

SANGON_DEFAULT_COL_MAP = {
    "seq_type": "A",
    "sample_name": "B",
    "sample_code": "C",
    "sample_type": "D",
    "ref_seq": "E",
    "resistance": "F",
    "target_len": "G",
    "plasmid_len": "H",
    "note": "I",
    "fwd_primer": "J",
    "rev_primer": "K",
    "conc": "L",
}

# 常见通用测序引物兜底列表（优先从模板自身「通用引物」工作表动态加载全部 200+ 官方通用引物）
UNIVERSAL_PRIMERS = [
    {"name": "M13F(-20)", "sequence": "GTAAAACGACGGCCAGT", "source": "universal"},
    {"name": "M13F(-47)", "sequence": "CGCCAGGGTTTTCCCAGTCACGAC", "source": "universal"},
    {"name": "M13R", "sequence": "CAGGAAACAGCTATGAC", "source": "universal"},
    {"name": "M13R-48", "sequence": "AGCGGATAACAATTTCACACAGGA", "source": "universal"},
    {"name": "T7", "sequence": "TAATACGACTCACTATAGGG", "source": "universal"},
    {"name": "T7-Ter", "sequence": "GCTAGTTATTGCTCAGCGG", "source": "universal"},
    {"name": "SP6", "sequence": "ATTTAGGTGACACTATAG", "source": "universal"},
    {"name": "T3", "sequence": "AATTAACCCTCACTAAAGGG", "source": "universal"},
    {"name": "CMV-F", "sequence": "CGCAAATGGGCGGTAGGCGTG", "source": "universal"},
    {"name": "BGH-R", "sequence": "TAGAAGGCACAGTCGAGG", "source": "universal"},
    {"name": "SV40-pA-R", "sequence": "GAAATTTGTGATGCTATTGC", "source": "universal"},
    {"name": "EF1a-F", "sequence": "TCAAGCCTCAGACAGTGGTTC", "source": "universal"},
    {"name": "U6-F", "sequence": "GAGGGCCTATTTCCCATGATT", "source": "universal"},
    {"name": "35S-F", "sequence": "GACGTAAGGGATGACGCACA", "source": "universal"},
    {"name": "NOS-R", "sequence": "CAAGACCGGCAACAGGATTC", "source": "universal"},
    {"name": "pGEX-5'", "sequence": "GGGCTGGCAAGCCACGTTTGGTG", "source": "universal"},
    {"name": "pGEX-3'", "sequence": "CCGGGAGCTGCATGTGTCAGAGG", "source": "universal"},
    {"name": "EGFP-N-R", "sequence": "CGTCGCCGTCCAGCTCGACCAG", "source": "universal"},
    {"name": "EGFP-C-F", "sequence": "CATGGTCCTGCTGGAGTTCGTG", "source": "universal"},
]

METHOD_CATALOG = [
    {
        "id": "whole-plasmid",
        "title": "全质粒三代全长测序（免引物）",
        "desc": "全长纳米孔/三代整粒测序（如生工 KBSeq全长测序（三代）或其他公司全质粒测序）；无需引物，自动留空引物列。",
        "needs_primers": False,
    },
    {
        "id": "insert-3rd",
        "title": "三代插入片段测序（锚点分析引物）",
        "desc": "针对质粒内指定基因/区段的三代测序（如生工 KBSeq插入片段测序（三代））；自动复用或设计双向/单向全质粒唯一分析引物（无需寄实体引物）。",
        "needs_primers": True,
    },
    {
        "id": "sanger",
        "title": "一代 Sanger 测序（单向 / 双向 / 长片段自动步移）",
        "desc": "常规一代测序；短/中片段支持单向或双向对测，长片段（默认 >1420 bp）自动 Primer Walking 步移，优先复用免费通用引物与本地引物库。",
        "needs_primers": True,
    },
    {
        "id": "custom",
        "title": "模板其他下拉测序类型（自定义 --seq-type）",
        "desc": "直接选用当前模板下拉列表中的任意服务（如生工二代+三代、混合 PCR、16S/ITS 或第三方公司专属测序项目）。",
        "needs_primers": False,
    },
]

RC_TABLE = str.maketrans("ACGTRYMKBDHVNacgtrymkbdhvn", "TGCAYRKMVHDBNtgcayrkmvhdbn")


def revcomp(seq: str) -> str:
    return seq.translate(RC_TABLE)[::-1]


def clean_dna(seq: str) -> str:
    return re.sub(r"\s+", "", seq or "").upper()


def calc_gc(seq: str) -> float:
    if not seq:
        return 0.0
    return sum(1 for c in seq if c in "GC") / len(seq)


def calc_tm_basic(seq: str) -> float:
    """简明盐校正 Tm 估算（仅用于候选引物排序与汇报参考）。"""
    n = len(seq)
    if n == 0:
        return 0.0
    gc = sum(1 for c in seq if c in "GC")
    if n < 14:
        return 2.0 * (n - gc) + 4.0 * gc
    return 64.9 + 41.0 * (gc - 16.4) / n


def col_to_idx(col: str) -> int:
    n = 0
    for ch in col.upper():
        if "A" <= ch <= "Z":
            n = n * 26 + (ord(ch) - ord("A") + 1)
    return n


def idx_to_col(idx: int) -> str:
    out = []
    n = idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(ord("A") + rem))
    return "".join(reversed(out))


def split_cell_ref(ref: str) -> tuple[str, int]:
    m = re.match(r"^\$?([A-Za-z]+)\$?(\d+)$", ref.strip())
    if not m:
        return "", 0
    return m.group(1).upper(), int(m.group(2))


def normalize_resistance(raw: str) -> str:
    if not raw:
        return ""
    s = raw.strip().lower()
    if any(k in s for k in ("kan", "neo", "卡那")):
        return "kana"
    if any(k in s for k in ("amp", "carb", "氨苄", "氨卞")):
        return "amp"
    if any(k in s for k in ("spec", "spc", "str", "aada", "壮观", "链霉")):
        return "spec"
    if any(k in s for k in ("chl", "cm", "cam", "氯霉")):
        return "chl"
    if any(k in s for k in ("gen", "庆大")):
        return "gen"
    if any(k in s for k in ("hyg", "潮霉")):
        return "hyg"
    if any(k in s for k in ("tet", "四环")):
        return "tet"
    if any(k in s for k in ("zeo", "博来")):
        return "zeo"
    return raw.strip()


def align_value_to_dropdown(field: str, value: str | None, options: list[str] | None) -> str | None:
    """将标准字段值语义对齐到第三方模板自带的下拉枚举（若存在）。"""
    if value is None or value == "" or not options:
        return value
    raw = str(value).strip()
    if raw in options:
        return raw
    low_map = {opt.strip().lower(): opt for opt in options}
    if raw.lower() in low_map:
        return low_map[raw.lower()]

    if field == "sample_type":
        groups = [
            ("strain", ("菌株", "菌液", "甘油菌", "平板", "菌样", "穿刺菌", "strain", "glycerol", "bacteria", "colony")),
            ("plasmid", ("质粒", "plasmid", "dna")),
            ("pcr_pure", ("pcr产物(已纯化)", "pcr已纯化", "纯化pcr", "胶回收", "purified pcr")),
            ("pcr_raw", ("pcr产物(未纯化)", "pcr未纯化", "未纯化pcr", "pcr产物", "pcr")),
            ("other", ("其他", "other")),
        ]
        rlow = raw.lower()
        target_group = None
        for gname, kws in groups:
            if any(k in rlow for k in kws):
                target_group = gname
                break
        if target_group:
            for gname, kws in groups:
                if gname == target_group:
                    for opt in options:
                        olow = opt.lower()
                        if any(k in olow for k in kws):
                            return opt

    elif field == "resistance":
        norm = normalize_resistance(raw)
        alias_map = {
            "kana": ("kana", "kan", "kanamycin", "卡那", "k+"),
            "amp": ("amp", "ampicillin", "氨苄", "氨卞", "a+"),
            "spec": ("spec", "spc", "spectinomycin", "壮观", "链霉"),
            "chl": ("chl", "cm", "cam", "chloramphenicol", "氯霉"),
            "gen": ("gen", "gent", "gentamicin", "庆大"),
            "hyg": ("hyg", "hygromycin", "潮霉"),
            "tet": ("tet", "tetracycline", "四环"),
            "zeo": ("zeo", "zeocin", "博来"),
        }
        for kws in [alias_map.get(norm, (raw.lower(),))]:
            for opt in options:
                olow = opt.lower()
                if any(k in olow for k in kws):
                    return opt

    elif field == "primer_source":
        rlow = raw.lower()
        buckets = [
            (("universal", "通用"), ("通用", "免费", "universal", "common")),
            (("dna_map", "primer_lib", "oxk_xlsx", "existing", "自带", "客户"), ("自带", "客户", "自备", "自有", "provided", "own", "customer")),
            (("auto_designed", "design", "合成", "新设计"), ("合成", "新合成", "定制", "synth", "order")),
            (("stored", "暂存"), ("暂存", "stored")),
            (("ref", "参照"), ("参照", "reference")),
        ]
        for src_kws, opt_kws in buckets:
            if any(k in rlow for k in src_kws):
                for opt in options:
                    olow = opt.lower()
                    if any(k in olow for k in opt_kws):
                        return opt

    elif field == "seq_req":
        rlow = raw.lower()
        req_buckets = [
            (("单向", "forward", "reverse", "single"), ("单向", "single")),
            (("双向", "both", "bi", "pair"), ("双向", "bi")),
            (("测通", "through", "full", "complete"), ("测通", "complete")),
            (("多向", "walking", "multi", "步移"), ("多向", "测通", "walking", "multi")),
        ]
        for src_kws, opt_kws in req_buckets:
            if any(k in rlow for k in src_kws):
                for opt in options:
                    olow = opt.lower()
                    if any(k in olow for k in opt_kws):
                        return opt

    elif field == "seq_type":
        rlow = raw.lower()
        for opt in options:
            if rlow in opt.lower() or opt.lower() in rlow:
                return opt

    return raw


def pick_dropdown_seq_type(method: str, options: list[str] | None, explicit_seq_type: str | None, is_sangon: bool) -> str | None:
    """结合 --method、--seq-type 与模板下拉列表确定实际写入的测序类型。"""
    if explicit_seq_type:
        return align_value_to_dropdown("seq_type", explicit_seq_type, options)

    if is_sangon:
        if method == "whole-plasmid":
            return DEFAULT_SANGON_WHOLE_TYPE
        if method == "insert-3rd":
            return DEFAULT_SANGON_INSERT_TYPE
        if method == "sanger":
            return align_value_to_dropdown("seq_type", "一代测序", options) or "一代测序(Sanger)"
        return DEFAULT_SANGON_INSERT_TYPE

    if options:
        if method == "whole-plasmid":
            for kw in ("全长", "全质粒", "三代", "whole", "plasmid", "nanopore"):
                for opt in options:
                    if kw in opt.lower() and "插入" not in opt:
                        return opt
        elif method == "insert-3rd":
            for kw in ("插入", "片段", "三代", "insert", "amplicon"):
                for opt in options:
                    if kw in opt.lower():
                        return opt
        elif method == "sanger":
            for kw in ("一代", "sanger", "常规", "普通", "单向", "双向", "测序"):
                for opt in options:
                    if kw in opt.lower() and "三代" not in opt and "全质粒" not in opt:
                        return opt
        return options[0]

    default_labels = {
        "whole-plasmid": "全质粒测序（三代）",
        "insert-3rd": "插入片段测序（三代）",
        "sanger": "一代测序（Sanger）",
        "custom": "",
    }
    return default_labels.get(method, "")


# ============================================================
# 1. SnapGene .dna / GenBank .gb / FASTA 解析器
# ============================================================

def _parse_genbank(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="ignore")
    circular = False
    name = path.stem
    m_locus = re.search(r"^LOCUS\s+(\S+)\s+\d+\s+bp\s+\S+\s+(\S+)", text, re.M)
    if m_locus:
        name = m_locus.group(1)
        circular = m_locus.group(2).lower() == "circular"

    m_orig = re.search(r"^ORIGIN\s*\n(.*?)(?:^//|\Z)", text, re.M | re.S)
    seq = re.sub(r"[^ACGTNacgtn]", "", m_orig.group(1)).upper() if m_orig else ""
    L = len(seq)

    features = []
    m_feat_sec = re.search(r"^FEATURES\s+Location/Qualifiers\s*\n(.*?)(?:^ORIGIN|\Z)", text, re.M | re.S)
    if m_feat_sec:
        blocks = re.split(r"\n(?=     \S)", m_feat_sec.group(1))
        for blk in blocks:
            lines = blk.splitlines()
            if not lines:
                continue
            m_head = re.match(r"^\s{5}(\S+)\s+(.+)$", lines[0])
            if not m_head:
                continue
            ftype, loc = m_head.group(1), m_head.group(2).strip()
            direction = "2" if "complement" in loc else "1"
            coords = [(int(a), int(b)) for a, b in re.findall(r"(\d+)\.\.(\d+)", loc)]
            if not coords:
                continue
            qtext = "\n".join(lines[1:])
            m_lbl = re.search(r'/(?:label|gene|product|note)="?([^"\n]+)"?', qtext)
            fname = m_lbl.group(1).strip() if m_lbl else ftype
            s, e = coords[0][0], coords[-1][1]
            span = sum((b - a + 1) if b >= a else (L - a + 1 + b) for a, b in coords)
            features.append({
                "name": fname,
                "type": ftype,
                "direction": direction,
                "start": s,
                "end": e,
                "length": span,
                "segments": coords,
            })

    return {
        "path": str(path),
        "name": name,
        "circular": circular,
        "length": L,
        "sequence": seq,
        "features": features,
        "primers": [],
    }


def parse_dna_file(path: Path) -> dict:
    """解析 SnapGene .dna 二进制图谱、GenBank .gb/.gbk 或 FASTA 文件。"""
    path = Path(path)
    suf = path.suffix.lower()
    if suf in (".fa", ".fasta", ".fna", ".txt"):
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        seq = "".join(ln for ln in lines if not ln.startswith(">")).upper()
        return {
            "path": str(path),
            "name": path.stem,
            "circular": False,
            "length": len(seq),
            "sequence": seq,
            "features": [],
            "primers": [],
        }
    if suf in (".gb", ".gbk", ".genbank"):
        return _parse_genbank(path)

    raw = path.read_bytes()
    packets = {}
    pos = 0
    while pos < len(raw):
        code = raw[pos]
        n = int.from_bytes(raw[pos + 1 : pos + 5], "big")
        end = pos + 5 + n
        if end > len(raw):
            raise ValueError(f"损坏的 SnapGene .dna 文件: {path}")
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
            ftype = feat.attrib.get("type", "")
            direction = feat.attrib.get("directionality", "0")
            segs = []
            for seg in feat.findall("Segment"):
                rng = seg.attrib.get("range", "")
                if "-" in rng:
                    a, b = rng.split("-", 1)
                    segs.append((int(a), int(b)))
            if segs:
                start = segs[0][0]
                end = segs[-1][1]
                span = sum((b - a + 1) if b >= a else (seq_len - a + 1 + b) for a, b in segs)
                features.append({
                    "name": name,
                    "type": ftype,
                    "direction": direction,
                    "start": start,
                    "end": end,
                    "length": span,
                    "segments": segs,
                })

    primers = []
    if 5 in packets:
        proot = ET.fromstring(packets[5])
        for pr in proot.findall("Primer"):
            pname = pr.attrib.get("name", "").strip()
            pseq = clean_dna(pr.attrib.get("sequence", ""))
            if pseq:
                primers.append({
                    "name": pname,
                    "sequence": pseq,
                    "source": "dna_map",
                })

    return {
        "path": str(path),
        "name": path.stem,
        "circular": circular,
        "length": seq_len,
        "sequence": seq,
        "features": features,
        "primers": primers,
    }


def resolve_plasmid_file(plasmid_arg: str, map_dir: Path | None) -> Path:
    """支持直接传 .dna/.gb/.fasta 文件路径，或在 map_dir 中按质粒名智能匹配（优先环状质粒）。"""
    direct = Path(plasmid_arg)
    if direct.is_file():
        return direct
    if map_dir is None or not map_dir.exists():
        raise FileNotFoundError(f"找不到质粒文件 '{plasmid_arg}'，且未提供有效的 --map-dir 目录。")

    query = plasmid_arg.strip().lower()
    token_re = re.compile(rf"(^|[^a-z0-9]){re.escape(query)}($|[^a-z0-9])", re.I)
    candidates = []
    exts = ("*.dna", "*.gb", "*.gbk", "*.fasta", "*.fa")
    files = []
    for pat in exts:
        files.extend(map_dir.rglob(pat))
    for p in sorted(set(files)):
        stem = p.stem.lower()
        score = None
        if stem == query:
            score = 0
        elif stem.startswith(query + "-") or stem.startswith(query + "_") or stem.startswith(query + " "):
            score = 1
        elif token_re.search(stem):
            score = 2
        elif query in stem:
            score = 3
        if score is not None:
            info = parse_dna_file(p)
            ext_rank = 0 if p.suffix.lower() == ".dna" else 1
            candidates.append((0 if info["circular"] else 1, ext_rank, score, len(stem), p))

    if not candidates:
        raise FileNotFoundError(f"在 {map_dir} 下未找到匹配 '{plasmid_arg}' 的图谱文件（.dna/.gb/.fasta）。")
    candidates.sort()
    return candidates[0][4]


# ============================================================
# 2. 通用 .xlsx 读取与模板探测引擎（纯标准库，支持任意厂商模板）
# ============================================================

def _read_shared_strings(z: ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    ns = {"a": NS_MAIN}
    root = ET.fromstring(z.read("xl/sharedStrings.xml"))
    return ["".join(si.itertext()) for si in root.findall("a:si", ns)]


def _list_workbook_sheets(z: ZipFile) -> list[dict]:
    """返回 [{'name': str, 'path': 'xl/worksheets/sheet1.xml', 'state': str}, ...]。"""
    ns = {"a": NS_MAIN, "r": NS_REL_OFFICE}
    wb_root = ET.fromstring(z.read("xl/workbook.xml"))
    rels_root = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    rid_to_target = {}
    for rel in rels_root.findall(f"{{{NS_REL_PKG}}}Relationship"):
        rid = rel.attrib.get("Id", "")
        tgt = rel.attrib.get("Target", "").lstrip("/")
        if not tgt.startswith("xl/"):
            tgt = "xl/" + tgt
        rid_to_target[rid] = tgt

    sheets = []
    for sh in wb_root.findall(".//a:sheets/a:sheet", ns):
        name = sh.attrib.get("name", "")
        rid = sh.attrib.get(f"{{{NS_REL_OFFICE}}}id", "")
        state = sh.attrib.get("state", "visible")
        path = rid_to_target.get(rid, "")
        if path and path in z.namelist():
            sheets.append({"name": name, "path": path, "state": state})
    if not sheets and "xl/worksheets/sheet1.xml" in z.namelist():
        sheets.append({"name": "Sheet1", "path": "xl/worksheets/sheet1.xml", "state": "visible"})
    return sheets


def _read_sheet_cells(z: ZipFile, sheet_path: str, ss: list[str], max_row: int | None = None) -> dict[int, dict[str, str]]:
    """返回 {row_num: {col_letter: text_value}}。"""
    ns = {"a": NS_MAIN}
    sroot = ET.fromstring(z.read(sheet_path))
    rows_map: dict[int, dict[str, str]] = {}
    for r in sroot.findall(".//a:sheetData/a:row", ns):
        rnum = int(r.attrib.get("r", "0") or 0)
        if max_row is not None and rnum > max_row:
            continue
        row_dict: dict[str, str] = {}
        for c in r.findall("a:c", ns):
            ref = c.attrib.get("r", "")
            col, _ = split_cell_ref(ref)
            if not col:
                continue
            t = c.attrib.get("t")
            v = c.find("a:v", ns)
            is_el = c.find("a:is", ns)
            txt = ""
            if t == "s" and v is not None and v.text is not None:
                idx = int(v.text)
                if 0 <= idx < len(ss):
                    txt = ss[idx]
            elif t == "inlineStr" and is_el is not None:
                txt = "".join(is_el.itertext())
            elif v is not None and v.text is not None:
                txt = v.text
            if txt.strip():
                row_dict[col] = txt.strip()
        if row_dict:
            rows_map[rnum] = row_dict
    return rows_map


def read_xlsx_sheet1_rows(xlsx_path: Path) -> list[dict]:
    with ZipFile(xlsx_path) as z:
        ss = _read_shared_strings(z)
        sheets = _list_workbook_sheets(z)
        rows_map = _read_sheet_cells(z, sheets[0]["path"], ss)
        return [rows_map[k] for k in sorted(rows_map)]


def _parse_validation_formula(formula: str, z: ZipFile, sheets: list[dict], current_sheet_path: str, ss: list[str]) -> list[str]:
    f = (formula or "").strip()
    if not f:
        return []
    # 1. 内联字面量列表："opt1,opt2,opt3"
    if (f.startswith('"') and f.endswith('"')) or ("," in f and "!" not in f and ":" not in f):
        inner = f.strip('"')
        parts = [p.strip() for p in re.split(r"[,，]", inner) if p.strip()]
        return parts

    # 2. 单元格范围引用：Sheet2!$A$2:$A$10 / '下拉列表'!$B$1:$B$6 / $M$2:$M$8
    f_clean = f.lstrip("=")
    target_path = current_sheet_path
    rng_str = f_clean
    if "!" in f_clean:
        sh_part, rng_str = f_clean.split("!", 1)
        sh_name = sh_part.strip().strip("'")
        for sh in sheets:
            if sh["name"] == sh_name:
                target_path = sh["path"]
                break

    m = re.match(r"^\$?([A-Za-z]+)\$?(\d+)(?::\$?([A-Za-z]+)\$?(\d+))?$", rng_str.strip())
    if not m:
        return []
    c1, r1 = col_to_idx(m.group(1)), int(m.group(2))
    c2, r2 = (col_to_idx(m.group(3)), int(m.group(4))) if m.group(3) else (c1, r1)
    cells = _read_sheet_cells(z, target_path, ss, max_row=max(r1, r2))
    opts = []
    for rnum in range(min(r1, r2), max(r1, r2) + 1):
        row = cells.get(rnum, {})
        for cidx in range(min(c1, c2), max(c1, c2) + 1):
            val = row.get(idx_to_col(cidx), "").strip()
            if val and val not in opts:
                opts.append(val)
    return opts


def _sqref_covers_row(sqref: str, target_row: int) -> list[str]:
    """返回 sqref 中覆盖 target_row 的全部列字母。"""
    cols = []
    for tok in (sqref or "").split():
        tok = tok.strip()
        # 整列范围 D:D 或 A:C
        m_whole = re.match(r"^\$?([A-Za-z]+):\$?([A-Za-z]+)$", tok)
        if m_whole:
            c1, c2 = col_to_idx(m_whole.group(1)), col_to_idx(m_whole.group(2))
            for ci in range(min(c1, c2), max(c1, c2) + 1):
                col = idx_to_col(ci)
                if col not in cols:
                    cols.append(col)
            continue
        m_rng = re.match(r"^\$?([A-Za-z]+)\$?(\d+)(?::\$?([A-Za-z]+)\$?(\d+))?$", tok)
        if not m_rng:
            continue
        c1, r1 = col_to_idx(m_rng.group(1)), int(m_rng.group(2))
        c2, r2 = (col_to_idx(m_rng.group(3)), int(m_rng.group(4))) if m_rng.group(3) else (c1, r1)
        if min(r1, r2) <= target_row <= max(r1, r2):
            for ci in range(min(c1, c2), max(c1, c2) + 1):
                col = idx_to_col(ci)
                if col not in cols:
                    cols.append(col)
    return cols


def extract_sheet_dropdowns(z: ZipFile, sheets: list[dict], sheet_path: str, ss: list[str], data_start_row: int) -> dict[str, list[str]]:
    """提取标准 <dataValidations> 和扩展 <x14:dataValidations> 中覆盖数据行的列表下拉枚举。"""
    ns = {"a": NS_MAIN, "x14": NS_X14, "xm": NS_XM}
    sroot = ET.fromstring(z.read(sheet_path))
    col_dropdowns: dict[str, list[str]] = {}

    # 1. 标准 dataValidations
    for dv in sroot.findall(".//a:dataValidations/a:dataValidation", ns):
        if dv.attrib.get("type") != "list":
            continue
        sqref = dv.attrib.get("sqref", "")
        cols = _sqref_covers_row(sqref, data_start_row)
        if not cols:
            continue
        f1 = dv.find("a:formula1", ns)
        if f1 is None or not f1.text:
            continue
        opts = _parse_validation_formula(f1.text, z, sheets, sheet_path, ss)
        if opts:
            for col in cols:
                if col not in col_dropdowns or len(opts) > len(col_dropdowns[col]):
                    col_dropdowns[col] = opts

    # 2. Excel 扩展跨表 x14:dataValidations
    for dv in sroot.findall(".//x14:dataValidations/x14:dataValidation", ns):
        if dv.attrib.get("type") != "list":
            continue
        sq_el = dv.find("xm:sqref", ns)
        f1_el = dv.find("x14:formula1/xm:f", ns)
        if sq_el is None or f1_el is None or not sq_el.text or not f1_el.text:
            continue
        cols = _sqref_covers_row(sq_el.text, data_start_row)
        if not cols:
            continue
        opts = _parse_validation_formula(f1_el.text, z, sheets, sheet_path, ss)
        if opts:
            for col in cols:
                if col not in col_dropdowns or len(opts) > len(col_dropdowns[col]):
                    col_dropdowns[col] = opts

    return col_dropdowns


HEADER_KEYWORDS = (
    "样品名称", "样本名称", "样品名", "样本名", "sample name", "sample_name",
    "测序类型", "测序方式", "服务类型", "测序要求", "sequencing type",
    "样品类型", "样本类型", "模板类型", "sample type", "template type",
    "抗性", "抗生素", "resistance", "antibiotic",
    "正向引物", "反向引物", "引物名称", "引物序列", "引物类型", "引物编号", "测序引物", "primer",
    "目标总长度", "目标长度", "质粒总长度", "载体大小", "插入片段", "片段长度", "全长", "length", "size",
    "参考序列", "reference", "浓度", "conc", "备注", "说明", "note", "载体名称", "vector",
)


def _check_xlsx_file(path: Path):
    if not path.is_file():
        raise FileNotFoundError(f"找不到模板文件: {path}")
    head = path.read_bytes()[:8]
    if head[:4] == b"\xd0\xcf\x11\xe0":
        raise ValueError(
            f"文件 '{path.name}' 为旧版二进制 .xls 格式（Excel 97-2003）。请先在 Excel / WPS / LibreOffice 中「另存为 .xlsx」后再传入即可无缝解析与零损填表。"
        )
    if head[:2] != b"PK":
        raise ValueError(f"文件 '{path.name}' 不是有效的 .xlsx 压缩工作簿。")


def load_template_universal_primers(template_path: Path | None) -> list[dict]:
    """若模板工作簿内含「通用引物 / Universal」工作表，自动读取全部精确 ACGT 通用引物（优先使用模板自身命名）。"""
    if not template_path or not Path(template_path).is_file():
        return []
    path = Path(template_path)
    if path.read_bytes()[:2] != b"PK":
        return []
    primers: list[dict] = []
    seen = set()
    with ZipFile(path, "r") as z:
        ss = _read_shared_strings(z)
        sheets = _list_workbook_sheets(z)
        target_sheets = [
            sh for sh in sheets
            if any(k in sh["name"].lower() for k in ("通用引物", "universal", "common primer"))
        ]
        for sh in target_sheets:
            rows = _read_sheet_cells(z, sh["path"], ss)
            for rnum in sorted(rows):
                row = rows[rnum]
                pname = row.get("A", "").strip()
                pseq = clean_dna(row.get("B", ""))
                if not pname or not pseq or pname in ("通用引物名称", "引物名称", "Name", "Primer"):
                    continue
                if len(pseq) < 12 or (set(pseq) - set("ACGT")):
                    continue
                key = (pname.lower(), pseq)
                if key in seen:
                    continue
                seen.add(key)
                primers.append({
                    "name": pname,
                    "sequence": pseq,
                    "source": "universal",
                })
    return primers


def _first_line(text: str) -> str:
    for ln in (text or "").splitlines():
        s = ln.strip()
        if s:
            return s
    return ""


def _infer_column_role(header_text: str) -> str | None:
    """根据列头文本（优先首行标题）推断标准测序语义字段名。"""
    raw = _first_line(header_text).lower()
    full = (header_text or "").lower()
    if not raw:
        return None

    # 顺序非常重要：先精确后泛化
    if any(k in raw for k in ("测序类型", "测序方式", "服务类型", "测序项目", "测序模式", "sequencing type", "seq type")):
        return "seq_type"
    if any(k in raw for k in ("测序要求", "测序方向", "单双向", "sequencing req")):
        return "seq_req"
    if any(k in raw for k in ("样品名称", "样本名称", "样品名", "样本名", "sample name", "sample_name")):
        return "sample_name"
    if any(k in raw for k in ("样品编号", "样本编号", "管号", "暂存编号", "sample code", "tube")):
        return "sample_code"
    if any(k in raw for k in ("样品类型", "样本类型", "模板类型", "样本状态", "sample type", "template type")):
        return "sample_type"
    if any(k in raw for k in ("载体名称", "质粒名称", "载体名", "质粒名", "vector name", "plasmid name", "vector")):
        if "大小" not in raw and "长度" not in raw and "size" not in raw and "length" not in raw:
            return "vector_name"
    if any(k in raw for k in ("参考序列", "reference seq", "ref seq", "reference")):
        return "ref_seq"
    if any(k in raw for k in ("抗性", "抗生素", "resistance", "antibiotic")):
        return "resistance"
    if any(k in raw for k in ("片段长度最小", "最小长度", "min length", "min size")):
        return "frag_len_min"
    if any(k in raw for k in ("片段长度最大", "最大长度", "max length", "max size")):
        return "frag_len_max"
    if any(k in raw for k in ("正向引物", "上游引物", "forward primer", "fwd primer", "f引物", "引物f", "测序引物f")):
        return "fwd_primer"
    if any(k in raw for k in ("反向引物", "下游引物", "reverse primer", "rev primer", "r引物", "引物r", "测序引物r")):
        return "rev_primer"
    if any(k in raw for k in ("引物编号", "暂存引物", "primer code", "primer id")):
        return "primer_code"
    if any(k in raw for k in ("引物来源", "引物类型", "是否合成", "引物提供方式", "primer source", "primer type")):
        return "primer_source"
    if any(k in raw for k in ("引物序列", "测序引物序列", "primer seq", "primer sequence")):
        return "primer_seq"
    if any(k in raw for k in ("引物名称", "引物名", "测序引物", "通用引物", "primer name", "primer")):
        if "序列" in full and "名称" not in raw and "名" not in raw:
            return "primer_seq"
        return "primer_name"
    if any(k in raw for k in ("质粒总长度", "质粒全长", "质粒长度", "质粒大小", "载体长度", "载体大小", "总长度", "plasmid len", "plasmid size", "vector size", "total length")):
        if "目标" not in raw and "插入" not in raw and "目的" not in raw and "insert" not in raw:
            return "plasmid_len"
    if any(k in raw for k in ("目标总长度", "目标长度", "插入片段长度", "插入片段大小", "目的片段", "片段长度", "片段大小", "insert size", "insert length", "target len", "fragment")):
        return "target_len"
    if any(k in raw for k in ("浓度", "concentration", "conc")):
        return "conc"
    if any(k in raw for k in ("样品说明", "备注", "说明", "特殊要求", "note", "remark", "comment")):
        return "note"
    return None


def _score_header_row(row_cells: dict[str, str]) -> int:
    score = 0
    matched_roles = set()
    for val in row_cells.values():
        low = _first_line(val).lower()
        if any(kw in low for kw in HEADER_KEYWORDS):
            score += 2
        role = _infer_column_role(val)
        if role:
            matched_roles.add(role)
    score += len(matched_roles) * 3
    if len(row_cells) == 1:
        score -= 5  # 单单元格大标题或填写提示行扣分
    return score


def inspect_xlsx_template(
    template_path: Path,
    sheet_selector: str | None = None,
    header_row_override: int | None = None,
    data_start_override: int | None = None,
    column_map_override: dict[str, str] | None = None,
    row_layout_override: str | None = None,
) -> dict:
    """自动探测任意测序公司 .xlsx 模板结构：工作表、表头行、数据起始行、列映射、样式与下拉枚举。"""
    template_path = Path(template_path)
    _check_xlsx_file(template_path)

    with ZipFile(template_path, "r") as z:
        ss = _read_shared_strings(z)
        sheets = _list_workbook_sheets(z)
        if not sheets:
            raise ValueError(f"模板不含有效工作表: {template_path}")

        chosen_sheet = None
        if sheet_selector is not None:
            if str(sheet_selector).isdigit():
                idx = int(sheet_selector)
                if 0 <= idx < len(sheets):
                    chosen_sheet = sheets[idx]
                elif 1 <= idx <= len(sheets):
                    chosen_sheet = sheets[idx - 1]
            else:
                for sh in sheets:
                    if sh["name"] == sheet_selector or sh["path"] == sheet_selector:
                        chosen_sheet = sh
                        break
            if chosen_sheet is None:
                avail = [sh["name"] for sh in sheets]
                raise ValueError(f"未找到工作表 '{sheet_selector}'，可用工作表: {avail}")
        else:
            # 自动挑表头得分最高的可见工作表
            best = None
            for sh in sheets:
                if sh["state"] != "visible":
                    continue
                rmap = _read_sheet_cells(z, sh["path"], ss, max_row=20)
                best_row_sc = max((_score_header_row(c) for c in rmap.values()), default=-1)
                cand = (best_row_sc, 0 if "说明" not in sh["name"] and "填表" not in sh["name"] else -2, sh)
                if best is None or cand[:2] > best[:2]:
                    best = cand
            chosen_sheet = best[2] if best else sheets[0]

        rows_top = _read_sheet_cells(z, chosen_sheet["path"], ss, max_row=25)
        all_rows = _read_sheet_cells(z, chosen_sheet["path"], ss)

        if header_row_override:
            header_row = int(header_row_override)
        else:
            scored = [(_score_header_row(cells), -rnum, rnum) for rnum, cells in rows_top.items()]
            scored.sort(reverse=True)
            header_row = scored[0][2] if scored else 1

        headers = rows_top.get(header_row, {})
        if data_start_override:
            data_start_row = int(data_start_override)
        else:
            data_start_row = header_row + 1
            # 若紧邻表头的下一行是“示例/填写说明”提示行，且没有被人工覆盖，则跳过该提示行
            next_row = rows_top.get(data_start_row, {})
            joined_next = " ".join(next_row.values()).lower()
            if next_row and any(k in joined_next for k in ("填写示例", "样例", "示例：", "example:")):
                data_start_row += 1

        # 语义列映射
        col_map: dict[str, str] = {}
        columns_detail = []
        for col in sorted(headers.keys(), key=col_to_idx):
            htxt = headers[col]
            role = _infer_column_role(htxt)
            if role and role not in col_map:
                col_map[role] = col
            columns_detail.append({
                "col": col,
                "header": _first_line(htxt),
                "inferred_field": role,
            })

        if column_map_override:
            for k, v in column_map_override.items():
                if v:
                    col_map[k] = str(v).upper()
                elif k in col_map:
                    del col_map[k]

        # 检查是否为生工官方 KBSeq 或生工官方 Sanger 模板
        header_blob = " ".join(
            val for rnum, row in rows_top.items() if rnum <= header_row for val in row.values()
        )
        is_sangon_kbseq = (
            "KBSeq" in header_blob
            and col_map.get("seq_type") == "A"
            and col_map.get("sample_name") == "B"
            and col_map.get("fwd_primer") == "J"
            and col_map.get("rev_primer") == "K"
        )
        sheet_names = [sh["name"] for sh in sheets]
        is_sangon_sanger = (
            not is_sangon_kbseq
            and "primer_name" in col_map
            and "primer_source" in col_map
            and "seq_req" in col_map
            and ("通用引物" in sheet_names or "Sanger测序" in header_blob)
        )

        # 提取模板自带下拉验证
        dropdowns_by_col = extract_sheet_dropdowns(z, sheets, chosen_sheet["path"], ss, data_start_row)
        dropdowns_by_field = {}
        for field, col in col_map.items():
            if col in dropdowns_by_col:
                dropdowns_by_field[field] = dropdowns_by_col[col]

        # 推断行布局：Sanger/含引物名称+测序要求或引物类型 → per_primer；独立 fwd+rev 无 seq_req → per_sample
        if row_layout_override:
            row_layout = row_layout_override
        elif is_sangon_sanger or ("primer_name" in col_map and ("seq_req" in col_map or "primer_source" in col_map)):
            row_layout = "per_primer"
        elif "fwd_primer" in col_map or "rev_primer" in col_map:
            row_layout = "per_sample"
        elif "primer_name" in col_map or "primer_seq" in col_map:
            row_layout = "per_primer"
        else:
            row_layout = "per_sample"

        # 抽取模板数据起始行的样式与行高（并严格校验 style id 不超出 styles.xml cellXfs 范围）
        ns = {"a": NS_MAIN}
        max_xf = None
        if "xl/styles.xml" in z.namelist():
            st_root = ET.fromstring(z.read("xl/styles.xml"))
            max_xf = len(st_root.findall(".//a:cellXfs/a:xf", ns))
        sroot = ET.fromstring(z.read(chosen_sheet["path"]))
        row_style_map: dict[str, str] = {}
        row_height: str | None = None
        for r_el in sroot.findall(".//a:sheetData/a:row", ns):
            rnum = int(r_el.attrib.get("r", "0") or 0)
            if rnum == data_start_row:
                row_height = r_el.attrib.get("ht")
                for c_el in r_el.findall("a:c", ns):
                    col, _ = split_cell_ref(c_el.attrib.get("r", ""))
                    sid = c_el.attrib.get("s")
                    if col and sid is not None and sid.isdigit():
                        if max_xf is None or int(sid) < max_xf:
                            row_style_map[col] = sid
                break
        if is_sangon_kbseq and not row_height:
            row_height = "26.4"

        existing_data_rows = [rnum for rnum in sorted(all_rows) if rnum >= data_start_row]

        return {
            "template_path": str(template_path),
            "sheets": [sh["name"] for sh in sheets],
            "selected_sheet": chosen_sheet["name"],
            "selected_sheet_path": chosen_sheet["path"],
            "is_sangon_kbseq": is_sangon_kbseq,
            "is_sangon_sanger": is_sangon_sanger,
            "has_universal_primer_sheet": any(
                any(k in n.lower() for k in ("通用引物", "universal", "common primer")) for n in sheet_names
            ),
            "header_row": header_row,
            "data_start_row": data_start_row,
            "row_layout": row_layout,
            "column_map": col_map,
            "columns": columns_detail,
            "dropdowns_by_col": dropdowns_by_col,
            "dropdowns_by_field": dropdowns_by_field,
            "row_style_map": row_style_map,
            "row_height": row_height,
            "existing_data_rows": existing_data_rows,
            "has_shared_strings": "xl/sharedStrings.xml" in z.namelist(),
        }


# ============================================================
# 3. 读取外部辅助表（质粒抗性表 & 实验室引物库，兼容旧 OXK 表）
# ============================================================

def lookup_resistance_from_index(plasmid_key: str, index_xlsx: Path | None) -> str:
    if not index_xlsx or not index_xlsx.is_file():
        return ""
    q = plasmid_key.strip().lower()
    base_m = re.match(r"^([a-zA-Z]+\d+)", q)
    base_q = base_m.group(1) if base_m else q
    for row in read_xlsx_sheet1_rows(index_xlsx):
        name = row.get("A", "").strip().lower()
        res = row.get("B", "").strip()
        if not name or not res or name in ("name", "质粒", "质粒名", "plasmid"):
            continue
        if name == q or name == base_q:
            return normalize_resistance(res)
    return ""


def infer_resistance_from_features(dna_info: dict) -> str:
    for f in dna_info["features"]:
        fname = f["name"].lower()
        if any(k in fname for k in ("kanr", "neor", "aph(3')", "kanamycin")):
            return "kana"
        if any(k in fname for k in ("ampr", "bla", "ampicillin")):
            return "amp"
        if any(k in fname for k in ("specr", "aada", "spectinomycin", "smr")):
            return "spec"
        if any(k in fname for k in ("camr", "cmr", "chloramphenicol")):
            return "chl"
        if any(k in fname for k in ("gentr", "gentamicin")):
            return "gen"
        if any(k in fname for k in ("hygr", "hygromycin", "hph")):
            return "hyg"
        if any(k in fname for k in ("tetr", "tetracycline")):
            return "tet"
    return ""


def load_primer_library(primer_xlsx: Path | None) -> list[dict]:
    if not primer_xlsx or not primer_xlsx.is_file():
        return []
    primers = []
    for row in read_xlsx_sheet1_rows(primer_xlsx):
        pid = row.get("A", "").strip()
        pseq = clean_dna(row.get("B", ""))
        desc = row.get("C", "").strip()
        if not pid or pid.lower().startswith(("primer", "引物", "name")) or not pseq:
            continue
        if set(pseq) - set("ACGT"):
            continue
        primers.append({
            "name": f"{pid} ({desc})" if desc else pid,
            "id": pid,
            "sequence": pseq,
            "source": "primer_lib",
        })
    return primers


# 向后兼容旧函数名
load_oxk_primers = load_primer_library


# ============================================================
# 4. 序列区间定位、引物比对、自动设计与 Sanger Primer Walking 引擎
# ============================================================

def find_all_hits(seq: str, circular: bool, primer: str) -> list[dict]:
    """在环状/线性序列的正反链上查找 primer 的全部精确结合位点（1-based 坐标）。"""
    primer = clean_dna(primer)
    L = len(seq)
    plen = len(primer)
    if plen == 0 or plen > L:
        return []
    search_seq = (seq + seq[: plen - 1]) if circular else seq
    hits = []

    idx = 0
    while True:
        pos = search_seq.find(primer, idx)
        if pos == -1 or pos >= L:
            break
        start_1 = pos + 1
        end_1 = ((pos + plen - 1) % L) + 1
        hits.append({
            "strand": "+",
            "start": start_1,
            "end": end_1,
            "five_prime": start_1,
            "three_prime": end_1,
        })
        idx = pos + 1

    rc_p = revcomp(primer)
    idx = 0
    while True:
        pos = search_seq.find(rc_p, idx)
        if pos == -1 or pos >= L:
            break
        start_1 = pos + 1
        end_1 = ((pos + plen - 1) % L) + 1
        hits.append({
            "strand": "-",
            "start": start_1,
            "end": end_1,
            "five_prime": end_1,
            "three_prime": start_1,
        })
        idx = pos + 1

    return hits


def circular_distance(a: int, b: int, L: int) -> int:
    """1-based 坐标从 a 沿正链走到 b 的前向步数（0..L-1）。"""
    return (b - a) % L


def advance_coord(pos_1: int, delta: int, L: int, circular: bool) -> int:
    if circular:
        return ((pos_1 - 1 + delta) % L) + 1
    return max(1, min(L, pos_1 + delta))


def extract_subseq(seq: str, circular: bool, start_1: int, end_1: int) -> str:
    """提取 1-based 闭区间 [start_1, end_1] 序列，支持环状跨原点。"""
    L = len(seq)
    s0 = (start_1 - 1) % L
    e0 = (end_1 - 1) % L
    if s0 <= e0:
        return seq[s0 : e0 + 1]
    if not circular:
        raise ValueError(f"线性序列不支持跨原点区间: {start_1}-{end_1}")
    return seq[s0:] + seq[: e0 + 1]


def match_single_feature(features: list[dict], query: str) -> dict:
    q = query.strip().lower()
    exact = [f for f in features if f["name"].lower() == q]
    if exact:
        return exact[0]
    partial = [f for f in features if q in f["name"].lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        partial.sort(key=lambda x: len(x["name"]))
        return partial[0]
    avail = ", ".join(f["name"] for f in features)
    raise ValueError(f"未在图谱中找到 Feature '{query}'。可用 Features: {avail}")


def resolve_target_region(
    dna_info: dict,
    feature_spec: str | None,
    range_spec: str | None,
    junction_spec: str | None,
    junction_len: int | None,
) -> dict | None:
    """解析目标区域，返回 {'start': 1-based, 'end': 1-based, 'length': int, 'label': str}。"""
    L = dna_info["length"]
    if range_spec:
        m = re.match(r"^\s*(\d+)\s*[-:,]\s*(\d+)\s*$", range_spec)
        if not m:
            raise ValueError(f"无法解析坐标区间 '{range_spec}'，请用 START-END 格式（如 968-2728）。")
        s, e = int(m.group(1)), int(m.group(2))
        span = (e - s + 1) if e >= s else (L - s + 1 + e)
        return {"start": s, "end": e, "length": span, "label": f"{s}-{e}"}

    if junction_spec:
        parts = [p.strip() for p in re.split(r"[:+,/]", junction_spec) if p.strip()]
        if len(parts) != 2:
            raise ValueError(f"junction 格式应为 FEAT1:FEAT2，收到 '{junction_spec}'")
        f1 = match_single_feature(dna_info["features"], parts[0])
        f2 = match_single_feature(dna_info["features"], parts[1])
        d12 = circular_distance(f1["end"], f2["start"], L)
        d21 = circular_distance(f2["end"], f1["start"], L)
        if d12 <= d21:
            center = ((f1["end"] - 1 + d12 // 2) % L) + 1
        else:
            center = ((f2["end"] - 1 + d21 // 2) % L) + 1
        half = (junction_len or 1500) // 2
        s = advance_coord(center, -half, L, dna_info["circular"])
        e = advance_coord(center, half, L, dna_info["circular"])
        span = (e - s + 1) if e >= s else (L - s + 1 + e)
        return {"start": s, "end": e, "length": span, "label": f"junction({f1['name']}:{f2['name']})@{center}"}

    if feature_spec:
        names = [x.strip() for x in feature_spec.split(",") if x.strip()]
        matched = [match_single_feature(dna_info["features"], n) for n in names]
        if len(matched) == 1:
            f = matched[0]
            return {"start": f["start"], "end": f["end"], "length": f["length"], "label": f["name"]}
        starts = [f["start"] for f in matched]
        ends = [f["end"] for f in matched]
        s, e = min(starts), max(ends)
        span = e - s + 1
        return {"start": s, "end": e, "length": span, "label": "+".join(f["name"] for f in matched)}

    return None


def find_existing_flanking_primers(
    dna_info: dict,
    pool: list[dict],
    target: dict,
    strand: str,
    min_offset: int,
    max_offset: int,
    prefer_universal: bool = False,
) -> list[dict]:
    """从已有引物池中查找全质粒精确唯一结合、且位于目标边界合适侧翼的引物。"""
    seq = dna_info["sequence"]
    circ = dna_info["circular"]
    L = dna_info["length"]
    found = []
    seen = set()

    for pr in pool:
        pseq = clean_dna(pr["sequence"])
        if pseq in seen or set(pseq) - set("ACGT"):
            continue
        seen.add(pseq)
        hits = find_all_hits(seq, circ, pseq)
        if len(hits) != 1:
            continue
        hit = hits[0]
        if hit["strand"] != strand:
            continue
        if strand == "+":
            if not circ and hit["three_prime"] >= target["start"]:
                continue
            offset = circular_distance(hit["three_prime"], target["start"], L) - 1
        else:
            if not circ and hit["three_prime"] <= target["end"]:
                continue
            offset = circular_distance(target["end"], hit["three_prime"], L) - 1
        if min_offset <= offset <= max_offset:
            src_bonus = -5.0 if (prefer_universal and pr.get("source") == "universal") else 0.0
            found.append({
                "name": pr["name"],
                "sequence": pseq,
                "source": pr["source"],
                "strand": strand,
                "start": hit["start"],
                "end": hit["end"],
                "offset": offset,
                "gc": round(calc_gc(pseq) * 100, 1),
                "tm": round(calc_tm_basic(pseq), 1),
                "score": round(src_bonus + abs(offset - 60) / 20.0 + abs(calc_gc(pseq) - 0.5) * 8.0, 3),
            })

    found.sort(key=lambda x: x["score"])
    return found


def design_flanking_primers(
    dna_info: dict,
    target: dict,
    strand: str,
    min_offset: int = 30,
    max_offset: int = 120,
    top_k: int = 20,
    name_prefix: str = "auto",
) -> list[dict]:
    """在目标区上游（+）或下游（-）自动设计高质量全质粒唯一测序引物。"""
    seq = dna_info["sequence"]
    circ = dna_info["circular"]
    L = dna_info["length"]
    ext = (seq + seq) if circ else seq

    def search_window(off_lo: int, off_hi: int, gc_lo: float, gc_hi: float) -> list[dict]:
        cands = []
        for offset in range(off_lo, off_hi + 1):
            for size in range(20, 24):
                if strand == "+":
                    end_0 = target["start"] - 1 - offset - 1
                    start_0 = end_0 - size + 1
                    if not circ and start_0 < 0:
                        continue
                    s_mod = start_0 % L
                    binding = ext[s_mod : s_mod + size]
                    primer = binding
                    hit_start = s_mod + 1
                    hit_end = ((s_mod + size - 1) % L) + 1
                else:
                    start_0 = target["end"] - 1 + offset + 1
                    if not circ and start_0 + size > L:
                        continue
                    s_mod = start_0 % L
                    binding = ext[s_mod : s_mod + size]
                    primer = revcomp(binding)
                    hit_start = s_mod + 1
                    hit_end = ((s_mod + size - 1) % L) + 1

                if len(primer) != size or (set(primer) - set("ACGT")):
                    continue
                gc = calc_gc(primer)
                if not (gc_lo <= gc <= gc_hi):
                    continue
                if any(b * 4 in primer for b in "ACGT"):
                    continue
                gc_3 = sum(1 for c in primer[-5:] if c in "GC")
                if not (1 <= gc_3 <= 3):
                    continue
                if revcomp(primer[-5:]) in primer:
                    continue
                tail14 = primer[-14:]
                search_circ = (seq + seq[: size - 1]) if circ else seq
                if search_circ.count(tail14) + search_circ.count(revcomp(tail14)) != 1:
                    continue
                if len(find_all_hits(seq, circ, primer)) != 1:
                    continue

                tm = calc_tm_basic(primer)
                score = (
                    abs(offset - 55) / 15.0
                    + abs(gc - 0.50) * 12.0
                    + abs(size - 22) * 0.4
                    + abs(tm - 59.0) * 0.15
                )
                cands.append({
                    "name": f"{name_prefix}_{'F' if strand == '+' else 'R'}_{hit_start}",
                    "sequence": primer,
                    "source": "auto_designed",
                    "strand": strand,
                    "start": hit_start,
                    "end": hit_end,
                    "offset": offset,
                    "gc": round(gc * 100, 1),
                    "tm": round(tm, 1),
                    "score": round(score, 3),
                })
        cands.sort(key=lambda x: x["score"])
        return cands[:top_k]

    res = search_window(min_offset, max_offset, 0.40, 0.60)
    if not res:
        res = search_window(max(10, min_offset - 15), max_offset + 120, 0.35, 0.65)
    return res


def pick_best_pair(fwd_cands: list[dict], rev_cands: list[dict]) -> tuple[dict, dict]:
    best = None
    for f in fwd_cands:
        for r in rev_cands:
            if revcomp(f["sequence"][-5:]) in r["sequence"] or revcomp(r["sequence"][-5:]) in f["sequence"]:
                continue
            tm_pen = abs(f["tm"] - r["tm"]) * 0.25
            sc = f["score"] + r["score"] + tm_pen
            if best is None or sc < best[0]:
                best = (sc, f, r)
    if best is None:
        if fwd_cands and rev_cands:
            return fwd_cands[0], rev_cands[0]
        raise RuntimeError("未能找到合适的正反向测序引物配对。")
    return best[1], best[2]


def lookup_named_primer(spec: str, dna_info: dict, pool: list[dict], expected_strand: str | None) -> dict:
    """支持直接传入引物序列，或按名称在通用引物 / .dna / 引物库中查找，并验证在质粒上唯一结合。"""
    s = clean_dna(spec)
    is_seq = len(s) >= 15 and not (set(s) - set("ACGT"))
    if is_seq:
        pname = "custom_seq"
        pseq = s
        src = "manual_seq"
    else:
        q = spec.strip().lower()
        match = None
        for pr in pool:
            if pr["name"].lower() == q or pr.get("id", "").lower() == q or q in pr["name"].lower():
                match = pr
                break
        if match is None:
            raise ValueError(f"未在通用引物、.dna 图谱或本地引物库中找到引物 '{spec}'。")
        pname = match["name"]
        pseq = clean_dna(match["sequence"])
        src = match["source"]

    hits = find_all_hits(dna_info["sequence"], dna_info["circular"], pseq)
    if len(hits) != 1:
        raise ValueError(f"引物 '{pname}' ({pseq}) 在质粒 {dna_info['name']} 上匹配 {len(hits)} 次（要求恰好 1 次）！")
    hit = hits[0]
    if expected_strand and hit["strand"] != expected_strand:
        raise ValueError(
            f"引物 '{pname}' 结合在 '{hit['strand']}' 链，但预期方向为 '{expected_strand}' 链！"
        )
    return {
        "name": pname,
        "sequence": pseq,
        "source": src,
        "strand": hit["strand"],
        "start": hit["start"],
        "end": hit["end"],
        "gc": round(calc_gc(pseq) * 100, 1),
        "tm": round(calc_tm_basic(pseq), 1),
    }


def plan_sanger_primers(
    dna_info: dict,
    primer_pool: list[dict],
    target: dict | None,
    mode: str,
    primer_source: str,
    min_offset: int,
    max_offset: int,
    read_len: int = 800,
    overlap: int = 180,
    explicit_fwd: str | None = None,
    explicit_rev: str | None = None,
) -> list[dict]:
    """规划一代 Sanger 测序引物清单（支持 forward / reverse / both / auto / walking 步移）。"""
    L = dna_info["length"]
    circ = dna_info["circular"]

    def get_cands(tgt: dict, strand: str, prefix: str = "sanger") -> list[dict]:
        cands = []
        if primer_source in ("auto", "existing"):
            cands = find_existing_flanking_primers(
                dna_info, primer_pool, tgt, strand, min_offset, max_offset, prefer_universal=True
            )
        if not cands and primer_source in ("auto", "design"):
            cands = design_flanking_primers(
                dna_info, tgt, strand, min_offset, max_offset, name_prefix=prefix
            )
        if not cands:
            raise RuntimeError(
                f"质粒 {dna_info['name']} 在 {tgt['label']} 附近未找到可用的 Sanger {strand} 链引物（source={primer_source}）。"
            )
        return cands

    if mode == "none":
        return []

    eff_mode = mode
    if eff_mode == "auto":
        if target is None:
            eff_mode = "both"
        elif target["length"] > (2 * read_len - overlap):
            eff_mode = "walking"
        else:
            eff_mode = "both"

    planned: list[dict] = []

    if eff_mode == "forward":
        if explicit_fwd:
            f = lookup_named_primer(explicit_fwd, dna_info, primer_pool, "+")
        else:
            if target is None:
                raise ValueError("Sanger forward 模式需指定 --feature / --range / --junction 或 --fwd-primer。")
            f = get_cands(target, "+", "sanger")[0]
        f = dict(f)
        f["role"] = "F1"
        planned.append(f)
        return planned

    if eff_mode == "reverse":
        if explicit_rev:
            r = lookup_named_primer(explicit_rev, dna_info, primer_pool, "-")
        else:
            if target is None:
                raise ValueError("Sanger reverse 模式需指定 --feature / --range / --junction 或 --rev-primer。")
            r = get_cands(target, "-", "sanger")[0]
        r = dict(r)
        r["role"] = "R1"
        planned.append(r)
        return planned

    # both 或 walking
    if target is None and not (explicit_fwd and explicit_rev):
        raise ValueError("Sanger 双向/步移模式需指定 --feature / --range / --junction 目标区域。")

    f1 = lookup_named_primer(explicit_fwd, dna_info, primer_pool, "+") if explicit_fwd else None
    r1 = lookup_named_primer(explicit_rev, dna_info, primer_pool, "-") if explicit_rev else None
    if f1 is None and r1 is None:
        f1, r1 = pick_best_pair(get_cands(target, "+", "sanger"), get_cands(target, "-", "sanger"))
    else:
        if f1 is None:
            f1 = get_cands(target, "+", "sanger")[0]
        if r1 is None:
            r1 = get_cands(target, "-", "sanger")[0]

    f1 = dict(f1)
    f1["role"] = "F1"
    r1 = dict(r1)
    r1["role"] = "R1"
    planned.append(f1)

    if eff_mode == "walking" and target is not None:
        off_f = f1.get("offset", circular_distance(f1["end"], target["start"], L) - 1)
        off_r = r1.get("offset", circular_distance(target["end"], r1["start"], L) - 1)
        cov_fwd = max(150, read_len - off_f)
        cov_rev = max(150, read_len - off_r)
        step = max(250, read_len - overlap)
        need_reach = target["length"] - cov_rev + overlap

        cur_cov = cov_fwd
        walk_idx = 2
        while cur_cov < need_reach:
            # 下一个步移目标起点放在当前已覆盖末端内侧（回退 overlap/2 以确保平滑拼接）
            anchor_rel = max(1, cur_cov - overlap // 2)
            anchor_coord = advance_coord(target["start"], anchor_rel, L, circ)
            sub_tgt = {
                "start": anchor_coord,
                "end": anchor_coord,
                "length": 1,
                "label": f"walk_F{walk_idx}@{anchor_coord}",
            }
            wf = dict(get_cands(sub_tgt, "+", f"walk{walk_idx}")[0])
            wf["role"] = f"Walk_F{walk_idx}"
            planned.append(wf)
            cur_cov = anchor_rel + max(200, read_len - wf.get("offset", 60))
            walk_idx += 1
            if walk_idx > 30:
                break

    planned.append(r1)
    return planned


# ============================================================
# 5. 字节级无损通用 .xlsx 写入与回读校验引擎（兼容生工与任意第三方模板）
# ============================================================

def _is_numeric_field(field: str) -> bool:
    return field in ("target_len", "plasmid_len", "frag_len_min", "frag_len_max")


def _validate_sangon_sanger_records(records: list[dict], tpl_info: dict):
    dd = tpl_info.get("dropdowns_by_field", {})
    for i, rec in enumerate(records, start=1):
        if not str(rec.get("sample_name") or "").strip():
            raise ValueError(f"第 {i} 行缺少必填项: 样品名称 (A列)")
        stype = str(rec.get("sample_type") or "")
        if dd.get("sample_type") and stype not in dd["sample_type"]:
            raise ValueError(f"第 {i} 行样品类型非法: {stype}（合法值: {dd['sample_type']}）")
        if "菌" in stype and not str(rec.get("resistance") or "").strip():
            raise ValueError(f"第 {i} 行样品类型为菌株，抗性 (E列) 必填！")
        fmin = rec.get("frag_len_min")
        fmax = rec.get("frag_len_max")
        if fmin is not None and fmax is not None and int(fmax) < int(fmin):
            raise ValueError(f"第 {i} 行片段长度最大值 ({fmax}) 不得小于最小值 ({fmin})！")
        if not str(rec.get("primer_name") or "").strip():
            raise ValueError(f"第 {i} 行 Sanger 测序缺少必填项: 引物名称 (I列)")
        psrc = str(rec.get("primer_source") or "")
        if dd.get("primer_source") and psrc not in dd["primer_source"]:
            raise ValueError(f"第 {i} 行引物类型非法: {psrc}（合法值: {dd['primer_source']}）")
        if psrc == "合成" and not str(rec.get("primer_seq") or "").strip():
            raise ValueError(f"第 {i} 行引物类型为「合成」，引物序列 (N列) 必填！")
        sreq = str(rec.get("seq_req") or "")
        if dd.get("seq_req") and sreq not in dd["seq_req"]:
            raise ValueError(f"第 {i} 行测序要求非法: {sreq}（合法值: {dd['seq_req']}）")


def _validate_sangon_records(records: list[dict]):
    for i, rec in enumerate(records, start=1):
        seq_type = rec.get("seq_type") or DEFAULT_SANGON_INSERT_TYPE
        sample_name = (rec.get("sample_name") or "").strip()
        sample_type = rec.get("sample_type") or DEFAULT_SAMPLE_TYPE
        if seq_type not in SANGON_VALID_SEQ_TYPES:
            raise ValueError(f"第 {i} 行生工测序类型非法: {seq_type}（合法值: {SANGON_VALID_SEQ_TYPES}）")
        if not sample_name:
            raise ValueError(f"第 {i} 行缺少必填项: 样品名称 (B列)")
        if sample_type not in SANGON_VALID_SAMPLE_TYPES:
            raise ValueError(f"第 {i} 行生工样品类型非法: {sample_type}（合法值: {SANGON_VALID_SAMPLE_TYPES}）")
        if sample_type == "菌株" and not (rec.get("resistance") or "").strip():
            raise ValueError(f"第 {i} 行样品类型为菌株，抗性 (F列) 必填！")
        if "PCR" in sample_type and not (rec.get("ref_seq") or "").strip():
            raise ValueError(f"第 {i} 行样品类型为 PCR 产物，参考序列 (E列) 必填！")
        if not rec.get("target_len") or int(rec["target_len"]) <= 0:
            raise ValueError(f"第 {i} 行缺少有效的目标总长度 (G列)！")
        if seq_type == DEFAULT_SANGON_INSERT_TYPE:
            if not rec.get("plasmid_len") or int(rec["plasmid_len"]) <= 0:
                raise ValueError(f"第 {i} 行 KBSeq插入片段测序 必填质粒总长度 (H列)！")
            if not (rec.get("fwd_primer") or rec.get("rev_primer")):
                raise ValueError(f"第 {i} 行 KBSeq插入片段测序 至少需填写 J(正向引物) 或 K(反向引物) 之一！")
        note_str = str(rec.get("note") or "").strip()
        if len(note_str) > 10:
            raise ValueError(
                f"第 {i} 行 样品说明/备注 (I列) 长度为 {len(note_str)}，超过生工官网限制（须 ≤ 10 个字符）！常规送样请留空。"
            )


def _validate_generic_records(records: list[dict], tpl_info: dict, note_max_len: int | None = None):
    dd_by_field = tpl_info.get("dropdowns_by_field", {})
    for i, rec in enumerate(records, start=1):
        if "sample_name" in tpl_info["column_map"] and not str(rec.get("sample_name") or "").strip():
            raise ValueError(f"第 {i} 行缺少必填项: 样品名称（{tpl_info['column_map']['sample_name']}列）")
        if note_max_len is not None:
            nstr = str(rec.get("note") or "").strip()
            if len(nstr) > note_max_len:
                raise ValueError(f"第 {i} 行备注长度 {len(nstr)} 超过该模板上限 {note_max_len} 字符！")
        # 若字段有下拉选项，校验对齐后的值是否在允许列表内
        for field in ("seq_type", "sample_type"):
            opts = dd_by_field.get(field)
            val = rec.get(field)
            if opts and val and str(val) not in opts:
                raise ValueError(
                    f"第 {i} 行 {field}='{val}' 不在模板下拉选项中！可选值: {opts}"
                )


def write_xlsx_from_template(
    template_path: Path,
    out_path: Path,
    records: list[dict],
    tpl_info: dict,
    overwrite: bool = False,
    note_max_len: int | None = None,
):
    """字节级无损套用生工或任意第三方测序模板写出 1..N 行数据，保留全部 Logo/样式/DataValidation/多表。"""
    template_path = Path(template_path)
    out_path = Path(out_path)
    if out_path.exists() and not overwrite:
        raise FileExistsError(f"拒绝覆盖已存在文件: {out_path}（如确认覆写请加 --overwrite）")
    if out_path.resolve() == template_path.resolve():
        raise ValueError("输出路径不得与模板路径相同！")

    if tpl_info.get("is_sangon_kbseq"):
        _validate_sangon_records(records)
    elif tpl_info.get("is_sangon_sanger"):
        _validate_sangon_sanger_records(records, tpl_info)
    else:
        _validate_generic_records(records, tpl_info, note_max_len=note_max_len)

    sheet_path = tpl_info["selected_sheet_path"]
    data_start_row = int(tpl_info["data_start_row"])
    col_map: dict[str, str] = tpl_info["column_map"]
    row_style_map: dict[str, str] = tpl_info.get("row_style_map") or {}
    row_height = tpl_info.get("row_height")

    # 按列序号排序写入，确保 XML 单元格顺序合法（Excel 要求每行内单元格按列严格递增）
    col_items = sorted(col_map.items(), key=lambda kv: col_to_idx(kv[1]))
    # 同列去重（防手动覆写冲突）
    dedup_cols: list[tuple[str, str]] = []
    seen_cols = set()
    for field, col in col_items:
        if col not in seen_cols:
            seen_cols.add(col)
            dedup_cols.append((col, field))

    max_col_idx = max(
        [col_to_idx(c["col"]) for c in tpl_info.get("columns", [])] + [col_to_idx(c) for c, _ in dedup_cols] + [1]
    )

    with ZipFile(template_path, "r") as zin:
        sheet_xml = zin.read(sheet_path).decode("utf-8")
        has_ss = "xl/sharedStrings.xml" in zin.namelist()
        ss_xml = zin.read("xl/sharedStrings.xml").decode("utf-8") if has_ss else ""

        ns_a = {"a": NS_MAIN}
        orig_dvs_count = len(ET.fromstring(sheet_xml).findall(".//a:dataValidation", ns_a))

        # 1. 定位 <sheetData> 内 data_start_row 之前的保留区间（保留全部表头/提示行一字节不动）
        m_sd_open = re.search(r"<sheetData\b[^>]*>", sheet_xml)
        m_sd_empty = re.search(r"<sheetData\b[^>]*/>", sheet_xml)
        if m_sd_open:
            sd_start = m_sd_open.end()
            sd_close = sheet_xml.find("</sheetData>", sd_start)
            if sd_close == -1:
                raise RuntimeError(f"模板 {sheet_path} 缺少 </sheetData> 闭合标签。")
            sd_body = sheet_xml[sd_start:sd_close]
            # 找出所有 r < data_start_row 的行，保留到最后一行表头的末尾
            keep_end_in_body = 0
            for m_row in re.finditer(r'<row\b[^>]*\br="(\d+)"[^>]*(?:/>|>.*?</row>)', sd_body, re.S):
                rnum = int(m_row.group(1))
                if rnum < data_start_row:
                    keep_end_in_body = m_row.end()
            prefix_xml = sheet_xml[: sd_start + keep_end_in_body]
            suffix_xml = sheet_xml[sd_close:]
        elif m_sd_empty:
            prefix_xml = sheet_xml[: m_sd_empty.start()] + "<sheetData>"
            suffix_xml = "</sheetData>" + sheet_xml[m_sd_empty.end() :]
        else:
            raise RuntimeError(f"模板 {sheet_path} 结构异常：未找到 <sheetData>。")

        # 2. 准备 sharedStrings：保留模板所有既有 <si>（多工作表绝对安全！），仅追加新字符串
        kept_si_xmls: list[str] = []
        existing_plain_map: dict[str, int] = {}
        new_strings: list[str] = []
        new_str_to_idx: dict[str, int] = {}
        if has_ss:
            kept_si_xmls = re.findall(r"<si\b[^>]*>.*?</si>", ss_xml, re.S)
            for idx_i, raw_si in enumerate(kept_si_xmls):
                m_plain = re.match(r'^<si><t(?:\s+xml:space="preserve")?>(.*?)</t></si>$', raw_si, re.S)
                if m_plain:
                    # 反转义用于复用索引
                    try:
                        txt_val = ET.fromstring(raw_si).findtext("t") or ""
                    except Exception:
                        txt_val = ""
                    if txt_val and txt_val not in existing_plain_map:
                        existing_plain_map[txt_val] = idx_i

        def alloc_shared_string(text: str) -> int:
            if text in existing_plain_map:
                return existing_plain_map[text]
            if text not in new_str_to_idx:
                new_str_to_idx[text] = len(kept_si_xmls) + len(new_strings)
                new_strings.append(text)
            return new_str_to_idx[text]

        # 3. 构造新数据行 (data_start_row .. data_start_row + N - 1)
        data_rows_xml = []
        ht_attr = f' ht="{row_height}"' if row_height else ""
        spans_attr = f' spans="1:{max_col_idx}"'

        for row_offset, rec in enumerate(records):
            rnum = data_start_row + row_offset
            cells = []
            # 将该行要写的所有列（含模板样式空单元格）按列升序输出
            target_cols = sorted(
                set([c for c, _ in dedup_cols] + list(row_style_map.keys())),
                key=col_to_idx,
            )
            col_to_field = {c: f for c, f in dedup_cols}
            for col in target_cols:
                field = col_to_field.get(col)
                val = rec.get(field) if field else None
                sid = row_style_map.get(col)
                s_attr = f' s="{sid}"' if sid is not None else ""
                if val is None or val == "":
                    if sid is not None:
                        cells.append(f'<c r="{col}{rnum}"{s_attr}/>')
                    continue
                if field and _is_numeric_field(field):
                    cells.append(f'<c r="{col}{rnum}"{s_attr}><v>{int(round(float(val)))}</v></c>')
                else:
                    text = str(val)
                    if has_ss:
                        idx = alloc_shared_string(text)
                        cells.append(f'<c r="{col}{rnum}"{s_attr} t="s"><v>{idx}</v></c>')
                    else:
                        preserve = ' xml:space="preserve"' if (text.startswith(" ") or text.endswith(" ")) else ""
                        cells.append(
                            f'<c r="{col}{rnum}"{s_attr} t="inlineStr"><is><t{preserve}>{xml_escape(text)}</t></is></c>'
                        )
            data_rows_xml.append(f'<row r="{rnum}"{ht_attr}{spans_attr}>' + "".join(cells) + "</row>")

        last_row = max(data_start_row - 1, data_start_row + len(records) - 1)
        new_sheet_xml = prefix_xml + "".join(data_rows_xml) + suffix_xml
        dim_ref = f"A1:{idx_to_col(max_col_idx)}{last_row}"
        new_sheet_xml = re.sub(
            r'<dimension\s+ref="[^"]*"\s*/>',
            f'<dimension ref="{dim_ref}"/>',
            new_sheet_xml,
            count=1,
        )

        # 4. 重拼 sharedStrings.xml（若模板使用 sharedStrings）
        replacements: dict[str, bytes] = {sheet_path: new_sheet_xml.encode("utf-8")}
        if has_ss:
            total_unique = len(kept_si_xmls) + len(new_strings)
            # 统计全部工作表的 sharedString 引用总数
            total_refs = 0
            for name in zin.namelist():
                if re.match(r"^xl/worksheets/sheet\d+\.xml$", name):
                    xml_bytes = replacements.get(name, zin.read(name))
                    s_parsed = ET.fromstring(xml_bytes)
                    total_refs += len(s_parsed.findall(".//a:c[@t='s']", ns_a))
            appended_si_xmls = [
                f'<si><t xml:space="preserve">{xml_escape(s)}</t></si>' if (s.startswith(" ") or s.endswith(" "))
                else f"<si><t>{xml_escape(s)}</t></si>"
                for s in new_strings
            ]
            m_sst_open = re.match(r"^(.*?<sst\b[^>]*>)", ss_xml, re.S)
            if not m_sst_open:
                raise RuntimeError("sharedStrings.xml 头部异常。")
            sst_head = m_sst_open.group(1)
            if 'count="' in sst_head:
                sst_head = re.sub(r'count="\d+"', f'count="{total_refs}"', sst_head)
            if 'uniqueCount="' in sst_head:
                sst_head = re.sub(r'uniqueCount="\d+"', f'uniqueCount="{total_unique}"', sst_head)
            new_ss_xml = sst_head + "".join(kept_si_xmls) + "".join(appended_si_xmls) + "</sst>"
            replacements["xl/sharedStrings.xml"] = new_ss_xml.encode("utf-8")

        # 5. 写出新 .xlsx（除目标 sheet 与 sharedStrings 外所有字节原封不动复制）
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with ZipFile(out_path, "w") as zout:
            zout.comment = zin.comment
            for entry in zin.infolist():
                data = replacements.get(entry.filename, zin.read(entry.filename))
                zout.writestr(copy(entry), data)

    verify_written_xlsx(out_path, len(records), template_path, sheet_path, data_start_row, orig_dvs_count)


def verify_written_xlsx(
    xlsx_path: Path,
    expected_data_rows: int,
    template_path: Path,
    sheet_path: str = "xl/worksheets/sheet1.xml",
    data_start_row: int = 4,
    expected_dv_count: int | None = None,
):
    with ZipFile(xlsx_path) as z, ZipFile(template_path) as zt:
        assert z.testzip() is None, "输出 .xlsx ZIP 完整性校验失败！"
        assert z.namelist() == zt.namelist(), "输出 .xlsx 内部文件清单与模板不一致！"
        ns = {"a": NS_MAIN}
        sroot = ET.fromstring(z.read(sheet_path))
        rows = sroot.findall(".//a:sheetData/a:row", ns)
        data_rows = [r for r in rows if int(r.attrib.get("r", "0") or 0) >= data_start_row]
        assert len(data_rows) == expected_data_rows, (
            f"数据行数不符：预期 {expected_data_rows}，实际 {len(data_rows)}"
        )
        dvs = sroot.findall(".//a:dataValidation", ns)
        if expected_dv_count is not None:
            assert len(dvs) == expected_dv_count, (
                f"DataValidation 数量变化：预期 {expected_dv_count}，实际 {len(dvs)}"
            )
        if "xl/sharedStrings.xml" in z.namelist():
            ssroot = ET.fromstring(z.read("xl/sharedStrings.xml"))
            ss_len = len(ssroot.findall("a:si", ns))
            for c in sroot.findall(".//a:c[@t='s']", ns):
                v_el = c.find("a:v", ns)
                assert v_el is not None and v_el.text is not None
                idx = int(v_el.text)
                assert 0 <= idx < ss_len, f"越界 sharedString 索引: {idx} (max={ss_len - 1})"
        if "xl/styles.xml" in z.namelist():
            st_root = ET.fromstring(z.read("xl/styles.xml"))
            xf_count = len(st_root.findall(".//a:cellXfs/a:xf", ns))
            if xf_count > 0:
                for c in sroot.findall(".//a:c[@s]", ns):
                    sid = int(c.attrib["s"])
                    assert 0 <= sid < xf_count, f"越界 style 索引: {sid} (cellXfs={xf_count})"


# ============================================================
# 6. 单条/批量任务组装（支持 4 种测序方式 + 宽表/长表展开）
# ============================================================

def _infer_effective_method(spec: dict, tpl_info: dict) -> str:
    explicit = (spec.get("method") or "").strip().lower()
    if explicit and explicit != "auto":
        return explicit

    st = (spec.get("seq_type") or "").strip()
    if st:
        low = st.lower()
        if any(k in low for k in ("全长", "全质粒", "whole")):
            return "whole-plasmid"
        if any(k in low for k in ("一代", "sanger")):
            return "sanger"
        if any(k in low for k in ("插入", "insert")):
            return "insert-3rd"
        return "custom"

    if tpl_info.get("row_layout") == "per_primer":
        return "sanger"

    has_region_or_primer = any(
        spec.get(k) for k in ("feature", "range", "junction", "fwd_primer", "rev_primer")
    )
    if has_region_or_primer:
        return "insert-3rd"
    return "whole-plasmid"


def _primer_origin_label(src: str) -> str:
    mapping = {
        "universal": "通用引物",
        "dna_map": "自带引物",
        "primer_lib": "自带引物",
        "oxk_xlsx": "自带引物",
        "manual_seq": "自带引物",
        "auto_designed": "合成引物",
    }
    return mapping.get(src, src)


def prepare_records(
    spec: dict,
    tpl_info: dict,
    map_dir: Path | None,
    index_xlsx: Path | None,
    primer_xlsx: Path | None,
    vendor_cfg: dict | None = None,
) -> tuple[list[dict], dict]:
    """根据一条送样规格与目标模板元数据，组装 1..K 行记录（宽表 1 行 / 长表每条引物 1 行）与汇报详情。"""
    vendor_cfg = vendor_cfg or {}
    is_sangon = bool(tpl_info.get("is_sangon_kbseq"))
    is_sangon_sanger = bool(tpl_info.get("is_sangon_sanger"))
    dd = tpl_info.get("dropdowns_by_field", {})
    row_layout = tpl_info.get("row_layout", "per_sample")

    method = _infer_effective_method(spec, tpl_info)
    explicit_seq_type = spec.get("seq_type") or vendor_cfg.get("default_seq_type")
    seq_type = pick_dropdown_seq_type(method, dd.get("seq_type"), explicit_seq_type, is_sangon)

    raw_sample_type = spec.get("sample_type") or vendor_cfg.get("default_sample_type") or DEFAULT_SAMPLE_TYPE
    sample_type = align_value_to_dropdown("sample_type", raw_sample_type, dd.get("sample_type"))

    mode = (spec.get("mode") or ("auto" if method == "sanger" else "both")).lower()
    primer_source = (spec.get("primer_source") or "auto").lower()
    min_offset = int(spec.get("min_offset", 40 if method == "sanger" else 30))
    max_offset = int(spec.get("max_offset", 130 if method == "sanger" else 120))
    read_len = int(spec.get("read_len", 800))
    overlap = int(spec.get("overlap", 180))
    include_primer_seq = bool(spec.get("include_primer_seq", False))

    # 纯 PCR 产物直接给参考序列（不依赖 .dna 图谱）
    if not spec.get("plasmid") and spec.get("ref_seq"):
        ref_seq = clean_dna(spec["ref_seq"])
        sample_name = (spec.get("sample_name") or "").strip()
        if not sample_name:
            raise ValueError("直接提交 PCR 参考序列时必须指定样品名称（--sample / sample_name）。")
        target_len = int(spec.get("target_len") or len(ref_seq))
        plasmid_len = int(spec.get("plasmid_len") or len(ref_seq))
        rec = {
            "seq_type": seq_type,
            "sample_name": sample_name,
            "sample_code": spec.get("sample_code"),
            "sample_type": sample_type,
            "vector_name": spec.get("vector_name"),
            "ref_seq": ref_seq,
            "resistance": align_value_to_dropdown("resistance", spec.get("resistance"), dd.get("resistance")),
            "target_len": target_len,
            "plasmid_len": plasmid_len,
            "note": spec.get("note"),
            "fwd_primer": clean_dna(spec.get("fwd_primer", "")) or None,
            "rev_primer": clean_dna(spec.get("rev_primer", "")) or None,
            "primer_name": spec.get("primer_name"),
            "primer_seq": clean_dna(spec.get("fwd_primer", "")) or clean_dna(spec.get("rev_primer", "")) or None,
            "conc": spec.get("conc"),
        }
        return [rec], {"method": method, "mode": "pcr_direct", "sample_name": sample_name, "target_len": target_len}

    dna_path = resolve_plasmid_file(spec["plasmid"], map_dir)
    dna_info = parse_dna_file(dna_path)
    lib_pool = load_primer_library(primer_xlsx)
    # 动态加载当前模板（及内置生工 Sanger 模板）中的 200+ 官方通用引物表，优先使用当前模板自身引物名
    tpl_univ = load_template_universal_primers(Path(tpl_info["template_path"]))
    if not tpl_univ and default_sanger_template_path().is_file():
        tpl_univ = load_template_universal_primers(default_sanger_template_path())
    univ_pool = tpl_univ + [
        u for u in UNIVERSAL_PRIMERS
        if clean_dna(u["sequence"]) not in {clean_dna(x["sequence"]) for x in tpl_univ}
    ]
    # 优先级：Sanger 优先通用免费引物 → 图谱内嵌 → 本地引物库；三代 KBSeq 优先图谱内嵌 → 本地引物库 → 通用引物
    if method == "sanger":
        primer_pool = univ_pool + dna_info["primers"] + lib_pool
    else:
        primer_pool = dna_info["primers"] + lib_pool + univ_pool

    sample_name = (spec.get("sample_name") or "").strip()
    if not sample_name:
        m = re.match(r"^([a-zA-Z]+\d+)", dna_path.stem)
        sample_name = m.group(1) if m else dna_path.stem
    vector_name = (spec.get("vector_name") or dna_info["name"]).strip()

    resistance = spec.get("resistance")
    if resistance:
        resistance = normalize_resistance(resistance)
    elif sample_type and any(k in sample_type.lower() for k in ("菌", "strain", "glycerol", "bacteria")):
        resistance = (
            lookup_resistance_from_index(spec["plasmid"], index_xlsx)
            or lookup_resistance_from_index(sample_name, index_xlsx)
            or infer_resistance_from_features(dna_info)
        )
    resistance = align_value_to_dropdown("resistance", resistance, dd.get("resistance"))

    target = resolve_target_region(
        dna_info,
        spec.get("feature"),
        spec.get("range"),
        spec.get("junction"),
        spec.get("target_len"),
    )

    planned_primers: list[dict] = []
    fwd_info = None
    rev_info = None

    if method == "whole-plasmid" or mode == "none":
        # 免引物测序（全质粒三代全长）
        pass
    elif method == "sanger":
        planned_primers = plan_sanger_primers(
            dna_info=dna_info,
            primer_pool=primer_pool,
            target=target,
            mode=mode,
            primer_source=primer_source,
            min_offset=min_offset,
            max_offset=max_offset,
            read_len=read_len,
            overlap=overlap,
            explicit_fwd=spec.get("fwd_primer"),
            explicit_rev=spec.get("rev_primer"),
        )
        for p in planned_primers:
            if p["strand"] == "+" and fwd_info is None:
                fwd_info = p
            elif p["strand"] == "-" and rev_info is None:
                rev_info = p
    elif method == "insert-3rd" or (method == "custom" and mode != "none" and (target or spec.get("fwd_primer") or spec.get("rev_primer"))):
        need_f = mode in ("both", "forward", "auto")
        need_r = mode in ("both", "reverse", "auto")

        if need_f and spec.get("fwd_primer"):
            fwd_info = lookup_named_primer(spec["fwd_primer"], dna_info, primer_pool, "+")
        if need_r and spec.get("rev_primer"):
            rev_info = lookup_named_primer(spec["rev_primer"], dna_info, primer_pool, "-")

        if (need_f and fwd_info is None) or (need_r and rev_info is None):
            if target is None:
                raise ValueError(
                    f"样品 '{sample_name}' 需要自动选择/设计引物，但未指定 --feature / --range / --junction 目标区域。"
                )

        def get_cands(strand: str) -> list[dict]:
            cands = []
            if primer_source in ("auto", "existing"):
                cands = find_existing_flanking_primers(dna_info, primer_pool, target, strand, min_offset, max_offset)
            if not cands and primer_source in ("auto", "design"):
                cands = design_flanking_primers(dna_info, target, strand, min_offset, max_offset)
            if not cands:
                raise RuntimeError(
                    f"质粒 {dna_info['name']} 目标区 {target['label']} 未找到可用的 {strand} 链侧翼引物（source={primer_source}）。"
                )
            return cands

        if need_f and need_r and fwd_info is None and rev_info is None:
            fwd_info, rev_info = pick_best_pair(get_cands("+"), get_cands("-"))
        else:
            if need_f and fwd_info is None:
                fwd_info = get_cands("+")[0]
            if need_r and rev_info is None:
                rev_info = get_cands("-")[0]

        if fwd_info:
            f_copy = dict(fwd_info)
            f_copy["role"] = "F1"
            planned_primers.append(f_copy)
        if rev_info:
            r_copy = dict(rev_info)
            r_copy["role"] = "R1"
            planned_primers.append(r_copy)

    # 计算目标总长度
    if spec.get("target_len"):
        target_len = int(spec["target_len"])
    elif method == "whole-plasmid":
        target_len = dna_info["length"]
    elif target is not None:
        target_len = int(target["length"])
    elif fwd_info and rev_info:
        target_len = circular_distance(fwd_info["start"], rev_info["end"], dna_info["length"]) + 1
    else:
        target_len = dna_info["length"]

    ref_seq = clean_dna(spec.get("ref_seq", "")) or None
    if sample_type and "pcr" in sample_type.lower() and not ref_seq:
        if target is not None:
            ref_seq = extract_subseq(dna_info["sequence"], dna_info["circular"], target["start"], target["end"])
        else:
            ref_seq = dna_info["sequence"]

    # 计算 Sanger 测序要求字段（单向 / 双向 / 测通 / 多向）
    raw_seq_req = spec.get("seq_req")
    if not raw_seq_req:
        if len(planned_primers) <= 1:
            raw_seq_req = "单向"
        elif len(planned_primers) == 2:
            raw_seq_req = "双向"
        else:
            raw_seq_req = "多向"
    seq_req_val = align_value_to_dropdown("seq_req", raw_seq_req, dd.get("seq_req"))

    base_rec = {
        "seq_type": seq_type,
        "seq_req": seq_req_val,
        "sample_name": sample_name,
        "sample_code": spec.get("sample_code"),
        "sample_type": sample_type,
        "vector_name": vector_name,
        "ref_seq": ref_seq,
        "resistance": resistance or None,
        "frag_len_min": target_len,
        "frag_len_max": target_len,
        "target_len": None if (is_sangon_sanger and method == "sanger") else target_len,
        "plasmid_len": dna_info["length"],
        "note": spec.get("note"),
        "conc": spec.get("conc"),
    }

    records: list[dict] = []
    if row_layout == "per_primer" and planned_primers:
        for pr in planned_primers:
            r = dict(base_rec)
            psrc_aligned = align_value_to_dropdown(
                "primer_source", _primer_origin_label(pr["source"]), dd.get("primer_source")
            )
            r["primer_name"] = pr["name"]
            r["primer_source"] = psrc_aligned
            # 生工 Sanger 官方规范：通用引物序列列留空，合成引物序列列必填，自带引物默认留空（加 --include-primer-seq 可填）
            if is_sangon_sanger and method == "sanger":
                if pr["source"] == "auto_designed" or include_primer_seq:
                    r["primer_seq"] = pr["sequence"]
                else:
                    r["primer_seq"] = None
                r["fwd_primer"] = None
                r["rev_primer"] = None
            else:
                r["primer_seq"] = None if (pr["source"] == "universal" and not include_primer_seq and "primer_name" in tpl_info["column_map"]) else pr["sequence"]
                r["fwd_primer"] = pr["sequence"] if pr["strand"] == "+" else None
                r["rev_primer"] = pr["sequence"] if pr["strand"] == "-" else None
            records.append(r)
    else:
        # 宽表（每样一行）：若 Sanger 步移超过 2 条引物，前两条填第一行，其余步移引物自动续行不丢失
        if len(planned_primers) > 2:
            # 拆成 (F1, R1) 首行 + 其余步移引物逐行
            f_list = [p for p in planned_primers if p["strand"] == "+"]
            r_list = [p for p in planned_primers if p["strand"] == "-"]
            row_count = max(len(f_list), len(r_list))
            for idx_r in range(row_count):
                r = dict(base_rec)
                if idx_r > 0:
                    r["sample_name"] = f"{sample_name}_w{idx_r + 1}"
                fp = f_list[idx_r] if idx_r < len(f_list) else None
                rp = r_list[idx_r] if idx_r < len(r_list) else None
                r["fwd_primer"] = fp["sequence"] if fp else None
                r["rev_primer"] = rp["sequence"] if rp else None
                r["primer_name"] = ", ".join(p["name"] for p in (fp, rp) if p) or None
                r["primer_seq"] = (fp or rp)["sequence"] if (fp or rp) else None
                records.append(r)
        else:
            r = dict(base_rec)
            r["fwd_primer"] = fwd_info["sequence"] if fwd_info else None
            r["rev_primer"] = rev_info["sequence"] if rev_info else None
            r["primer_name"] = ", ".join(p["name"] for p in planned_primers) or None
            r["primer_seq"] = planned_primers[0]["sequence"] if planned_primers else None
            if planned_primers:
                r["primer_source"] = align_value_to_dropdown(
                    "primer_source", _primer_origin_label(planned_primers[0]["source"]), dd.get("primer_source")
                )
            records.append(r)

    amplicon_span = None
    if fwd_info and rev_info:
        amplicon_span = circular_distance(fwd_info["start"], rev_info["end"], dna_info["length"]) + 1

    detail = {
        "sample_name": sample_name,
        "method": method,
        "seq_type_filled": seq_type,
        "sample_type_filled": sample_type,
        "row_layout": row_layout,
        "rows_generated": len(records),
        "dna_file": Path(dna_info["path"]).name,
        "plasmid_len": dna_info["length"],
        "circular": dna_info["circular"],
        "resistance": resistance or None,
        "target_region": target,
        "target_len_filled": target_len,
        "fwd_primer": fwd_info,
        "rev_primer": rev_info,
        "primers": planned_primers,
        "primer_to_primer_bp": amplicon_span,
    }
    return records, detail


# ============================================================
# 7. 本地配置寻根（兼容 sequencing-order-local.json 与旧 sangon-kbseq-local.json）
# ============================================================

def default_template_path() -> Path:
    return Path(__file__).resolve().parent / "templates" / "sangon_kbseq_template.xlsx"


def default_sanger_template_path() -> Path:
    return Path(__file__).resolve().parent / "templates" / "sangon_sanger_template.xlsx"


def _hub_parent_dir() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "AGENTS.md").is_file():
            return parent.parent
    parents = here.parents
    if len(parents) > 4:
        return parents[4]
    return Path.cwd()


def default_local_config_path() -> Path:
    """默认本机配置文件位置：
    1. 环境变量 SEQUENCING_ORDER_CONFIG / SANGON_KBSEQ_CONFIG 优先；
    2. 与 agent-hub/ 同级的 sequencing-order-local.json；
    3. 若不存在但存在旧版 sangon-kbseq-local.json，则无缝回退读取旧配置。
    """
    for env_key in ("SEQUENCING_ORDER_CONFIG", "SANGON_KBSEQ_CONFIG"):
        env_cfg = os.environ.get(env_key)
        if env_cfg:
            return Path(env_cfg)
    hub_parent = _hub_parent_dir()
    new_cfg = hub_parent / "sequencing-order-local.json"
    old_cfg = hub_parent / "sangon-kbseq-local.json"
    if new_cfg.is_file():
        return new_cfg
    if old_cfg.is_file():
        return old_cfg
    return new_cfg


def load_local_config(config_arg: str | None) -> tuple[dict, Path]:
    cfg_path = Path(config_arg) if config_arg else default_local_config_path()
    if cfg_path.is_file():
        return json.loads(cfg_path.read_text(encoding="utf-8-sig")), cfg_path
    return {}, cfg_path


def resolve_runtime_paths(args) -> dict:
    cfg, cfg_path = load_local_config(getattr(args, "config", None))
    profiles = cfg.get("profiles", {})
    prof = {}
    pname = getattr(args, "profile", None) or cfg.get("default_profile")
    if pname and pname in profiles:
        prof = profiles[pname]
    elif profiles:
        prof = next(iter(profiles.values()))

    vendors = cfg.get("vendors", {})
    vendor_name = getattr(args, "vendor", None) or prof.get("default_vendor") or cfg.get("default_vendor") or "sangon"
    vendor_cfg = vendors.get(vendor_name, {}) if isinstance(vendors, dict) else {}

    map_dir = Path(args.map_dir) if getattr(args, "map_dir", None) else (Path(prof["map_dir"]) if prof.get("map_dir") else None)
    index_xlsx = Path(args.index) if getattr(args, "index", None) else (Path(prof["index_xlsx"]) if prof.get("index_xlsx") else None)
    primer_arg = getattr(args, "primers", None) or getattr(args, "oxk", None)
    primer_cfg = prof.get("primer_xlsx") or prof.get("oxk_xlsx")
    primer_xlsx = Path(primer_arg) if primer_arg else (Path(primer_cfg) if primer_cfg else None)
    output_dir = Path(prof["output_dir"]) if prof.get("output_dir") else None
    owner_name = prof.get("owner_name", "")

    return {
        "map_dir": map_dir,
        "index_xlsx": index_xlsx,
        "primer_xlsx": primer_xlsx,
        "output_dir": output_dir,
        "owner_name": owner_name,
        "vendor_name": vendor_name,
        "vendor_cfg": vendor_cfg,
        "vendors": vendors,
        "config_path": str(cfg_path) if cfg_path.is_file() else None,
        "config_target_path": cfg_path,
        "raw_cfg": cfg,
    }


# ============================================================
# 8. CLI 命令实现
# ============================================================

def cmd_inspect(args):
    rp = resolve_runtime_paths(args)
    dna_path = resolve_plasmid_file(args.plasmid, rp["map_dir"])
    info = parse_dna_file(dna_path)
    res_idx = lookup_resistance_from_index(args.plasmid, rp["index_xlsx"])
    res_feat = infer_resistance_from_features(info)

    print(f"质粒图谱: {info['path']}")
    print(f"长度/拓扑: {info['length']} bp ({'环状 circular' if info['circular'] else '线性 linear'})")
    print(f"推断抗性: {res_idx or res_feat or '未知'} (索引表={res_idx or '-'}, 图谱Feature={res_feat or '-'})")

    print(f"\n--- Features ({len(info['features'])}) ---")
    for i, f in enumerate(info["features"], 1):
        d = "+" if f["direction"] == "1" else ("-" if f["direction"] == "2" else ".")
        print(f"  {i:2d}. {f['name']:28s} | {f['start']:6d}..{f['end']:<6d} ({f['length']:5d} bp) [{d}] {f['type']}")

    print(f"\n--- 图谱内嵌引物 ({len(info['primers'])}) ---")
    for pr in info["primers"]:
        hits = find_all_hits(info["sequence"], info["circular"], pr["sequence"])
        hit_str = ", ".join(f"{h['strand']}:{h['start']}..{h['end']}" for h in hits) or "无精确匹配"
        print(f"  - {pr['name']:28s} | {pr['sequence']} ({len(pr['sequence'])} nt) -> {hit_str}")

    tpl_univ = load_template_universal_primers(default_sanger_template_path()) if default_sanger_template_path().is_file() else []
    univ_all = tpl_univ + [
        u for u in UNIVERSAL_PRIMERS
        if clean_dna(u["sequence"]) not in {clean_dna(x["sequence"]) for x in tpl_univ}
    ]
    univ_hits = []
    for pr in univ_all:
        hits = find_all_hits(info["sequence"], info["circular"], pr["sequence"])
        if hits:
            univ_hits.append((pr, hits))
    print(f"\n--- 通用测序引物精确匹配 ({len(univ_hits)} / 库共 {len(univ_all)} 条) ---")
    for pr, hits in univ_hits:
        hit_str = ", ".join(f"{h['strand']}:{h['start']}..{h['end']}" for h in hits)
        print(f"  - {pr['name']:18s} | {pr['sequence']} -> {hit_str}")

    if rp["primer_xlsx"] and rp["primer_xlsx"].is_file():
        lib_hits = []
        for pr in load_primer_library(rp["primer_xlsx"]):
            hits = find_all_hits(info["sequence"], info["circular"], pr["sequence"])
            if hits:
                lib_hits.append((pr, hits))
        print(f"\n--- 本地引物库精确匹配 ({len(lib_hits)}) ---")
        for pr, hits in lib_hits:
            hit_str = ", ".join(f"{h['strand']}:{h['start']}..{h['end']}" for h in hits)
            print(f"  - {pr['name']:36s} | {pr['sequence']} -> {hit_str}")


def _parse_column_map_arg(raw: str | None) -> dict[str, str] | None:
    if not raw:
        return None
    p = Path(raw)
    text = p.read_text(encoding="utf-8-sig") if p.is_file() else raw
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("--column-map 须为 JSON 对象（例如 '{\"sample_name\":\"A\",\"primer_seq\":\"D\"}'）")
    return {str(k): str(v).upper() for k, v in data.items() if v}


def cmd_inspect_template(args):
    # inspect-template
    rp = resolve_runtime_paths(args)
    if args.template:
        tpl_path = Path(args.template)
        vcfg = {}
    elif args.vendor and args.vendor not in ("sangon", "sangon-sanger", "sangon-kbseq"):
        vcfg = rp["vendors"].get(args.vendor, {})
        if not vcfg.get("template_path"):
            raise SystemExit(f"未在本地配置中找到已登记的测序公司 '{args.vendor}'，请先用 --template 传入空白模板或运行 save-vendor 登记。")
        tpl_path = Path(vcfg["template_path"])
    elif args.vendor == "sangon-sanger":
        tpl_path = default_sanger_template_path()
        vcfg = {}
    else:
        tpl_path = default_template_path()
        vcfg = {}

    cmap_override = _parse_column_map_arg(args.column_map) or vcfg.get("column_map")
    info = inspect_xlsx_template(
        tpl_path,
        sheet_selector=args.sheet or vcfg.get("sheet"),
        header_row_override=args.header_row or vcfg.get("header_row"),
        data_start_override=args.start_row or vcfg.get("data_start_row"),
        column_map_override=cmap_override,
        row_layout_override=args.row_layout or vcfg.get("row_layout"),
    )
    if args.format == "text":
        print(f"模板路径: {info['template_path']}")
        print(f"工作表: {info['selected_sheet']}（全部: {', '.join(info['sheets'])}）")
        print(f"表头行: 第 {info['header_row']} 行 | 数据起始行: 第 {info['data_start_row']} 行 | 布局: {info['row_layout']}")
        tpl_kind = (
            "生工官方 KBSeq 三代模板"
            if info["is_sangon_kbseq"]
            else ("生工官方 Sanger 一代模板（含内置通用引物表）" if info.get("is_sangon_sanger") else "通用第三方模板")
        )
        print(f"模板类型: {tpl_kind}")
        print("\n--- 列映射 ---")
        for c in info["columns"]:
            dd_str = f"  下拉={info['dropdowns_by_col'][c['col']]}" if c["col"] in info["dropdowns_by_col"] else ""
            print(f"  {c['col']:3s} | {c['header']:24s} -> {c['inferred_field'] or '(未映射)'}{dd_str}")
        if info["existing_data_rows"]:
            print(f"\n⚠️ 模板数据区已有非空行: {info['existing_data_rows']}（填表时将自动清理替换为新样本）")
    else:
        print(json.dumps(info, ensure_ascii=False, indent=2))


def cmd_methods(args):
    rp = resolve_runtime_paths(args)
    tpl_path = None
    vcfg = {}
    if args.template:
        tpl_path = Path(args.template)
    elif args.vendor == "sangon-sanger":
        tpl_path = default_sanger_template_path()
    elif args.vendor and args.vendor not in ("sangon", "sangon-kbseq"):
        vcfg = rp["vendors"].get(args.vendor, {})
        if vcfg.get("template_path"):
            tpl_path = Path(vcfg["template_path"])
    else:
        tpl_path = default_template_path()

    tpl_info = inspect_xlsx_template(
        tpl_path,
        sheet_selector=vcfg.get("sheet"),
        header_row_override=vcfg.get("header_row"),
        data_start_override=vcfg.get("data_start_row"),
        column_map_override=vcfg.get("column_map"),
        row_layout_override=vcfg.get("row_layout"),
    ) if tpl_path and tpl_path.is_file() else None

    sanger_info = inspect_xlsx_template(default_sanger_template_path()) if default_sanger_template_path().is_file() else None

    out = {
        "methods": METHOD_CATALOG,
        "template_dropdown_seq_types": (tpl_info["dropdowns_by_field"].get("seq_type", []) if tpl_info else []),
        "template_dropdown_sample_types": (tpl_info["dropdowns_by_field"].get("sample_type", []) if tpl_info else []),
        "sanger_dropdown_seq_reqs": (sanger_info["dropdowns_by_field"].get("seq_req", []) if sanger_info else []),
        "sanger_dropdown_primer_sources": (sanger_info["dropdowns_by_field"].get("primer_source", []) if sanger_info else []),
        "template_row_layout": tpl_info["row_layout"] if tpl_info else None,
        "registered_vendors": [
            "sangon (内置生工 KBSeq 三代 + Sanger 一代双空白官方模板)",
        ] + sorted(rp["vendors"].keys()),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_save_vendor(args):
    rp = resolve_runtime_paths(args)
    tpl_path = Path(args.template).resolve()
    cmap_override = _parse_column_map_arg(args.column_map)
    info = inspect_xlsx_template(
        tpl_path,
        sheet_selector=args.sheet,
        header_row_override=args.header_row,
        data_start_override=args.start_row,
        column_map_override=cmap_override,
        row_layout_override=args.row_layout,
    )

    cfg = dict(rp["raw_cfg"]) if isinstance(rp["raw_cfg"], dict) else {}
    vendors = dict(cfg.get("vendors", {}))
    vendors[args.name] = {
        "template_path": str(tpl_path),
        "sheet": info["selected_sheet"],
        "header_row": info["header_row"],
        "data_start_row": info["data_start_row"],
        "row_layout": info["row_layout"],
        "column_map": info["column_map"],
        "default_seq_type": args.default_seq_type,
        "default_sample_type": args.default_sample_type,
        "note_max_len": args.note_max_len,
        "filename_tag": args.filename_tag or f"{args.name}-测序样本登记表",
    }
    cfg["vendors"] = vendors
    if args.set_default:
        cfg["default_vendor"] = args.name

    target_cfg = rp["config_target_path"]
    target_cfg.parent.mkdir(parents=True, exist_ok=True)
    target_cfg.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "ok": True,
        "config_path": str(target_cfg),
        "vendor": args.name,
        "saved": vendors[args.name],
        "dropdowns_by_field": info["dropdowns_by_field"],
    }, ensure_ascii=False, indent=2))


def cmd_fill(args):
    rp = resolve_runtime_paths(args)
    vendor_name = rp["vendor_name"]
    vcfg = rp["vendor_cfg"] if not args.template else {}

    # 若使用内置生工厂商：按测序方式自动在生工 Sanger 一代模板与 KBSeq 三代模板间切换
    wants_sanger = (
        vendor_name == "sangon-sanger"
        or args.method == "sanger"
        or (args.seq_type and any(k in args.seq_type.lower() for k in ("sanger", "一代")))
    )
    if args.template:
        tpl_path = Path(args.template)
        filename_tag = f"{tpl_path.stem}-已填"
    elif vendor_name in ("sangon", "sangon-kbseq", "sangon-sanger"):
        if wants_sanger and default_sanger_template_path().is_file():
            tpl_path = default_sanger_template_path()
            filename_tag = "生工Sanger测序样本登记表"
        else:
            tpl_path = default_template_path()
            filename_tag = "生工KBSeq测序样本登记表"
    elif vcfg.get("template_path"):
        tpl_path = Path(vcfg["template_path"])
        filename_tag = vcfg.get("filename_tag") or f"{vendor_name}-测序样本登记表"
    else:
        raise SystemExit(
            f"未找到测序公司 '{vendor_name}' 的已登记模板。请先通过 --template <空白模板.xlsx> 传入或用 save-vendor 登记。"
        )

    cmap_override = _parse_column_map_arg(args.column_map) or vcfg.get("column_map")
    tpl_info = inspect_xlsx_template(
        tpl_path,
        sheet_selector=args.sheet or vcfg.get("sheet"),
        header_row_override=args.header_row or vcfg.get("header_row"),
        data_start_override=args.start_row or vcfg.get("data_start_row"),
        column_map_override=cmap_override,
        row_layout_override=args.row_layout or vcfg.get("row_layout"),
    )

    if args.batch:
        specs = json.loads(Path(args.batch).read_text(encoding="utf-8-sig"))
        if isinstance(specs, dict) and "samples" in specs:
            specs = specs["samples"]
        # 允许 CLI 参数作为批量条目的兜底默认值
        for sp in specs:
            if args.method and args.method != "auto" and not sp.get("method"):
                sp["method"] = args.method
            if args.seq_type and not sp.get("seq_type"):
                sp["seq_type"] = args.seq_type
            if args.sample_type and not sp.get("sample_type"):
                sp["sample_type"] = args.sample_type
            if args.mode and not sp.get("mode"):
                sp["mode"] = args.mode
    else:
        if not args.plasmid and not args.ref_seq:
            raise SystemExit("请指定 --plasmid（或 --batch 批量 JSON 文件）。")
        specs = [{
            "plasmid": args.plasmid,
            "sample_name": args.sample,
            "method": args.method,
            "seq_type": args.seq_type,
            "seq_req": args.seq_req,
            "sample_type": args.sample_type,
            "sample_code": args.sample_code,
            "vector_name": args.vector_name,
            "resistance": args.resistance,
            "feature": args.feature,
            "range": args.range,
            "junction": args.junction,
            "target_len": args.target_len,
            "mode": args.mode,
            "primer_source": args.primer_source,
            "include_primer_seq": args.include_primer_seq,
            "fwd_primer": args.fwd_primer,
            "rev_primer": args.rev_primer,
            "ref_seq": args.ref_seq,
            "note": args.note,
            "conc": args.conc,
            "min_offset": args.min_offset if args.min_offset is not None else (40 if args.method == "sanger" else 30),
            "max_offset": args.max_offset if args.max_offset is not None else (130 if args.method == "sanger" else 120),
            "read_len": args.read_len,
            "overlap": args.overlap,
        }]

    all_records: list[dict] = []
    details: list[dict] = []
    for sp in specs:
        recs, det = prepare_records(
            sp, tpl_info, rp["map_dir"], rp["index_xlsx"], rp["primer_xlsx"], vendor_cfg=vcfg
        )
        all_records.extend(recs)
        details.append(det)

    if args.output:
        out_path = Path(args.output)
    elif rp["output_dir"]:
        date_str = args.date or datetime.now().strftime("%Y%m%d")
        owner = f"-{rp['owner_name']}" if rp["owner_name"] else ""
        out_path = rp["output_dir"] / f"{date_str}{owner}-{filename_tag}.xlsx"
    else:
        raise SystemExit("请指定 -o/--output 输出路径，或在本机 sequencing-order-local.json 中配置 output_dir。")

    note_max = args.note_max_len if args.note_max_len is not None else vcfg.get("note_max_len")
    write_xlsx_from_template(tpl_path, out_path, all_records, tpl_info, overwrite=args.overwrite, note_max_len=note_max)

    summary = {
        "ok": True,
        "vendor": vendor_name if not args.template else "custom_template",
        "template": str(tpl_path),
        "sheet": tpl_info["selected_sheet"],
        "row_layout": tpl_info["row_layout"],
        "output": str(out_path),
        "sample_count": len(specs),
        "row_count": len(all_records),
        "samples": details,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="通用测序送样登记表自动填表工具（内置生工空白模板 + 支持任意测序公司模板 + 三代全长/插入/一代Sanger步移）"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # inspect
    p_ins = sub.add_parser("inspect", help="查看质粒 .dna/.gb/.fasta 图谱长度、Features、通用/内嵌/引物库匹配与抗性")
    p_ins.add_argument("--plasmid", required=True, help="质粒编号（如 pDemo1）或 .dna/.gb/.fasta 文件路径")
    p_ins.add_argument("--config", default=None, help="本机配置文件路径（默认自动寻根 sequencing-order-local.json）")
    p_ins.add_argument("--profile", default=None, help="配置文件中的课题 profile 名")
    p_ins.add_argument("--map-dir", default=None, help="载体图谱根目录（覆盖配置）")
    p_ins.add_argument("--index", default=None, help="质粒抗性表 .xlsx 路径（覆盖配置）")
    p_ins.add_argument("--primers", default=None, help="本地引物库 .xlsx 路径（覆盖配置）")
    p_ins.add_argument("--oxk", default=None, help=argparse.SUPPRESS)
    p_ins.set_defaults(func=cmd_inspect)

    # inspect-template
    p_tpl = sub.add_parser("inspect-template", help="自动探测生工或任意第三方测序公司空白 .xlsx 模板的列映射与下拉选项")
    p_tpl.add_argument("--template", default=None, help="第三方测序公司空白模板 .xlsx 路径（留空则检查内置生工模板）")
    p_tpl.add_argument("--vendor", default=None, help="已登记的测序公司名称")
    p_tpl.add_argument("--sheet", default=None, help="显式指定工作表名称或序号")
    p_tpl.add_argument("--header-row", type=int, default=None, help="显式指定表头行号（1-based）")
    p_tpl.add_argument("--start-row", type=int, default=None, help="显式指定数据起始行号（1-based）")
    p_tpl.add_argument("--row-layout", choices=["per_sample", "per_primer"], default=None, help="强制宽表或长表布局")
    p_tpl.add_argument("--column-map", default=None, help="JSON 字符串或文件路径覆盖列映射")
    p_tpl.add_argument("--config", default=None, help="本机配置文件路径")
    p_tpl.add_argument("--format", choices=["json", "text"], default="json", help="输出格式（默认 json）")
    p_tpl.set_defaults(func=cmd_inspect_template)

    # methods
    p_m = sub.add_parser("methods", help="列出可选测序方式与当前模板自带的下拉测序类型")
    p_m.add_argument("--template", default=None, help="可选：指定第三方模板查看其下拉测序选项")
    p_m.add_argument("--vendor", default=None, help="可选：指定已登记测序公司名")
    p_m.add_argument("--config", default=None, help="本机配置文件路径")
    p_m.set_defaults(func=cmd_methods)

    # save-vendor
    p_sv = sub.add_parser("save-vendor", help="将第三方测序公司的空白模板一次登记到本地配置，以后直接按 --vendor 复用")
    p_sv.add_argument("--name", required=True, help="厂商代号（如 tsingke / genewiz / biosune）")
    p_sv.add_argument("--template", required=True, help="该公司空白 .xlsx 模板路径")
    p_sv.add_argument("--sheet", default=None, help="工作表名（留空自动识别）")
    p_sv.add_argument("--header-row", type=int, default=None, help="表头行号（留空自动识别）")
    p_sv.add_argument("--start-row", type=int, default=None, help="数据起始行号（留空自动识别）")
    p_sv.add_argument("--row-layout", choices=["per_sample", "per_primer"], default=None, help="行布局（留空自动识别）")
    p_sv.add_argument("--column-map", default=None, help="JSON 覆盖列映射")
    p_sv.add_argument("--default-seq-type", default=None, help="该公司默认测序类型文本")
    p_sv.add_argument("--default-sample-type", default=None, help="该公司默认样品类型文本")
    p_sv.add_argument("--note-max-len", type=int, default=None, help="备注最大字符数限制")
    p_sv.add_argument("--filename-tag", default=None, help="自动输出文件名后缀标签")
    p_sv.add_argument("--set-default", action="store_true", help="设为本机默认测序公司")
    p_sv.add_argument("--config", default=None, help="本机配置文件路径")
    p_sv.set_defaults(func=cmd_save_vendor)

    # fill
    p_fill = sub.add_parser("fill", help="按内置生工模板或任意测序公司模板填写单样本/批量测序登记表")
    p_fill.add_argument("--batch", default=None, help="批量样本 JSON 文件路径（数组或 {\"samples\": [...]}）")
    p_fill.add_argument("--plasmid", default=None, help="质粒编号（如 pDemo1）或 .dna/.gb/.fasta 文件路径")
    p_fill.add_argument("--sample", default=None, help="样品名称（如 pDemo1-1）")
    p_fill.add_argument(
        "--method",
        default="auto",
        choices=["auto", "whole-plasmid", "insert-3rd", "sanger", "custom"],
        help="测序方式：whole-plasmid(三代全质粒免引物)/insert-3rd(三代插入片段)/sanger(一代单向·双向·自动步移)/custom(自定义下拉)/auto",
    )
    p_fill.add_argument("--seq-type", default=None, help="模板下拉中的精确测序类型文本（留空按 --method 与模板下拉自动匹配）")
    p_fill.add_argument("--seq-req", default=None, help="一代 Sanger 测序要求（单向/双向/测通/多向，留空自动按引物数推导）")
    p_fill.add_argument("--sample-type", default=None, help="样品类型（默认 菌株，自动对齐第三方模板下拉如 菌液）")
    p_fill.add_argument("--sample-code", default=None, help="样品编号/管号（可选）")
    p_fill.add_argument("--vector-name", default=None, help="载体/质粒名称（第三方模板含载体列时自动填入）")
    p_fill.add_argument("--resistance", default=None, help="抗性（菌株/菌液默认自动查表或从 .dna 推断，自动对齐模板下拉）")
    p_fill.add_argument("--feature", default=None, help="待测 Feature 名称（多个用逗号分隔，如 GFP,Flag）")
    p_fill.add_argument("--range", default=None, help="待测 1-based 闭区间坐标（如 968-2728）")
    p_fill.add_argument("--junction", default=None, help="待测连接处 FEAT1:FEAT2（配合 --target-len 使用）")
    p_fill.add_argument("--target-len", type=int, default=None, help="目标总长度 bp（留空自动按目标区或全长计算）")
    p_fill.add_argument(
        "--mode",
        default=None,
        choices=["auto", "both", "forward", "reverse", "walking", "none"],
        help="引物模式：both(双向)/forward(单向正向)/reverse(单向反向)/walking(一代长片段步移)/auto/none",
    )
    p_fill.add_argument("--primer-source", default="auto", choices=["auto", "existing", "design"], help="引物来源：auto/existing/design")
    p_fill.add_argument("--include-primer-seq", action="store_true", help="一代 Sanger 时对通用/自带引物也一并填入引物序列列")
    p_fill.add_argument("--fwd-primer", default=None, help="手动指定正向引物名称或序列")
    p_fill.add_argument("--rev-primer", default=None, help="手动指定反向引物名称或序列")
    p_fill.add_argument("--ref-seq", default=None, help="参考序列（PCR 产物必填）")
    p_fill.add_argument("--note", default=None, help="样品说明/备注")
    p_fill.add_argument("--conc", default=None, help="浓度")
    p_fill.add_argument("--min-offset", type=int, default=None, help="侧翼引物距目标边界最小偏移 bp")
    p_fill.add_argument("--max-offset", type=int, default=None, help="侧翼引物距目标边界最大偏移 bp")
    p_fill.add_argument("--read-len", type=int, default=800, help="一代 Sanger 单条测序读长 bp（默认 800）")
    p_fill.add_argument("--overlap", type=int, default=180, help="一代 Sanger 步移相邻反应重叠长度 bp（默认 180）")
    p_fill.add_argument("--vendor", default=None, help="测序公司代号（默认 sangon，或已 save-vendor 登记的公司名）")
    p_fill.add_argument("--template", default=None, help="临时传入任意测序公司空白 .xlsx 模板路径（即插即用）")
    p_fill.add_argument("--sheet", default=None, help="显式指定第三方模板工作表名或序号")
    p_fill.add_argument("--header-row", type=int, default=None, help="显式指定表头行号")
    p_fill.add_argument("--start-row", type=int, default=None, help="显式指定数据起始行号")
    p_fill.add_argument("--row-layout", choices=["per_sample", "per_primer"], default=None, help="强制宽表或长表输出")
    p_fill.add_argument("--column-map", default=None, help="JSON 覆盖列映射")
    p_fill.add_argument("--note-max-len", type=int, default=None, help="备注最大字符数限制")
    p_fill.add_argument("--config", default=None, help="本机配置文件路径")
    p_fill.add_argument("--profile", default=None, help="配置文件中的课题 profile 名")
    p_fill.add_argument("--map-dir", default=None, help="载体图谱根目录（覆盖配置）")
    p_fill.add_argument("--index", default=None, help="质粒抗性索引表 .xlsx 路径（覆盖配置）")
    p_fill.add_argument("--primers", default=None, help="本地引物库 .xlsx 路径（覆盖配置）")
    p_fill.add_argument("--oxk", default=None, help=argparse.SUPPRESS)
    p_fill.add_argument("--date", default=None, help="自动命名日期 YYYYMMDD（默认当天）")
    p_fill.add_argument("-o", "--output", default=None, help="输出 .xlsx 路径（留空按本机配置自动命名）")
    p_fill.add_argument("--overwrite", action="store_true", help="允许覆盖已存在的输出文件")
    p_fill.set_defaults(func=cmd_fill)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
