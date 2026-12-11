#!/usr/bin/env python3
"""
paper-reading 通用 PDF 辅助工具：
1. extract-text : 按页提取 PDF 文字层（UTF-8）
2. render-page  : 将指定页渲染为 PNG（用于查看页内图表位置，默认写入系统临时目录）
3. crop-figure  : 渲染指定页 -> 按比例裁切 Figure -> 自动去白边 -> 缩放到 <=1600px 宽 -> 输出 Base64 JPEG Data URI

跨平台渲染后端优先级：PyMuPDF (fitz) -> pdftoppm -> Windows 内置 Windows.Data.Pdf
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Tuple

if TYPE_CHECKING:
    from PIL import Image


def _require_pil():
    try:
        from PIL import Image
        return Image
    except ImportError as exc:
        raise RuntimeError("图像处理需要 Pillow，请先运行 `pip install pillow`。") from exc


def extract_text(pdf_path: Path, start_page: int = 1, end_page: Optional[int] = None) -> str:
    """按页提取 PDF 文字层，返回带 [Page N] 标记的文本。"""
    pages_out = []

    try:
        import fitz  # PyMuPDF

        doc = fitz.open(str(pdf_path))
        total = len(doc)
        end = min(end_page or total, total)
        for p in range(max(1, start_page), end + 1):
            text = doc[p - 1].get_text("text") or ""
            pages_out.append(f"=== [PDF Page {p}/{total}] ===\n{text.strip()}")
        doc.close()
        return "\n\n".join(pages_out)
    except ImportError:
        pass

    try:
        import pdfplumber

        with pdfplumber.open(str(pdf_path)) as pdf:
            total = len(pdf.pages)
            end = min(end_page or total, total)
            for p in range(max(1, start_page), end + 1):
                text = pdf.pages[p - 1].extract_text() or ""
                pages_out.append(f"=== [PDF Page {p}/{total}] ===\n{text.strip()}")
        return "\n\n".join(pages_out)
    except ImportError:
        pass

    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        total = len(reader.pages)
        end = min(end_page or total, total)
        for p in range(max(1, start_page), end + 1):
            text = reader.pages[p - 1].extract_text() or ""
            pages_out.append(f"=== [PDF Page {p}/{total}] ===\n{text.strip()}")
        return "\n\n".join(pages_out)
    except ImportError:
        raise RuntimeError("未找到可用的 PDF 文字提取库，请安装 pymupdf / pdfplumber / pypdf 之一。")


def _render_with_fitz(pdf_path: Path, page_num: int, dpi: int) -> Image.Image:
    import fitz
    Image = _require_pil()

    doc = fitz.open(str(pdf_path))
    if page_num < 1 or page_num > len(doc):
        raise ValueError(f"页码超出范围: {page_num} (总页数 {len(doc)})")
    page = doc[page_num - 1]
    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    doc.close()
    return img


def _render_with_pdftoppm(pdf_path: Path, page_num: int, dpi: int) -> Image.Image:
    Image = _require_pil()
    with tempfile.TemporaryDirectory() as td:
        prefix = Path(td) / "page"
        cmd = [
            "pdftoppm",
            "-png",
            "-r",
            str(dpi),
            "-f",
            str(page_num),
            "-l",
            str(page_num),
            str(pdf_path),
            str(prefix),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        pngs = sorted(Path(td).glob("page-*.png"))
        if not pngs:
            raise RuntimeError("pdftoppm 未生成 PNG 文件。")
        with Image.open(pngs[0]) as im:
            return im.convert("RGB")


def _render_with_windows_pdf(pdf_path: Path, page_num: int, dpi: int) -> Image.Image:
    """使用 Windows 10/11 内置 Windows.Data.Pdf 渲染指定页（通过环境变量传路径，零脚本注入风险）。"""
    Image = _require_pil()
    scale = dpi / 96.0
    with tempfile.TemporaryDirectory() as td:
        out_png = Path(td) / "page.png"
        ps_script = f"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{ $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }})[0]
Function Await($WinRtTask, $ResultType) {{
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}}
Function AwaitAction($WinRtTask) {{
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{ $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' }})[0]
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
}}
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType=WindowsRuntime]
$null = [Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]

$pdfPath = [System.IO.Path]::GetFullPath($env:PDF_TOOLS_INPUT)
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($pdfPath)) ([Windows.Storage.StorageFile])
$pdfDoc = Await ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
$idx = {int(page_num) - 1}
if ($idx -lt 0 -or $idx -ge $pdfDoc.PageCount) {{ throw "页码超出范围" }}
$page = $pdfDoc.GetPage($idx)
$opts = New-Object Windows.Data.Pdf.PdfPageRenderOptions
$opts.DestinationWidth = [uint32]([math]::Round($page.Size.Width * {scale:.4f}))
$opts.DestinationHeight = [uint32]([math]::Round($page.Size.Height * {scale:.4f}))
$stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
AwaitAction ($page.RenderToStreamAsync($stream, $opts))
$stream.Seek(0)
$reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
$size = [uint32]$stream.Size
$null = Await ($reader.LoadAsync($size)) ([uint32])
$bytes = New-Object byte[] $size
$reader.ReadBytes($bytes)
[System.IO.File]::WriteAllBytes($env:PDF_TOOLS_OUTPUT, $bytes)
$page.Dispose()
"""
        env = os.environ.copy()
        env["PDF_TOOLS_INPUT"] = str(pdf_path)
        env["PDF_TOOLS_OUTPUT"] = str(out_png)
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        if res.returncode != 0 or not out_png.exists():
            raise RuntimeError(f"Windows.Data.Pdf 渲染失败: {res.stderr.strip()}")
        with Image.open(out_png) as im:
            return im.convert("RGB")


