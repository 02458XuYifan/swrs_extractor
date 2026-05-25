"""
主控流水线 - 串联 PDF解析 -> AI提取 -> Excel生成
支持并发加速
"""
import time
import logging
from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor, as_completed
from pdf_parser import PDFParser
from ai_extractor import AIExtractor, StructuredRequirement
from excel_generator import ExcelGenerator

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


@dataclass
class PipelineConfig:
    pdf_path: str = ""
    toc_page_range: tuple = (3, 7)
    ai_api_key: str = ""
    ai_base_url: str = ""
    ai_model: str = ""
    ai_extra_headers: dict = field(default_factory=dict)
    output_dir: str = "./output"
    output_name: str = "SWRS_Requirements.xlsx"
    batch_size: int = 5
    max_retries: int = 3
    rate_limit_delay: float = 0.5
    limit: int = 0
    workers: int = 5


class SWRSPipeline:
    def __init__(self, config: PipelineConfig):
        self.config = config
        self.parser = PDFParser(config.pdf_path)
        self.ai = AIExtractor(
            api_key=config.ai_api_key,
            base_url=config.ai_base_url,
            model=config.ai_model,
            extra_headers=config.ai_extra_headers or None
        )
        self.excel = ExcelGenerator(config.output_dir)

    def run(self) -> str:
        start_time = time.time()

        # ========== Step 1: 解析目录 ==========
        logger.info("=" * 60)
        logger.info("Step 1/4: Parsing PDF table of contents...")
        toc_entries = self.parser.extract_toc(self.config.toc_page_range, ai_extractor=self.ai)
        logger.info(f"  Found {len(toc_entries)} requirements")

        if not toc_entries:
            logger.error("  No requirements found! Check TOC page range and regex.")
            return ""

        self._calc_page_ends(toc_entries)

        if self.config.limit > 0:
            toc_entries = toc_entries[:self.config.limit]
            logger.info(f"  --limit {self.config.limit}: only processing first {len(toc_entries)} requirements")

        # ========== Step 2: 预缓存所有PDF页面 ==========
        logger.info("=" * 60)
        logger.info("Step 2/4: Pre-extracting all PDF pages...")
        page_cache = {}
        for entry in toc_entries:
            page_start = entry.page_start
            page_end = entry.page_end if entry.page_end else entry.page_start
            for p in range(page_start, page_end + 1):
                if p not in page_cache:
                    page_cache[p] = self.parser.extract_page_content(p)
        logger.info(f"  Cached {len(page_cache)} unique pages")

        # ========== Step 3: 并发调用AI ==========
        logger.info("=" * 60)
        workers = self.config.workers
        logger.info(f"Step 3/4: AI structuring with {workers} concurrent workers...")

        total = len(toc_entries)
        results = [None] * total
        success_count = 0
        fail_count = 0

        def process_one(idx, entry):
            page_start = entry.page_start
            page_end = entry.page_end if entry.page_end else entry.page_start
            pages = [page_cache[p] for p in range(page_start, page_end + 1)]

            ai_result = self._call_ai_with_retry(pages, {
                "req_id": entry.req_id,
                "name": entry.name,
                "page_start": entry.page_start
            })

            r = ai_result[0] if ai_result else {}
            description = r.get("description", "")

            # 根据AI返回的 image_count 决定保存几张图片
            ai_image_count = r.get("image_count", 0)
            has_image = r.get("has_image", False)

            image_paths = []
            if has_image and ai_image_count > 0:
                all_images = []
                for page in pages:
                    all_images.extend(page.images)
                images_to_save = all_images[:ai_image_count]
                if images_to_save:
                    image_paths = self.excel.save_images(entry.req_id, images_to_save, description)

            # legacy_id 和 change_log 写入备注
            notes_parts = []
            legacy_id = r.get("legacy_id", "")
            change_log = r.get("change_log", "")
            if legacy_id:
                notes_parts.append(f"Legacy ID: {legacy_id}")
            if change_log:
                notes_parts.append(f"Change Log: {change_log}")

            return StructuredRequirement(
                seq=idx + 1,
                req_id=entry.req_id,
                version=entry.version,
                name=entry.name,
                page_range=(
                    f"{page_start}-{page_end}"
                    if page_end != page_start
                    else str(page_start)
                ),
                purpose=r.get("purpose", ""),
                verification_method=r.get("verification_method", ""),
                description=description,
                has_image=has_image and ai_image_count > 0,
                image_paths=image_paths,
                notes="\n".join(notes_parts)
            )

        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_idx = {}
            for i, entry in enumerate(toc_entries):
                future = executor.submit(process_one, i, entry)
                future_to_idx[future] = (i, entry)

            for future in as_completed(future_to_idx):
                idx, entry = future_to_idx[future]
                page_info = f"p.{entry.page_start}" if entry.page_end == entry.page_start else f"p.{entry.page_start}-{entry.page_end}"
                try:
                    req = future.result()
                    results[idx] = req
                    success_count += 1
                    logger.info(
                        f"  ✅ [{success_count + fail_count}/{total}] "
                        f"{entry.req_id}: {entry.name} ({page_info})"
                    )
                except Exception as e:
                    fail_count += 1
                    logger.error(
                        f"  ❌ [{success_count + fail_count}/{total}] "
                        f"{entry.req_id}: {e}"
                    )
                    results[idx] = StructuredRequirement(
                        seq=idx + 1,
                        req_id=entry.req_id,
                        version=entry.version,
                        name=entry.name,
                        page_range=str(entry.page_start),
                        purpose="",
                        verification_method="",
                        description=f"[EXTRACTION FAILED: {e}]",
                        has_image=False,
                        notes="extraction failed - manual check needed"
                    )

        # ========== Step 4: 生成Excel ==========
        logger.info("=" * 60)
        logger.info("Step 4/4: Generating Excel...")
        output_path = self.excel.generate(results, self.config.output_name)

        total_time = time.time() - start_time
        logger.info("=" * 60)
        logger.info(f"Done! Success: {success_count}, Failed: {fail_count}, Total time: {total_time:.1f}s")
        avg = total_time / total if total > 0 else 0
        logger.info(f"  Average: {avg:.1f}s/req with {workers} workers")
        logger.info(f"Output: {output_path}")
        logger.info(f"Images: {self.config.output_dir}/SWRS_Images/")

        self.parser.close()
        return output_path

    def _calc_page_ends(self, entries: list):
        all_starts_sorted = sorted(set(e.page_start for e in entries))

        for entry in entries:
            next_pages = [p for p in all_starts_sorted if p > entry.page_start]
            if next_pages:
                entry.page_end = next_pages[0]
            else:
                entry.page_end = entry.page_start + 2
            entry.page_end = min(entry.page_end, self.parser.total_pages)

    def _call_ai_with_retry(self, pages, toc_entry) -> list:
        for attempt in range(self.config.max_retries):
            try:
                return self.ai.extract_requirements(pages, toc_entry)
            except Exception as e:
                logger.warning(f"    AI call failed (attempt {attempt+1}/{self.config.max_retries}): {e}")
                if attempt < self.config.max_retries - 1:
                    wait = 2 ** attempt
                    logger.info(f"    Retrying in {wait}s...")
                    time.sleep(wait)
        raise RuntimeError(f"AI call failed {self.config.max_retries} consecutive times")
