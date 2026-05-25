"""
PDF解析器 - 提取目录、页面文字、表格、图片
依赖: pdfplumber, PyMuPDF(fitz)
"""
import re
import json
import logging
import pdfplumber
import fitz  # PyMuPDF
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class PageContent:
    page_num: int
    text: str
    tables: list
    images: list


@dataclass
class TOCEntry:
    req_id: str
    version: str
    name: str
    page_start: int
    page_end: Optional[int] = None
    is_new: bool = False
    is_updated: bool = False


class PDFParser:
    def __init__(self, pdf_path: str):
        self.pdf_path = Path(pdf_path)
        self.plumber = pdfplumber.open(pdf_path)
        self.fitz_doc = fitz.open(pdf_path)
        self.total_pages = len(self.plumber.pages)

    # ================================================================
    # 目录自动检测
    # ================================================================

    def auto_detect_toc(self, ai_extractor=None, scan_range: int = 20) -> tuple:
        """
        自动检测需求列表页范围。
        返回 (toc_start, toc_end)，1-indexed
        """
        scan_end = min(scan_range, self.total_pages)
        logger.info(f"  Auto-detecting requirement list in first {scan_end} pages...")

        page_texts = {}
        for page_idx in range(scan_end):
            page = self.plumber.pages[page_idx]
            text = page.extract_text()
            if text and text.strip():
                page_texts[page_idx + 1] = text

        if not page_texts:
            raise ValueError("PDF front pages contain no extractable text.")

        if ai_extractor:
            try:
                return self._ai_detect_toc(ai_extractor, page_texts)
            except Exception as e:
                logger.warning(f"  AI detection failed: {e}")
                logger.info("  Falling back to regex detection...")

        return self._regex_detect_toc(page_texts)

    def _ai_detect_toc(self, ai_extractor, page_texts: dict) -> tuple:
        """让AI分析前N页文本，找到需求列表所在页码范围"""
        summary_parts = []
        for page_num, text in sorted(page_texts.items()):
            preview = text[:800]
            summary_parts.append(f"--- Page {page_num} ---\n{preview}")

        prompt = "\n\n".join(summary_parts)
        client = ai_extractor.client
        model = ai_extractor.model

        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": """You are a document structure analyzer.

Your task: find the REQUIREMENT LIST pages in a PDF document.

A requirement list (also called "Requirement Log", "List of requirements", "Requirement Index") is a structured table or list that contains ALL requirements in the document. Each entry typically has:
- A requirement ID (numeric or alphanumeric)
- A version number (e.g. v1, v2)
- A requirement name/title
- A page number reference

This is NOT the same as a general Table of Contents. The requirement list is specifically a catalog of all individual requirements, usually found near the beginning of the document.

Key characteristics:
- Contains many entries (often dozens or hundreds) in a compact list format
- Each line follows a consistent pattern: ID + version + name + page
- May span multiple consecutive pages
- Often appears under a heading like "Requirement Log", "List of requirements", or similar

Respond with ONLY a JSON object:
{
    "toc_start": <first page number containing requirement list entries>,
    "toc_end": <last page number containing requirement list entries>,
    "confidence": "high" or "medium" or "low",
    "reason": "brief explanation"
}

