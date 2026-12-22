"""Dịch vụ kết nối công cụ OCR DocExtract (https://github.com/l-tkphu01/PDF-To-Text.git).

Quy trình:
1. Gửi tệp PDF gốc lên DocExtract (POST /api/files).
2. Khởi chạy tác vụ OCR (POST /api/jobs) với PaddleOCR/VietOCR/Tesseract tùy chọn.
3. Chờ hoàn tất và tải PDF có lớp chữ Unicode NFC (Searchable PDF).
4. Trích xuất văn bản từng trang sang Markdown sạch (giữ mốc <!-- Trang N --> cho legal_chunker.py)
   bằng thư viện thuần Python `pypdf` (nhẹ, không tốn RAM như PyMuPDF 2.x).
5. Tự động xóa tệp tạm trên DocExtract sau khi trích xuất xong.
"""

from __future__ import annotations

import io
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

import requests

# Biểu thức chuẩn hóa tiêu đề Điều / Chương / Mục trong text PDF thành Markdown rõ ràng
_CHUONG_RE = re.compile(r"^(Chương|CHƯƠNG|CHUONG)\s+([IVXLCDM]+|\d+)\b(.*)$")
_MUC_RE = re.compile(r"^(Mục|MỤC)\s+(\d+)\b(.*)$")
_DIEU_RE = re.compile(r"^(Điều|ĐIỀU|Dieu)\s+(\d+[a-zđA-ZĐ]?)\s*([\.\:\-])\s*(.*)$")


def _candidate_urls() -> list[str]:
    """Liệt kê URL DocExtract ưu tiên theo biến môi trường DOCEXTRACT_URL."""
    urls: list[str] = []
    env_url = (os.getenv("DOCEXTRACT_URL") or "").strip().rstrip("/")
    if env_url:
        urls.append(env_url)
    for fallback in ("http://host.docker.internal:8000", "http://127.0.0.1:8000"):
        if fallback not in urls:
            urls.append(fallback)
    return urls


def _resolve_active_url(timeout_sec: float = 4.0) -> tuple[str, dict[str, Any]]:
    """Tìm URL DocExtract đang hoạt động và trả kèm dữ liệu /api/health."""
    last_err = ""
    for base in _candidate_urls():
        try:
            resp = requests.get(f"{base}/api/health", timeout=timeout_sec)
            if resp.status_code == 200:
                return (base, resp.json())
            last_err = f"HTTP {resp.status_code} tại {base}"
        except Exception as err:
            last_err = f"{base}: {err}"
    raise RuntimeError(
        f"Không kết nối được công cụ OCR DocExtract (PDF-To-Text). "
        f"Hãy kiểm tra container pdftotext-docextract-1 đang chạy ở cổng 8000. Chi tiết: {last_err}"
    )


def check_ocr_health() -> dict[str, Any]:
    """Kiểm tra tình trạng sẵn sàng của dịch vụ OCR DocExtract cho giao diện Admin."""
    try:
        base, data = _resolve_active_url(timeout_sec=3.0)
        return {
            "available": True,
            "url": base,
            "status": str(data.get("status") or "ok"),
            "tesseract": data.get("tesseract") or {},
            "vietocr": data.get("vietocr") or {},
            "max_upload_mb": int(data.get("max_upload_mb") or 200),
            "error": "",
        }
    except Exception as err:
        return {
            "available": False,
            "url": "",
            "status": "offline",
            "tesseract": {},
            "vietocr": {},
            "max_upload_mb": 0,
            "error": str(err),
        }


def _clean_page_lines_to_markdown(raw_text: str) -> str:
    """Chuẩn hóa NFC, dọn ký tự rác và gắn heading Markdown cho Chương/Mục/Điều."""
    text = unicodedata.normalize("NFC", raw_text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Gỡ ký tự điều khiển vô hình (trừ newline & tab)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b\u200c\u200d\ufeff]", "", text)

    lines_out: list[str] = []
    for raw_line in text.split("\n"):
        line = re.sub(r"[ \t]+", " ", raw_line).strip()
        if not line:
            if lines_out and lines_out[-1] != "":
                lines_out.append("")
            continue

        if _DIEU_RE.match(line):
            if lines_out and lines_out[-1] != "":
                lines_out.append("")
            lines_out.append(f"### {line}")
            continue

        if _CHUONG_RE.match(line) or _MUC_RE.match(line):
            if lines_out and lines_out[-1] != "":
                lines_out.append("")
            lines_out.append(f"## {line}")
            continue

        lines_out.append(line)

    return "\n".join(lines_out).strip()


