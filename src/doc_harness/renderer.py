"""Deterministic Markdown -> DOCX renderer (no LLM involved)."""
import re
import shutil
from copy import deepcopy
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

INLINE = re.compile(
    r"(\*\*[^*]+\*\*|\*[^*\s][^*\n]*\*|`[^`]+`"
    r"|\[[^\]]+\]\((?:[^()\s]|\([^()\s]*\))+\)"
    r"|https?://(?:[^\s<>()\[\]]|\([^\s<>()]*\))+)"
)
IMAGE = re.compile(r"^!\[(.*?)\]\((.+?)\)\s*$")
BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
NUMBERED = re.compile(r"^(\s*)(\d+)[.)]\s+(.*)$")
RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


# ----------------------------------------------------------------- helpers
def find_office_binary() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def normalize_url(url: str) -> str | None:
    """Return a safe absolute URL, or None if it cannot be made one."""
    url = url.strip().strip("<>").replace(" ", "%20")
    if re.match(r"^(https?|mailto):", url, re.I):
        return url
    if re.match(r"^[\w-]+(\.[\w-]+)+([/?#]|$)", url):
        return "https://" + url
    return None


def pdf_link_uris(pdf_path: Path) -> list[str] | None:
    """URIs of the clickable links inside a PDF (None if pypdf is unavailable)."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    uris: list[str] = []
    try:
        for page in PdfReader(str(pdf_path)).pages:
            for annot in page.get("/Annots") or []:
                action = annot.get_object().get("/A")
                if action is not None and action.get_object().get("/URI"):
                    uris.append(str(action.get_object()["/URI"]))
    except Exception:
        return None
    return uris


def docx_link_urls(docx_path: Path) -> list[str]:
    """External hyperlink targets stored in a DOCX (in document order, de-duplicated)."""
    import zipfile

    with zipfile.ZipFile(docx_path) as z:
        rels = z.read("word/_rels/document.xml.rels").decode("utf-8")
        doc = z.read("word/document.xml").decode("utf-8")
    targets = dict(
        (rid, url)
        for rid, url in re.findall(r'Id="(rId\d+)"[^>]*Target="(https?://[^"]+)"', rels)
    )
    targets.update(
        (rid, url)
        for url, rid in re.findall(r'Target="(https?://[^"]+)"[^>]*Id="(rId\d+)"', rels)
    )
    ordered = [targets[r] for r in re.findall(r'<w:hyperlink[^>]*r:id="(rId\d+)"', doc) if r in targets]
    return list(dict.fromkeys(u.replace("&amp;", "&") for u in ordered))


def inject_pdf_links(pdf_path: Path, urls: list[str]) -> int:
    """Add clickable link annotations for URLs the PDF converter left unlinked.

    Older LibreOffice versions (e.g. 7.3) drop hyperlinks on DOCX->PDF. This finds each
    URL's printed text in the PDF (even when it wraps across lines) and adds the link.
    Returns the number of links added (0 if dependencies are missing).
    """
    try:
        import pdfplumber
        from pypdf import PdfWriter
        from pypdf.annotations import Link
    except ImportError:
        return 0

    present = set(pdf_link_uris(pdf_path) or [])
    todo = [u for u in dict.fromkeys(urls) if u not in present]
    if not todo:
        return 0

    def norm(t: str) -> str:
        return re.sub(r"[-\s]", "", t)

    found: list[tuple[int, tuple[float, float, float, float], str]] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page_no, page in enumerate(pdf.pages):
            words = page.extract_words(use_text_flow=True)
            height = float(page.height)
            for url in list(todo):
                target = norm(url)
                for i, w in enumerate(words):
                    acc = norm(w["text"])
                    if not acc or not target.startswith(acc):
                        continue
                    j = i
                    while acc != target and j + 1 < len(words):
                        j += 1
                        acc += norm(words[j]["text"])
                        if not target.startswith(acc):
                            break
                    if acc != target:
                        continue
                    lines: dict[int, list[dict]] = {}
                    for part in words[i : j + 1]:
                        lines.setdefault(round(part["top"]), []).append(part)
                    for group in lines.values():
                        x0 = min(g["x0"] for g in group)
                        x1 = max(g["x1"] for g in group)
                        top = min(g["top"] for g in group)
                        bottom = max(g["bottom"] for g in group)
                        found.append((page_no, (x0, height - bottom, x1, height - top), url))
                    todo.remove(url)
                    break
    if not found:
        return 0

    writer = PdfWriter(clone_from=str(pdf_path))
    for page_no, rect, url in found:
        writer.add_annotation(page_number=page_no, annotation=Link(rect=rect, url=url))
    tmp = pdf_path.with_suffix(".linked.pdf")
    with open(tmp, "wb") as f:
        writer.write(f)
    tmp.replace(pdf_path)
    return len({u for _, _, u in found})


def strip_marks(text: str) -> str:
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\*([^*]+)\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text.strip()


def _shade(element_pr, fill: str) -> None:
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    element_pr.append(shd)


def shade_paragraph(p, fill: str) -> None:
    _shade(p._p.get_or_add_pPr(), fill)


def shade_cell(cell, fill: str) -> None:
    _shade(cell._tc.get_or_add_tcPr(), fill)


def left_border(p, color="2B6CB0", size=18) -> None:
    pbdr = OxmlElement("w:pBdr")
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), str(size))
    left.set(qn("w:space"), "8")
    left.set(qn("w:color"), color)
    pbdr.append(left)
    p._p.get_or_add_pPr().append(pbdr)


def mono(run, size=9, color=None) -> None:
    run.font.name = "Consolas"
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), "Consolas")
    run.font.size = Pt(size)
    if color:
        run.font.color.rgb = RGBColor.from_string(color)


def add_hyperlink(p, url: str, text: str, size=None) -> None:
    rid = p.part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), rid)
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "1D4ED8")
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    rpr.append(color)
    rpr.append(underline)
    if size:
        sz = OxmlElement("w:sz")
        sz.set(qn("w:val"), str(int(size * 2)))
        rpr.append(sz)
    run.append(rpr)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    run.append(t)
    link.append(run)
    p._p.append(link)


def add_inline(p, text: str, size=None, bold=False, color=None) -> None:
    for part in INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run = p.add_run(part[2:-2])
            run.bold = True
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            run = p.add_run(part[1:-1])
            mono(run, size=(size or 11) - 1, color="9F1239")
            if size:
                run.font.size = Pt(size - 1)
            continue
        elif part.startswith("[") and "](" in part:
            m = re.match(r"\[([^\]]+)\]\((.+)\)$", part)
            url = normalize_url(m.group(2))
            if url:
                add_hyperlink(p, url, m.group(1), size=size)
                continue
            run = p.add_run(m.group(1))
        elif part.startswith(("http://", "https://")):
            trailing = ""
            while part and part[-1] in ".,;:":
                trailing = part[-1] + trailing
                part = part[:-1]
            add_hyperlink(p, normalize_url(part) or part, part, size=size)
            if trailing:
                tail = p.add_run(trailing)
                if size:
                    tail.font.size = Pt(size)
            continue
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            run = p.add_run(part[1:-1])
            run.italic = True
        else:
            run = p.add_run(part)
        if bold:
            run.bold = True
        if size:
            run.font.size = Pt(size)
        if color:
            run.font.color.rgb = RGBColor.from_string(color)


def _is_block_start(line: str) -> bool:
    s = line.strip()
    return bool(
        not s
        or s.startswith(("```", "|", ">", "#"))
        or IMAGE.match(s)
        or BULLET.match(line)
        or NUMBERED.match(line)
        or RULE.match(line)
    )


def referenced_images(markdown: str) -> list[str]:
    found = []
    for line in markdown.splitlines():
        m = IMAGE.match(line.strip())
        if m:
            found.append(m.group(2).strip())
    return found


# ------------------------------------------------------------------ blocks
# ------------------------------------------------------------ theme helpers
def brand(doc) -> tuple[str, str]:
    """Primary / accent colours taken from the template's Heading 1 / Heading 2 styles."""

    def style_rgb(name: str, default: str) -> str:
        try:
            rgb = doc.styles[name].font.color.rgb
            return str(rgb) if rgb is not None else default
        except Exception:
            return default

    return style_rgb("Heading 1", "1F3A5F"), style_rgb("Heading 2", "2B6CB0")


