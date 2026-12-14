# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""The F24 written on the Agenzia's own form: the first page of the "Modello
F24 ordinario" (2013 edition, the one its "modello e istruzioni" page links),
with what the F24 file says, box by box. Positions are PDF points from the
bottom left, measured on that page's drawing (pdfminer): rows are 12 points
tall; an amount ends with two cent cells after the printed comma."""

import io

from reportlab.pdfgen import canvas
from stdnum.it import codicefiscale

from odoo.tools import file_open
from odoo.tools.pdf import PdfFileReader, PdfFileWriter

FORM = "l10n_it_f24_base/data/modello_f24.pdf"
# Monospace capitals, as the Agenzia's own F24s and the payroll and accounting
# programs print them: at 12 points a character is 7.2 wide, one cell
FONT, SIZE = "Courier-Bold", 12
ROW = 12.0
LIFT = 3.3  # baseline over a row's bottom
DEBIT, CREDIT = 401.4, 487.8  # right edges of the amount columns
SALDO, SIGN = 574.0, 491.3  # right edge of a saldo, centre of its sign cell
TAX = [(156.6, 214.2, "tax"), (221.4, 264.6, "rateazione"), (271.8, 315.0, "year")]
# mm/aaaa: a tick parts the month from the year
PERIOD = [
    (221.4, 234.85, "period_from:mm"),
    (234.85, 264.6, "period_from:yyyy"),
    (271.8, 286.49, "period_to:mm"),
    (286.49, 315.0, "period_to:yyyy"),
]
# Section: bottom of its first row, rows, its columns (x0, x1, value)
SECTIONS = {
    "erario": (589.9, 6, TAX),
    "inps": (
        481.6,
        4,
        [
            (19.8, 48.6, "office_code"),
            (55.8, 84.6, "causale"),
            (91.8, 214.2, "reference"),
            *PERIOD,
        ],
    ),
    "regioni": (397.9, 4, [(19.9, 48.7, "ente_code", 14.4), *TAX]),
    "imu": (
        313.9,
        4,
        [
            (20.27, 63.5, "ente_code", 10.8),
            (73.6, 83.0, "imu_ravvedimento"),
            (87.6, 97.0, "imu_property_changed"),
            (102.0, 111.4, "imu_acconto"),
            (116.1, 125.4, "imu_saldo"),
            (131.1, 145.5, "imu_property_count"),
            *TAX,
        ],
    ),
    "inail": (
        229.9,
        3,
        [
            (99.0, 135.0, "office_code"),
            (142.2, 199.8, "reference"),
            (207.0, 221.4, "inail_check_code"),
            (236.0, 279.2, "inail_reference_number"),
            (286.2, 300.6, "causale"),
        ],
    ),
    "altro_previdence": (
        169.9,
        2,
        [
            (63.0, 99.0, "office_code"),
            (106.2, 135.0, "causale"),
            (142.2, 214.2, "reference"),
            *PERIOD,
        ],
    ),
}


def _money(amount):
    """Integer part with thousands dots, and the cents."""
    cents = round(abs(amount) * 100)
    return f"{cents // 100:,}".replace(",", "."), f"{cents % 100:02d}"


class Writer:
    def __init__(self, pdf):
        self.pdf = pdf
        pdf.setFont(FONT, SIZE)

    def _draw(self, draw, x, room, bottom, value):
        """In capitals, smaller if wider than its room in the box."""
        text = str(value).upper()
        width = self.pdf.stringWidth(text, FONT, SIZE)
        self.pdf.setFont(FONT, min(SIZE, SIZE * room / width))
        draw(x, bottom + LIFT, text)
        self.pdf.setFont(FONT, SIZE)

    def centre(self, x0, x1, bottom, value):
        if value not in (None, False, ""):
            self._draw(
                self.pdf.drawCentredString, (x0 + x1) / 2, x1 - x0, bottom, value
            )

    def left(self, x, right, bottom, value):
        if value:
            self._draw(self.pdf.drawString, x, right - x - 1, bottom, value)

    def cells(self, x0, pitch, bottom, value):
        for i, char in enumerate(str(value or "")):
            self.centre(x0 + i * pitch, x0 + (i + 1) * pitch, bottom, char)

    def amount(self, right, bottom, amount, sign=None, zero=False):
        """Right of the printed comma: the cents; left of it: the euros. A
        saldo's sign, + or -, goes in its own cell centred on `sign`."""
        if not (amount or sign or zero):
            return
        euros, cents = _money(amount)
        self.cells(right - 14.4, 7.2, bottom, cents)
        self.pdf.drawRightString(right - 15.8, bottom + LIFT, euros)
        if sign:
            self.centre(sign - 3.6, sign + 3.6, bottom, "-" if amount < 0 else "+")


