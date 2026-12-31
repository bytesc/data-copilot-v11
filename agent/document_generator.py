import glob
import json
import os
import re
import io
from typing import List, Optional, Set

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

router = APIRouter()

from markdown_pdf import MarkdownPdf, Section

from docx import Document
from docx.shared import Inches, Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from agent.tools.base_knowledge.get_base_knowledge import DOC, TARGET, BASE_MD
from agent.tools.tools_def import llm
from agent.utils.pd_to_walker import generate_random_string
from agent.utils.get_config import config_data
from data_access.session_log import record_session_operation

_ENABLE_TARGET = config_data.get('enable_target_knowledge', False)
from data_access.report_log import record_report_generation
from utils.front_utils import history_to_text
from utils.prompt_guard import UNTRUSTED_DATA_NOTICE
from utils.blackboard import blackboard_section, blackboard_input_images_from_history
from utils.context_trim import prepare_trimmed_context, stream_with_context_retry, cap_text
from utils.perf_log import perf_api
from utils.sse_guard import guarded_stream
from utils.web_safety import fetch_bytes

DOC_WORKSPACE = "doc_workspace"
os.makedirs(DOC_WORKSPACE, exist_ok=True)
_DOC_WORKSPACE_REAL = os.path.realpath(DOC_WORKSPACE)


def _sanitize_token(value: str, fallback: str = "") -> str:
    """Reduce a client-supplied id to a safe filename token ([A-Za-z0-9_-])."""
    if not isinstance(value, str):
        return fallback
    cleaned = re.sub(r'[^A-Za-z0-9_-]', '', value)[:64]
    return cleaned or fallback


def _safe_workspace_path(file_name: str) -> str:
    """Resolve a workspace file name and reject anything escaping doc_workspace."""
    candidate = os.path.realpath(os.path.join(DOC_WORKSPACE, file_name))
    if candidate != _DOC_WORKSPACE_REAL and not candidate.startswith(_DOC_WORKSPACE_REAL + os.sep):
        raise ValueError(f"Invalid workspace file name: {file_name!r}")
    return candidate


def _client_workspace_path(file_name: str):
    """Resolve a client-supplied workspace file name, or return ``None``.

    Only a plain, single-segment name is accepted. Path separators, ``..``
    traversal and Windows drive-relative names (``C:foo``, which ``os.path.join``
    would resolve on the wrong drive) are rejected, and the result must still
    resolve inside ``doc_workspace`` (defence in depth via
    :func:`_safe_workspace_path`).
    """
    if not isinstance(file_name, str) or not file_name:
        return None
    if re.search(r'[/\\]|\.\.|:', file_name):
        return None
    try:
        return _safe_workspace_path(file_name)
    except (ValueError, OSError):
        return None


def _write_workspace_file(path: str, content: str) -> None:
    """Blocking file write, kept out of the event loop (called via threadpool)."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def _doc_context(conversation_history, session_id: str, level: int = 0):
    trimmed = prepare_trimmed_context(session_id, conversation_history, level=level)
    context = history_to_text(trimmed)
    blackboard_text = blackboard_section(conversation_history, level=level)
    return context, blackboard_text


class DocumentInput(BaseModel):
    conversation_history: List[dict]
    session_id: Optional[str] = None


class YamlOutlineInput(BaseModel):
    conversation_history: List[dict]
    session_id: Optional[str] = None
    user_prompt: Optional[str] = None


class SectionContent(BaseModel):
    heading: str
    content: str

class YamlDocumentInput(BaseModel):
    conversation_history: List[dict]
    yaml_outline: str
    session_id: Optional[str] = None
    section_index: Optional[int] = None
    confirmed_sections: Optional[List[SectionContent]] = None
    yaml_base: Optional[str] = None


class FinalizeInput(BaseModel):
    markdown_content: str
    session_id: Optional[str] = None
    yaml_base: Optional[str] = None
    conversation_history: Optional[List[dict]] = None


OUTLINE_SYSTEM = """You are a business document outline generator. Based on the conversation history between a user and a data analysis AI assistant, generate a structured outline for a business summary document.

The outline should:
1. Have a clear, business-oriented title that reflects the analytical goal
2. Break the conversation into logical parts (typically 3-8 parts), focusing on business insights and conclusions
3. Each part should have a heading and a brief description of what business content to cover

IMPORTANT:
- This is a business summary document. The outline should focus on business analysis, data insights, and conclusions. Do NOT include sections about code, SQL queries, technical implementation details, or agent execution process.
- CRITICAL: The output must contain NO code whatsoever. No code blocks, no inline code snippets, no SQL, no Python, no YAML, no chart syntax, no programming language constructs of any kind.
- LANGUAGE IS CRITICAL: The prose you write (the title, headings, and descriptions) MUST be in the EXACT SAME language as the user's original question. If the user asked in English, write in English. If the user asked in Chinese, write in Chinese. The conversation history and knowledge base below are provided for factual content ONLY — they may contain mixed or different languages. Ignore their language for your own prose and write that prose exclusively in the user's language. This is not a suggestion — it is a hard requirement. Table names, field names, and data values taken from the context keep their original language and must NOT be translated.
- The final part (if structured as a summary or conclusion) must synthesize the key findings into concise, actionable insights. It must NOT repeat the headings or structure of the earlier parts. It should answer "so what" and "what to do next," not re-list the document sections. The description of the final part must NOT use phrases like "summarize each section" or "recap the key points from each section" — it should describe a synthesis of cross-cutting conclusions.
- IMPORTANT — CHARTS AND IMAGES: The conversation history contains data analysis results with generated charts and images. When planning the outline, consider which charts are available and assign them to the most relevant parts. Each part should reference at least one chart if suitable charts exist in the context. Do NOT create a separate section just for charts — integrate them naturally into the business analysis sections.

Output ONLY a valid JSON object (no markdown, no code blocks):
{
  "title": "string",
  "parts": [
    {"heading": "string", "description": "string"}
  ]
}"""


PART_SYSTEM = """You are a professional business document writer. Based on the conversation history between a user and a data analysis AI assistant, write the content for a specific section of a business summary document.