def tint(hex_color: str, strength: float = 0.9) -> str:
    """Mix a colour with white (strength 0.9 = very light)."""
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (0, 2, 4))
    mix = lambda c: int(c + (255 - c) * strength)  # noqa: E731
    return f"{mix(r):02X}{mix(g):02X}{mix(b):02X}"


class ColumnFlow:
    """Lets wide blocks (title, tables, code, figures) span a multi-column template.

    If the template's last section has N > 1 columns, text flows in N columns and wide
    blocks sit in continuous single-column sections. With 1 column this does nothing.
    """

    def __init__(self, doc):
        self.doc = doc
        self.sect = doc.element.body.sectPr
        cols = self.sect.find(qn("w:cols")) if self.sect is not None else None
        self.n = int(cols.get(qn("w:num"), 1)) if cols is not None else 1
        self.active = self.n > 1
        self.cur = 1 if self.active else self.n
        self.has_content = False
        if self.active:
            self._set_cols(self.sect, 1)

    @staticmethod
    def _set_cols(sect, num: int) -> None:
        cols = sect.find(qn("w:cols"))
        if cols is None:
            return
        cols.set(qn("w:num"), str(num))
        if num == 1 and cols.get(qn("w:sep")):
            del cols.attrib[qn("w:sep")]

    def _break(self) -> None:
        sect = deepcopy(self.sect)
        self._set_cols(sect, self.cur)
        if self.n > 1 and self.cur == self.n:
            src = self.sect.find(qn("w:cols"))
            if src is not None and src.get(qn("w:sep")):
                sect.find(qn("w:cols")).set(qn("w:sep"), src.get(qn("w:sep")))
        for ref in sect.xpath("w:headerReference|w:footerReference"):
            sect.remove(ref)
        if sect.find(qn("w:type")) is None:
            t = OxmlElement("w:type")
            t.set(qn("w:val"), "continuous")
            pg = sect.find(qn("w:pgSz"))
            (pg.addprevious(t) if pg is not None else sect.insert(0, t))
        p = self.doc.add_paragraph()
        ppr = p._p.get_or_add_pPr()
        spacing = OxmlElement("w:spacing")
        for k, v in (("w:before", "0"), ("w:after", "0"), ("w:line", "20"), ("w:lineRule", "exact")):
            spacing.set(qn(k), v)
        ppr.append(spacing)
        rpr = OxmlElement("w:rPr")
        sz = OxmlElement("w:sz")
        sz.set(qn("w:val"), "2")
        rpr.append(sz)
        ppr.append(rpr)
        ppr.append(sect)

    def need(self, kind: str) -> None:
        """Call before adding a block; kind is 'wide' or 'narrow'."""
        if self.active:
            want = 1 if kind == "wide" else self.n
            if want != self.cur:
                if self.has_content:
                    self._break()
                self.cur = want
                self.has_content = False
        self.has_content = True

    def finish(self) -> None:
        if self.active:
            self._set_cols(self.sect, self.cur)