def render_page_image(pdf_path: Path, page_num: int, dpi: int = 250) -> Image.Image:
    """按优先级自动选择后端渲染 PDF 页面为 PIL Image。"""
    try:
        import fitz  # noqa: F401
        return _render_with_fitz(pdf_path, page_num, dpi)
    except ImportError:
        pass

    if shutil.which("pdftoppm"):
        return _render_with_pdftoppm(pdf_path, page_num, dpi)

    if os.name == "nt":
        return _render_with_windows_pdf(pdf_path, page_num, dpi)

    raise RuntimeError("未找到可用的 PDF 渲染后端（需安装 pymupdf 或 poppler/pdftoppm）。")


def trim_whitespace(img: Image.Image, threshold: int = 248, pad: int = 12) -> Image.Image:
    """去除四周白边并保留少量安全边距，避免裁掉面板标签。"""
    gray = img.convert("L")
    mask = gray.point(lambda x: 0 if x >= threshold else 255)
    bbox = mask.getbbox()
    if not bbox:
        return img
    x0 = max(0, bbox[0] - pad)
    y0 = max(0, bbox[1] - pad)
    x1 = min(img.width, bbox[2] + pad)
    y1 = min(img.height, bbox[3] + pad)
    return img.crop((x0, y0, x1, y1))


def crop_and_encode(
    pdf_path: Path,
    page_num: int,
    bbox_frac: Optional[Tuple[float, float, float, float]] = None,
    dpi: int = 250,
    target_width: int = 1600,
    quality: int = 88,
) -> Tuple[str, Tuple[int, int]]:
    """
    渲染页面 -> 按归一化坐标 (x0,y0,x1,y1) 裁切 -> 去白边 -> 缩放到指定宽度 -> 返回 Base64 JPEG Data URI。
    """
    img = render_page_image(pdf_path, page_num, dpi=dpi)
    if bbox_frac:
        x0, y0, x1, y1 = bbox_frac
        w, h = img.size
        box = (
            max(0, int(round(x0 * w))),
            max(0, int(round(y0 * h))),
            min(w, int(round(x1 * w))),
            min(h, int(round(y1 * h))),
        )
        img = img.crop(box)

    img = trim_whitespace(img)

    if img.width > target_width:
        Image = _require_pil()
        new_h = int(round(img.height * (target_width / img.width)))
        lanczos = getattr(Image, "Resampling", Image).LANCZOS
        img = img.resize((target_width, new_h), lanczos)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}", img.size


def main() -> None:
    parser = argparse.ArgumentParser(description="paper-reading 通用 PDF 文字提取与原图裁切工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_text = sub.add_parser("extract-text", help="按页提取 PDF 文字层")
    p_text.add_argument("pdf", type=Path)
    p_text.add_argument("--start", type=int, default=1)
    p_text.add_argument("--end", type=int, default=None)
    p_text.add_argument("--out", type=Path, default=None, help="可选：写入 UTF-8 文本文件路径")

    p_render = sub.add_parser("render-page", help="渲染单页为临时 PNG 以便查看图表坐标")
    p_render.add_argument("pdf", type=Path)
    p_render.add_argument("--page", type=int, required=True)
    p_render.add_argument("--dpi", type=int, default=150)
    p_render.add_argument("--out", type=Path, required=True)

    p_crop = sub.add_parser("crop-figure", help="裁切论文原图并输出 Base64 JPEG Data URI")
    p_crop.add_argument("pdf", type=Path)
    p_crop.add_argument("--page", type=int, required=True)
    p_crop.add_argument(
        "--bbox",
        type=str,
        default=None,
        help="归一化裁切框 x0,y0,x1,y1 (0~1)，省略则裁整页去白边",
    )
    p_crop.add_argument("--dpi", type=int, default=250)
    p_crop.add_argument("--width", type=int, default=1600)
    p_crop.add_argument("--quality", type=int, default=88)
    p_crop.add_argument("--out-txt", type=Path, default=None, help="可选：将 Data URI 写入文件而非打印")
    p_crop.add_argument("--preview", type=Path, default=None, help="可选：另存临时预览 JPG 用于核对")

    args = parser.parse_args()

    if args.cmd == "extract-text":
        text = extract_text(args.pdf, args.start, args.end)
        if args.out:
            args.out.write_text(text, encoding="utf-8")
            print(f"OK: {args.out}")
        else:
            sys.stdout.reconfigure(encoding="utf-8")
            print(text)

    elif args.cmd == "render-page":
        img = render_page_image(args.pdf, args.page, dpi=args.dpi)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        img.save(args.out, format="PNG")
        print(json.dumps({"out": str(args.out), "width": img.width, "height": img.height}, ensure_ascii=False))

    elif args.cmd == "crop-figure":
        bbox = None
        if args.bbox:
            parts = [float(x.strip()) for x in args.bbox.split(",")]
            if len(parts) != 4:
                raise ValueError("--bbox 必须为 4 个 0~1 之间的数字: x0,y0,x1,y1")
            bbox = (parts[0], parts[1], parts[2], parts[3])

        data_uri, size = crop_and_encode(
            args.pdf,
            args.page,
            bbox_frac=bbox,
            dpi=args.dpi,
            target_width=args.width,
            quality=args.quality,
        )
        if args.preview:
            args.preview.parent.mkdir(parents=True, exist_ok=True)
            raw = base64.b64decode(data_uri.split(",", 1)[1])
            args.preview.write_bytes(raw)
        if args.out_txt:
            args.out_txt.write_text(data_uri, encoding="utf-8")
            print(json.dumps({"out_txt": str(args.out_txt), "size": size}, ensure_ascii=False))
        else:
            print(data_uri)


if __name__ == "__main__":
    main()
