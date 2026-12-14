import base64
import re
import unicodedata
from datetime import datetime

from dateutil.relativedelta import relativedelta
from stdnum import iban
from stdnum.it import codicefiscale

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare, float_is_zero
from odoo.tools.pdf import merge_pdf

from ..wizards.f24_import import PERIOD_RE, parse_f24_pdf
from .f24_pdf import f24_pdf

SECTIONS = [
    ("erario", "Erario"),
    ("inps", "INPS"),
    ("regioni", "Regioni"),
    ("imu", "IMU e altri tributi locali"),
    ("inail", "INAIL"),
    ("altro_previdence", "Altri enti previdenziali e assicurativi"),
]
# Rows of each section in record V of the ordinary model ("tipo modello" A)
SECTION_ROWS = {
    "erario": 6,
    "inps": 4,
    "regioni": 4,
    "imu": 4,
    "inail": 3,
    "altro_previdence": 2,
}
# Codici regione of the Sezione Regioni (Agenzia delle Entrate, table T0)
REGIONS = [
    (f"{code:02d}", f"{code:02d} {name}")
    for code, name in enumerate(
        [
            "Abruzzo",
            "Basilicata",
            "Bolzano",
            "Calabria",
            "Campania",
            "Emilia Romagna",
            "Friuli Venezia Giulia",
            "Lazio",
            "Liguria",
            "Lombardia",
            "Marche",
            "Molise",
            "Piemonte",
            "Puglia",
            "Sardegna",
            "Sicilia",
            "Toscana",
            "Trento",
            "Umbria",
            "Valle d'Aosta",
            "Veneto",
        ],
        start=1,
    )
]
# Digits of the numeric codes of l10n_it.f24.code, leading zeros included
CODE_WIDTHS = {"inps_office": 4, "inail_office": 5, "other_ente": 4}
# Desktop Telematico accepts file names of 3 to 26 characters
FILE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{3,26}$")


def _cents(amount, width=15):
    return f"{int(round((amount or 0) * 100)):0{width}d}"


def _an(value, width):
    """Text in ASCII capitals, as SOGEI's checker asks, a character each:
    accents dropped, ’ as ', others blank."""
    text = "".join(
        unicodedata.normalize("NFKD", c).encode("ascii", "ignore").decode()[:1] or " "
        for c in str(value or "").replace("\u2019", "'")
    )
    return text.upper().ljust(width)[:width]


def _nu(value, width):
    return str(value or "").zfill(width)[:width]


def _period(value):
    """mm/aaaa, as typed, to the MMAAAA of the file."""
    return _nu((value or "").replace("/", ""), 6)


def _flag(value):
    return "1" if value else "0"


