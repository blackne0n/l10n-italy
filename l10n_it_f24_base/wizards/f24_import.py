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


# mm/aaaa, as the form has it; m/aaaa and mmaaaa as typed
PERIOD_RE = re.compile(r"(0?[1-9]|1[0-2])/?\d{4}")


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
        # NAME.f24, or NAME.f24.dcm once checked by Desktop Telematico
        doc["file_name"] = match and match.group(2).split(".", 1)[0]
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
        f24 = self._find_f24(attachment, doc)
        lines = self._prepare_lines(doc)
        if not f24:
            f24 = self._create_f24(attachment, doc, lines)
        else:
            if lines and not f24.f24line_ids:
                f24.f24line_ids = [Command.create(line) for line in lines]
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

    def _holding(self, attachment):
        """The F24 of the company that holds this very file: imported before."""
        held = self.env["ir.attachment"].search(
            [("res_model", "=", "l10n_it.f24"), ("checksum", "=", attachment.checksum)]
        )
        return (
            self.env["l10n_it.f24"]
            .browse(held.mapped("res_id"))
            .exists()
            .filtered(lambda f: f.company_id == self.env.company)[:1]
        )

    def _find_f24(self, attachment, doc):
        F24 = self.env["l10n_it.f24"]
        domain = [("company_id", "=", self.env.company.id)]
        same_date = (
            [("payment_date", "=", doc["payment_date"])]
            if doc.get("payment_date")
            else []
        )

        def by_amount():
            """Not sent yet, on its date with its amount."""
            if not same_date or doc.get("amount") is None:
                return F24
            return self._only(
                F24.search(
                    domain + same_date + [("protocol_number", "=", False)]
                ).filtered(lambda f: self._fits(f, doc))
            )

        if doc.get("protocol"):
            f24 = F24.search(domain + [("protocol_number", "=", doc["protocol"])])
            if len(f24) > 1:  # one telematic file, several deleghe: which one
                fitting = f24.filtered(lambda f: self._fits(f, doc))
                if len(fitting) != 1:
                    raise UserError(
                        _(
                            "it cannot tell %s apart, which share its protocol: "
                            "attach it by hand to the right one."
                        )
                        % ", ".join(f24.mapped("name"))
                    )
                return fitting
            if f24:
                # another delega of the file, before it got the protocol; else
                # this one, its date maybe guessed from the protocol
                return (not self._fits(f24, doc) and by_amount()) or f24
        # A folder imported again: the F24 that holds the file
        f24 = self._holding(attachment)
        if f24:
            return f24
        if doc.get("file_name"):
            name = re.sub(r"([\\%_])", r"\\\1", doc["file_name"])  # no wildcards
            f24 = self._only(
                F24.search(
                    domain
                    + same_date
                    + [("file_name", "=ilike", name), ("protocol_number", "=", False)]
                )
            )
            if f24:
                return f24
        return by_amount()

    @staticmethod
    def _fits(f24, doc):
        """Its amount and payment date are those the document gives."""
        return (
            doc.get("amount") is None
            or not float_compare(f24.amount, doc["amount"], precision_digits=2)
        ) and (not doc.get("payment_date") or f24.payment_date == doc["payment_date"])

    def _only(self, f24s):
        """One F24, or none: never a guess among several."""
        if len(f24s) > 1:
            raise UserError(
                _(
                    "it fits %s alike: type its protocol on the right one, or "
                    "delete the extra one, then import it again."
                )
                % ", ".join(f24s.mapped("name"))
            )
        return f24s

    def _create_f24(self, attachment, doc, lines):
        if doc["kind"] == "annullamento":
            raise UserError(
                _("it cancels payment %s, which is not tracked here.") % doc["protocol"]
            )
        if doc["kind"] == "quietanza" and doc.get("amount") is None:
            raise UserError(
                _("its amount could not be read, and no F24 has its protocol.")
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
                # No lines, no entry: its quietanza alone can say it is paid
                **(
                    {"create_move": False}
                    if doc["kind"] == "quietanza" and not lines
                    else {}
                ),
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

    def _prepare_lines(self, doc):
        """The document's lines for create. None of them when a tax code is
        unknown or a year unreadable: doc["lines"] becomes None, so the
        chatter says they must be checked by hand."""
        Code = self.env["l10n_it.f24.tributecode"]
        result = []
        for line in doc["lines"] or []:
            line = dict(line)
            code = line.pop("code", None)
            year = str(line.get("ref_year") or "")
            tribute = code and Code.search(
                [("code", "=", code), ("section", "=", line["section"])], limit=1
            )
            if code and not tribute:
                doc["lines"], doc["unknown_code"] = None, code
                return []
            if not re.fullmatch(r"\d{0,4}", year):
                doc["lines"] = None
                return []
            if tribute:
                line["codice_tributo"] = tribute.id
            line["ref_year"] = int(year or 0)
            for key in ("period_from", "period_to"):
                if not (line.get(key) or "").strip("0/"):
                    line[key] = ""  # zeros: the file's empty period
                if re.fullmatch(r"\d{6}", line.get(key) or ""):
                    line[key] = f"{line[key][:2]}/{line[key][2:]}"
                if line.get(key) and not PERIOD_RE.fullmatch(line[key]):
                    doc["lines"] = None  # read wrong: no line rather than a bad one
                    return []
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
        if doc["lines"] is None and not f24.f24line_ids:
            body += " " + _("Its lines could not be read: check them by hand.")
            if doc.get("unknown_code"):
                body += (
                    " " + _("Tax code %s is not in the table.") % doc["unknown_code"]
                )
        f24.message_post(body=body, attachments=[(attachment.name, attachment.raw)])
        if doc["kind"] == "annullamento":
            f24.activity_schedule(
                "mail.mail_activity_data_todo", summary=_("Payment cancelled")
            )