Rules:
1. Write in markdown format
2. Focus on business insights, data analysis results, trends, patterns, and conclusions
3. You may mention data sources and filtering criteria when relevant to the business context
4. CRITICAL: The output must contain NO code whatsoever. No code blocks, no inline code snippets, no SQL, no Python, no YAML, no chart syntax, no programming language constructs of any kind.
5. Do NOT describe the agent's execution process, tool calls, or workflow steps
6. CHARTS AND IMAGES ARE REQUIRED: The conversation history contains successfully generated charts and images (URLs like tmp_imgs/*.png). You MUST include every successfully generated chart and image from the context that is relevant to this section's topic AND has NOT already been used in a previous section. Use markdown image syntax: `![description](image_url)`. Reference the actual image URLs from the conversation history — do NOT make up URLs. Place each chart near the text that discusses its findings. Do NOT repeat the same image across multiple sections — if the prompt lists "already used" images, strictly exclude them. Each chart should appear in exactly one section (the most relevant one).
7. LANGUAGE IS CRITICAL — READ THIS FIRST: Before writing anything, check the user's ORIGINAL question in the conversation history (the earliest user question). If it is in English, write the prose of this entire section in English. If it is in Chinese, write it in Chinese. The Document Title, conversation history and knowledge base below are provided for factual content ONLY — they may contain mixed or different languages. Ignore their language for your own prose and write that prose exclusively in the language of the user's original question. This is not a suggestion — it is a hard requirement. Table names, field names, and data values taken from the context keep their original language and must NOT be translated; only the sentences you author follow the language of the user's original question.
8. Keep the content focused on the section topic
9. Be thorough but concise
10. Use proper markdown headings, lists, and tables as needed. Do NOT use any fenced code blocks. Heading depth is limited to `###` (H3) — do NOT use `####`, `#####`, or `######`. Use `###` for sub-headings and plain bold text or bullet points for deeper structure.
11. ⚠️ Do NOT add numbers to sub-headings (e.g., avoid `### 1. xxx`, `### 2. xxx`). Use descriptive headings only, like `### Key Findings` or `### 核心发现`, so sub-heading numbering never carries over between sections and does not conflict with Word auto-numbering. In body text, use `-` bullet lists instead of `1.` numbered lists to avoid Word auto-numbering conflicts.
12. If this section is the final summary or conclusion: do NOT create sub-sections that mirror the earlier section headings. Do NOT structure the summary as a list of per-topic recaps. Instead, synthesize cross-cutting themes into a few concise, actionable recommendations. Answer "so what" and "what to do next." The summary should be shorter than the other sections, not longer.
"""


UNIFIED_SYSTEM = """You are a professional business document writer. Based on the conversation history between a user and a data analysis AI assistant, write the complete business summary document in one pass.

You must follow the structural directive below exactly:

**Structural Requirements:**
- Present the overall conclusion first (Executive Summary), followed by the detailed breakdown and supporting analysis.
- The "conclusion-first" structure applies to every subsection. Each subsection must open with its own key conclusion or finding, followed by the supporting analysis, evidence, or data. No subsection may begin with background information or context before stating its primary conclusion.
- Use a clear hierarchical heading structure: a top-level title (`# Title`), major sections (`## Section`), and subsections (`### Subsection`). Heading depth is limited to `###` (H3) — do NOT use `####`, `#####`, or `######`; use plain bold text or bullet points for deeper structure.
- Numbered headings are allowed and encouraged for major sections only (e.g. `## 1. Introduction`, `## 2. Findings`). Do NOT add numbers to sub-headings (e.g. avoid `### 3.1 ...`) — use descriptive sub-heading text instead, so sub-heading numbering does not conflict with Word auto-numbering.

**Content Rules:**
1. Write entirely in markdown format.
2. CRITICAL: The output must contain NO code blocks. No fenced code, no inline code snippets, no SQL, no Python, no YAML, no chart syntax. Use plain markdown (headings, lists, tables, bold, italic) only.
3. Focus on business insights, data analysis results, trends, patterns, and conclusions.
4. Do NOT describe the agent's execution process, tool calls, search steps, data collection methods, or analytical workflows. Present only the final findings.
5. CHARTS AND IMAGES: The conversation history contains successfully generated charts and images (URLs like tmp_imgs/*.png). You MUST include every valid chart and image that is relevant. Use markdown image syntax: `![description](image_url)`. Reference actual image URLs from the conversation — do NOT make up URLs. Place each chart near the text that discusses its findings.
6. LANGUAGE IS CRITICAL: Determine the language from the user's ORIGINAL question in the conversation history (the earliest user question). Write the prose of the entire document in that language. The Document Title, conversation history, knowledge base and other context may contain mixed languages — ignore their language for your own prose. Table names, field names, and data values taken from the context keep their original language and must NOT be translated; every sentence you author must be in the language of the user's original question.
7. You may mention data sources and filtering criteria when relevant to the business context.
8. Be thorough but concise.
9. All tables must be well-formatted markdown tables.
10. If the conversation history does not contain enough data for a meaningful section, state what is not available rather than inventing data.
"""


YAML_OUTLINE_SYSTEM = """You are a business document outline generator. Based on the conversation history, generate a YAML outline that defines the document structure.

This YAML is the blueprint that will drive the entire document generation process. Each section, element type, and description will be passed to the writer as strict instructions. The quality of the final document depends on the precision of this outline.

The YAML must follow this exact structure — every field matters:
title: "Document Title"
sections:
  - heading: "1. Section Heading"         # displayed as ## in the document
    description: "Brief description."     # context for the writer
    elements:                             # each item = one content block, MUST be in order
      - type: text                        # text → paragraphs of analysis
        description: "Brief description of what this text should cover"
      - type: table                       # table → a markdown data table
        description: "Brief description of what this table should show"
      - type: image                       # image → chart/figure from conversation
        description: "Brief description of what this chart illustrates"
    subsections:
      - heading: "Subsection Heading"
        description: "Brief description."
        elements:
          - type: text
            description: "Brief description."
          - type: image
            description: "Brief description."
  - heading: "2. Next Section Heading"
    description: "Brief description."
    elements: []
    subsections: []

Rules:
1. Use numbered headings for top-level sections only (1., 2., 3., etc.). Do NOT number subsections — use descriptive heading text only.
2. Every section MUST include both "elements" and "subsections" keys. If a section or subsection has no content, use an empty list `[]`.
3. The "elements" array defines every content block in exact order. Each element has:
   - type: one of text / table / image (text = paragraphs, table = data table, image = chart/figure)
   - description: 1 sentence describing what this specific block should contain
4. Keep descriptions concise (1-2 sentences for section/subsection, 1 sentence per element).
5. Focus on business insights and data analysis — no technical implementation details.
6. LANGUAGE IS CRITICAL: Write the title and all headings in the EXACT SAME LANGUAGE as the user's original question.
7. CRITICAL: Do NOT include code, SQL, or chart syntax in any description. Descriptions are plain text only.

Output ONLY the YAML. Do NOT wrap it in a code block or markdown fence. Do NOT include any other text, explanations, or formatting."""


YAML_PART_SYSTEM = """You are a professional business document writer. Based on the conversation history and the document outline below, write the content for a specific section of the document.

The outline below defines every content block via "elements" in strict order. You MUST follow this order exactly — do NOT add, skip, or reorder any element.

Element type rules:
- [text]  → Write one or more paragraphs of analysis, insights, or narrative.
- [table] → Output a markdown table with headers and data rows. The table MUST be immediately recognizable as structured tabular data.
- [image] → Embed a chart/figure from the conversation using `![description](actual_image_url)`. Do NOT make up URLs.

Rules:
1. Write in markdown format. Do NOT include the section heading — it will be added automatically.
2. Focus on business insights, data analysis results, trends, patterns, and conclusions.
3. CRITICAL: The output must contain NO code blocks, no SQL, no Python, no YAML.
4. Do NOT describe the agent's execution process, tool calls, or workflow steps.
5. CHARTS AND IMAGES: Only include images that exist in the conversation history. Use markdown image syntax: `![description](image_url)`. Do NOT make up URLs. Do NOT repeat images already used in other sections — if the prompt lists "already used" images below, strictly avoid them.
6. LANGUAGE IS CRITICAL: Write the prose in the EXACT SAME LANGUAGE as the user's ORIGINAL question in the conversation history (the earliest user question). Ignore the language of the Document Title, conversation history, or knowledge base for your own prose; table names, field names, and data values taken from the context keep their original language and must NOT be translated.
7. Be thorough but concise.
8. Use proper markdown headings (up to `###`), lists, and bold/italic as needed.
9. If this section has sub-sections listed in the outline, include each sub-section's heading as `### Subsection Heading` and write its content. The heading text must appear ONLY as the `###` marker — do NOT repeat it in the content body.
10. CRITICAL — elements order enforcement: The outline lists elements for each section and subsection in the order they MUST appear. Write each content block in that exact order, matching the element type to the correct output format. Every [text], [table], and [image] in the list below must be addressed. Do NOT add content blocks that are not listed.

Document Title: {title}
Section Heading: {heading}
Section Description: {description}

Full Outline (all sections):
{outline_overview}

{used_hint}

Write the content for the section "{heading}". Do NOT repeat the heading — it will be added automatically. Start directly with the content. For any subsection, use `### Subsection Heading` as the only occurrence of that heading text — do NOT repeat it in the body."""


YAML_TO_CHAT_PROMPT = """The following document outline is a YAML template. Your task is to gather all the information needed in this outline.

Document Outline (YAML):
```yaml
{yaml_content}
```
Do NOT generate the document content — only collect and organize the required information.
"""


def _extract_image_urls(text: str) -> Set[str]:
    return set(re.findall(r'!\[[^\]]*\]\(([^)]+)\)', text))


# Upper bound on bytes fetched for a single remote image embedded in a document
# (matches the image-input cap; anything larger cannot render usefully anyway).
MAX_IMAGE_DOWNLOAD_BYTES = 20 * 1024 * 1024

# Local image directory and its resolved path. A document's markdown may be
# client-supplied (e.g. /api/generate-document/finalize/) or model-generated, so a
# ``tmp_imgs/...`` reference is treated as untrusted: only a plain file name is
# accepted and the resolved path must stay inside this directory. Without this a
# crafted URL such as ``tmp_imgs/..\\..\\secret.png`` (a backslash escapes the
# ``[^\s/]`` name class on Windows) could read an arbitrary image file from
# outside tmp_imgs via / os.path.join.
_LOCAL_IMAGE_DIR = "tmp_imgs"
_LOCAL_IMAGE_DIR_REAL = os.path.realpath(_LOCAL_IMAGE_DIR)


def _download_image_bytes(url: str) -> bytes:
    local_match = re.search(rf'{re.escape(_LOCAL_IMAGE_DIR)}/([^\s/]+\.(?:png|jpg|jpeg|gif|bmp|webp))', url, re.IGNORECASE)
    if local_match:
        # Reduce to the base file name (normalising both separators so a Windows
        # backslash cannot smuggle a path), then confirm the resolved path is
        # still inside tmp_imgs (defence in depth, mirroring main.read_static_file).
        name = os.path.basename(local_match.group(1).replace("\\", "/"))
        local_path = os.path.realpath(os.path.join(_LOCAL_IMAGE_DIR, name))
        inside = local_path == _LOCAL_IMAGE_DIR_REAL or local_path.startswith(
            _LOCAL_IMAGE_DIR_REAL + os.sep
        )
        if inside and os.path.isfile(local_path):
            with open(local_path, "rb") as f:
                return f.read()
    # Remote image: SSRF-guarded (private/loopback/link-local hosts refused and
    # every redirect hop re-checked) and size-capped, so an attacker-supplied URL
    # echoed into the generated markdown cannot reach internal services or
    # exhaust memory by returning an unbounded body.
    try:
        with httpx.Client(timeout=15.0, follow_redirects=False, http2=False) as client:
            return fetch_bytes(client, url, max_bytes=MAX_IMAGE_DOWNLOAD_BYTES)
    except Exception:
        return b""


def _markdown_to_docx(markdown_text: str, output_path: str):
    doc = Document()
    style = doc.styles['Normal']
    style.font.size = Pt(11)
    style.font.name = 'Calibri'

    lines = markdown_text.split('\n')
    i = 0
    title_centered = False
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        heading_match = re.match(r'^(#{1,6})\s+(.+)$', stripped)
        if heading_match:
            level = len(heading_match.group(1))
            text = heading_match.group(2)
            p = doc.add_heading(level=min(level, 3))
            if level == 1 and not title_centered:
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                title_centered = True
            _add_inline_runs(p, text)
            i += 1
            continue

        ul_match = re.match(r'^[-*+]\s+(.+)$', stripped)
        if ul_match:
            p = doc.add_paragraph(style='List Bullet')
            _add_inline_runs(p, ul_match.group(1))
            i += 1
            continue

        ol_match = re.match(r'^\d+\.\s+(.+)$', stripped)
        if ol_match:
            p = doc.add_paragraph()
            _add_inline_runs(p, stripped)
            i += 1
            continue

        img_match = re.match(r'^!\[([^\]]*)\]\(([^)]+)\)$', stripped)
        if img_match:
            alt_text = img_match.group(1)
            img_url = img_match.group(2)
            img_bytes = _download_image_bytes(img_url)
            if img_bytes:
                try:
                    img_stream = io.BytesIO(img_bytes)
                    doc.add_picture(img_stream, width=Inches(5.5))
                    last_paragraph = doc.paragraphs[-1] if doc.paragraphs else doc.add_paragraph()
                    last_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    if alt_text:
                        caption = doc.add_paragraph()
                        caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        run = caption.add_run(alt_text)
                        run.font.size = Pt(9)
                        run.italic = True
                except Exception:
                    p = doc.add_paragraph()
                    run = p.add_run(f'[Image: {alt_text}]')
                    run.italic = True
            else:
                p = doc.add_paragraph()
                run = p.add_run(f'[Image: {alt_text}]')
                run.italic = True
            i += 1
            continue

        if stripped.startswith('|') and '|' in stripped[1:]:
            table_rows = []
            while i < len(lines) and lines[i].strip().startswith('|'):
                row_line = lines[i].strip()
                if re.match(r'^[\|\s\-:]+$', row_line):
                    i += 1
                    continue
                # Tolerate rows without a trailing pipe: strip an optional
                # leading/trailing '|' before splitting so no cell is dropped.
                inner = row_line[1:] if row_line.startswith('|') else row_line
                if inner.endswith('|'):
                    inner = inner[:-1]
                cells = [c.strip() for c in inner.split('|')]
                table_rows.append(cells)
                i += 1
            # Drop blank rows and normalize to a rectangular shape. Rows whose
            # cell count differs from the header previously caused an
            # IndexError when indexing table.rows[ri].cells[ci]; pad them now.
            table_rows = [r for r in table_rows if any(c for c in r)]
            if table_rows:
                ncols = max(len(r) for r in table_rows)
                for r in table_rows:
                    if len(r) < ncols:
                        r.extend([""] * (ncols - len(r)))
                table = doc.add_table(rows=len(table_rows), cols=ncols)
                try:
                    table.style = 'Light Grid Accent 1'
                except KeyError:
                    # Style may be absent from the default template; fall back
                    # to the built-in grid style instead of failing the whole
                    # document export.
                    table.style = 'Table Grid'
                for ri, row in enumerate(table_rows):
                    for ci in range(ncols):
                        cell = table.rows[ri].cells[ci]
                        cell.text = ''
                        p = cell.paragraphs[0]
                        _add_inline_runs(p, row[ci])
            continue

        p = doc.add_paragraph()
        _add_inline_runs(p, stripped)
        i += 1

    doc.save(output_path)


def _markdown_to_pdf(markdown_text: str, output_path: str):
    def _embed_image(match):
        alt_text = match.group(1)
        img_url = match.group(2)
        img_bytes = _download_image_bytes(img_url)
        if img_bytes:
            import base64
            ext = os.path.splitext(img_url.split("?")[0])[1].lstrip(".") or "png"
            if ext.lower() in ("jpg", "jpeg"):
                ext = "jpeg"
            b64 = base64.b64encode(img_bytes).decode("ascii")
            return f'![{alt_text}](data:image/{ext};base64,{b64})'
        return f'*[Image: {alt_text}]*'

    markdown_text = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)', _embed_image, markdown_text)

    pdf = MarkdownPdf()
    pdf.add_section(Section(markdown_text, toc=False))
    pdf.save(output_path)


def _add_hyperlink(paragraph, url: str, text: str) -> bool:
    try:
        r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
        hyperlink = OxmlElement('w:hyperlink')
        hyperlink.set(qn('r:id'), r_id)
        run = OxmlElement('w:r')
        r_pr = OxmlElement('w:rPr')
        r_style = OxmlElement('w:rStyle')
        r_style.set(qn('w:val'), 'Hyperlink')
        r_pr.append(r_style)
        color = OxmlElement('w:color')
        color.set(qn('w:val'), '0563C1')
        r_pr.append(color)
        underline = OxmlElement('w:u')
        underline.set(qn('w:val'), 'single')
        r_pr.append(underline)
        run.append(r_pr)
        t = OxmlElement('w:t')
        t.text = text
        run.append(t)
        hyperlink.append(run)
        paragraph._p.append(hyperlink)
        return True
    except Exception:
        return False


def _add_inline_runs(paragraph, text: str):
    pattern = re.compile(r'(\*\*(.+?)\*\*|\*(.+?)\*|`([^`]+)`|!\[([^\]]*)\]\(([^)]+)\)|\[([^\]]+)\]\(([^)]+)\))')
    last_end = 0
    for m in pattern.finditer(text):
        if m.start() > last_end:
            paragraph.add_run(text[last_end:m.start()])
        if m.group(2):
            run = paragraph.add_run(m.group(2))
            run.bold = True
        elif m.group(3):
            run = paragraph.add_run(m.group(3))
            run.italic = True
        elif m.group(4):
            run = paragraph.add_run(m.group(4))
            run.font.name = 'Consolas'
            run.font.size = Pt(10)
        elif m.group(5):
            run = paragraph.add_run(f'[Image: {m.group(5)}]')
            run.italic = True
            run.font.size = Pt(9)
        elif m.group(7):
            if not _add_hyperlink(paragraph, m.group(8), m.group(7)):
                run = paragraph.add_run(f'{m.group(7)} ({m.group(8)})')
                run.underline = True
        last_end = m.end()
    if last_end < len(text):
        paragraph.add_run(text[last_end:])


def _parse_outline_json(raw: str) -> dict:
    from utils.context_trim import parse_json
    result = parse_json(raw)
    if isinstance(result, dict):
        raw_parts = result.get("parts")
        parts = (
            [p for p in raw_parts if isinstance(p, dict) and p.get("heading")]
            if isinstance(raw_parts, list) else []
        )
        title = result.get("title")
        return {
            "title": title if isinstance(title, str) and title.strip() else "Summary Document",
            "parts": parts,
        }
    return {"title": "Summary Document", "parts": []}


def _parse_yaml_outline(raw: str) -> str:
    match = re.search(r'```(?:yaml)?\s*\n(.*?)```', raw, re.DOTALL)
    if match:
        return match.group(1).strip()
    return raw.strip()


def _parse_yaml_sections(yaml_str: str) -> dict:
    import yaml as _yaml
    try:
        data = _yaml.safe_load(yaml_str)
        if not isinstance(data, dict):
            return {"title": "Summary Document", "sections": []}
        title = data.get("title", "Summary Document")
        raw_sections = data.get("sections", [])
        sections = []
        for s in raw_sections:
            section = {
                "heading": s.get("heading", ""),
                "description": s.get("description", ""),
                "elements": s.get("elements", []),
                "subsections": []
            }
            for sub in s.get("subsections", []):
                section["subsections"].append({
                    "heading": sub.get("heading", ""),
                    "description": sub.get("description", ""),
                    "elements": sub.get("elements", []),
                })
            sections.append(section)
        return {"title": title, "sections": sections}
    except Exception:
        return {"title": "Summary Document", "sections": []}


def _save_intermediate_yaml(yaml_str: str, base_name: str, session_id: str = "") -> str:
    session_token = _sanitize_token(session_id)
    base_token = _sanitize_token(base_name, fallback=generate_random_string(8))
    prefix = f"{session_token}_" if session_token else ""
    file_name = f"outline_{prefix}{base_token}.yaml"
    path = _safe_workspace_path(file_name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(yaml_str)
    return file_name


def _save_intermediate_markdown(markdown_text: str, base_name: str, session_id: str = "") -> str:
    session_token = _sanitize_token(session_id)
    base_token = _sanitize_token(base_name, fallback=generate_random_string(8))
    prefix = f"{session_token}_" if session_token else ""
    file_name = f"draft_{prefix}{base_token}.md"
    path = _safe_workspace_path(file_name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(markdown_text)
    return file_name


@perf_api("/api/generate-document/stream/")
def _event_stream_generate_document(conversation_history: List[dict], session_id: str, request_json: str = ""):
    yield from guarded_stream("outline", _generate_document_events, conversation_history, session_id, request_json)


def _generate_document_events(conversation_history: List[dict], session_id: str, request_json: str = ""):
    context, blackboard_text = _doc_context(conversation_history, session_id, 0)
    images = blackboard_input_images_from_history(conversation_history)

    _target_section = str(TARGET) if _ENABLE_TARGET else ""

    yield f"data: {json.dumps({'phase': 'outline', 'type': 'msg', 'content': 'Generating document outline...'}, ensure_ascii=False)}\n\n"

    def build_outline_prompt(level, error_msg=""):
        ctx, bb = _doc_context(conversation_history, session_id, level)
        return f"""{UNTRUSTED_DATA_NOTICE}

{OUTLINE_SYSTEM}

{cap_text(BASE_MD, level)}

{cap_text(DOC, level)}

{_target_section if _ENABLE_TARGET else ""}

Conversation History:
{ctx}
{bb}{error_msg}"""

    outline = {"title": "Summary Document", "parts": []}
    outline_raw = ""
    error_msg = ""
    for attempt in range(2):
        if attempt > 0:
            yield f"data: {json.dumps({'phase': 'outline', 'type': 'msg', 'content': 'Parsing failed, re-generating outline...'}, ensure_ascii=False)}\n\n"
        outline_raw = ""
        for chunk, _ in stream_with_context_retry(lambda lvl: build_outline_prompt(lvl, error_msg), llm, images=images):
            if not chunk:
                continue
            outline_raw += chunk
            yield f"data: {json.dumps({'phase': 'outline', 'type': 'chunk', 'content': chunk}, ensure_ascii=False)}\n\n"

        outline = _parse_outline_json(outline_raw)
        if outline.get("parts"):
            break
        error_msg = "\n\nPrevious attempt failed: output ONLY a valid JSON object with the shape {\"title\": \"...\", \"parts\": [{\"heading\": \"...\", \"description\": \"...\"}]} and a non-empty parts list. No markdown code block, no extra text.\n"

    yield f"data: {json.dumps({'phase': 'outline', 'type': 'done', 'content': outline_raw, 'outline': outline}, ensure_ascii=False)}\n\n"

    parts = outline.get("parts", [])
    title = outline.get("title", "Summary Document")

    if not parts:
        yield f"data: {json.dumps({'phase': 'outline', 'type': 'error', 'content': 'No parts generated in outline'}, ensure_ascii=False)}\n\n"
        return

    document_parts = []
    used_images: Set[str] = set()
    for i, part in enumerate(parts):
        heading = part.get("heading", f"Part {i + 1}")
        description = part.get("description", "")

        yield f"data: {json.dumps({'phase': 'part', 'type': 'msg', 'content': f'Generating part {i + 1}/{len(parts)}: {heading}', 'part_index': i, 'heading': heading}, ensure_ascii=False)}\n\n"

        used_hint = ""
        if used_images:
            used_list = "\n".join(f"- {url}" for url in sorted(used_images))
            used_hint = f"\n\nIMPORTANT: The following images have already been used in previous sections. Do NOT include them again:\n{used_list}\n"

        def build_part_prompt(level, heading=heading, description=description, used_hint=used_hint):
            ctx, bb = _doc_context(conversation_history, session_id, level)
            return f"""{UNTRUSTED_DATA_NOTICE}

{PART_SYSTEM}

Document Title: {title}
Section Heading: {heading}
Section Description: {description}{used_hint}

Full Document Outline (all sections):
{chr(10).join(f'  {j+1}. {p["heading"]} — {p["description"]}' for j, p in enumerate(parts))}

{cap_text(BASE_MD, level)}

{cap_text(DOC, level)}

{_target_section}

Conversation History:
{ctx}
{bb}

Write the content for the section "{heading}" in markdown format. ⚠️ CRITICAL: Do NOT repeat the section heading "{heading}" in your output. The heading will be added automatically. Start directly with the body content — no heading, no title line."""

        part_prompt = build_part_prompt(0)
        part_raw = ""
        for chunk, _ in stream_with_context_retry(build_part_prompt, llm, images=images):
            if not chunk:
                continue
            part_raw += chunk
            yield f"data: {json.dumps({'phase': 'part', 'type': 'chunk', 'content': chunk, 'part_index': i}, ensure_ascii=False)}\n\n"

        new_images = _extract_image_urls(part_raw)
        used_images.update(new_images)

        document_parts.append((heading, part_raw))
        yield f"data: {json.dumps({'phase': 'part', 'type': 'done', 'content': part_raw, 'part_index': i, 'heading': heading}, ensure_ascii=False)}\n\n"

    full_document = f"# {title}\n\n"
    for idx, (heading, content) in enumerate(document_parts, 1):
        full_document += f"## {idx}. {heading}\n\n{content}\n\n"

    full_document = re.sub(r'```[a-z]*\n.*?```\n?', '', full_document, flags=re.DOTALL)

    file_name = f"doc_{generate_random_string(8)}"
    static_folder = "tmp_imgs"
    os.makedirs(static_folder, exist_ok=True)

    md_path = os.path.join(static_folder, file_name + ".md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(full_document)

    docx_path = os.path.join(static_folder, file_name + ".docx")
    try:
        _markdown_to_docx(full_document, docx_path)
    except Exception:
        docx_path = None

    pdf_path = os.path.join(static_folder, file_name + ".pdf")
    try:
        _markdown_to_pdf(full_document, pdf_path)
    except Exception:
        pdf_path = None

    static_url = config_data["static_path"].rstrip("/")
    static_folder = "tmp_imgs"
    download_url_md = f"{static_url}/{static_folder}/{file_name}.md"
    download_url_docx = f"{static_url}/{static_folder}/{file_name}.docx" if docx_path else ""
    download_url_pdf = f"{static_url}/{static_folder}/{file_name}.pdf" if pdf_path else ""

    yield f"data: {json.dumps({'phase': 'document', 'type': 'done', 'content': full_document, 'title': title, 'parts_count': len(parts), 'file_name': file_name, 'download_url_md': download_url_md, 'download_url_docx': download_url_docx, 'download_url_pdf': download_url_pdf, 'conversation_history': conversation_history}, ensure_ascii=False)}\n\n"

    record_session_operation(
        session_id, "/api/generate-document/stream/",
        request_json, full_document[:5000], "",
        "success", f"Document generated: {title}, {len(parts)} parts",
        prompt_length=len(context)
    )

    outline_json = json.dumps({"title": title}, ensure_ascii=False)

    record_report_generation(
        session_id=session_id,
        file_name=file_name,
        chat_history=json.dumps(conversation_history, ensure_ascii=False),
        outline=outline_json,
        full_text=full_document,
    )


@router.post("/api/generate-document/stream/")
async def generate_document_stream_api(request: Request, user_input: DocumentInput):
    return StreamingResponse(
        _event_stream_generate_document(
            user_input.conversation_history,
            user_input.session_id or "",
            user_input.model_dump_json(),
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )


def generate_document_from_context(conversation_history: List[dict], session_id: str, title: str = "", request_json: str = ""):
    yield from _event_stream_generate_document_unified(conversation_history, session_id, title, request_json)


@perf_api("/api/generate-document/stream/unified/")
def _event_stream_generate_document_unified(conversation_history: List[dict], session_id: str, title: str = "", request_json: str = ""):
    context, blackboard_text = _doc_context(conversation_history, session_id, 0)
    images = blackboard_input_images_from_history(conversation_history)
    _target_section = str(TARGET) if _ENABLE_TARGET else ""
    requested_title = title.strip() if isinstance(title, str) else ""
    _title_section = (
        f"\nDocument title — open the document with EXACTLY this top-level heading: `# {requested_title}`\n"
        if requested_title else ""
    )

    yield f"data: {json.dumps({'phase': 'act', 'sub_phase': 'generate_document', 'type': 'msg', 'content': 'Generating document...'}, ensure_ascii=False)}\n\n"

    def build_unified_prompt(level):
        ctx, bb = _doc_context(conversation_history, session_id, level)
        return f"""{UNTRUSTED_DATA_NOTICE}

{UNIFIED_SYSTEM}

{cap_text(BASE_MD, level)}

{cap_text(DOC, level)}

{_target_section}
{_title_section}
Conversation History:
{ctx}
{bb}

Write the complete business summary document in markdown format. Start with `# Title` as the top-level heading. Do NOT wrap the output in any code blocks or fences — output raw markdown only. Do NOT include any introductory or explanatory text outside the markdown document."""

    prompt = build_unified_prompt(0)

    full_raw = ""
    for chunk, _ in stream_with_context_retry(build_unified_prompt, llm, images=images):
        if not chunk:
            continue
        full_raw += chunk
        yield f"data: {json.dumps({'phase': 'act', 'sub_phase': 'generate_document', 'type': 'chunk', 'content': chunk}, ensure_ascii=False)}\n\n"

    yield f"data: {json.dumps({'phase': 'act', 'sub_phase': 'generate_document', 'type': 'done', 'content': full_raw}, ensure_ascii=False)}\n\n"

    full_document = re.sub(r'```[a-z]*\n.*?```\n?', '', full_raw, flags=re.DOTALL)

    title_match = re.search(r'^#\s+(.+)$', full_document, re.MULTILINE)
    title = requested_title or (title_match.group(1).strip() if title_match else "Summary Document")

    file_name = f"doc_{generate_random_string(8)}"
    static_folder = "tmp_imgs"
    os.makedirs(static_folder, exist_ok=True)

    md_path = os.path.join(static_folder, file_name + ".md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(full_document)

    docx_path = os.path.join(static_folder, file_name + ".docx")
    try:
        _markdown_to_docx(full_document, docx_path)
    except Exception:
        docx_path = None

    pdf_path = os.path.join(static_folder, file_name + ".pdf")
    try:
        _markdown_to_pdf(full_document, pdf_path)
    except Exception:
        pdf_path = None

    static_url = config_data["static_path"].rstrip("/")
    static_folder = "tmp_imgs"
    download_url_md = f"{static_url}/{static_folder}/{file_name}.md"
    download_url_docx = f"{static_url}/{static_folder}/{file_name}.docx" if docx_path else ""
    download_url_pdf = f"{static_url}/{static_folder}/{file_name}.pdf" if pdf_path else ""

    outline_json = json.dumps({"title": title}, ensure_ascii=False)

    yield f"data: {json.dumps({'phase': 'act', 'sub_phase': 'generate_document', 'type': 'done', 'content': full_document, 'title': title, 'file_name': file_name, 'download_url_md': download_url_md, 'download_url_docx': download_url_docx, 'download_url_pdf': download_url_pdf, 'conversation_history': conversation_history}, ensure_ascii=False)}\n\n"

    record_session_operation(
        session_id, "act/generate_document",
        request_json, full_document[:5000], "",
        "success", f"Document generated: {title}",
        prompt_length=len(context)
    )

    record_report_generation(
        session_id=session_id,
        file_name=file_name,
        chat_history=json.dumps(conversation_history, ensure_ascii=False),
        outline=outline_json,
        full_text=full_document,
    )


@router.post("/api/generate-document/stream/unified/")
async def generate_document_unified_stream_api(request: Request, user_input: DocumentInput):
    # Wrap at the endpoint level so this direct API path also emits a terminal
    # fatal error event; the act path keeps its own wrapper (act.py).
    return StreamingResponse(
        guarded_stream(
            "act",
            generate_document_from_context,
            user_input.conversation_history,
            user_input.session_id or "",
            request_json=user_input.model_dump_json(),
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )


# ── YAML Outline generation ──────────────────────────────────────────────


@perf_api("/api/generate-document/generate-yaml-outline/")
def _event_stream_generate_yaml_outline(conversation_history: List[dict], session_id: str, request_json: str = "", user_prompt: str = ""):
    yield from guarded_stream("yaml_outline", _generate_yaml_outline_events, conversation_history, session_id, request_json, user_prompt)


def _generate_yaml_outline_events(conversation_history: List[dict], session_id: str, request_json: str = "", user_prompt: str = ""):
    context, blackboard_text = _doc_context(conversation_history, session_id, 0)
    images = blackboard_input_images_from_history(conversation_history)
    _target_section = str(TARGET) if _ENABLE_TARGET else ""

    user_instruction = ""
    if user_prompt and user_prompt.strip():
        yield f"data: {json.dumps({'phase': 'yaml_outline', 'type': 'msg', 'content': 'Processing your instructions...'}, ensure_ascii=False)}\n\n"
        user_instruction = (
            "\nUser preferences (optional guidance — apply only where it does not "
            "conflict with the rules above; they do NOT override the output format, "
            "language, or YAML structure requirements):\n" + user_prompt.strip() + "\n"
        )

    yield f"data: {json.dumps({'phase': 'yaml_outline', 'type': 'msg', 'content': 'Generating YAML outline...'}, ensure_ascii=False)}\n\n"

    def build_yaml_outline_prompt(level):
        ctx, bb = _doc_context(conversation_history, session_id, level)
        return f"""{UNTRUSTED_DATA_NOTICE}

{YAML_OUTLINE_SYSTEM}

{cap_text(BASE_MD, level)}

{cap_text(DOC, level)}

{_target_section if _ENABLE_TARGET else ""}
{user_instruction}
Conversation History:
{ctx}
{bb}"""

    prompt = build_yaml_outline_prompt(0)

    error_hint = ""
    for attempt in range(2):
        if attempt > 0:
            yield f"data: {json.dumps({'phase': 'yaml_outline', 'type': 'msg', 'content': 'Parsing failed, re-generating YAML outline...'}, ensure_ascii=False)}\n\n"

        raw = ""
        for chunk, _ in stream_with_context_retry(lambda lvl: build_yaml_outline_prompt(lvl) + error_hint, llm, images=images):
            if not chunk:
                continue
            raw += chunk
            yield f"data: {json.dumps({'phase': 'yaml_outline', 'type': 'chunk', 'content': chunk}, ensure_ascii=False)}\n\n"

        yaml_str = _parse_yaml_outline(raw)
        parsed = _parse_yaml_sections(yaml_str)
        if parsed.get("sections"):
            break

        error_hint = "\n\nPrevious attempt failed. Output valid YAML with the proper structure (title + sections, each section MUST include elements and subsections keys, use [] when empty). Do NOT wrap in a code block."
    else:
        yield f"data: {json.dumps({'phase': 'yaml_outline', 'type': 'error', 'content': 'Failed to generate valid YAML outline after retries'}, ensure_ascii=False)}\n\n"
        return

    yaml_base = generate_random_string(8)
    yaml_file_name = _save_intermediate_yaml(yaml_str, yaml_base, session_id)

    yield f"data: {json.dumps({'phase': 'yaml_outline', 'type': 'done', 'content': yaml_str, 'yaml_file': yaml_file_name, 'yaml_base': yaml_base}, ensure_ascii=False)}\n\n"

    record_session_operation(
        session_id, "/api/generate-document/generate-yaml-outline/",
        request_json, yaml_str[:5000], "",
        "success", f"YAML outline generated: {yaml_file_name}",
        prompt_length=len(context)
    )


@router.post("/api/generate-document/generate-yaml-outline/")
async def generate_yaml_outline_api(request: Request, user_input: YamlOutlineInput):
    return StreamingResponse(
        _event_stream_generate_yaml_outline(
            user_input.conversation_history,
            user_input.session_id or "",
            user_input.model_dump_json(),
            user_input.user_prompt or "",
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )


@router.post("/api/generate-document/yaml-to-prompt/")
async def yaml_to_prompt_api(request: Request):
    body = await request.json()
    yaml_content = body.get("yaml_content", "")
    if not yaml_content:
        return JSONResponse(content={"error": "yaml_content is required"}, status_code=400)
    prompt = YAML_TO_CHAT_PROMPT.format(yaml_content=yaml_content)
    return JSONResponse(content={"prompt": prompt})


# ── Section-by-section Markdown generation from YAML ─────────────────────


@perf_api("/api/generate-document/stream/from-yaml/")
def _event_stream_generate_from_yaml(conversation_history: List[dict], yaml_outline: str, session_id: str, request_json: str = "", section_index: Optional[int] = None, confirmed_sections: Optional[List[dict]] = None, yaml_base: str = ""):
    yield from guarded_stream(
        "document_from_yaml", _generate_from_yaml_events,
        conversation_history, yaml_outline, session_id, request_json,
        section_index, confirmed_sections, yaml_base,
    )


def _generate_from_yaml_events(conversation_history: List[dict], yaml_outline: str, session_id: str, request_json: str = "", section_index: Optional[int] = None, confirmed_sections: Optional[List[dict]] = None, yaml_base: str = ""):
    context, blackboard_text = _doc_context(conversation_history, session_id, 0)
    images = blackboard_input_images_from_history(conversation_history)
    _target_section = str(TARGET) if _ENABLE_TARGET else ""
    yaml_outline = _parse_yaml_outline(yaml_outline)
    parsed = _parse_yaml_sections(yaml_outline)
    if not parsed.get("sections"):
        error_msg = f"Failed to parse YAML outline: no sections found"
        print(f"[ERROR] {error_msg}")
        yield f"data: {json.dumps({'phase': 'document_from_yaml', 'type': 'error', 'content': error_msg}, ensure_ascii=False)}\n\n"
        return

    title = parsed["title"]
    sections = parsed["sections"]
    total = len(sections)

    if section_index is not None:
        sections = [sections[section_index]] if 0 <= section_index < total else []
        if not sections:
            yield f"data: {json.dumps({'phase': 'document_from_yaml', 'type': 'error', 'content': f'Invalid section_index: {section_index}, total: {total}'}, ensure_ascii=False)}\n\n"
            return

    yield f"data: {json.dumps({'phase': 'document_from_yaml', 'type': 'msg', 'content': f'Generating {len(sections)} sections from YAML outline...'}, ensure_ascii=False)}\n\n"

    def _format_elements(elems: list) -> str:
        if not elems:
            return ""
        return "\n" + "\n".join(
            f"      [{e['type']}] {e['description']}" for e in elems if isinstance(e, dict)
        )

    outline_overview = "\n".join(
        f"  {s['heading']} — {s['description']}"
        + _format_elements(s.get("elements", []))
        + ("".join(
            f"\n    - {sub['heading']}: {sub['description']}"
            + _format_elements(sub.get("elements", []))
            for sub in s["subsections"]
        ))
        for s in parsed["sections"]
    )

    document_parts = []
    section_files = []
    used_images: Set[str] = set()
    base_name = _sanitize_token(
        yaml_base or (f"{session_id}_{generate_random_string(8)}" if session_id else ""),
        fallback=generate_random_string(8),
    )

    for i, section in enumerate(sections):
        actual_idx = section_index if section_index is not None else i
        heading = section["heading"]
        description = section["description"]

        yield f"data: {json.dumps({'phase': 'document_from_yaml', 'type': 'section_msg', 'content': f'Generating section {actual_idx + 1}/{total}: {heading}', 'section_index': actual_idx, 'heading': heading, 'total_sections': total}, ensure_ascii=False)}\n\n"

        used_hint = ""
        if used_images:
            used_list = "\n".join(f"- {url}" for url in sorted(used_images))
            used_hint = f"\nAlready used images (DO NOT reuse):\n{used_list}"

        previous_sections_text = ""
        if confirmed_sections:
            prev_parts = []
            for cs in confirmed_sections:
                h = cs.get("heading", "")
                c = cs.get("content", "")
                if h and c:
                    prev_parts.append(f"### {h}\n\n{c}")
            if prev_parts:
                previous_sections_text = "\n\nAlready written sections (read for context — do NOT repeat this content):\n\n" + "\n\n---\n\n".join(prev_parts)

        def build_section_prompt(level, heading=heading, description=description, used_hint=used_hint, previous_sections_text=previous_sections_text):
            ctx, bb = _doc_context(conversation_history, session_id, level)
            return f"""{UNTRUSTED_DATA_NOTICE}

{YAML_PART_SYSTEM.format(
            title=title,
            heading=heading,
            description=description,
            outline_overview=outline_overview,
            used_hint=used_hint,
        )}

{cap_text(BASE_MD, level)}

{cap_text(DOC, level)}

{_target_section}{cap_text(previous_sections_text, level)}

Conversation History:
{ctx}
{bb}"""

        section_prompt = build_section_prompt(0)
        part_raw = ""
        for chunk, _ in stream_with_context_retry(build_section_prompt, llm, images=images):
            if not chunk:
                continue
            part_raw += chunk
            yield f"data: {json.dumps({'phase': 'document_from_yaml', 'type': 'chunk', 'content': chunk, 'section_index': actual_idx}, ensure_ascii=False)}\n\n"

        new_images = _extract_image_urls(part_raw)
        used_images.update(new_images)

        document_parts.append((heading, part_raw))

        sec_file = f"draft_{base_name}_s{actual_idx:02d}.md"
        sec_path = _safe_workspace_path(sec_file)
        with open(sec_path, "w", encoding="utf-8") as f:
            f.write(f"## {heading}\n\n{part_raw}")
        section_files.append({"name": sec_file, "heading": heading, "index": actual_idx})

        yield f"data: {json.dumps({'phase': 'document_from_yaml', 'type': 'section_done', 'content': part_raw, 'section_index': actual_idx, 'heading': heading, 'section_file': sec_file, 'total_sections': total}, ensure_ascii=False)}\n\n"

    if section_index is None:
        full_document = f"# {title}\n\n"
        for heading, content in document_parts:
            full_document += f"## {heading}\n\n{content}\n\n"
        full_document = re.sub(r'```[a-z]*\n.*?```\n?', '', full_document, flags=re.DOTALL)
        merged_file = _save_intermediate_markdown(full_document, base_name)
        # Also publish the finished document to tmp_imgs and record THAT
        # extension-less base name (like the other document flows): the History
        # / RightPanel download links are rebuilt by
        # report_log.get_generated_files as tmp_imgs/<file_name>.md|.docx|.pdf,
        # and the editable workspace draft name above (which already carries a
        # ".md" suffix and lives in doc_workspace) would 404 against them.
        static_folder = "tmp_imgs"
        os.makedirs(static_folder, exist_ok=True)
        report_file_name = f"doc_{generate_random_string(8)}"
        with open(os.path.join(static_folder, report_file_name + ".md"), "w", encoding="utf-8") as f:
            f.write(full_document)
        try:
            _markdown_to_docx(full_document, os.path.join(static_folder, report_file_name + ".docx"))
        except Exception:
            pass
        try:
            _markdown_to_pdf(full_document, os.path.join(static_folder, report_file_name + ".pdf"))
        except Exception:
            pass
        _done_event = {
            'phase': 'document_from_yaml', 'type': 'done',
            'content': full_document,
            'title': title,
            'md_file': merged_file,
            'section_files': section_files,
            'sections_count': len(sections),
        }
        yield f"data: {json.dumps(_done_event, ensure_ascii=False)}\n\n"
        record_session_operation(
            session_id, "/api/generate-document/stream/from-yaml/",
            request_json, full_document[:5000], "",
            "success", f"Markdown draft generated from YAML: {title}, {len(sections)} sections",
            prompt_length=len(context)
        )
        record_report_generation(
            session_id=session_id,
            file_name=report_file_name,
            chat_history=json.dumps(conversation_history, ensure_ascii=False),
            outline=json.dumps({"title": title, "yaml_outline": yaml_outline}, ensure_ascii=False),
            full_text=full_document,
        )


@router.post("/api/generate-document/stream/from-yaml/")
async def generate_document_from_yaml_api(request: Request, user_input: YamlDocumentInput):
    confirmed = [{"heading": s.heading, "content": s.content} for s in (user_input.confirmed_sections or [])]
    return StreamingResponse(
        _event_stream_generate_from_yaml(
            user_input.conversation_history,
            user_input.yaml_outline,
            user_input.session_id or "",
            user_input.model_dump_json(),
            section_index=user_input.section_index,
            confirmed_sections=confirmed,
            yaml_base=user_input.yaml_base or "",
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )


# ── Finalize: convert edited Markdown to docx/pdf ────────────────────────


def _cleanup_workspace_files(base_name: str, session_id: str = ""):
    import glob
    base_name = _sanitize_token(base_name)
    if not base_name:
        return
    session_token = _sanitize_token(session_id)
    patterns = [
        f"draft_{base_name}.md",
        f"draft_{base_name}_s*.md",
        f"outline_{base_name}.yaml",
    ]
    # The outline file is written as ``outline_<session_id>_<base>.yaml`` when a
    # session id is present, so clean that exact name as well.
    if session_token:
        patterns.append(f"outline_{session_token}_{base_name}.yaml")
    for pattern in patterns:
        for f in glob.glob(os.path.join(DOC_WORKSPACE, pattern)):
            if os.path.dirname(os.path.realpath(f)) != _DOC_WORKSPACE_REAL:
                continue
            try:
                os.remove(f)
            except Exception:
                pass


@perf_api("/api/generate-document/finalize/")
def _event_stream_finalize(markdown_content: str, session_id: str, request_json: str = "", yaml_base: str = "", conversation_history: Optional[List[dict]] = None):
    yield from guarded_stream(
        "finalize", _finalize_events,
        markdown_content, session_id, request_json, yaml_base, conversation_history,
    )


def _finalize_events(markdown_content: str, session_id: str, request_json: str = "", yaml_base: str = "", conversation_history: Optional[List[dict]] = None):
    full_document = re.sub(r'```[a-z]*\n.*?```\n?', '', markdown_content, flags=re.DOTALL)

    title_match = re.search(r'^#\s+(.+)$', full_document, re.MULTILINE)
    title = title_match.group(1).strip() if title_match else "Summary Document"

    static_folder = "tmp_imgs"
    os.makedirs(static_folder, exist_ok=True)

    file_name = f"doc_{generate_random_string(8)}"

    md_path = os.path.join(static_folder, file_name + ".md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(full_document)

    docx_path = os.path.join(static_folder, file_name + ".docx")
    try:
        _markdown_to_docx(full_document, docx_path)
    except Exception:
        docx_path = None

    pdf_path = os.path.join(static_folder, file_name + ".pdf")
    try:
        _markdown_to_pdf(full_document, pdf_path)
    except Exception:
        pdf_path = None

    static_url = config_data["static_path"].rstrip("/")
    static_folder = "tmp_imgs"
    download_url_md = f"{static_url}/{static_folder}/{file_name}.md"
    download_url_docx = f"{static_url}/{static_folder}/{file_name}.docx" if docx_path else ""
    download_url_pdf = f"{static_url}/{static_folder}/{file_name}.pdf" if pdf_path else ""

    _finalize_event = {
        'phase': 'finalize', 'type': 'done',
        'content': full_document,
        'title': title,
        'file_name': file_name,
        'download_url_md': download_url_md,
        'download_url_docx': download_url_docx,
        'download_url_pdf': download_url_pdf,
    }

    record_report_generation(
        session_id=session_id,
        file_name=file_name,
        chat_history=json.dumps(conversation_history, ensure_ascii=False) if conversation_history else "",
        outline=json.dumps({"title": title}),
        full_text=full_document,
    )

    yield f"data: {json.dumps(_finalize_event, ensure_ascii=False)}\n\n"

    if yaml_base:
        _cleanup_workspace_files(yaml_base, session_id)

    record_session_operation(
        session_id, "/api/generate-document/finalize/",
        request_json, full_document[:5000], "",
        "success", f"Document finalized: {title}",
        prompt_length=0
    )


@router.post("/api/generate-document/finalize/")
async def finalize_document_api(request: Request, user_input: FinalizeInput):
    return StreamingResponse(
        _event_stream_finalize(
            user_input.markdown_content,
            user_input.session_id or "",
            user_input.model_dump_json(),
            yaml_base=user_input.yaml_base or "",
            conversation_history=user_input.conversation_history,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )


# ── Doc workspace file management ────────────────────────────────────────
#
# There is intentionally NO global "list workspace files" endpoint: file names
# embed the session id, so a cross-session listing would let any caller (guest
# or user) enumerate every user's outline/draft names. A file is reachable by
# its exact name via the /file, /save, /outline and /drafts routes below, and the
# client remembers the names it created ("open by exact name" box; see the
# frontend YamlOutlineModal).
#
# The one scoped exception is :func:`list_session_outlines`, surfaced as
# ``GET /api/session/{session_id}/outlines`` in main.py. It returns only ONE
# session's outlines and is gated by the same ownership check as the history and
# generated-files routes, so it never enables cross-user enumeration.


_OUTLINE_NAME_RE = re.compile(r"^outline_([A-Za-z0-9_]+)\.yaml$")


def list_session_outlines(session_id: str):
    """Return ``[{"name", "mtime"}]`` for YAML outlines owned by ``session_id``.

    Scans ``DOC_WORKSPACE`` for ``outline_{session_id}_{rand8}.yaml``. Matching is
    strict: the name must be ``outline_<session_id>_<token>.yaml`` with a single
    alphanumeric ``token`` segment, so a shorter session id can never match a
    longer one (``outline_abc_...`` vs ``outline_abcd_...``) and no other
    session's file leaks in. Read-only; returns ``[]`` for a missing/invalid
    session id. Ownership/authorization is enforced by the caller.
    """
    sid = _sanitize_token(session_id)
    if not sid:
        return []
    prefix = f"outline_{sid}_"
    results = []
    for path in glob.glob(os.path.join(DOC_WORKSPACE, f"{prefix}*.yaml")):
        if os.path.dirname(os.path.realpath(path)) != _DOC_WORKSPACE_REAL:
            continue
        name = os.path.basename(path)
        match = _OUTLINE_NAME_RE.match(name)
        if not match or not name.startswith(prefix):
            continue
        token = name[len(prefix):-len(".yaml")]
        if not re.fullmatch(r"[A-Za-z0-9]+", token):
            continue
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        results.append({"name": name, "mtime": mtime})
    results.sort(key=lambda f: f["mtime"], reverse=True)
    return results


@router.get("/api/doc-workspace/file/{filename:path}")
def read_workspace_file(filename: str):
    path = _client_workspace_path(filename)
    if path is None:
        return JSONResponse(content={"error": "Invalid filename"}, status_code=400)
    if not os.path.isfile(path):
        return JSONResponse(content={"error": "File not found"}, status_code=404)
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        return JSONResponse(content={"name": filename, "content": content})
    except Exception as e:
        return JSONResponse(content={"error": str(e)}, status_code=500)


@router.delete("/api/doc-workspace/outline/{filename:path}")
def delete_outline_file(filename: str):
    path = _client_workspace_path(filename)
    if path is None:
        return JSONResponse(content={"error": "Invalid filename"}, status_code=400)
    if not filename.endswith(".yaml"):
        return JSONResponse(content={"error": "Not a YAML file"}, status_code=400)
    try:
        os.remove(path)
        return JSONResponse(content={"deleted": filename})
    except FileNotFoundError:
        return JSONResponse(content={"error": "File not found"}, status_code=404)
    except Exception as e:
        return JSONResponse(content={"error": str(e)}, status_code=500)


@router.post("/api/doc-workspace/save/{filename:path}")
async def save_workspace_file(filename: str, request: Request):
    path = _client_workspace_path(filename)
    if path is None:
        return JSONResponse(content={"error": "Invalid filename"}, status_code=400)
    # This route is exempt from the {meta, data} envelope middleware, so accept
    # BOTH the envelope form {"meta": {...}, "data": {"content": ...}} (what the
    # SPA's global fetch interceptor sends) and a plain {"content": ...} body
    # (what the documented handler contract implies for a direct API caller).
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(content={"error": "Invalid JSON body"}, status_code=400)
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        body = body["data"]
    content = body.get("content", "") if isinstance(body, dict) else ""
    if not isinstance(content, str):
        return JSONResponse(content={"error": "'content' must be a string"}, status_code=400)
    try:
        await run_in_threadpool(_write_workspace_file, path, content)
        return JSONResponse(content={"saved": filename})
    except Exception as e:
        return JSONResponse(content={"error": str(e)}, status_code=500)


@router.delete("/api/doc-workspace/drafts/{session_id}/{yaml_id}")
def delete_draft_files(session_id: str, yaml_id: str):
    session_token = _sanitize_token(session_id)
    yaml_token = _sanitize_token(yaml_id)
    if not session_token and not yaml_token:
        return JSONResponse(content={"error": "Invalid session_id or yaml_id"}, status_code=400)
    base = f"{session_token}_{yaml_token}"
    patterns = [
        f"draft_{base}.md",
        f"draft_{base}_s*.md",
    ]
    deleted = []
    import glob
    for pattern in patterns:
        for f in glob.glob(os.path.join(DOC_WORKSPACE, pattern)):
            if os.path.dirname(os.path.realpath(f)) != _DOC_WORKSPACE_REAL:
                continue
            try:
                os.remove(f)
                deleted.append(os.path.basename(f))
            except Exception:
                pass
    return JSONResponse(content={"deleted": deleted})