class F24(models.Model):
    _name = "l10n_it.f24"
    _description = "F24"
    _order = "payment_date desc, id desc"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _check_company_auto = True
    _rec_names_search = ["name", "description", "protocol_number"]

    name = fields.Char(
        string="Reference", required=True, readonly=True, copy=False, default="/"
    )
    description = fields.Char(tracking=True)
    file_name = fields.Char(
        compute="_compute_file_name",
        store=True,
        readonly=False,
        help="Name of the .f24 file, as Desktop Telematico will show it: "
        "3 to 26 letters, digits, '-' or '_'.",
    )
    sent_by = fields.Selection(
        [("company", "Us"), ("intermediary", "Intermediary")],
        default="company",
        required=True,
        tracking=True,
        help="Us: the file is generated here and sent with Desktop Telematico "
        "or F24 web. Intermediary: the commercialista or payroll consultant "
        "sends it; it is tracked here (lines, receipts, accounting) "
        "but no file is generated.",
    )
    protocol_number = fields.Char(tracking=True, copy=False)
    sent_date = fields.Date(
        string="Sent On",
        compute="_compute_sent_date",
        store=True,
        help="The day its protocol was given: the protocol starts with it " "(YYMMDD).",
    )
    date = fields.Date(
        required=True,
        default=fields.Date.context_today,
    )
    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
    )
    amount = fields.Float(
        string="Total Amount",
        compute="_compute_amount",
        store=True,
        readonly=False,
        tracking=True,
        help="Sum of the lines; set by hand only for an F24 tracked without lines.",
    )
    payment_date = fields.Date(
        required=True,
        tracking=True,
        default=lambda self: (
            (
                lambda today: today + relativedelta(day=16, months=1)
                if today.day >= 16
                else today + relativedelta(day=16)
            )(fields.Date.context_today(self))
        ),
    )
    bank_account_id = fields.Many2one(
        "res.partner.bank",
        tracking=True,
        check_company=True,
        compute="_compute_bank_account_id",
        store=True,
        readonly=False,
        precompute=True,
    )

    attach_id = fields.Many2one(
        "ir.attachment", string="F24 File", readonly=True, copy=False
    )

    create_move = fields.Boolean(string="Create Accounting Move", default=True)
    move_id = fields.Many2one(
        "account.move",
        string="Related Move",
        tracking=True,
        copy=False,
        check_company=True,
    )

    residual = fields.Float(
        string="Residual Amount", compute="_compute_residual", store=True
    )
    reconciled = fields.Boolean(compute="_compute_residual", store=True)

    state = fields.Selection(
        [
            ("draft", "Draft"),
            ("sent", "Sent"),
            ("confirmed", "Confirmed"),
            ("paid", "Paid"),
        ],
        string="Status",
        default="draft",
        required=True,
        tracking=True,
        copy=False,
    )

    # Necessary if the fornitore is a person, otherwise ignored
    fornitore_birth_place = fields.Char()
    fornitore_birth_province = fields.Char()

    f24line_ids = fields.One2many("l10n_it.f24.line", "f24_id", string="F24 Lines")
    erario_line_ids = fields.One2many(
        "l10n_it.f24.line", "f24_id", domain=[("section", "=", "erario")]
    )
    inps_line_ids = fields.One2many(
        "l10n_it.f24.line", "f24_id", domain=[("section", "=", "inps")]
    )
    regioni_line_ids = fields.One2many(
        "l10n_it.f24.line", "f24_id", domain=[("section", "=", "regioni")]
    )
    imu_line_ids = fields.One2many(
        "l10n_it.f24.line", "f24_id", domain=[("section", "=", "imu")]
    )
    inail_line_ids = fields.One2many(
        "l10n_it.f24.line", "f24_id", domain=[("section", "=", "inail")]
    )
    altro_line_ids = fields.One2many(
        "l10n_it.f24.line", "f24_id", domain=[("section", "=", "altro_previdence")]
    )

    financial_office_code = fields.Char(size=3)
    act_code = fields.Char(string="ACT Code", size=11)
    imu_operation_id = fields.Char(string="IMU Operation Identifier", size=18)
    other_ente_code = fields.Char(string="Other Social Security Body Code", size=4)
    other_ente_id = fields.Many2one(
        "l10n_it.f24.code",
        string="Codice Ente",
        compute="_compute_other_ente_id",
        inverse="_inverse_other_ente_id",
        domain=[("kind", "=", "other_ente")],
    )

    @staticmethod
    def _drop_amount_with_lines(vals):
        """Lines make the total: a total sent with them (the form does) is ignored."""
        if any(key.endswith("line_ids") and vals[key] for key in vals):
            vals.pop("amount", None)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._drop_amount_with_lines(vals)
            if vals.get("name", "/") == "/":
                vals["name"] = self.env["ir.sequence"].next_by_code(
                    "l10n_it.f24",
                    sequence_date=vals.get("payment_date") or vals.get("date"),
                )
        return super().create(vals_list)

    def write(self, vals):
        self._drop_amount_with_lines(vals)
        return super().write(vals)

    @api.depends("company_id")
    def _compute_bank_account_id(self):
        """The F24 account of its company, unless it has one of that company."""
        for record in self:
            if record.bank_account_id.partner_id != record.company_id.partner_id:
                record.bank_account_id = self.env["res.partner.bank"].search(
                    [
                        ("partner_id", "=", record.company_id.partner_id.id),
                        ("l10n_it_is_f24_payment", "=", True),
                    ],
                    limit=1,
                )

    @api.depends("name", "description")
    def _compute_display_name(self):
        for record in self:
            record.display_name = " - ".join(
                filter(None, (record.name, record.description))
            )

    @staticmethod
    def _slug_file_name(text):
        """ASCII letters and digits joined by '-', at most 26 characters."""
        text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore")
        slug = re.sub(r"[^A-Za-z0-9]+", "-", text.decode()).strip("-")
        return slug[:26].strip("-")

    @api.depends("name", "description")
    def _compute_file_name(self):
        for record in self:
            slug = self._slug_file_name(record.description)
            record.file_name = (
                slug if len(slug) >= 3 else self._slug_file_name(record.name)
            )

    @api.constrains("file_name")
    def _check_file_name(self):
        for record in self:
            if record.file_name and not FILE_NAME_RE.match(record.file_name):
                raise ValidationError(
                    _(
                        "The F24 file name must have 3 to 26 characters among "
                        "letters, digits, '-' and '_' (Desktop Telematico)."
                    )
                )

    @api.depends("other_ente_code")
    def _compute_other_ente_id(self):
        Code = self.env["l10n_it.f24.code"]
        for record in self:
            record.other_ente_id = Code._find("other_ente", record.other_ente_code)

    def _inverse_other_ente_id(self):
        for record in self.filtered("other_ente_id"):
            record.other_ente_code = record.other_ente_id.code

    @api.depends("f24line_ids.amount")
    def _compute_amount(self):
        for record in self:
            if record.f24line_ids:
                record.amount = round(sum(record.f24line_ids.mapped("amount")), 2)
            else:
                record.amount = record.amount

    @api.depends("protocol_number")
    def _compute_sent_date(self):
        for record in self:
            protocol = record.protocol_number or ""
            try:
                record.sent_date = re.fullmatch(r"\d{17}", protocol) and (
                    datetime.strptime("20" + protocol[:6], "%Y%m%d").date()
                )
            except ValueError:
                record.sent_date = False

    @api.depends(
        "state", "move_id.line_ids.amount_residual", "move_id.line_ids.currency_id"
    )
    def _compute_residual(self):
        for record in self:
            precision = record.company_id.currency_id.decimal_places
            if not record.move_id:
                continue
            clearing = record.company_id.l10n_it_account_f24_clearing_account_id
            lines = record.move_id.line_ids.filtered(
                lambda ml, clearing=clearing: ml.account_id == clearing
            )
            record.residual = abs(sum(lines.mapped("amount_residual")))
            # matched with its own reversal only: cancelled, not paid
            partials = lines.matched_debit_ids | lines.matched_credit_ids
            others = (partials.debit_move_id | partials.credit_move_id).move_id
            others -= record.move_id
            cancelled = others and all(
                move.reversed_entry_id == record.move_id for move in others
            )
            if not cancelled and float_is_zero(
                record.residual, precision_digits=precision
            ):
                record.reconciled = True
                record.state = "paid"
            else:
                record.reconciled = False
                record.state = "confirmed"

    ## Actions
    def action_mark_sent(self):
        """The F24 was sent (by us or by the intermediary): freeze its file."""
        for record in self.filtered(lambda r: r.state == "draft"):
            if (
                record.sent_by == "company"
                and record.f24line_ids
                and not record.attach_id
            ):
                record._store_f24_file()
            record.state = "sent"

    def action_reset_to_draft(self):
        # Paid without accounting entry: paid by a quietanza, maybe the wrong one
        # Confirmed without entry: waiting for a quietanza that may never come
        self.filtered(
            lambda r: r.state == "sent"
            or (r.state in ("confirmed", "paid") and not r.move_id)
        ).write({"state": "draft", "attach_id": False})

    def action_confirm(self):
        """Create the accounting move of the F24."""
        for record in self:
            if not record.f24line_ids:
                raise ValidationError(_("You cannot confirm an F24 without lines."))
            if float_compare(record.amount, 0, precision_digits=2) < 0:
                raise ValidationError(
                    _("The total amount of the F24 cannot be negative.")
                )
            # Sent already: its file was frozen then, or it was sent outside Odoo
            if (
                record.sent_by == "company"
                and record.state == "draft"
                and not record.attach_id
            ):
                record._store_f24_file()
            if record.create_move:
                record.action_create_move()
            # No entry to reconcile: a quietanza imported before proves the payment
            record.state = (
                "paid"
                if not record.move_id and record._pdfs("quietanza")
                else "confirmed"
            )

    def action_create_move(self):
        """Create the accounting move for the F24."""
        for record in self:
            if not record.company_id.l10n_it_account_f24_journal_id:
                raise ValidationError(
                    _(
                        "The company must have an F24 journal to create the "
                        "accounting move."
                    )
                )
            if not record.company_id.l10n_it_account_f24_clearing_account_id:
                raise ValidationError(
                    _(
                        "The company must have an F24 clearing account to create "
                        "the accounting move."
                    )
                )
            # its residual says paid: always zero on an account never reconciled
            if not record.company_id.l10n_it_account_f24_clearing_account_id.reconcile:
                raise ValidationError(
                    _(
                        "The F24 clearing account must allow reconciliation: an "
                        "F24 is paid when its payment is reconciled with it."
                    )
                )
            if record.move_id:
                raise ValidationError(
                    _("An accounting move has already been created for this F24.")
                )
            move = self.env["account.move"].create(
                {
                    "date": record.payment_date,
                    "ref": record.display_name,
                    "move_type": "entry",
                    "company_id": record.company_id.id,
                    "journal_id": record.company_id.l10n_it_account_f24_journal_id.id,
                    "auto_post": "at_date",
                }
            )
            move.line_ids = record._prepare_f24_move_lines()
            record.move_id = move.id

    def _prepare_f24_move_lines(self):
        self.ensure_one()
        currency = self.company_id.currency_id
        clearing = self.company_id.l10n_it_account_f24_clearing_account_id

        lines_to_create = []
        tot_debito = 0.0
        tot_credito = 0.0

        for line in self.f24line_ids:
            debito = line.debit or 0.0  # amount owed
            credito = line.credit or 0.0  # amount compensated

            if float_is_zero(
                debito, precision_rounding=currency.rounding
            ) and float_is_zero(credito, precision_rounding=currency.rounding):
                continue

            code = line.codice_tributo.code or line.causale or ""
            label = (
                f"{line.rateazione}/{line.ref_year} - {code}"
                if line.rateazione and line.ref_year
                else f"{line.ref_year} - {code}"
                if line.ref_year
                else code
            )

            # Debito (owed): debit the liability account (reduces payable)
            if debito > 0:
                debit_account = (
                    line.debit_account_id
                    or line.codice_tributo.with_company(
                        self.company_id
                    ).debit_account_id
                )
                if not debit_account:
                    raise ValidationError(
                        _("Missing debit account for F24 line %s.") % (label or line.id)
                    )

                lines_to_create.append(
                    (
                        0,
                        0,
                        {
                            "name": label,
                            "account_id": debit_account.id,
                            "debit": debito,
                            "credit": 0.0,
                        },
                    )
                )
                tot_debito += debito

            # Credito (compensation): credit the tax credit asset account
            if credito > 0:
                credit_account = (
                    line.credit_account_id
                    or line.codice_tributo.with_company(
                        self.company_id
                    ).credit_account_id
                )
                if not credit_account:
                    raise ValidationError(
                        _("Missing credit account for F24 line %s.")
                        % (label or line.id)
                    )

                lines_to_create.append(
                    (
                        0,
                        0,
                        {
                            "name": label,
                            "account_id": credit_account.id,
                            "debit": 0.0,
                            "credit": credito,
                        },
                    )
                )
                tot_credito += credito

        # Single balancing clearing line (net to pay)
        net = tot_debito - tot_credito
        if not float_is_zero(net, precision_rounding=currency.rounding):
            lines_to_create.append(
                (
                    0,
                    0,
                    {
                        "name": _("F24 clearing"),
                        "account_id": clearing.id,
                        "debit": 0.0 if net > 0 else -net,
                        "credit": net if net > 0 else 0.0,
                    },
                )
            )

        return lines_to_create

    def action_print_f24(self):
        """Download the F24 file: regenerated while in draft, frozen after."""
        self.ensure_one()
        if self.sent_by != "company":
            raise UserError(_("This F24 is sent by the intermediary: no file."))
        if self.state == "draft" or not self.attach_id:
            self._store_f24_file()
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{self.attach_id.id}?download=true",
            "target": "self",
        }

    def _store_f24_file(self, content=None):
        """Freeze the .f24 file: `content` when given (what was sent), else
        made now."""
        self.ensure_one()
        content = content or self._get_f24_file_content()
        if self.attach_id:
            self.attach_id.unlink()
        self.attach_id = self.env["ir.attachment"].create(
            {
                "name": f"{self.file_name}.f24",
                "type": "binary",
                "datas": base64.b64encode(content),
                "res_model": self._name,
                "res_id": self.id,
                "mimetype": "text/plain",
            }
        )

    def action_download_pdfs(self, kind=False):
        """The PDFs of these F24s merged in one, by payment date: those of
        one kind the importer reads (quietanza, delega, ricevuta), or all."""
        attachments = self._pdfs(kind)
        if not attachments:
            raise UserError(_("The selected F24s have no such PDF."))
        return self._download(
            f"F24-{kind or 'documenti'}.pdf", merge_pdf(attachments.mapped("raw"))
        )

    def _pdfs(self, kind=False):
        """The PDF attachments of these F24s by payment date, of one kind or all."""
        attachments = self.env["ir.attachment"].search(
            [
                ("res_model", "=", self._name),
                ("res_id", "in", self.ids),
                ("mimetype", "=", "application/pdf"),
            ]
        )
        dates = {f24.id: f24.payment_date for f24 in self}
        attachments = attachments.sorted(lambda a: (dates[a.res_id], a.id))
        if kind:
            # ponytail: reads every PDF at each download; store the kind at
            # import if this gets slow
            attachments = attachments.filtered(
                lambda a: (parse_f24_pdf(a.raw) or {}).get("kind") == kind
            )
        return attachments

    def action_print_f24_pdf(self):
        """This F24 on the Agenzia's form, made now: never attached, as the
        importer would read it back as a delega. Refused as the file is: a
        section with more lines than the form's rows would lose some. Several
        F24s give one PDF, a page each."""
        for f24 in self:
            f24._check_f24_file()
        if len(self) == 1:
            return self._download(f"{self.name.replace('/', '-')}.pdf", f24_pdf(self))
        return self._download("F24.pdf", merge_pdf([f24_pdf(f24) for f24 in self]))

    def _download(self, name, data):
        download = self.env["l10n_it.f24.download"].create(
            {"name": name, "file": base64.b64encode(data)}
        )
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{download._name}/{download.id}/file/"
            f"{download.name}?download=true",
            "target": "self",
        }

    def _get_f24_file_content(self):
        """The F24 telematico file (records A, M, V, Z), ASCII with CR LF."""
        self.ensure_one()
        self._check_f24_file()
        account = self.bank_account_id.sanitized_acc_number or ""
        if (
            self.sent_by == "company"
            and float_compare(self.amount, 0, precision_digits=2) > 0
            and not (account.startswith("IT") and iban.is_valid(account))
        ):
            raise UserError(
                _(
                    "An F24 with an amount to pay is debited to an Italian "
                    "account: set the IBAN of one as its bank account."
                )
            )
        records = [
            self._print_a_record(),
            self._print_m_record(),
            self._print_v_record(),
            self._print_z_record(),
        ]
        for record in records:
            if len(record) != 1898:
                raise UserError(
                    _("Internal error: record %(type)s is %(len)s characters long.")
                    % {"type": record[0], "len": len(record)}
                )
        return "".join(r + "\r\n" for r in records).encode("ascii", "strict")

    def _check_f24_file(self):
        self.ensure_one()
        sections = dict(SECTIONS)
        if not self.f24line_ids:
            raise UserError(_("The F24 has no lines."))
        if float_compare(self.amount, 0, precision_digits=2) < 0:
            raise UserError(_("The total amount of the F24 cannot be negative."))
        self.company_id._l10n_it_f24_codice_fiscale()
        if not self.company_id.partner_id.is_company and not (
            self.fornitore_birth_place and self.fornitore_birth_province
        ):
            raise UserError(_("Set the birth place and province of the taxpayer."))
        for section, rows in SECTION_ROWS.items():
            lines = self.f24line_ids.filtered(lambda line, s=section: line.section == s)
            if len(lines) > rows:
                raise UserError(
                    _(
                        "Section %(section)s has %(count)s lines but the F24 form "
                        "holds %(rows)s: split it into two F24s."
                    )
                    % {"section": sections[section], "count": len(lines), "rows": rows}
                )
            if section in ("erario", "regioni", "imu") and lines.filtered(
                lambda line: not line.codice_tributo
            ):
                raise UserError(
                    _("Every line of section %s needs a tax code.") % sections[section]
                )
            if section in ("inps", "altro_previdence") and lines.filtered(
                lambda line: not line.causale
            ):
                raise UserError(
                    _("Every line of section %s needs a causale.") % sections[section]
                )
        if self.altro_line_ids and not self.other_ente_code:
            raise UserError(_("Set the code of the other social security body."))

    def _person_names(self):
        """Surname and first name of a company that is a person: those of
        partner_firstname when installed, else split as l10n_it_edi does for
        e-invoices (first word: first name)."""
        partner = self.company_id.partner_id
        if "lastname" in partner._fields:
            return partner.lastname or "", partner.firstname or ""
        first, _sep, last = (partner.name or "").strip().partition(" ")
        return last.strip(), first

    ## Print records
    def _print_a_record(self):
        "Print the header record."
        self.ensure_one()
        company = self.company_id.partner_id
        # Record type (1)
        record = "A"
        # Filler (2)
        record += " " * 14
        # Fornitura code (16)
        record += "F24A0"
        # Fornitore type (21) 14 for company, 04 for person
        record += "14" if company.is_company else "04"
        # Fornitore fiscal code (23)
        record += str(codicefiscale.compact(company.l10n_it_codice_fiscale)).ljust(16)[
            :16
        ]
        # Company: skip person data and print the company name; person: the reverse
        if company.is_company:
            # Skip person data (117 chars)
            record += " " * 45
            record += "0" * 8
            record += " " * 119
            record += "0" * 5
            # Company name (216)
            record += _an(company.name, 60)
            record += " " * 77
            record += "0" * 5
            record += " " * 77
            record += "0" * 5
        else:
            # Fornitore is a person
            # Last name (39)
            surname, name = self._person_names()
            sex = codicefiscale.get_gender(company.l10n_it_codice_fiscale)
            birth_date = codicefiscale.get_birth_date(company.l10n_it_codice_fiscale)
            record += _an(surname, 24)
            record += _an(name, 20)
            record += sex
            record += birth_date.strftime("%d%m%Y")
            record += _an(self.fornitore_birth_place, 40)
            record += _an(self.fornitore_birth_province, 2)
            # Skip address data, its CAP numeric
            record += " " * 77 + "0" * 5
            # Skip giuridical person data: name, sede and domicilio, CAPs numeric
            record += " " * 137 + "0" * 5 + " " * 77 + "0" * 5

        # Origin flag
        record += " "
        # Reserved space
        record += " " * 81
        # Progressive
        record += "001"
        # Total n of send
        record += "001"
        # User fillable
        record += " " * 100
        # Reserved Space
        record += " " * 1270
        # Control character
        record += "A"

        return record

    def _print_m_record(self):
        self.ensure_one()
        company = self.company_id.partner_id
        # Record type (1)
        record = "M"
        # Fiscal code (2)
        record += str(codicefiscale.compact(company.l10n_it_codice_fiscale)).ljust(16)
        # Progressive (18)
        record += "00000001"
        # User space (26)
        record += " " * 3
        # Filler (29)
        record += " " * 25
        # User space, for F24 identification (54)
        record += " " * 20
        # Filler (74)
        record += " " * 16
        # Filler (90)
        record += " "
        # Valuta delega (always E) (91)
        record += "E"
        # Esercizio a cavallo (92)
        record += "0"
        # Flag versante/firmatario (93)
        record += "0"
        # Skip versante/firmatario data (x chars)
        record += " " * 16
        record += "0"
        record += " " * 45
        record += "0" * 8
        record += " " * 84
        record += "0" * 5
        record += " " * 35

        # Skip anagraphic residence of the taxpayer (288)
        record += " " * 42
        record += "0" * 5
        record += " " * 47
        # Filler
        record += " " * 56
        if not company.is_company:
            surname, name = self._person_names()
            # last name (438)
            record += _an(surname, 24)
            # first name (462)
            record += _an(name, 20)
            # Birth date (482)
            record += codicefiscale.get_birth_date(
                company.l10n_it_codice_fiscale
            ).strftime("%d%m%Y")
            # Sex (490)
            record += codicefiscale.get_gender(company.l10n_it_codice_fiscale)
            # Birth place (491)
            record += _an(self.fornitore_birth_place, 25)
            record += _an(self.fornitore_birth_province, 2)
            # Company name (518), empty
            record += " " * 55
        else:
            record += " " * 44
            record += "0" * 8
            record += " " * 28
            # Company name (518)
            record += _an(company.name, 55)
        # Skip coobbligato (573, 575)
        record += " " * 18
        # Filler (591)
        record += " " * 1150

        ## INFORMAZIONI CONTO DI ADDEBITO
        if self.amount > 0 and self.bank_account_id:
            # IBAN (1741)
            record += (self.bank_account_id.sanitized_acc_number).ljust(27)[:27]
        else:
            record += " " * 27
        # Filler (1768)
        record += " " * 41
        # Email (1809))
        record += " " * 60

        ## Dati di riepilogo della delega
        # Currency (Always EURO) (1869)
        record += "EURO"
        # total debt amount (1873)
        if self.amount > 0:
            record += (
                f"{self.amount:,.2f}".replace(",", "X")
                .replace(".", ",")
                .replace("X", ".")
                .ljust(15)
            )
        else:
            record += "0,00".ljust(15)
        # Versamento date (1888)
        record += self.payment_date.strftime("%d-%m-%Y")
        # Filler (1898)
        record += "A"

        return record

    def _print_v_record(self):
        """Record V of the ordinary model (tipo modello A), all sections."""
        self.ensure_one()
        # Record type, fiscal code, progressive, user and filler spaces (1-89)
        record = "V"
        record += _an(
            codicefiscale.compact(self.company_id.partner_id.l10n_it_codice_fiscale),
            16,
        )
        record += "00000001" + " " * 3 + " " * 25 + " " * 20 + " " * 16
        # Model type (90)
        record += "A"
        lines = {
            section: self.f24line_ids.filtered(
                lambda line, s=section: line.section == s
            )
            for section in SECTION_ROWS
        }
        # Erario (91): office, act, 6 rows of 58
        record += _an(self.financial_office_code, 3)
        record += _nu(self.act_code, 11) if self.act_code else "0" * 11
        record += self._print_v_rows(
            lines["erario"],
            6,
            lambda line: _an(line.codice_tributo.code, 4)
            + _an(line.certification_number, 16)
            + _nu(line.rateazione, 4)
            + _nu(line.ref_year, 4),
            " " * 24 + "0" * 4,
        )
        # INPS (499): 4 rows of 67
        record += self._print_v_rows(
            lines["inps"],
            4,
            lambda line: _nu(line.office_code, 4)
            + _an(line.causale, 4)
            + _an(line.reference, 17)
            + _period(line.period_from)
            + _period(line.period_to),
            "0" * 4 + " " * 21 + "0" * 12,
        )
        # Regioni (813): 4 rows of 44
        record += self._print_v_rows(
            lines["regioni"],
            4,
            lambda line: _nu(line.ente_code, 2)
            + _an(line.codice_tributo.code, 4)
            + _nu(line.rateazione, 4)
            + _nu(line.ref_year, 4),
            "0" * 2 + " " * 8 + "0" * 4,
        )
        # IMU and other local taxes (1035): operation id, 4 rows of 68
        record += _an(self.imu_operation_id, 18)
        record += self._print_v_rows(
            lines["imu"],
            4,
            lambda line: _an(line.ente_code, 4)
            + _flag(line.imu_ravvedimento)
            + _flag(line.imu_property_changed)
            + _flag(line.imu_acconto)
            + _flag(line.imu_saldo)
            + _nu(line.imu_property_count or "", 3)
            + _cents(line.imu_deduction)
            + _an(line.codice_tributo.code, 4)
            + _nu(line.rateazione, 4)
            + _nu(line.ref_year, 4),
            " " * 4 + "0" * 22 + " " * 8 + "0" * 4,
        )
        # INAIL (1371): 3 rows of 52
        record += self._print_v_rows(
            lines["inail"],
            3,
            lambda line: _nu(line.office_code, 5)
            + _nu(line.reference, 8)
            + _nu(line.inail_check_code, 2)
            + _nu(line.inail_reference_number, 6)
            + _an(line.causale, 1),
            "0" * 21 + " ",
        )
        # Other social security bodies (1573): body code, 2 rows of 60
        record += _nu(self.other_ente_code, 4)
        record += self._print_v_rows(
            lines["altro_previdence"],
            2,
            lambda line: _an(line.office_code, 5)
            + _an(line.causale, 4)
            + _nu(line.reference, 9)
            + _period(line.period_from)
            + _period(line.period_to),
            " " * 9 + "0" * 21,
        )
        # Filler (1743)
        record += " " * 50
        # Saldo Finale F24 (1793)
        record += _cents(max(self.amount, 0))
        # versamento date (1808)
        record += self.payment_date.strftime("%d%m%Y")
        # Filler (1816)
        record += " " * 82
        # Filler (1898)
        record += "A"

        return record

    @staticmethod
    def _print_v_rows(lines, rows, print_keys, empty_keys):
        """Rows of a section (keys, then debit and credit), then its totals."""
        record = ""
        for line in lines:
            record += print_keys(line) + _cents(line.debit) + _cents(line.credit)
        record += (empty_keys + "0" * 30) * (rows - len(lines))
        debit = round(sum(lines.mapped("debit")), 2)
        credit = round(sum(lines.mapped("credit")), 2)
        sign = " " if not (debit or credit) else "N" if credit > debit else "P"
        return (
            record + _cents(debit) + _cents(credit) + sign + _cents(abs(debit - credit))
        )

    def _print_z_record(self):
        self.ensure_one()
        # Record type (1)
        record = "Z"
        # Filler (2)
        record += " " * 14
        # Number of V records (16)
        record += "000000001"
        # Number of M records (25)
        record += "000000001"
        # Filler (34)
        record += " " * 1864
        # Filler (1898)
        record += "A"

        return record


