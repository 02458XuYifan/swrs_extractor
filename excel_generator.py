"""
Excel生成器 - 将结构化需求输出为Excel文件
"""
import re
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from pathlib import Path


class ExcelGenerator:
    COLUMNS = [
        ("序号", 6),
        ("需求编号(Req ID)", 14),
        ("版本(Version)", 10),
        ("需求名称(Req Name)", 40),
        ("所在页码(Page)", 10),
        ("Purpose", 40),
        ("Verification Method", 18),
        ("需求描述(Requirement Description)", 100),
        ("图片链接(Image Link)", 45),
        ("备注(Notes)", 30),
    ]

    # 橙色主题
    HEADER_FILL = PatternFill("solid", fgColor="ED7D31")
    HEADER_FONT = Font(name="Calibri", bold=True, color="FFFFFF", size=11)
    ROW_EVEN_FILL = PatternFill("solid", fgColor="FBE5D6")
    ROW_ODD_FILL = PatternFill("solid", fgColor="FFFFFF")

    BODY_FONT = Font(name="Calibri", size=10)
    DESC_FONT = Font(name="Cascadia Mono", size=9)
    LINK_FONT = Font(name="Calibri", color="0563C1", underline="single", size=10)

    WRAP_ALIGNMENT = Alignment(wrap_text=True, vertical="top")
    THIN_BORDER = Border(
        left=Side(style="thin", color="D9D9D9"),
        right=Side(style="thin", color="D9D9D9"),
        top=Side(style="thin", color="D9D9D9"),
        bottom=Side(style="thin", color="D9D9D9"),
    )
    HEADER_BORDER = Border(
        left=Side(style="thin", color="C55A11"),
        right=Side(style="thin", color="C55A11"),
        top=Side(style="thin", color="C55A11"),
        bottom=Side(style="medium", color="C55A11"),
    )

    DESC_COL = 8
    IMG_COL = 9
    NOTES_COL = 10

    # 图片文件夹名（相对于Excel文件所在目录）
    IMAGE_DIR_NAME = "SWRS_Images"

    def __init__(self, output_dir: str = "./output"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.image_dir = self.output_dir / self.IMAGE_DIR_NAME
        self.image_dir.mkdir(exist_ok=True)

    def save_images(self, req_id: str, images: list, description: str = "") -> list:
        """
        保存图片，返回相对于Excel文件的路径列表。
        - 单张图：SWRS_Images/{req_id}.ext
        - 多张图：SWRS_Images/{req_id}/IMAGE_N_desc.ext
        """
        if not images:
            return []

        paths = []

        if len(images) == 1:
            img = images[0]
            filename = f"{req_id}.{img['ext']}"
            filepath = self.image_dir / filename
            filepath.write_bytes(img["data"])
            # 相对路径：Excel和SWRS_Images在同一目录下
            paths.append(f"./{self.IMAGE_DIR_NAME}/{filename}")
        else:
            sub_dir = self.image_dir / str(req_id)
            sub_dir.mkdir(parents=True, exist_ok=True)

            for i, img in enumerate(images):
                img_num = i + 1
                img_desc = self._extract_image_desc(description, img_num)
                if img_desc:
                    safe_name = re.sub(r'[<>:"/\\|?*]', '_', img_desc)
                    safe_name = safe_name[:80]
                    filename = f"IMAGE_{img_num}_{safe_name}.{img['ext']}"
                else:
                    filename = f"IMAGE_{img_num}.{img['ext']}"

                filepath = sub_dir / filename
                filepath.write_bytes(img["data"])
                paths.append(f"./{self.IMAGE_DIR_NAME}/{req_id}/{filename}")

        return paths

    def _extract_image_desc(self, description: str, image_num: int) -> str:
        """从描述中提取 [IMAGE N: description] 的描述部分"""
        pattern = rf"\[IMAGE\s+{image_num}\s*:\s*(.+?)\]"
        match = re.search(pattern, description)
        if match:
            return match.group(1).strip()
        return ""

    def generate(self, requirements: list, output_name: str) -> str:
        wb = Workbook()
        ws = wb.active
        ws.title = "SWRS Requirements"

        # 写表头
        for col_idx, (col_name, col_width) in enumerate(self.COLUMNS, 1):
            cell = ws.cell(row=1, column=col_idx, value=col_name)
            cell.font = self.HEADER_FONT
            cell.fill = self.HEADER_FILL
            cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
            cell.border = self.HEADER_BORDER
            ws.column_dimensions[get_column_letter(col_idx)].width = col_width

        ws.row_dimensions[1].height = 30
        ws.freeze_panes = "A2"

        # 写数据
        for row_idx, req in enumerate(requirements, 2):
            num_images = len(req.image_paths) if req.image_paths else 0
            is_even = (row_idx % 2 == 0)
            row_fill = self.ROW_EVEN_FILL if is_even else self.ROW_ODD_FILL

            # 构建图片链接文本
            img_link_text = ""
            img_hyperlink = ""
            if num_images == 1:
                img_desc = self._extract_image_desc(req.description, 1)
                label = img_desc if img_desc else Path(req.image_paths[0]).stem
                img_link_text = f"📎 [IMAGE 1] {label}"
                img_hyperlink = req.image_paths[0]
            elif num_images > 1:
                lines = []
                for i, img_path in enumerate(req.image_paths):
                    img_num = i + 1
                    img_desc = self._extract_image_desc(req.description, img_num)
                    label = img_desc if img_desc else Path(img_path).stem
                    lines.append(f"📎 [IMAGE {img_num}] {label}")
                img_link_text = "\n".join(lines)
                # 多图链接指向子文件夹
                img_hyperlink = f"./{self.IMAGE_DIR_NAME}/{req.req_id}/"

            values = [
                req.seq, req.req_id, req.version, req.name,
                req.page_range, req.purpose, req.verification_method,
                req.description,
                img_link_text,
                req.notes,
            ]

            for col_idx, value in enumerate(values, 1):
                cell = ws.cell(row=row_idx, column=col_idx, value=value)
                cell.alignment = self.WRAP_ALIGNMENT
                cell.border = self.THIN_BORDER
                cell.fill = row_fill
                cell.font = self.BODY_FONT

            # 描述列等宽字体
            ws.cell(row=row_idx, column=self.DESC_COL).font = self.DESC_FONT

            # 图片链接列
            if num_images > 0:
                link_cell = ws.cell(row=row_idx, column=self.IMG_COL)
                link_cell.font = self.LINK_FONT
                link_cell.hyperlink = img_hyperlink

        output_path = self.output_dir / output_name
        wb.save(output_path)
        return str(output_path)