If no requirement list is found, respond:
{
    "toc_start": 0,
    "toc_end": 0,
    "confidence": "none",
    "reason": "explanation"
}"""
                },
                {"role": "user", "content": f"Find the requirement list pages in this document:\n\n{prompt}"}
            ],
            temperature=0.1
        )

        raw = response.choices[0].message.content.strip()
        result = ai_extractor._parse_response(raw)

        toc_start = result.get("toc_start", 0)
        toc_end = result.get("toc_end", 0)
        confidence = result.get("confidence", "none")
        reason = result.get("reason", "")

        logger.info(f"  AI detection result: page {toc_start}-{toc_end} (confidence: {confidence})")
        logger.info(f"  Reason: {reason}")

        if toc_start > 0 and toc_end > 0 and confidence != "none":
            return (toc_start, toc_end)

        raise ValueError(
            f"AI could not find requirement list (confidence: {confidence}). "
            f"Reason: {reason}. "
            f"Please specify manually with --toc-start and --toc-end"
        )

    def _regex_detect_toc(self, page_texts: dict) -> tuple:
        """回退方案：通用正则检测"""
        toc_pages = []
        for page_num, text in sorted(page_texts.items()):
            lines = text.strip().split("\n")
            trailing_number_count = 0
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                if re.search(r"[\s.]{2,}\d{2,3}\s*$", line):
                    trailing_number_count += 1
                elif re.match(r"^\d+\s+v\d+\s+.+\s+\d{2,3}\s*$", line):
                    trailing_number_count += 1
            if trailing_number_count >= 5:
                toc_pages.append(page_num)
                logger.info(f"    Page {page_num}: {trailing_number_count} TOC-like lines ✓")

        if not toc_pages:
            raise ValueError(
                "Could not auto-detect requirement list pages by regex. "
                "Please specify manually with --toc-start and --toc-end"
            )

        toc_start = min(toc_pages)
        toc_end = max(toc_pages)
        logger.info(f"  Regex-detected requirement list range: page {toc_start} - {toc_end}")
        return (toc_start, toc_end)

    # ================================================================
    # 目录解析
    # ================================================================

    def extract_toc(self, toc_page_range: tuple, ai_extractor=None) -> list:
        """
        从需求列表页提取需求条目。
        优先用AI解析（准确），失败后回退到正则解析。
        """
        # 收集每页文本
        page_texts = {}
        for page_num in range(toc_page_range[0], toc_page_range[1] + 1):
            page = self.plumber.pages[page_num - 1]
            text = page.extract_text()
            if text:
                page_texts[page_num] = text

        all_text = "\n".join(text for _, text in sorted(page_texts.items()))
        toc_page_count = toc_page_range[1] - toc_page_range[0] + 1

        # 优先用AI解析
        if ai_extractor:
            try:
                entries = self._ai_parse_toc(ai_extractor, page_texts)
                if entries:
                    logger.info(f"  AI parsed {len(entries)} requirements from TOC")
                    # 推算结束页
                    for i in range(len(entries) - 1):
                        entries[i].page_end = entries[i + 1].page_start
                    if entries:
                        entries[-1].page_end = self.total_pages
                    return entries
            except Exception as e:
                logger.warning(f"  AI TOC parsing failed: {e}")
                logger.info("  Falling back to regex parsing...")

        # 回退到正则解析
        entries = self._regex_parse_toc(all_text, toc_page_count)

        for i in range(len(entries) - 1):
            entries[i].page_end = entries[i + 1].page_start
        if entries:
            entries[-1].page_end = self.total_pages

        return entries

    def _ai_parse_toc(self, ai_extractor, page_texts: dict) -> list:
        """
        用AI解析目录页文本，提取所有需求条目。
        分页发送，避免token超限。
        """
        all_entries = []
        seen_ids = set()

        pages_sorted = sorted(page_texts.keys())
        batch_size = 3
        for batch_start in range(0, len(pages_sorted), batch_size):
            batch_pages = pages_sorted[batch_start:batch_start + batch_size]
            batch_text_parts = []
            for pn in batch_pages:
                batch_text_parts.append(f"--- Page {pn} ---\n{page_texts[pn]}")
            batch_text = "\n\n".join(batch_text_parts)

            client = ai_extractor.client
            model = ai_extractor.model

            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": """You are a requirement list parser.

Given raw text from PDF pages containing a requirement list, extract every requirement entry.

IMPORTANT:
- The text contains page headers and footers mixed in between entries - IGNORE them completely
- Requirement names may span multiple lines due to text wrapping - merge them into one complete name
- Page numbers may appear glued to text without a space (e.g. "some function280" means the name is "some function" and the page is 280)
- If there is a "change log" section listing new/updated/deleted requirements, those are DUPLICATES of entries already in the main list - skip them entirely
- Only extract from the MAIN requirement list

Each entry typically contains:
- A requirement ID (numeric or alphanumeric identifier)
- A version (e.g. v1, v2, v11)
- A requirement name/title (may be long and span multiple lines)
- A page number where the requirement details can be found

Respond with ONLY a JSON object in this format:
{
    "requirements": [
        {"req_id": "<id>", "version": "<version>", "name": "<full requirement name>", "page": <page_number>},
        ...
    ]
}