class F24Line(models.Model):
    _name = "l10n_it.f24.line"
    _description = "F24 Line"

    f24_id = fields.Many2one(
        "l10n_it.f24", string="F24", required=True, ondelete="cascade"
    )
    section = fields.Selection(
        SECTIONS,
        compute="_compute_section",
        store=True,
        readonly=False,
        precompute=True,
        required=True,
    )

    codice_tributo = fields.Many2one(comodel_name="l10n_it.f24.tributecode")
    certification_number = fields.Char(size=16)
    rateazione = fields.Char(string="Rateazione/Regione/Prov./Mese Rif.", size=4)
    ref_year = fields.Integer(string="Reference Year")
    causale = fields.Char(
        size=4, help="INPS or other body: causale contributo. INAIL: causale."
    )
    office_code = fields.Char(
        string="Sede", size=5, help="INPS (4), INAIL (5) or other body (5) office."
    )
    ente_code = fields.Char(
        string="Region / Body",
        size=4,
        help="Regioni: region code (2). IMU: municipality (cadastral code) "
        "or body code (4).",
    )
    reference = fields.Char(
        string="Matricola / Posizione",
        size=17,
        help="INPS: matricola. INAIL: codice ditta. Other body: codice posizione.",
    )
    region_code = fields.Selection(
        REGIONS,
        string="Codice Regione",
        compute="_compute_region_code",
        inverse="_inverse_region_code",
    )
    # Pickers on the codes above, from the tables of the Agenzia delle Entrate
    inps_office_id = fields.Many2one(
        "l10n_it.f24.code",
        string="Codice Sede INPS",
        compute="_compute_office_ids",
        inverse="_inverse_inps_office_id",
        domain=[("kind", "=", "inps_office")],
    )
    inps_causale_id = fields.Many2one(
        "l10n_it.f24.code",
        string="Causale Contributo INPS",
        compute="_compute_inps_causale_id",
        inverse="_inverse_inps_causale_id",
        domain=[("kind", "=", "inps_causale")],
    )
    inail_office_id = fields.Many2one(
        "l10n_it.f24.code",
        string="Codice Sede INAIL",
        compute="_compute_office_ids",
        inverse="_inverse_inail_office_id",
        domain=[("kind", "=", "inail_office")],
    )
    # Comune, or province for diritti camerali
    imu_ente_id = fields.Many2one(
        "l10n_it.f24.code",
        string="Codice Ente IMU",
        compute="_compute_imu_ente_id",
        inverse="_inverse_imu_ente_id",
        domain=[("kind", "in", ("municipality", "province"))],
    )
    inail_check_code = fields.Char(string="INAIL c.c.", size=2)
    inail_reference_number = fields.Char(string="INAIL Reference Number", size=6)
    period_from = fields.Char(size=7, help="mm/aaaa")
    period_to = fields.Char(size=7, help="mm/aaaa")
    imu_ravvedimento = fields.Boolean(string="Ravv.")
    imu_property_changed = fields.Boolean(string="Immob. variati")
    imu_acconto = fields.Boolean(string="Acc.")
    imu_saldo = fields.Boolean(string="Saldo")
    imu_property_count = fields.Integer(string="Number of Properties")
    imu_deduction = fields.Float(string="Detrazione")
    # cents when stored: the file, the entry and the totals add up the same
    debit = fields.Float(string="Debit Amount", digits=(16, 2))
    credit = fields.Float(string="Credit Amount", digits=(16, 2))

    debit_account_id = fields.Many2one("account.account", string="Debit Account")
    credit_account_id = fields.Many2one("account.account", string="Credit Account")

    amount = fields.Float(compute="_compute_amount", store=True)

    @api.depends("debit", "credit")
    def _compute_amount(self):
        for record in self:
            record.amount = round((record.debit or 0.0) - (record.credit or 0.0), 2)

    @api.constrains("period_from", "period_to")
    def _check_period(self):
        for record in self:
            for period in (record.period_from, record.period_to):
                if period and not PERIOD_RE.fullmatch(period):
                    raise ValidationError(
                        _("%s is not a period: write the month and the year, mm/aaaa.")
                        % period
                    )

    @api.depends("ente_code")
    def _compute_region_code(self):
        regions = dict(REGIONS)
        for record in self:
            code = (record.ente_code or "").zfill(2)
            record.region_code = code if code in regions else False

    def _inverse_region_code(self):
        for record in self:
            record.ente_code = record.region_code

    # Each picker depends on its own code only: in the form, a picker set on a
    # new line is not yet in its code, and any recompute (of the section from
    # the tax code, or from another code typed) would empty it. Each tab
    # shows only its pickers.
    @api.depends("office_code")
    def _compute_office_ids(self):
        Code = self.env["l10n_it.f24.code"]
        for record in self:
            record.inps_office_id = Code._find("inps_office", record.office_code)
            record.inail_office_id = Code._find("inail_office", record.office_code)

    @api.depends("causale")
    def _compute_inps_causale_id(self):
        Code = self.env["l10n_it.f24.code"]
        for record in self:
            record.inps_causale_id = Code._find("inps_causale", record.causale)

    @api.depends("ente_code")
    def _compute_imu_ente_id(self):
        Code = self.env["l10n_it.f24.code"]
        for record in self:
            record.imu_ente_id = Code._find(
                "municipality", record.ente_code
            ) or Code._find("province", record.ente_code)

    # A new line from the form sends the empty pickers too: they leave the
    # code typed by hand alone
    def _inverse_inps_office_id(self):
        for record in self.filtered("inps_office_id"):
            record.office_code = record.inps_office_id.code

    def _inverse_inps_causale_id(self):
        for record in self.filtered("inps_causale_id"):
            record.causale = record.inps_causale_id.code

    def _inverse_inail_office_id(self):
        for record in self.filtered("inail_office_id"):
            record.office_code = record.inail_office_id.code

    def _inverse_imu_ente_id(self):
        for record in self.filtered("imu_ente_id"):
            record.ente_code = record.imu_ente_id.code

    @api.depends("codice_tributo")
    def _compute_section(self):
        for record in self:
            if record.codice_tributo:
                record.section = record.codice_tributo.section
            elif not record.section:
                record.section = "erario"

    @api.constrains("debit", "credit")
    def _check_debit_credit(self):
        for record in self:
            if record.debit and record.credit:
                raise ValidationError(
                    _("A line cannot have both debit and credit amounts.")
                )
            if (record.debit or 0) < 0 or (record.credit or 0) < 0:
                raise ValidationError(
                    _("A line's amount cannot be negative: put it in the other column.")
                )


