"""
AI结构化引擎 - 调用LLM将页面原始内容解析为结构化需求
支持 OpenAI API 兼容格式
"""
import json
import re
import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass
class StructuredRequirement:
    seq: int
    req_id: str
    version: str
    name: str
    page_range: str
    purpose: str
    verification_method: str
    description: str
    has_image: bool
    image_paths: list = field(default_factory=list)
    notes: str = ""


SYSTEM_PROMPT = """You are a requirements document parsing expert. Given raw text and table data from PDF pages, extract structured SWRS requirement information.

You MUST respond with ONLY a valid JSON object, no markdown fences, no extra text.

Output format:
{
    "purpose": "Purpose field content - copy exactly from source",
    "verification_method": "Verification Method value - copy exactly from source",
    "legacy_id": "Legacy ID value, empty string if none",
    "change_log": "Version change notes, empty string if none",
    "description": "COMPLETE Requirement Description - see rules below",
    "has_image": false,
    "image_count": 0,
    "notes": ""
}

CRITICAL RULES for "description" field:
1. COPY THE FULL ORIGINAL TEXT VERBATIM. Do NOT summarize, shorten, paraphrase, or omit anything.
2. Include EVERY sentence, EVERY bullet point, EVERY condition, EVERY signal name exactly as written.
3. For pseudocode/logic: preserve exact formatting, indentation, signal names, operators, values.
4. If content spans multiple pages, include ALL content from ALL pages.
5. NEVER write "see above", "similar to", "same as", or any shorthand. Always write the full content.

IMAGE PLACEHOLDER RULES:
When you encounter an [IMAGE on page X ...] marker in the source text:
- Replace it with a NUMBERED placeholder: [IMAGE 1: description], [IMAGE 2: description], etc.
- Number them sequentially starting from 1, in the order they appear in the text
- The description should be based on the surrounding context (e.g. what the text says the figure shows)
- Set "has_image": true and "image_count": N (total number of images)
- Example: if text says "The light distribution is shown below:" followed by an image marker,
  write: "The light distribution is shown below:\n[IMAGE 1: Light distribution diagram of Country Light (Class C in ECE R123)]"
- If there are 3 images, they should be [IMAGE 1: ...], [IMAGE 2: ...], [IMAGE 3: ...]

TABLE FORMATTING RULES (very important):
When you encounter a table, format it as a fixed-width aligned text table using the following rules:
- Use "+" and "-" for borders, "|" for column separators
- Pad each cell with spaces so all columns are aligned
- Include a header separator row
- Example:
+------------------+----------+----------+----------+
| Signal Name      | AHL      | DBL      | ADB      |
+------------------+----------+----------+----------+
| VehSpdLgt E2E    | Failsafe | Default  | NA       |
| VehSpdLgt QF!=3  | Failsafe | Default  | NA       |
+------------------+----------+----------+----------+
- Each column width should fit the longest content in that column
- Include ALL rows, do NOT omit any rows or write "..." or "etc."
- This format ensures readability when displayed in Excel cells with monospace rendering

6. Return ONLY the JSON object."""


class AIExtractor:
    def __init__(self, api_key: str, base_url: str = None,
                 model: str = "gpt-4o", extra_headers: dict = None):
        from openai import OpenAI
        client_kwargs = {"api_key": api_key}
        if base_url:
            client_kwargs["base_url"] = base_url
        if extra_headers:
            client_kwargs["default_headers"] = extra_headers
        self.client = OpenAI(**client_kwargs)
        self.model = model

    def extract_requirements(self, pages: list, toc_entry: dict = None) -> list:
        user_content = self._build_prompt(pages, toc_entry)

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_content}
                ],
                temperature=0.1,
                response_format={"type": "json_object"}
            )
        except Exception as e:
            if "response_format" in str(e) or "json_object" in str(e):
                logger.info("    Model does not support response_format, falling back to plain request")
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_content}
                    ],
                    temperature=0.1
                )
            else:
                raise

        raw = response.choices[0].message.content

        logger.debug(f"    AI raw response (first 200 chars): {repr(raw[:200])}")

        result = self._parse_response(raw)

        if isinstance(result, dict):
            if "requirements" in result:
                return result["requirements"]
            return [result]
        return result

    def _parse_response(self, raw: str) -> dict:
        if not raw or not raw.strip():
            raise ValueError("AI returned empty response")

        text = raw.strip()

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        md_match = re.search(r"```(?:json)?\s*\n?(.*?)\n?\s*```", text, re.DOTALL)
        if md_match:
            try:
                return json.loads(md_match.group(1).strip())
            except json.JSONDecodeError:
                pass

        first_brace = text.find("{")
        last_brace = text.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            candidate = text[first_brace:last_brace + 1]
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                pass

        first_bracket = text.find("[")
        last_bracket = text.rfind("]")
        if first_bracket != -1 and last_bracket != -1 and last_bracket > first_bracket:
            candidate = text[first_bracket:last_bracket + 1]
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                pass

        logger.error(f"    Failed to parse AI response. Raw content:\n{text[:500]}")
        raise ValueError(f"Cannot parse AI response as JSON. First 100 chars: {text[:100]}")

    def _build_prompt(self, pages, toc_entry):
        parts = []
        if toc_entry:
            parts.append(
                f"Target requirement: ID={toc_entry['req_id']}, "
                f"Name={toc_entry['name']}, "
                f"Starting page={toc_entry['page_start']}"
            )
            parts.append(
                "Extract ONLY the content belonging to this requirement. "
                "COPY ALL TEXT VERBATIM - do NOT summarize or shorten.\n"
            )

        # 给图片加全局编号，方便AI对应
        global_img_idx = 0
        for page in pages:
            parts.append(f"--- Page {page.page_num} ---")
            parts.append(f"[TEXT]\n{page.text}")
            if page.tables:
                for i, table in enumerate(page.tables):
                    parts.append(f"\n[TABLE {i+1} on page {page.page_num}]")
                    for row in table:
                        parts.append(" | ".join(str(cell) if cell else "" for cell in row))
            if page.images:
                for img in page.images:
                    global_img_idx += 1
                    parts.append(
                        f"\n[IMAGE #{global_img_idx} on page {page.page_num}: "
                        f"{img['width']}x{img['height']}, format={img['ext']}]"
                    )
            parts.append("")
        return "\n".join(parts)