Extract ALL entries from the main list. Do NOT omit any. Do NOT invent entries that don't exist."""
                    },
                    {"role": "user", "content": f"Extract all requirement entries from these pages:\n\n{batch_text}"}
                ],
                temperature=0.1
            )

            raw = response.choices[0].message.content.strip()
            result = ai_extractor._parse_response(raw)

            reqs = result.get("requirements", [])
            for r in reqs:
                rid = str(r.get("req_id", ""))
                if rid and rid not in seen_ids:
                    seen_ids.add(rid)
                    all_entries.append(TOCEntry(
                        req_id=rid,
                        version=r.get("version", ""),
                        name=r.get("name", ""),
                        page_start=int(r.get("page", 0))
                    ))

        all_entries = [e for e in all_entries if e.page_start > 0]

        return all_entries


    def _regex_parse_toc(self, text: str, toc_page_count: int = 1) -> list:
        """
        回退方案：正则解析目录。
        """
        lines = text.split("\n")

        # 自动检测页眉页脚
        line_counts = {}
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            line_counts[stripped] = line_counts.get(stripped, 0) + 1

        repeat_threshold = max(2, toc_page_count // 2)
        auto_skip_lines = set()
        for line_text, count in line_counts.items():
            if count >= repeat_threshold:
                auto_skip_lines.add(line_text)

        # 需求头行正则
        head_pattern = re.compile(r"^(\d{5,})\s+(v\d+)\s+(.+)")

        cleaned_lines = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if stripped in auto_skip_lines:
                continue
            if re.match(r"^\d{1,3}$", stripped):
                continue
            cleaned_lines.append(stripped)

        head_indices = []
        for i, line in enumerate(cleaned_lines):
            if head_pattern.match(line):
                head_indices.append(i)

        entries = []
        seen_ids = set()

        for idx, head_i in enumerate(head_indices):
            if idx + 1 < len(head_indices):
                end_i = head_indices[idx + 1]
            else:
                end_i = len(cleaned_lines)

            merged = " ".join(cleaned_lines[head_i:end_i])

            match = head_pattern.match(cleaned_lines[head_i])
            if not match:
                continue

            req_id = match.group(1)
            if req_id in seen_ids:
                continue
            seen_ids.add(req_id)

            version = match.group(2)
            after_version = re.sub(r"^\d{5,}\s+v\d+\s+", "", merged)

            page_num = None
            name = None

            m = re.match(r"^(.+)\s+(\d{2,3})\s*$", after_version)
            if m:
                name = m.group(1).strip()
                page_num = int(m.group(2))

            if page_num is None:
                m = re.match(r"^(.+[a-zA-Z)}\]])(\d{2,3})\s*$", after_version)
                if m:
                    name = m.group(1).strip()
                    page_num = int(m.group(2))

            if page_num is None:
                all_nums = list(re.finditer(r"(\d{2,3})", after_version))
                if all_nums:
                    last = all_nums[-1]
                    page_num = int(last.group(1))
                    name = after_version[:last.start()].strip()

            if page_num is None or name is None:
                continue

            entries.append(TOCEntry(
                req_id=req_id,
                version=version,
                name=name,
                page_start=page_num
            ))

        return entries

    # ================================================================
    # 调试工具
    # ================================================================

    def debug_toc(self, toc_page_range: tuple):
        print("=" * 80)
        print("DEBUG: 需求列表页原始文本")
        print("=" * 80)
        for page_num in range(toc_page_range[0] - 1, toc_page_range[1]):
            page = self.plumber.pages[page_num]
            text = page.extract_text()
            print(f"\n--- Page {page_num + 1} ---")
            print(text)

    def debug_parsed_toc(self, toc_page_range: tuple, ai_extractor=None):
        entries = self.extract_toc(toc_page_range, ai_extractor)
        print("=" * 80)
        print(f"DEBUG: 解析结果 - 共 {len(entries)} 条需求")
        print("=" * 80)
        print(f"{'#':<4} {'Req ID':<10} {'Ver':<5} {'Page':<6} {'Name'}")
        print("-" * 80)
        for i, e in enumerate(entries, 1):
            print(f"{i:<4} {e.req_id:<10} {e.version:<5} {e.page_start:<6} {e.name}")
        print(f"\n总计: {len(entries)} 条")

    # ================================================================
    # 页面内容提取
    # ================================================================

    def extract_page_content(self, page_num: int) -> PageContent:
        idx = page_num - 1
        page = self.plumber.pages[idx]
        text = page.extract_text() or ""
        tables = page.extract_tables() or []
        images = self._extract_images(idx)
        return PageContent(page_num=page_num, text=text, tables=tables, images=images)

    def extract_range(self, start: int, end: int) -> list:
        end = min(end, self.total_pages)
        return [self.extract_page_content(p) for p in range(start, end + 1)]

    def _extract_images(self, page_idx: int) -> list:
        page = self.fitz_doc[page_idx]
        images = []
        for img_idx, img in enumerate(page.get_images(full=True)):
            xref = img[0]
            try:
                base_image = self.fitz_doc.extract_image(xref)
                if not base_image:
                    continue
                w = base_image["width"]
                h = base_image["height"]
                data_len = len(base_image["image"])
                if w < 200 or h < 200:
                    continue
                aspect = max(w, h) / max(min(w, h), 1)
                if aspect > 8:
                    continue
                if data_len < 5000:
                    continue
                pixels = w * h
                bytes_per_pixel = data_len / max(pixels, 1)
                if bytes_per_pixel < 0.05 and data_len < 10000:
                    continue
                images.append({
                    "index": img_idx,
                    "width": w,
                    "height": h,
                    "ext": base_image["ext"],
                    "data": base_image["image"]
                })
            except Exception:
                continue
        return images

    # ================================================================
    # 清理
    # ================================================================

    def close(self):
        self.plumber.close()
        self.fitz_doc.close()
