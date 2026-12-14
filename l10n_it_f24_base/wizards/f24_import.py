# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""Import F24 PDFs: deleghe (to pay or printed after sending), quietanze,
ricevute di invio and annullamenti of the Agenzia delle Entrate."""

import io
import re
from datetime import datetime

from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LTChar
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage

from odoo import Command, _, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare

# Section labels of the quietanza
QUIETANZA_SECTIONS = {
    "ERARIO": "erario",
    "INPS": "inps",
    "REGIONI": "regioni",
    "TRIB.LOCALI": "imu",
}
# Section headers of the delega form
DELEGA_SECTIONS = {
    "SEZIONEERARIO": "erario",
    "SEZIONEINPS": "inps",
    "SEZIONEREGIONI": "regioni",
    "SEZIONEIMUEALTRITRIBUTILOCALI": "imu",
    "SEZIONEALTRIENTIPREVIDENZIALIEASSICURATIVI": "altro",
}


def pdf_rows(data, max_pages=None):
    """Text of a PDF as rows of (x, token), top to bottom.

    Characters closer than 4 points join into one token, so the boxes of
    the F24 form keep their digits apart ("1 3" for region 13)."""
    manager = PDFResourceManager()
    device = PDFPageAggregator(manager)
    interpreter = PDFPageInterpreter(manager, device)
    rows = []
    for number, page in enumerate(PDFPage.get_pages(io.BytesIO(data))):
        if max_pages and number >= max_pages:
            break
        interpreter.process_page(page)
        layout = device.get_result()
        chars, stack = [], list(layout)
        while stack:
            item = stack.pop()
            if isinstance(item, LTChar):
                if item.get_text().strip():
                    chars.append(
                        (layout.height - item.y1, item.x0, item.x1, item.get_text())
                    )
            elif hasattr(item, "__iter__"):
                stack.extend(item)
        page_rows = []
        for top, x0, x1, text in sorted(chars):
            if not page_rows or top - page_rows[-1][0] > 2:
                page_rows.append((top, []))
            page_rows[-1][1].append((x0, x1, text))
        for _top, row_chars in page_rows:
            tokens = []
            for x0, x1, text in sorted(row_chars):
                if tokens and x0 - tokens[-1][2] <= 4:
                    tokens[-1][1] += text
                    tokens[-1][2] = x1
                else:
                    tokens.append([x0, text, x1])
            rows.append([(round(x0), text) for x0, text, _x1 in tokens])
    return rows


def _cols(row, start, end):
    return "".join(token for x, token in row if start <= x < end)


def _amount(text):
    digits = re.sub(r"\D", "", text or "")
    return int(digits) / 100 if digits else 0.0


def _date(text, fmt):
    try:
        return datetime.strptime(text, fmt).date()
    except (TypeError, ValueError):
        return None


def _quietanza_lines(rows):
    lines = []
    start = next(
        (
            i
            for i, row in enumerate(rows)
            if "DETTAGLIODEITRIBUTI" in dict(row).values()
        ),
        len(rows),
    )
    for row in rows[start + 1 :]:
        section = QUIETANZA_SECTIONS.get(_cols(row, 0, 100))
        if not section:
            if re.search(r"\d,\d\d", _cols(row, 400, 600)):
                return None  # a section we do not read (INAIL, other bodies)
            continue
        code, key = _cols(row, 100, 150), _cols(row, 150, 200)
        period, year = _cols(row, 320, 338), _cols(row, 338, 400)
        line = {
            "section": section,
            "debit": _amount(_cols(row, 400, 500)),
            "credit": _amount(_cols(row, 500, 600)),
        }
        if section == "inps":
            line.update(
                office_code=code,
                causale=key,
                reference=_cols(row, 200, 320),
                period_from=period.zfill(2) + year,
            )
        else:
            line.update(
                code=key,
                ente_code=code,
                rateazione=period.replace("/", "").zfill(4) if period else "",
                ref_year=year,
            )
        lines.append(line)
    return lines


def _delega_lines(rows):
    lines, section = [], None
    for row in rows:
        row = [(x, token) for x, token in row if x >= 19.5]  # side watermark
        header = row and DELEGA_SECTIONS.get(row[0][1])
        if header:
            section = header
            continue
        if any(token == "SALDOFINALE" for _x, token in row):
            break
        amounts = {
            "debit": _amount(_cols(row, 330, 405)),
            "credit": _amount(_cols(row, 405, 485)),
        }
        code = _cols(row, 160, 200)
        if section in ("erario", "regioni", "imu") and re.fullmatch(
            r"[0-9A-Z]{4}", code
        ):
            lines.append(
                dict(
                    amounts,
                    section=section,
                    code=code,
                    ente_code=_cols(row, 19.5, 70) if section != "erario" else "",
                    rateazione=_cols(row, 215, 270),
                    ref_year=_cols(row, 270, 300),
                )
            )
        elif section == "inps" and re.fullmatch(r"\d{4}", _cols(row, 19.5, 50)):
            lines.append(
                dict(
                    amounts,
                    section=section,
                    office_code=_cols(row, 19.5, 50),
                    causale=_cols(row, 50, 90),
                    reference=_cols(row, 90, 210),
                    period_from=_cols(row, 210, 262),
                    period_to=_cols(row, 262, 325),
                )
            )
        elif section == "altro" and re.fullmatch(r"\d{5}", _cols(row, 90, 135)):
            lines.append(
                dict(
                    amounts,
                    section="inail",
                    office_code=_cols(row, 90, 135),
                    reference=_cols(row, 135, 200),
                    inail_check_code=_cols(row, 200, 230),
                    inail_reference_number=_cols(row, 230, 280),
                    causale=_cols(row, 280, 300),
                )
            )
        elif section == "altro" and (amounts["debit"] or amounts["credit"]):
            if not any(token == "+" for _x, token in row):
                return None  # other social security bodies are not read
    return lines


def _delega_date(rows):
    """The payment date written in the boxes under "giorno mese anno"."""
    starts = [i for i, row in enumerate(rows) if "giorno" in dict(row).values()]
    digits = []
    for row in rows[starts[-1] + 1 :] if starts else []:
        if any("cod.ABI" in token for _x, token in row):
            break
        digits += [(x, t) for x, t in row if 19.5 <= x < 140 and re.fullmatch(r"\d", t)]
    return _date("".join(t for _x, t in sorted(digits)), "%d%m%Y")


def parse_f24_pdf(data):
    """What an F24 PDF says, or None if it is not one.

    Returns a dict with kind (delega, quietanza, ricevuta, annullamento),
    protocol, payment_date, amount, vat, iban, file_name, intermediary,
    cancel_date and lines (None when they cannot be read)."""
    try:
        rows = pdf_rows(data)
    except Exception:  # not a PDF, damaged, or with a password: pdfminer's own
        return None
    text = " ".join(token for row in rows for _x, token in row)
    match = re.search(r"IT\d\d[A-Z]\d{10}[0-9A-Z]{12}", text)
    doc = {"iban": match and match.group(0), "lines": []}
    match = re.search(
        r"(?:CODICEFISCALE|CONTRIBUENTE) ((?:[0-9A-Z] ){10,15}[0-9A-Z])\b", text
    )
    match = match or re.search(r"Contribuente: ([0-9A-Z]{11,16})\b", text)
    doc["vat"] = match and match.group(1).replace(" ", "")
    if "QUIETANZA" in text:
        doc["kind"] = "quietanza"
        match = re.search(
            r"PROTOCOLLOTELEMATICO Saldodelega (\d{17}) \d{6} (\S+)", text
        )
        doc["protocol"] = match and match.group(1)
        doc["amount"] = match and _amount(match.group(2))
        match = re.search(r"DATADELVERSAMENTO ((?:\d ){8})", text)
        doc["payment_date"] = match and _date(match.group(1).replace(" ", ""), "%d%m%Y")
        doc["lines"] = _quietanza_lines(rows)
    elif "ANNULLATO" in text:
        doc["kind"] = "annullamento"
        match = re.search(r"Protocollo telematico: (\d{17})", text)
        doc["protocol"] = match and match.group(1)
        match = re.search(r"ANNULLATO IN DATA (\S+)", text)
        doc["cancel_date"] = match and _date(match.group(1), "%d/%m/%Y")
    elif "al seguente file:" in text:
        # ponytail: first payment only; a file with several deleghe needs a loop
        doc["kind"] = "ricevuta"
        match = re.search(r"protocollo (\d{17}) al seguente file: (\S+)", text)
        doc["protocol"] = match and match.group(1)
        doc["file_name"] = match and match.group(2).rsplit(".", 1)[0]
        match = re.search(
            r"Data versamento : (\S+) Importo versamento : E\. (\S+)", text
        )
        doc["payment_date"] = match and _date(match.group(1), "%d-%m-%Y")
        doc["amount"] = match and _amount(match.group(2))
    elif "DELEGAIRREVOCABILEA:" in text:
        doc["kind"] = "delega"
        rows = pdf_rows(data, max_pages=1)  # the other pages are copies
        text = " ".join(token for row in rows for _x, token in row)
        match = re.search(r"Protocollo(\d{17})", text)
        doc["protocol"] = match and match.group(1)
        doc["intermediary"] = "intermediario" in text
        match = re.search(r"Scadenza (\d\d/\d\d/\d{4})", text)
        doc["payment_date"] = (
            _date(match.group(1), "%d/%m/%Y") if match else _delega_date(rows)
        )
        start = next(
            (i for i, row in enumerate(rows) if "SALDOFINALE" in dict(row).values()),
            len(rows),
        )
        doc["amount"] = next(
            (
                _amount(_cols(row, 480, 600))
                for row in rows[start:]
                if re.search(r"\d", _cols(row, 480, 600))
            ),
            0.0,
        )
        doc["lines"] = _delega_lines(rows)
    else:
        return None
    lines = doc["lines"]
    if lines and float_compare(
        sum(line["debit"] - line["credit"] for line in lines),
        doc.get("amount") or 0.0,
        precision_digits=2,
    ):
        doc["lines"] = None
    return doc


class F24Import(models.TransientModel):
    _name = "l10n_it.f24.import"
    _description = "Import F24 PDFs"

    attachment_ids = fields.Many2many(
        "ir.attachment", string="PDF Files", required=True
    )

    def action_import(self):
        self.ensure_one()
        company = self.env.company
        codes = {
            re.sub(r"^IT", "", code or "")
            for code in (company.partner_id.l10n_it_codice_fiscale, company.vat)
        }
        docs, skipped = [], []
        for attachment in self.attachment_ids:
            doc = parse_f24_pdf(attachment.raw)
            if not doc:
                skipped.append(_("%s: not an F24 document.") % attachment.name)
            elif doc["vat"] and doc["vat"] not in codes:
                skipped.append(
                    _("%(file)s: taxpayer %(vat)s, not %(company)s.")
                    % {
                        "file": attachment.name,
                        "vat": doc["vat"],
                        "company": company.name,
                    }
                )
            else:
                docs.append((attachment, doc))
        f24s = self.env["l10n_it.f24"]
        # Documents with a payment date first: a print without one may then
        # find, by protocol, the F24 its receipt created
        for attachment, doc in sorted(docs, key=lambda d: not d[1].get("payment_date")):
            try:
                with self.env.cr.savepoint():
                    f24s |= self._import_document(attachment, doc)
            except UserError as error:
                skipped.append(f"{attachment.name}: {error.args[0]}")
        if not f24s:
            raise UserError("\n".join(skipped))
        action = {
            "type": "ir.actions.act_window",
            "name": _("Imported F24"),
            "res_model": "l10n_it.f24",
            "view_mode": "list,form",
            "views": [(False, "list"), (False, "form")],
            "domain": [("id", "in", f24s.ids)],
        }
        if not skipped:
            return action
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Some files were not imported"),
                "message": "\n".join(skipped),
                "type": "warning",
                "sticky": True,
                "next": action,
            },
        }

    def _import_document(self, attachment, doc):
        f24 = self._find_f24(doc)
        if not f24:
            f24 = self._create_f24(attachment, doc)
        else:
            if doc["lines"] and not f24.f24line_ids:
                f24.f24line_ids = [
                    Command.create(line) for line in self._prepare_lines(doc["lines"])
                ]
            if doc.get("intermediary"):
                f24.sent_by = "intermediary"
            if doc.get("protocol") and doc["kind"] != "annullamento":
                # Sent: no file is generated, it may have been sent elsewhere
                f24.protocol_number = f24.protocol_number or doc["protocol"]
                if f24.state == "draft":
                    f24.state = "sent"
        if doc["kind"] == "quietanza" and not f24.create_move and not f24.move_id:
            # No accounting entry to reconcile: the quietanza proves the payment
            f24.state = "paid"
        self._post_document(f24, attachment, doc)
        return f24

    def _find_f24(self, doc):
        F24 = self.env["l10n_it.f24"]
        domain = [("company_id", "=", self.env.company.id)]
        if doc.get("protocol"):
            f24 = F24.search(
                domain + [("protocol_number", "=", doc["protocol"])], limit=1
            )
            if f24:
                return f24
        if doc.get("file_name"):
            f24 = F24.search(
                domain
                + [
                    ("file_name", "=ilike", doc["file_name"]),
                    ("protocol_number", "=", False),
                ],
                limit=1,
            )
            if f24:
                return f24
        if not doc.get("payment_date"):
            return F24
        return F24.search(
            domain
            + [
                ("payment_date", "=", doc["payment_date"]),
                ("protocol_number", "=", False),
            ]
        ).filtered(
            lambda f: not float_compare(
                f.amount, doc["amount"] or 0.0, precision_digits=2
            )
        )[:1]

    def _create_f24(self, attachment, doc):
        if doc["kind"] == "annullamento":
            raise UserError(
                _("it cancels payment %s, which is not tracked here.") % doc["protocol"]
            )
        payment_date = doc.get("payment_date")
        if not payment_date and doc.get("protocol"):
            # The protocol starts with the sending date (YYMMDD)
            payment_date = _date("20" + doc["protocol"][:6], "%Y%m%d")
        if not payment_date:
            raise UserError(
                _(
                    "no payment date and no matching F24: import it with its "
                    "receipt or quietanza, or create the F24 first."
                )
            )
        lines = self._prepare_lines(doc["lines"] or [])
        bank = self.env["res.partner.bank"].search(
            [
                ("partner_id", "=", self.env.company.partner_id.id),
                ("sanitized_acc_number", "=", doc.get("iban")),
            ],
            limit=1,
        )
        keys = dict.fromkeys(
            line.get("code") or line.get("causale")
            for line in (doc["lines"] if lines else [])
        )
        # Sent outside Odoo when it has a protocol: tracked, no file generated
        f24 = self.env["l10n_it.f24"].create(
            {
                "description": " ".join(filter(None, keys))
                or attachment.name.rsplit(".", 1)[0],
                "payment_date": payment_date,
                "amount": doc["amount"],
                "protocol_number": doc.get("protocol"),
                "state": "sent" if doc.get("protocol") else "draft",
                "sent_by": "intermediary"
                if doc.get("intermediary") or doc["kind"] == "quietanza"
                else "company",
                **({"bank_account_id": bank.id} if bank else {}),
                "f24line_ids": [Command.create(line) for line in lines],
            }
        )
        if not doc.get("payment_date"):
            f24.activity_schedule(
                "mail.mail_activity_data_todo",
                summary=_("Check the payment date"),
                note=_(
                    "The document has no payment date: it was set to the day "
                    "protocol %s was sent."
                )
                % doc["protocol"],
            )
        return f24

    def _prepare_lines(self, lines):
        """Lines for create, or none if a tax code is unknown."""
        Code = self.env["l10n_it.f24.tributecode"]
        result = []
        for line in lines:
            line = dict(line)
            code = line.pop("code", None)
            if code:
                tribute = Code.search(
                    [("code", "=", code), ("section", "=", line["section"])], limit=1
                )
                if not tribute:
                    return []
                line["codice_tributo"] = tribute.id
            line["ref_year"] = int(line.get("ref_year") or 0)
            for key in ("period_from", "period_to"):
                if re.fullmatch(r"\d{6}", line.get(key) or ""):
                    line[key] = f"{line[key][:2]}/{line[key][2:]}"
            result.append(line)
        return result

    def _post_document(self, f24, attachment, doc):
        """Attach the PDF to the chatter, once, with what it says."""
        if self.env["ir.attachment"].search_count(
            [
                ("res_model", "=", f24._name),
                ("res_id", "=", f24.id),
                ("checksum", "=", attachment.checksum),
            ]
        ):
            return
        values = {
            "protocol": doc.get("protocol") or "-",
            "date": doc.get("payment_date") or doc.get("cancel_date") or "-",
            "amount": doc.get("amount") or 0.0,
            "file": doc.get("file_name") or "-",
        }
        body = {
            "delega": _(
                "Delega: payment date %(date)s, EUR %(amount).2f, "
                "protocol %(protocol)s."
            ),
            "quietanza": _(
                "Quietanza: paid on %(date)s, EUR %(amount).2f, protocol %(protocol)s."
            ),
            "ricevuta": _(
                "Ricevuta di invio of file %(file)s: protocol %(protocol)s, "
                "payment date %(date)s, EUR %(amount).2f."
            ),
            "annullamento": _(
                "Annullamento: payment %(protocol)s cancelled on %(date)s."
            ),
        }[doc["kind"]] % values
        if doc["lines"] is None:
            body += " " + _("Its lines could not be read: check them by hand.")
        f24.message_post(body=body, attachments=[(attachment.name, attachment.raw)])
        if doc["kind"] == "annullamento":
            f24.activity_schedule(
                "mail.mail_activity_data_todo", summary=_("Payment cancelled")
            )