class F24TributeCode(models.Model):
    _name = "l10n_it.f24.tributecode"
    _description = "F24 Tribute Code"
    _rec_name = "code"
    _rec_names_search = ["code", "description"]

    code = fields.Char(required=True)
    description = fields.Char(required=True)
    active = fields.Boolean(default=True)
    usage_mode = fields.Selection(
        selection=[
            ("d", "Debit only"),
            ("e", "Debit or credit"),
            ("r", "Credit only"),
        ],
        help="Modalità di utilizzo, as in the Agenzia delle Entrate table.",
        required=True,
    )
    section = fields.Selection(selection=SECTIONS, required=True)
    rateazione = fields.Selection(
        string="Rateazione/Regione/Provincia",
        selection=[
            ("0000", "0000"),
            ("00MM", "Mese"),
            ("00T0", "Regioni"),
            ("00T1", "Enti Locali"),
            ("00T2", "Province italiane"),
            ("00T3", "Enti territoriali emittenti prestiti obbligazionari"),
            ("00T4", "Codici catastali dei comuni italiani"),
            ("FFFF", "07"),
            ("NNRR", "Rateazione"),
        ],
        required=True,
    )
    ref_year = fields.Selection(
        string="Reference Year",
        selection=[
            ("0000", "None"),
            ("AAAA", "Year"),
        ],
        required=True,
    )
    office_code = fields.Boolean(string="Office code required")
    act_code = fields.Boolean(string="ACT code required")
    max_ref_year = fields.Integer(string="Max reference year", default=0)

    # an account belongs to its companies: one default each
    debit_account_id = fields.Many2one(
        "account.account",
        string="Default Debit Account",
        company_dependent=True,
        check_company=True,
    )
    credit_account_id = fields.Many2one(
        "account.account",
        string="Default Credit Account",
        company_dependent=True,
        check_company=True,
    )

    @api.depends("code", "description")
    def _compute_display_name(self):
        for record in self:
            record.display_name = f"{record.code} {record.description or ''}"[:60]