# ------------------------------------------------------------------ blocks
def add_table(doc, rows: list[list[str]], primary: str, zebra: str) -> None:
    ncols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=ncols)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for ri, row in enumerate(rows):
        tr = table.rows[ri]._tr
        trpr = tr.get_or_add_trPr()
        trpr.append(OxmlElement("w:cantSplit"))
        if ri == 0:
            trpr.append(OxmlElement("w:tblHeader"))
        for ci in range(ncols):
            cell = table.cell(ri, ci)
            text = row[ci] if ci < len(row) else ""
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.keep_with_next = ri < len(rows) - 1
            if ri == 0:
                shade_cell(cell, primary)
                add_inline(p, text, size=10, bold=True, color="FFFFFF")
            else:
                if ri % 2 == 0:
                    shade_cell(cell, zebra)
                add_inline(p, text, size=10)
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(4)


def add_code_block(doc, code_lines: list[str]) -> None:
    lines = code_lines or [""]
    keep = len(lines) <= 30
    for i, line in enumerate(lines):
        p = doc.add_paragraph()
        pf = p.paragraph_format
        pf.space_after = Pt(0)
        pf.space_before = Pt(6 if i == 0 else 0)
        pf.line_spacing = 1.0
        pf.left_indent = Inches(0.1)
        pf.right_indent = Inches(0.1)
        pf.keep_with_next = keep and i < len(lines) - 1
        shade_paragraph(p, "F3F4F6")
        mono(p.add_run(line.replace("\t", "    ") or " "), size=8.5)
    tail = doc.add_paragraph()
    tail.paragraph_format.space_after = Pt(4)