def extract_markdown_from_searchable_pdf(pdf_bytes: bytes) -> tuple[str, int]:
    """Trích xuất văn bản từng trang từ Searchable PDF thành Markdown kèm mốc <!-- Trang N -->."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    page_count = len(reader.pages)
    if page_count == 0:
        raise ValueError("Tệp PDF không có trang nào.")

    md_parts: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            page_txt = page.extract_text() or ""
        except Exception:
            page_txt = ""
        cleaned = _clean_page_lines_to_markdown(page_txt)
        md_parts.append(f"<!-- Trang {idx} -->")
        if cleaned:
            md_parts.append(cleaned)
        md_parts.append("")

    markdown_text = "\n".join(md_parts).strip() + "\n"
    return (markdown_text, page_count)


def _safe_pdf_filename(raw_name: str) -> str:
    """Làm sạch tên tệp PDF trước khi gửi lên DocExtract."""
    base = Path(str(raw_name or "document.pdf")).name
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-")
    if not clean.lower().endswith(".pdf"):
        clean = f"{clean or 'document'}.pdf"
    return clean


def run_pdf_ocr_to_markdown(
    *,
    pdf_bytes: bytes,
    filename: str,
    engine: str = "auto",
    mode: str = "balanced",
    lang: str = "vie+eng",
    acknowledge_signature: bool = True,
    timeout_sec: int = 600,
) -> dict[str, Any]:
    """Tải PDF gốc lên DocExtract, chạy OCR, tải Searchable PDF về và xuất Markdown."""
    if not pdf_bytes or len(pdf_bytes) < 32:
        raise ValueError("Tệp PDF rỗng hoặc không hợp lệ.")
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("Nội dung tệp không phải định dạng PDF hợp lệ (thiếu header %PDF).")

    safe_engine = engine if engine in ("auto", "vietocr", "tesseract") else "auto"
    safe_mode = mode if mode in ("auto", "fast", "balanced", "high") else "balanced"
    safe_lang = lang if lang in ("vie", "eng", "vie+eng") else "vie+eng"
    safe_name = _safe_pdf_filename(filename)

    t0 = time.perf_counter()
    base_url, _ = _resolve_active_url(timeout_sec=5.0)
    doc_id = ""

    try:
        # Bước 1: Upload PDF gốc lên DocExtract
        up_resp = requests.post(
            f"{base_url}/api/files",
            files={"files": (safe_name, pdf_bytes, "application/pdf")},
            timeout=60,
        )
        if up_resp.status_code >= 400:
            raise RuntimeError(f"DocExtract từ chối tải tệp PDF (HTTP {up_resp.status_code}): {up_resp.text[:300]}")
        up_data = up_resp.json()
        results = up_data.get("results") or []
        if not results or not results[0].get("ok"):
            err_detail = (results[0].get("error") if results else "") or "Không rõ lỗi tải tệp"
            raise ValueError(f"DocExtract không nhận được tệp PDF: {err_detail}")

        file_meta = results[0]["file"]
        doc_id = str(file_meta["id"])
        warnings = list(file_meta.get("warnings") or [])
        est_pages = int(file_meta.get("pages") or 0)
        # Tự co giãn thời gian chờ theo số trang PDF (tránh cắt cụt khi OCR PDF scan 20–50 trang bằng VietOCR trên CPU)
        if est_pages > 0:
            per_page_sec = 8 if (safe_engine == "tesseract" or safe_mode == "fast") else 25
            effective_timeout_sec = min(1800, max(int(timeout_sec), 180 + est_pages * per_page_sec))
        else:
            effective_timeout_sec = max(600, int(timeout_sec))
        job_finished = False

        # Bước 2: Tạo tác vụ OCR trên DocExtract
        job_resp = requests.post(
            f"{base_url}/api/jobs",
            json={
                "file_ids": [doc_id],
                "lang": safe_lang,
                "mode": safe_mode,
                "engine": safe_engine,
                "preserve": True,
                "validate_quality": True,
                "merge_images": False,
                "acknowledge_signature": bool(acknowledge_signature),
            },
            timeout=30,
        )
        if job_resp.status_code >= 400:
            detail = ""
            try:
                detail = str(job_resp.json().get("detail") or job_resp.text[:300])
            except Exception:
                detail = job_resp.text[:300]
            raise RuntimeError(f"Không tạo được tác vụ OCR trên DocExtract: {detail}")

        job_data = job_resp.json()
        job_id = str(job_data["id"])
        items = job_data.get("items") or []
        if not items:
            raise RuntimeError("DocExtract không trả về mục tác vụ nào.")
        item_id = str(items[0]["id"])

        # Bước 3: Chờ tác vụ OCR hoàn thành
        deadline = time.monotonic() + effective_timeout_sec
        final_item: dict[str, Any] = items[0]
        while True:
            poll_resp = requests.get(f"{base_url}/api/jobs/{job_id}", timeout=15)
            if poll_resp.status_code >= 400:
                raise RuntimeError(f"Lỗi kiểm tra tiến trình OCR (HTTP {poll_resp.status_code}).")
            poll_data = poll_resp.json()
            poll_items = poll_data.get("items") or []
            if poll_items:
                final_item = poll_items[0]
            if poll_data.get("done"):
                job_finished = True
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Quá thời gian chờ OCR ({effective_timeout_sec}s cho {est_pages or '?'} trang). "
                    f"Tác vụ vẫn đang chạy nền trên DocExtract — hãy thử chọn 'Tesseract' + chế độ 'Nhanh' nếu cần nhanh hơn."
                )
            time.sleep(2.0)

        item_status = str(final_item.get("status") or "")
        if item_status == "failed" or not final_item.get("result"):
            err_msg = str(final_item.get("error") or final_item.get("message") or "OCR thất bại.")
            raise RuntimeError(f"DocExtract OCR thất bại: {err_msg}")

        # Bước 4: Tải Searchable PDF kết quả
        res_resp = requests.get(
            f"{base_url}/api/jobs/{job_id}/items/{item_id}/result",
            timeout=60,
        )
        if res_resp.status_code >= 400:
            raise RuntimeError(f"Không tải được PDF sau OCR (HTTP {res_resp.status_code}).")
        searchable_pdf_bytes = res_resp.content

        # Bước 5: Chuyển Searchable PDF sang Markdown sạch
        markdown_text, page_count = extract_markdown_from_searchable_pdf(searchable_pdf_bytes)
        text_only_len = len(re.sub(r"<!--.*?-->|\s+", "", markdown_text))
        if text_only_len < 10:
            warnings.append("Văn bản trích xuất sau OCR rất ít — vui lòng kiểm tra lại bằng chế độ 'Chính xác cao (VietOCR)'.")

        ocr_result = final_item.get("result") or {}
        if isinstance(ocr_result.get("warnings"), list):
            for w in ocr_result["warnings"]:
                w_str = str(w).strip()
                if w_str and w_str not in warnings:
                    warnings.append(w_str)

        elapsed_ms = float(f"{(time.perf_counter() - t0) * 1000:.1f}")
        return {
            "ok": True,
            "filename": safe_name,
            "markdown_text": markdown_text,
            "page_count": page_count,
            "ocr_status": item_status,
            "engine_used": safe_engine,
            "mode_used": safe_mode,
            "method": str(file_meta.get("recommended_method") or ""),
            "doc_type": str(file_meta.get("doc_type") or ""),
            "warnings": warnings,
            "elapsed_ms": elapsed_ms,
            "searchable_pdf_bytes": searchable_pdf_bytes,
        }
    finally:
        # Chỉ dọn tệp tạm trên DocExtract khi job ĐÃ kết thúc (tuyệt đối không xóa giữa chừng khi timeout làm DocExtract báo FileNotFoundError)
        if doc_id and locals().get("job_finished", False):
            try:
                requests.delete(f"{base_url}/api/files/{doc_id}", timeout=5)
            except Exception:
                pass