class F24Download(models.TransientModel):
    """A PDF merged for download, removed with the other transient records."""

    _name = "l10n_it.f24.download"
    _description = "F24 PDFs Download"

    name = fields.Char()
    file = fields.Binary(attachment=False)


class F24Code(models.Model):
    """Codes of the F24 form other than tax codes (INPS and INAIL offices,
    INPS causali, other social security bodies, comuni of table T4,
    provinces of table T6), from the tables of the Agenzia delle Entrate.
    New codes are added from the F24 Codes menu."""

    _name = "l10n_it.f24.code"
    _description = "F24 Form Code"
    _order = "kind, code"
    _rec_name = "code"
    _rec_names_search = ["code", "name"]

    kind = fields.Selection(
        [
            ("inps_office", "INPS Office"),
            ("inps_causale", "INPS Causale"),
            ("inail_office", "INAIL Office"),
            ("other_ente", "Other Social Security Body"),
            ("municipality", "Municipality"),
            ("province", "Province (Diritti Camerali)"),
        ],
        required=True,
    )
    code = fields.Char(required=True)
    name = fields.Char()
    active = fields.Boolean(default=True)

    _sql_constraints = [
        ("kind_code_uniq", "unique(kind, code)", "This F24 code already exists."),
    ]

    @api.depends("code", "name")
    def _compute_display_name(self):
        for record in self:
            record.display_name = f"{record.code} {record.name or ''}".strip()

    def _find(self, kind, code):
        """The code of this kind, with or without leading zeros."""
        if not code:
            return self.browse()
        codes = {code, code.zfill(CODE_WIDTHS.get(kind, 0)), code.lstrip("0")}
        return self.search([("kind", "=", kind), ("code", "in", list(codes))], limit=1)
