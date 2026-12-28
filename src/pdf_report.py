"""Render a report as a paginated A4 PDF with ReportLab."""

from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    CondPageBreak,
    Image,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
)

from src import __version__
from src.metric_exporter import EXPORTED, WidgetResult
from src.report_model import (
    REPORT_TITLE,
    STATISTICS_NOTE,
    STATUS_LABELS,
    SYNTHETIC_NOTICE,
    TABLE_HEADINGS,
    Report,
    availability,
    service_title,
    table_row,
)

MARGIN = 16 * mm
CONTENT_WIDTH = A4[0] - 2 * MARGIN
FRAME_PADDING = 6  # points that ReportLab adds inside the page margins
MAX_IMAGE_HEIGHT = 110 * mm

_INK = colors.HexColor("#1c2127")
_MUTED = colors.HexColor("#59636e")
_LINE = colors.HexColor("#dde1e6")
_WARN = colors.HexColor("#7a4d00")
_WARN_BG = colors.HexColor("#fff6e0")
_BAD = colors.HexColor("#a32020")

_BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=9.5, leading=13.5, textColor=_INK)
_SMALL = ParagraphStyle("small", _BODY, fontSize=8, leading=11, textColor=_MUTED)
_CELL = ParagraphStyle("cell", _BODY, fontSize=7.5, leading=9.5)
_TITLE = ParagraphStyle("title", _BODY, fontName="Helvetica-Bold", fontSize=20, leading=25)
_H2 = ParagraphStyle(
    "h2", _BODY, fontName="Helvetica-Bold", fontSize=14, leading=18, spaceBefore=10, spaceAfter=6
)
_H3 = ParagraphStyle("h3", _BODY, fontName="Helvetica-Bold", fontSize=10.5, leading=14)
_FAILURE = ParagraphStyle("failure", _BODY, textColor=_BAD)
_NOTICE = ParagraphStyle(
    "notice", _BODY, fontName="Helvetica-Bold", textColor=_WARN, backColor=_WARN_BG,
    borderPadding=6, leftIndent=6, rightIndent=6, spaceBefore=4, spaceAfter=14,
)  # fmt: skip


def render_pdf(report: Report) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=MARGIN - FRAME_PADDING,
        rightMargin=MARGIN - FRAME_PADDING,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=_plain(f"{report.settings.project_name}: {REPORT_TITLE}"),
        author=_plain(report.settings.project_name),
    )
    document.build(_story(report), canvasmaker=_numbered_canvas(report))
    return buffer.getvalue()


def _plain(text: str) -> str:
    """The built-in PDF fonts only cover Windows-1252; show other characters as '?'."""
    return text.encode("cp1252", "replace").decode("cp1252")


def _paragraph(text: str, style: ParagraphStyle = _BODY) -> Paragraph:
    return Paragraph(escape(_plain(text)), style)


def _story(report: Report) -> list[Any]:
    story: list[Any] = []
    if report.synthetic:
        story.append(_paragraph(SYNTHETIC_NOTICE, _NOTICE))
    story += [_paragraph(REPORT_TITLE, _TITLE), _paragraph(STATUS_LABELS[report.status], _SMALL)]
    story.append(Spacer(1, 4 * mm))
    details = [[_paragraph(k, _SMALL), _paragraph(v)] for k, v in report.details()]
    story.append(Table(details, colWidths=[38 * mm, CONTENT_WIDTH - 38 * mm], style=_PLAIN_TABLE))

    story.append(_paragraph("Executive summary", _H2))
    story += [_paragraph(line) for line in report.summary()]
    story.append(Spacer(1, 3 * mm))
    story.append(_figures(report))

    for service, results in report.services().items():
        # Keep the heading with at least the first graph instead of stranding it.
        story.append(CondPageBreak(95 * mm))
        story.append(_paragraph(service_title(service), _H2))
        story += [_widget(report, result) for result in results]

    if any(result.series for result in report.exported):
        story.append(_paragraph(STATISTICS_NOTE, _SMALL))
    for heading, results in (
        ("Failed widgets", report.failed),
        ("Skipped widgets", report.skipped),
    ):
        if results:
            story += [CondPageBreak(40 * mm), _paragraph(heading, _H2), _reason_table(results)]
    return story


