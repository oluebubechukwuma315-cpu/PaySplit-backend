"""Make files: data in, bytes out. Nothing here reads the database."""

import csv
import io
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from fpdf import FPDF
from fpdf.enums import TableBordersLayout, XPos, YPos
from fpdf.fonts import FontFace

# The fonts inside every PDF reader don't have ₦, or letters like ọ.
FONTS = Path(__file__).parent.parent / "assets" / "fonts"
FONT = "DejaVu"

GREY = (90, 98, 110)
LIGHT = (238, 241, 245)
LINE = (205, 211, 219)


@dataclass
class Document:
    filename: str
    media_type: str
    content: bytes


@dataclass
class StatementLine:
    when: datetime
    reference: str
    type: str
    # The wallet, person or employer on the other side.
    name: str
    # Kobo. Above zero is money in, below zero is money out.
    change: int
    balance: int


@dataclass
class Statement:
    owner: str
    first: date
    last: date
    opening: int
    closing: int
    lines: list[StatementLine]

    @property
    def money_in(self) -> int:
        return sum(line.change for line in self.lines if line.change > 0)

    @property
    def money_out(self) -> int:
        return -sum(line.change for line in self.lines if line.change < 0)


def format_naira(kobo: int) -> str:
    """85000050 becomes ₦850,000.50. Whole numbers only, no floats."""
    naira, rest = divmod(kobo, 100)
    return f"₦{naira:,}.{rest:02d}"


def format_day(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


# ---------------------------------------------------------
# CSV
# ---------------------------------------------------------

def plain_amount(kobo: int) -> str:
    """For spreadsheets: no ₦ and no commas."""
    naira, rest = divmod(kobo, 100)
    return f"{naira}.{rest:02d}"


def safe_cell(text: str) -> str:
    """Excel runs text that starts like this as a formula."""
    if text.startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + text
    return text


def statement_csv(statement: Statement) -> Document:
    file = io.StringIO()
    writer = csv.writer(file)

    writer.writerow(
        [
            "Date",
            "Time",
            "Reference",
            "Type",
            "Name",
            "Money in",
            "Money out",
            "Balance",
        ]
    )

    def balance_row(day: date, title: str, amount: int) -> list[str]:
        return [str(day), "", "", title, "", "", "", plain_amount(amount)]

    writer.writerow(
        balance_row(statement.first, "Opening balance", statement.opening)
    )
    for line in statement.lines:
        writer.writerow(
            [
                f"{line.when:%Y-%m-%d}",
                f"{line.when:%H:%M}",
                safe_cell(line.reference),
                line.type,
                safe_cell(line.name),
                plain_amount(line.change) if line.change > 0 else "",
                plain_amount(-line.change) if line.change < 0 else "",
                plain_amount(line.balance),
            ]
        )
    writer.writerow(
        balance_row(statement.last, "Closing balance", statement.closing)
    )

    return Document(
        filename=f"{statement_name(statement)}.csv",
        media_type="text/csv; charset=utf-8",
        # The -sig tells Excel it's UTF-8. Without it, Ọlá looks broken.
        content=file.getvalue().encode("utf-8-sig"),
    )


def statement_name(statement: Statement) -> str:
    return f"paysplit-statement-{statement.first}-to-{statement.last}"


# ---------------------------------------------------------
# PDF
# ---------------------------------------------------------

class PaySplitPdf(FPDF):
    def __init__(self, title: str):
        super().__init__()
        self.add_font(FONT, "", FONTS / "DejaVuSans.ttf")
        self.add_font(FONT, "B", FONTS / "DejaVuSans-Bold.ttf")
        self.set_title(title)
        self.set_draw_color(*LINE)
        self.set_margin(16)
        self.set_auto_page_break(True, margin=18)
        self.add_page()

        self.write_line("PaySplit", size=11, bold=True, color=GREY)
        self.write_line(title, size=18, bold=True)
        self.ln(3)

    def footer(self) -> None:
        self.set_y(-13)
        self.set_font(FONT, size=8)
        self.set_text_color(*GREY)
        self.cell(0, 6, f"Page {self.page_no()}", align="R")

    def write_line(
        self,
        text: str,
        size: float = 10,
        bold: bool = False,
        color: tuple[int, int, int] = (20, 24, 31),
    ) -> None:
        self.set_font(FONT, "B" if bold else "", size)
        self.set_text_color(*color)
        self.multi_cell(
            0,
            size * 0.55,
            one_piece(text),
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

    def write_pairs(self, rows: list[tuple[str, str]]) -> None:
        """A label on the left, its value on the right."""
        self.set_font(FONT, size=10)
        self.set_text_color(20, 24, 31)
        with self.table(
            col_widths=(30, 70),
            first_row_as_headings=False,
            borders_layout=TableBordersLayout.HORIZONTAL_LINES,
            line_height=7,
            text_align="LEFT",
        ) as table:
            for label, value in rows:
                row = table.row()
                row.cell(label, style=FontFace(color=GREY))
                row.cell(one_piece(value))

    def finish(self, filename: str) -> Document:
        return Document(
            filename=filename,
            media_type="application/pdf",
            content=bytes(self.output()),
        )


def one_piece(text: str) -> str:
    """Phones may send ọ as o plus a dot. The font wants one letter."""
    return unicodedata.normalize("NFC", text)


def receipt_pdf(
    reference: str,
    amount: int,
    rows: list[tuple[str, str]],
) -> Document:
    pdf = PaySplitPdf("Receipt")
    pdf.write_line(format_naira(amount), size=24, bold=True)
    pdf.ln(4)
    pdf.write_pairs(rows)
    return pdf.finish(f"paysplit-receipt-{reference}.pdf")


def statement_pdf(statement: Statement) -> Document:
    pdf = PaySplitPdf("Salary account statement")
    pdf.write_line(statement.owner, bold=True)
    pdf.write_line(
        f"{format_day(statement.first)} to {format_day(statement.last)}"
    )
    pdf.ln(4)
    pdf.write_pairs(
        [
            ("Opening balance", format_naira(statement.opening)),
            ("Money in", format_naira(statement.money_in)),
            ("Money out", format_naira(statement.money_out)),
            ("Closing balance", format_naira(statement.closing)),
        ]
    )
    pdf.ln(6)

    if not statement.lines:
        pdf.write_line("Nothing happened in this period.", color=GREY)

    pdf.set_font(FONT, size=8)
    pdf.set_text_color(20, 24, 31)
    if statement.lines:
        with pdf.table(
            col_widths=(17, 40, 21, 21, 21),
            borders_layout=TableBordersLayout.HORIZONTAL_LINES,
            headings_style=FontFace(emphasis="BOLD", fill_color=LIGHT),
            line_height=4.5,
            padding=1,
            text_align=("LEFT", "LEFT", "RIGHT", "RIGHT", "RIGHT"),
        ) as table:
            table.row(["Date", "Details", "Money in", "Money out", "Balance"])
            for line in statement.lines:
                details = f"{line.type}: {line.name}" if line.name else line.type
                table.row(
                    [
                        f"{line.when:%d %b %Y}",
                        one_piece(f"{details}\n{line.reference}"),
                        format_naira(line.change) if line.change > 0 else "",
                        format_naira(-line.change) if line.change < 0 else "",
                        format_naira(line.balance),
                    ]
                )

    return pdf.finish(f"{statement_name(statement)}.pdf")