def add_image(doc, workspace: Path, alt: str, rel: str, avail) -> str | None:
    img_path = (workspace / rel).resolve()
    if workspace.resolve() not in img_path.parents or not img_path.exists():
        doc.add_paragraph(f"[Missing chart: {rel}]")
        return rel
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.keep_with_next = bool(alt)
    p.paragraph_format.space_before = Pt(6)
    p.add_run().add_picture(str(img_path), width=min(avail, Inches(6.3)))
    if alt:
        names = {st.name for st in doc.styles}
        if "Figure Caption" in names:  # template controls the look
            cap = doc.add_paragraph(alt, style="Figure Caption")
        else:
            cap = doc.add_paragraph()
            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = cap.add_run(alt)
            run.italic = True
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)
    return None


# -------------------------------------------------------------------- main
def render_markdown(
    md_path: Path, workspace: Path, template_path: Path | None, out_docx: Path
) -> list[str]:
    """Render Markdown to DOCX. Returns a list of missing image paths."""
    doc = Document(str(template_path)) if template_path and template_path.exists() else Document()
    sec = doc.sections[-1]
    avail = sec.page_width - sec.left_margin - sec.right_margin
    primary, accent = brand(doc)
    zebra, callout_fill = tint(primary, 0.92), tint(accent, 0.9)
    flow = ColumnFlow(doc)

    lines = md_path.read_text(encoding="utf-8").splitlines()
    missing: list[str] = []
    seen_title = False
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()

        if s.startswith("```"):
            i += 1
            block = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block.append(lines[i])
                i += 1
            flow.need("wide")
            add_code_block(doc, block)
            i += 1
            continue

        if not s or RULE.match(line):
            i += 1
            continue

        m = HEADING.match(s)
        if m:
            level, text = len(m.group(1)), strip_marks(m.group(2))
            nxt = next((x.strip() for x in lines[i + 1 :] if x.strip()), "")
            is_title = level == 1 and not seen_title
            wide_next = nxt.startswith(("```", "|")) or bool(IMAGE.match(nxt))
            flow.need("wide" if (is_title or wide_next) else "narrow")
            if is_title:
                doc.add_heading(text, 0)
                seen_title = True
            else:
                # With a document title (#), sections (##) use Heading 1, sub-sections (###) Heading 2...
                shift = 1 if seen_title else 0
                doc.add_heading(text, max(1, min(level - shift, 3)))
            i += 1
            continue

        m = IMAGE.match(s)
        if m:
            flow.need("wide")
            bad = add_image(doc, workspace, m.group(1).strip(), m.group(2).strip(), avail)
            if bad:
                missing.append(bad)
            i += 1
            continue

        if s.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            if rows:
                flow.need("wide")
                add_table(doc, rows, primary, zebra)
            continue

        flow.need("narrow")

        if s.startswith(">"):
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip().lstrip(">").strip())
                i += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.25)
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(8)
            left_border(p, color=accent)
            shade_paragraph(p, callout_fill)
            add_inline(p, " ".join(q for q in quote if q))
            continue

        m = BULLET.match(line)
        if m:
            style = "List Bullet 2" if len(m.group(1).replace("\t", "    ")) >= 2 else "List Bullet"
            p = doc.add_paragraph(style=style)
            add_inline(p, m.group(2))
            i += 1
            continue

        m = NUMBERED.match(line)
        if m:
            p = doc.add_paragraph()
            pf = p.paragraph_format
            pf.left_indent = Inches(0.35)
            pf.first_line_indent = Inches(-0.25)
            pf.space_after = Pt(4)
            pf.tab_stops.add_tab_stop(Inches(0.35))
            add_inline(p, f"{m.group(2)}.\t{m.group(3)}")
            i += 1
            continue

        para = [s]
        i += 1
        while i < len(lines) and not _is_block_start(lines[i]):
            para.append(lines[i].strip())
            i += 1
        add_inline(doc.add_paragraph(), " ".join(para))

    flow.finish()
    out_docx.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out_docx)
    return missing