_PLAIN_TABLE = [
    ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ("LEFTPADDING", (0, 0), (-1, -1), 0),
    ("TOPPADDING", (0, 0), (-1, -1), 1.5),
    ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
]
_GRID_TABLE = [
    ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ("LINEBELOW", (0, 0), (-1, -1), 0.5, _LINE),
    ("LEFTPADDING", (0, 0), (-1, -1), 3),
    ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ("TOPPADDING", (0, 0), (-1, -1), 2.5),
    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
]


def _figures(report: Report) -> Table:
    number = ParagraphStyle("number", _BODY, fontName="Helvetica-Bold", fontSize=14, leading=18)
    cells = [
        [_paragraph(value, number), _paragraph(name, _SMALL)] for name, value in report.figures()
    ]
    return Table(
        [cells],
        colWidths=[CONTENT_WIDTH / len(cells)] * len(cells),
        style=[("BOX", (0, 0), (-1, -1), 0.5, _LINE), ("INNERGRID", (0, 0), (-1, -1), 0.5, _LINE)],
    )


def _widget(report: Report, result: WidgetResult) -> KeepTogether:
    heading = f"{result.title}  ({result.region})" if result.region else result.title
    block: list[Any] = [_paragraph(heading, _H3)]
    if result.description:
        block.append(_paragraph(result.description, _SMALL))
    if result.status != EXPORTED or not result.image:
        block.append(_paragraph(f"Not collected. {result.message}", _FAILURE))
    else:
        block += [Spacer(1, 2 * mm), _image(result.image)]
        if result.series:
            block.append(_series_table(result))
        window = report.time_range(result.start, result.end)
        block.append(_paragraph(f"{availability(result)} Window: {window}.", _SMALL))
    block.append(Spacer(1, 7 * mm))
    return KeepTogether(block)


def _image(data: bytes) -> Image:
    image = Image(BytesIO(data))
    scale = min(CONTENT_WIDTH / image.imageWidth, MAX_IMAGE_HEIGHT / image.imageHeight)
    image.drawWidth = image.imageWidth * scale
    image.drawHeight = image.imageHeight * scale
    return image


def _series_table(result: WidgetResult) -> Table:
    head = ParagraphStyle("head", _CELL, fontName="Helvetica-Bold", textColor=_MUTED)
    rows = [[_paragraph(heading, head) for heading in TABLE_HEADINGS]]
    rows += [[_paragraph(cell, _CELL) for cell in table_row(series)] for series in result.series]
    weights = (24, 12, 9, 14, 10, 10, 10, 10, 10, 13)
    widths = [CONTENT_WIDTH * weight / sum(weights) for weight in weights]
    return Table(rows, colWidths=widths, repeatRows=1, style=_GRID_TABLE)


def _reason_table(results: list[WidgetResult]) -> Table:
    head = ParagraphStyle("head", _CELL, fontName="Helvetica-Bold", textColor=_MUTED)
    rows = [[_paragraph(heading, head) for heading in ("Widget", "Region", "Reason")]]
    rows += [
        [_paragraph(cell, _CELL) for cell in (result.name, result.region or "–", result.message)]
        for result in results
    ]
    widths = [CONTENT_WIDTH * share for share in (0.3, 0.15, 0.55)]
    return Table(rows, colWidths=widths, repeatRows=1, style=_GRID_TABLE)


def _numbered_canvas(report: Report) -> type[Canvas]:
    """A canvas that writes 'Page X of Y', which needs the total before saving."""
    left = _plain(f"{report.settings.project_name} | {report.settings.environment}")
    if report.synthetic:
        left += " | Synthetic demo data"
    right = f"cloudwatch-dashboard {__version__}, {report.local_time(report.generated_at)}"

    class NumberedCanvas(Canvas):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._pages: list[dict[str, Any]] = []

        def showPage(self) -> None:  # noqa: N802 - ReportLab's method name
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self) -> None:
            for number, page in enumerate(self._pages, start=1):
                self.__dict__.update(page)
                self.setFont("Helvetica", 7.5)
                self.setFillColor(_MUTED)
                self.drawString(MARGIN, 10 * mm, left)
                self.drawCentredString(A4[0] / 2, 6 * mm, f"Page {number} of {len(self._pages)}")
                self.drawRightString(A4[0] - MARGIN, 10 * mm, right)
                super().showPage()
            super().save()

    return NumberedCanvas