def _value(line, name):
    if ":" in name:  # a period's month or year
        name, part = name.split(":")
        value = (line[name] or "").replace("/", "").zfill(6)
        return value[:2] if part == "mm" else value[2:]
    if name == "tax":
        return line.codice_tributo.code
    if name == "year":
        return line.ref_year or ""
    if name == "rateazione":  # four digits, as the file has it
        return line.rateazione.zfill(4) if line.rateazione else ""
    value = line[name]
    if isinstance(value, bool):
        return "X" if value else ""
    return value or ""


def f24_pdf(f24):
    """The F24 on the first page of the official form, as PDF bytes."""
    f24.ensure_one()
    with file_open(FORM, "rb") as form:
        page = PdfFileReader(io.BytesIO(form.read())).getPage(0)
    overlay = io.BytesIO()
    pdf = canvas.Canvas(overlay, pagesize=(595.276, 841.89))
    w = Writer(pdf)
    if f24.protocol_number:  # above the form, where the Agenzia's own copies have it
        pdf.setFont("Times-Bold", 11)
        pdf.drawString(20, 822.8, f"Protocollo {f24.protocol_number}")
        pdf.setFont(FONT, SIZE)
    partner = f24.company_id.partner_id
    cf = str(codicefiscale.compact(partner.l10n_it_codice_fiscale or ""))
    w.left(338, 574.0, 783.0, f24.bank_account_id.bank_id.name)  # delega irrevocabile a
    w.cells(113.4, 14.4, 722.6, cf)
    if partner.is_company:
        w.left(116, 408.6, 698.5, partner.name)
    else:
        surname, name = f24._person_names()
        w.left(116, 408.6, 698.5, surname)
        w.left(418, 567.0, 698.5, name)
        birth = codicefiscale.get_birth_date(cf)
        w.cells(113.4, 14.4, 674.6, birth.strftime("%d%m%Y"))
        w.centre(243.1, 257.5, 674.6, codicefiscale.get_gender(cf))
        w.left(274, 530.1, 674.6, f24.fornitore_birth_place)
        w.centre(538.0, 566.8, 674.6, f24.fornitore_birth_province)
    # domicilio fiscale: the taxpayer's address
    w.left(116, 322.2, 650.6, partner.city)
    w.cells(329.4, 14.4, 650.6, partner.state_id.code)
    w.left(368, 567.0, 650.6, partner.street)
    for section, (top, rows, columns) in SECTIONS.items():
        lines = f24.f24line_ids.filtered(lambda line, s=section: line.section == s)
        for row, line in enumerate(lines[:rows]):
            bottom = top - row * ROW
            for x0, x1, name, *pitch in columns:
                if pitch:  # a character per cell
                    w.cells(x0, pitch[0], bottom, _value(line, name))
                else:
                    w.centre(x0, x1, bottom, _value(line, name))
            w.amount(DEBIT, bottom, line.debit)
            w.amount(CREDIT, bottom, line.credit)
        bottom = top - rows * ROW  # the totals
        debit, credit = sum(lines.mapped("debit")), sum(lines.mapped("credit"))
        if lines:
            w.amount(DEBIT, bottom, debit)
            w.amount(CREDIT, bottom, credit)
            w.amount(SALDO, bottom, debit - credit, sign=SIGN)
    w.cells(19.8, 14.4, 517.4, f24.financial_office_code)
    w.cells(77.4, 14.4, 517.4, f24.act_code)
    w.cells(315.0, 14.38, 338.8, f24.imu_operation_id)
    deduction = sum(f24.f24line_ids.mapped("imu_deduction"))
    w.amount(152.8, 265.3, deduction)
    w.cells(19.83, 10.8, 169.9, f24.other_ente_code)
    w.amount(SALDO, 121.9, max(f24.amount, 0), zero=True)  # saldo finale: + printed
    if f24.payment_date:
        w.cells(27.04, 14.4, 49.9, f24.payment_date.strftime("%d%m%Y"))
    account = f24.bank_account_id.sanitized_acc_number or ""
    if f24.amount > 0 and account.startswith("IT"):
        # its first two cells print IT
        w.cells(122.65 + 2 * 7.2, 7.2, 27.7, account[2:])
    pdf.save()
    page.mergePage(PdfFileReader(io.BytesIO(overlay.getvalue())).getPage(0))
    writer = PdfFileWriter()
    writer.addPage(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
