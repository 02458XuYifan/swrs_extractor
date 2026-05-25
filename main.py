#!/usr/bin/env python3
"""
SWRS Requirement Extractor & PDF to Markdown
"""
import argparse
import yaml
from pathlib import Path
from pipeline import SWRSPipeline, PipelineConfig
from pdf_parser import PDFParser
from ai_extractor import AIExtractor


def load_config(config_path: str) -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    model_cfg = cfg.get("models", [{}])[0]
    return {
        "ai_model": model_cfg.get("model", ""),
        "ai_base_url": model_cfg.get("apiBase", ""),
        "ai_api_key": model_cfg.get("apiKey", ""),
        "ai_extra_headers": model_cfg.get("requestOptions", {}).get("headers", {}),
    }


def run_extract(args, ai, ai_cfg, output_dir, pdf_stem):
    """需求提取模式"""
    p = PDFParser(args.pdf)

    if args.toc_start > 0 and args.toc_end > 0:
        toc_range = (args.toc_start, args.toc_end)
        print(f"Using manually specified TOC range: page {toc_range[0]} - {toc_range[1]}")
    else:
        try:
            toc_range = p.auto_detect_toc(ai_extractor=ai)
        except ValueError as e:
            print(f"Error: {e}")
            p.close()
            return

    if args.debug_toc:
        print("\n--- Raw TOC Text ---")
        p.debug_toc(toc_range)
        print("\n--- Parsed Results ---")
        p.debug_parsed_toc(toc_range, ai_extractor=ai)
        p.close()
        return

    p.close()

    output_name = args.output_name if args.output_name else f"{pdf_stem}.xlsx"

    pipeline_config = PipelineConfig(
        pdf_path=args.pdf,
        toc_page_range=toc_range,
        ai_api_key=ai_cfg["ai_api_key"],
        ai_base_url=ai_cfg["ai_base_url"],
        ai_model=ai_cfg["ai_model"],
        ai_extra_headers=ai_cfg["ai_extra_headers"],
        output_dir=output_dir,
        output_name=output_name,
        rate_limit_delay=args.rate_limit,
        max_retries=args.max_retries,
        limit=args.limit,
        workers=args.workers,
    )

    pipeline = SWRSPipeline(pipeline_config)
    pipeline.run()


def run_markdown(args, ai, output_dir):
    """PDF 转 Markdown 模式"""
    from pdf_to_markdown import PDFToMarkdown

    page_range = None
    if args.page_start > 0 and args.page_end > 0:
        page_range = (args.page_start, args.page_end)
    elif args.page_start > 0:
        page_range = (args.page_start, 99999)
    elif args.page_end > 0:
        page_range = (1, args.page_end)

    converter = PDFToMarkdown(
        pdf_path=args.pdf,
        output_dir=output_dir,
        ai_extractor=ai,
        workers=args.workers,
        rate_limit=args.rate_limit
    )
    converter.convert(page_range=page_range)


def main():
    parser = argparse.ArgumentParser(
        description="SWRS Requirement Extractor & PDF to Markdown",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Default: extract requirements AND convert to Markdown
  python main.py SWRS_doc.pdf

  # Only extract requirements
  python main.py SWRS_doc.pdf --mode extract

  # Only convert to Markdown
  python main.py SWRS_doc.pdf --mode markdown

  # Convert specific page range to Markdown only
  python main.py SWRS_doc.pdf --mode markdown --page-start 1 --page-end 50

  # Debug TOC detection
  python main.py SWRS_doc.pdf --debug-toc
        """
    )

    parser.add_argument("pdf", help="PDF file path")
    parser.add_argument("--mode", choices=["all", "extract", "markdown"], default="all",
                        help="Mode: 'all'=both (default), 'extract'=requirements only, 'markdown'=markdown only")
    parser.add_argument("--toc-start", type=int, default=0, help="TOC start page, 0=auto-detect (default: 0)")
    parser.add_argument("--toc-end", type=int, default=0, help="TOC end page, 0=auto-detect (default: 0)")
    parser.add_argument("--page-start", type=int, default=0, help="Markdown mode: start page (default: first page)")
    parser.add_argument("--page-end", type=int, default=0, help="Markdown mode: end page (default: last page)")
    parser.add_argument("--config", default="config.yaml", help="AI config file path (default: config.yaml)")
    parser.add_argument("--output-dir", default="", help="Output directory (default: ./output/<pdf_name>)")
    parser.add_argument("--output-name", default="", help="Output Excel filename")
    parser.add_argument("--rate-limit", type=float, default=0.1, help="API call interval in seconds (default: 0.1)")
    parser.add_argument("--max-retries", type=int, default=3, help="Max retries on failure (default: 3)")
    parser.add_argument("--limit", type=int, default=0, help="Only extract first N requirements (default: 0=all)")
    parser.add_argument("--workers", type=int, default=20, help="Concurrent AI workers (default: 20)")
    parser.add_argument("--debug-toc", action="store_true", help="Debug: detect TOC and print parsed results")

    args = parser.parse_args()

    if not Path(args.pdf).exists():
        print(f"Error: File not found: {args.pdf}")
        return

    # 加载AI配置
    config_path = Path(args.config)
    if not config_path.exists():
        print(f"Error: Config file not found: {config_path}")
        print(f"Create one from config.yaml.example")
        return

    ai_cfg = load_config(str(config_path))

    ai = AIExtractor(
        api_key=ai_cfg["ai_api_key"],
        base_url=ai_cfg["ai_base_url"],
        model=ai_cfg["ai_model"],
        extra_headers=ai_cfg["ai_extra_headers"] or None
    )

    pdf_stem = Path(args.pdf).stem
    output_dir = args.output_dir if args.output_dir else f"./output/{pdf_stem}"

    # debug-toc 直接走 extract 流程
    if args.debug_toc:
        run_extract(args, ai, ai_cfg, output_dir, pdf_stem)
        return

    # 执行
    if args.mode == "all":
        print("=" * 60)
        print("Phase 1/2: Extracting requirements to Excel...")
        print("=" * 60)
        run_extract(args, ai, ai_cfg, output_dir, pdf_stem)

        print()
        print("=" * 60)
        print("Phase 2/2: Converting PDF to Markdown...")
        print("=" * 60)
        run_markdown(args, ai, output_dir)

    elif args.mode == "extract":
        run_extract(args, ai, ai_cfg, output_dir, pdf_stem)

    elif args.mode == "markdown":
        run_markdown(args, ai, output_dir)


if __name__ == "__main__":
    main()
