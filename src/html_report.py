"""Render a report as one self-contained HTML file."""

import base64
from html import escape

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

# No scripts and no external resources: the policy lets the page load nothing else.
_POLICY = "default-src 'none'; img-src data:; style-src 'unsafe-inline'"

_STYLE = """
:root { color-scheme: light; --ink: #1c2127; --muted: #59636e; --line: #dde1e6;
  --accent: #1f66b8; --warn-bg: #fff6e0; --warn: #7a4d00; --bad-bg: #fdeeee; --bad: #a32020; }
* { box-sizing: border-box; }
body { margin: 0; background: #f5f6f8; color: var(--ink);
  font: 16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif; }
main { max-width: 1000px; margin: 0 auto; padding: 32px 20px 48px; }
h1 { font-size: 1.75rem; line-height: 1.25; margin: 0 0 4px; }
h2 { font-size: 1.3rem; margin: 40px 0 12px; }
h3 { font-size: 1.05rem; margin: 0; }
p { margin: 0 0 8px; }
.muted { color: var(--muted); font-size: .9rem; }
.notice { background: var(--warn-bg); color: var(--warn); border-radius: 6px;
  padding: 10px 14px; margin: 0 0 24px; font-weight: 600; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 4px 20px; margin: 20px 0; }
dt { color: var(--muted); }
dd { margin: 0; overflow-wrap: anywhere; }
.figures { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px; margin: 16px 0; padding: 0; list-style: none; }
.figures li, article { background: #fff; border: 1px solid var(--line); border-radius: 8px; }
.figures li { padding: 12px 16px; }
.figures strong { display: block; font-size: 1.5rem; line-height: 1.3; }
nav a { color: var(--accent); margin-right: 18px; }
article { padding: 18px; margin: 0 0 16px; }
article header { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 16px; }
img { display: block; max-width: 100%; height: auto; margin: 12px auto; }
.table { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: .85rem;
  font-variant-numeric: tabular-nums; }
th, td { padding: 6px 10px; text-align: right; border-bottom: 1px solid var(--line);
  white-space: nowrap; }
th { color: var(--muted); font-weight: 600; }
th:first-child, td:first-child, th:nth-child(2), td:nth-child(2), th:last-child, td:last-child,
.words th, .words td { text-align: left; }
.words td { white-space: normal; overflow-wrap: anywhere; }
.failure { background: var(--bad-bg); color: var(--bad); border-radius: 6px; padding: 10px 14px;
  margin: 12px 0 0; overflow-wrap: anywhere; }
footer { margin-top: 40px; border-top: 1px solid var(--line); padding-top: 16px; }
@media (max-width: 600px) { dl { grid-template-columns: 1fr; } dd { margin-bottom: 8px; } }
@media print { body { background: #fff; } main { max-width: none; padding: 0; }
  article { break-inside: avoid; } nav { display: none; } }
"""


def render_html(report: Report) -> str:
    settings = report.settings
    title = f"{settings.project_name}: {REPORT_TITLE}"
    services = report.services()
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        f'<meta http-equiv="Content-Security-Policy" content="{_POLICY}">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{escape(title)}</title><style>{_STYLE}</style></head><body><main>",
    ]
    if report.synthetic:
        parts.append(f'<p class="notice">{escape(SYNTHETIC_NOTICE)}</p>')
    parts.append(f"<h1>{REPORT_TITLE}</h1>")
    parts.append(f'<p class="muted">{escape(STATUS_LABELS[report.status])}</p><dl>')
    parts += [f"<dt>{name}</dt><dd>{escape(value)}</dd>" for name, value in report.details()]
    parts.append("</dl><h2>Executive summary</h2>")
    parts += [f"<p>{escape(line)}</p>" for line in report.summary()]
    parts.append('<ul class="figures">')
    parts += [
        f"<li><strong>{escape(v)}</strong>{escape(name)}</li>" for name, v in report.figures()
    ]
    parts.append("</ul><nav>")
    parts += [
        f'<a href="#{escape(service)}">{escape(service_title(service))}</a>' for service in services
    ]
    parts.append("</nav>")

    for service, results in services.items():
        parts.append(f'<section id="{escape(service)}"><h2>{escape(service_title(service))}</h2>')
        parts += [_widget(report, result) for result in results]
        parts.append("</section>")

    if any(result.series for result in report.exported):
        parts.append(f'<p class="muted">{escape(STATISTICS_NOTE)}</p>')
    if report.failed:
        parts.append("<h2>Failed widgets</h2>")
        parts.append(_word_table(("Widget", "Region", "Reason"), report.failed))
    if report.skipped:
        parts.append("<h2>Skipped widgets</h2>")
        parts.append(_word_table(("Widget", "Region", "Reason"), report.skipped))
    parts.append(
        f'<footer class="muted">Generated by cloudwatch-dashboard {__version__} '
        f"on {escape(report.local_time(report.generated_at))}.</footer></main></body></html>"
    )
    return "\n".join(parts)


def _widget(report: Report, result: WidgetResult) -> str:
    title = escape(result.title)
    parts = [
        f"<article><header><h3>{title}</h3>",
        f'<span class="muted">{escape(result.region)}</span></header>',
    ]
    if result.description:
        parts.append(f'<p class="muted">{escape(result.description)}</p>')
    if result.status != EXPORTED or not result.image:
        parts.append(f'<p class="failure">Not collected. {escape(result.message)}</p></article>')
        return "".join(parts)

    image = base64.b64encode(result.image).decode("ascii")
    parts.append(f'<img alt="Graph: {title}" src="data:image/png;base64,{image}">')
    if result.series:
        parts.append('<div class="table"><table><thead><tr>')
        parts += [f"<th>{heading}</th>" for heading in TABLE_HEADINGS]
        parts.append("</tr></thead><tbody>")
        for series in result.series:
            cells = "".join(f"<td>{escape(cell)}</td>" for cell in table_row(series))
            parts.append(f"<tr>{cells}</tr>")
        parts.append("</tbody></table></div>")
    window = report.time_range(result.start, result.end)
    parts.append(f'<p class="muted">{escape(availability(result))} Window: {escape(window)}.</p>')
    parts.append("</article>")
    return "".join(parts)


def _word_table(headings: tuple[str, ...], results: list[WidgetResult]) -> str:
    head = "".join(f"<th>{heading}</th>" for heading in headings)
    rows = "".join(
        f"<tr><td>{escape(r.name)}</td><td>{escape(r.region or '–')}</td>"
        f"<td>{escape(r.message)}</td></tr>"
        for r in results
    )
    return (
        f'<div class="table"><table class="words"><thead><tr>{head}</tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
    )
