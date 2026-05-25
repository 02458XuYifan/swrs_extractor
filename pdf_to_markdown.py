"""
PDF 转 Markdown 引擎
- 检测跨页内容（表格、段落），合并后交给 AI 处理
- 图片单独提取，AI 标记位置后插入引用
- 并发加速
"""
import re
import time
import logging
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from pdf_parser import PDFParser

logger = logging.getLogger(__name__)


class PDFToMarkdown:

    AI_SYSTEM_PROMPT = """You are a PDF-to-Markdown converter.

Given raw text and table data extracted from one or more consecutive PDF pages, convert them into clean, well-formatted Markdown.

RULES:
1. Preserve ALL original content verbatim. Do NOT summarize or omit anything.
2. Use proper Markdown heading levels (# ## ### etc.) based on section numbering or text formatting.
3. Convert tables to Markdown table syntax. If table data spans multiple pages, merge them into ONE continuous table.
4. Preserve bullet points and numbered lists.
5. Preserve code/pseudocode in fenced code blocks (```).
6. Remove page headers and footers (repeated text across pages).
7. Preserve line breaks between paragraphs.
8. Do NOT add any explanation — output ONLY the Markdown content.
9. If the page is blank or contains only headers/footers, output nothing.

IMAGE RULES:
- The source text contains image markers like [IMAGE 1 on page X: WxH, format=ext]
- For each image marker, output EXACTLY: <!--IMAGE_N--> at the correct position in the text flow
- N must match the marker number (IMAGE 1 → <!--IMAGE_1-->, IMAGE 2 → <!--IMAGE_2--> etc.)
- Place them exactly where the image appears relative to surrounding text
- Do NOT skip any image markers"""

    def __init__(self, pdf_path: str, output_dir: str, ai_extractor=None,
                 workers: int = 20, rate_limit: float = 0.1):
        self.pdf_path = Path(pdf_path)
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.image_dir = self.output_dir / "images"
        self.image_dir.mkdir(exist_ok=True)
        self.parser = PDFParser(pdf_path)
        self.ai = ai_extractor
        self.workers = workers
        self.rate_limit = rate_limit
        self.header_footer_lines = self._detect_headers_footers()

    def _detect_headers_footers(self, scan_pages: int = 15) -> set:
        """扫描前N页，统计高频行作为页眉页脚"""
        line_counts = {}
        scan_end = min(scan_pages, self.parser.total_pages)
        for i in range(scan_end):
            page = self.parser.plumber.pages[i]
            text = page.extract_text()
            if not text:
                continue
            for line in text.split("\n"):
                stripped = line.strip()
                if stripped and len(stripped) > 3:
                    line_counts[stripped] = line_counts.get(stripped, 0) + 1
        threshold = max(2, scan_end // 2)
        return {line for line, count in line_counts.items() if count >= threshold}

    def _build_page_groups(self, start_page: int, end_page: int) -> list:
        """
        将页面分组，检测跨页表格并合并相邻页。
        
        返回: [(start, end), ...] 每组是需要一起交给AI的页码范围
        
        检测逻辑：
        - 如果第N页末尾有未闭合的表格（最后几行是表格行），
          且第N+1页开头也是表格行 → 合并为一组
        - 如果第N页末尾的段落在句中截断（不以句号/冒号结尾），
          且第N+1页开头不是新章节标题 → 合并
        """
        pages_data = {}
        for p in range(start_page, end_page + 1):
            page = self.parser.plumber.pages[p - 1]
            text = page.extract_text() or ""
            tables = page.extract_tables() or []
            pages_data[p] = {"text": text, "tables": tables}

        groups = []
        current_start = start_page
        p = start_page

        while p <= end_page:
            if p == end_page:
                groups.append((current_start, p))
                break

            should_merge = self._should_merge_pages(pages_data[p], pages_data[p + 1])

            if should_merge:
                # 继续往后看，可能连续多页需要合并
                p += 1
            else:
                groups.append((current_start, p))
                p += 1
                current_start = p

        return groups

    def _should_merge_pages(self, page_data: dict, next_page_data: dict) -> bool:
        """判断两页是否需要合并"""
        text = page_data["text"]
        next_text = next_page_data["text"]
        tables = page_data["tables"]
        next_tables = next_page_data["tables"]

        # 清理页眉页脚
        lines = [l.strip() for l in text.split("\n") if l.strip() and l.strip() not in self.header_footer_lines]
        next_lines = [l.strip() for l in next_text.split("\n") if l.strip() and l.strip() not in self.header_footer_lines]

        if not lines or not next_lines:
            return False

        # 规则1：跨页表格 — 当前页有表格，下一页开头也像表格行
        if tables:
            # 下一页也有表格，可能是同一个表格
            if next_tables:
                # 检查列数是否相同
                last_table_cols = len(tables[-1][0]) if tables[-1] and tables[-1][0] else 0
                next_table_cols = len(next_tables[0][0]) if next_tables[0] and next_tables[0][0] else 0
                if last_table_cols > 0 and last_table_cols == next_table_cols:
                    return True

        # 规则2：段落截断 — 当前页最后一行在句中断开
        last_line = lines[-1]
        next_first = next_lines[0]
        # 最后一行不以句末标点结尾，且下一页开头不是章节标题
        if not re.search(r"[.。:：;；!！?？)\]]\s*$", last_line):
            if not re.match(r"^\d+(\.\d+)*\s+", next_first):
                # 下一页开头是小写字母或续接内容
                if next_first[0].islower() or next_first[0] in "·-•–":
                    return True

        return False

    def _save_images_for_pages(self, page_range: tuple) -> dict:
        """
        提取指定页码范围内的所有图片，保存到文件。
        返回: {全局编号: 相对路径} 的映射
        """
        image_map = {}
        global_idx = 0
        for page_num in range(page_range[0], page_range[1] + 1):
            page_content = self.parser.extract_page_content(page_num)
            for img in page_content.images:
                global_idx += 1
                filename = f"page{page_num}_img{global_idx}.{img['ext']}"
                filepath = self.image_dir / filename
                filepath.write_bytes(img["data"])
                image_map[global_idx] = f"./images/{filename}"
        return image_map

    def _build_ai_input(self, page_range: tuple) -> str:
        """构建发给AI的输入文本"""
        parts = []
        global_img_idx = 0

        for page_num in range(page_range[0], page_range[1] + 1):
            page_content = self.parser.extract_page_content(page_num)
            parts.append(f"--- Page {page_num} ---")
            parts.append(f"[TEXT]\n{page_content.text}")

            if page_content.tables:
                for i, table in enumerate(page_content.tables):
                    parts.append(f"\n[TABLE {i+1} on page {page_num}]")
                    for row in table:
                        parts.append(" | ".join(str(cell) if cell else "" for cell in row))

            if page_content.images:
                for img in page_content.images:
                    global_img_idx += 1
                    parts.append(
                        f"\n[IMAGE {global_img_idx} on page {page_num}: "
                        f"{img['width']}x{img['height']}, format={img['ext']}]"
                    )

            parts.append("")

        return "\n".join(parts)

    def _ai_convert(self, page_range: tuple) -> str:
        """调用AI转换一组页面"""
        user_content = self._build_ai_input(page_range)

        response = self.ai.client.chat.completions.create(
            model=self.ai.model,
            messages=[
                {"role": "system", "content": self.AI_SYSTEM_PROMPT},
                {"role": "user", "content": user_content}
            ],
            temperature=0.1
        )

        md = response.choices[0].message.content.strip()

        # 去除代码块包裹
        for prefix in ["```markdown", "```md", "```"]:
            if md.startswith(prefix):
                md = md[len(prefix):].strip()
                break
        if md.endswith("```"):
            md = md[:-3].strip()

        return md

    def _process_group(self, page_range: tuple) -> tuple:
        """
        处理一组页面：
        1. 提取并保存图片
        2. AI 转换文字
        3. 替换图片占位符为实际引用
        """
        # 保存图片
        image_map = self._save_images_for_pages(page_range)

        # AI 转换
        md = self._ai_convert(page_range)

        # 替换 <!--IMAGE_N--> 为 Markdown 图片引用
        for img_idx, img_path in image_map.items():
            placeholder = f"<!--IMAGE_{img_idx}-->"
            md_img = f"\n![Figure {img_idx}]({img_path})\n"
            md = md.replace(placeholder, md_img)

        # 兜底：如果AI没标记某些图片，追加到末尾
        used = set(re.findall(r"!\[Figure \d+\]", md))
        for img_idx, img_path in image_map.items():
            if f"![Figure {img_idx}]" not in md:
                md += f"\n![Figure {img_idx}]({img_path})\n"

        return (page_range, md)

    def convert(self, page_range: tuple = None) -> str:
        """执行全文转换"""
        start_time = time.time()

        if page_range:
            start_page, end_page = page_range
            end_page = min(end_page, self.parser.total_pages)
        else:
            start_page = 1
            end_page = self.parser.total_pages

        total_pages = end_page - start_page + 1
        logger.info(f"Converting {total_pages} pages (p.{start_page}-{end_page})...")

        # 分组：检测跨页表格，合并需要一起处理的页面
        logger.info("Detecting cross-page tables and grouping pages...")
        groups = self._build_page_groups(start_page, end_page)
        merged_count = sum(1 for g in groups if g[1] - g[0] > 0)
        logger.info(f"  {len(groups)} groups ({merged_count} merged groups with cross-page content)")

        # 并发处理
        total_groups = len(groups)
        results = [None] * total_groups
        done_count = 0

        with ThreadPoolExecutor(max_workers=self.workers) as executor:
            futures = {}
            for i, group in enumerate(groups):
                f = executor.submit(self._process_group, group)
                futures[f] = i

            for future in as_completed(futures):
                idx = futures[future]
                group = groups[idx]
                try:
                    _, md = future.result()
                    results[idx] = md
                    done_count += 1
                    if done_count % 20 == 0 or done_count == total_groups:
                        elapsed = time.time() - start_time
                        speed = done_count / elapsed if elapsed > 0 else 0
                        eta = (total_groups - done_count) / speed if speed > 0 else 0
                        logger.info(
                            f"  [{done_count}/{total_groups}] "
                            f"{speed:.1f} groups/s, ETA {eta:.0f}s"
                        )
                except Exception as e:
                    logger.error(f"  Group p.{group[0]}-{group[1]} failed: {e}")
                    results[idx] = f"\n<!-- Pages {group[0]}-{group[1]} conversion failed: {e} -->\n"
                    done_count += 1

        # 合并
        md_parts = []
        for i, md in enumerate(results):
            group = groups[i]
            if group[0] == group[1]:
                md_parts.append(f"<!-- Page {group[0]} -->")
            else:
                md_parts.append(f"<!-- Pages {group[0]}-{group[1]} -->")
            md_parts.append(md if md else "")
            md_parts.append("\n---\n")

        full_md = "\n".join(md_parts)

        # 保存
        output_name = self.pdf_path.stem + ".md"
        output_path = self.output_dir / output_name
        output_path.write_text(full_md, encoding="utf-8")

        total_time = time.time() - start_time
        speed = total_pages / total_time if total_time > 0 else 0
        logger.info("=" * 60)
        logger.info(f"Done! {total_pages} pages in {total_time:.1f}s ({speed:.1f} pages/s)")
        logger.info(f"Output: {output_path}")
        logger.info(f"Images: {self.image_dir}")

        self.parser.close()
        return str(output_path)
