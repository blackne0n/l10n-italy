# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
import base64
import datetime
import io
from unittest.mock import Mock, patch

import openpyxl
from reportlab.pdfgen import canvas

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, TransactionCase, tagged
from odoo.tools.pdf import PdfFileReader

from ..models.f24_pdf import _value, f24_pdf
from ..wizards.f24_import import parse_f24_pdf, pdf_rows

CF = "12345670546"  # synthetic partita IVA, the example of l10n_it_edi


def ade_table(rows):
    """An xlsx shaped as the table of tax codes of the Agenzia delle Entrate."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(("TRIBUTO", "MODALITA' DI UTILIZZO (1)", "TIPO TRIBUTO"))
    sheet.append((None, None, None, "RATEAZIONE/ REGIONE/ PROV. (2)"))
    for row in rows:
        sheet.append(row)
    sheet.append((None, "(1)", "L'indicazione del termine D..."))
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def fake_pdf(rows):
    """A PDF with text at (x, top) positions, as F24 documents place it."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(595, 842))
    pdf.setFont("Helvetica", 8)
    for top, cells in rows:
        for x, text in cells:
            pdf.drawString(x, 842 - top, text)
    pdf.save()
    return buffer.getvalue()


def spaced(x, text, step=14):
    return [(x + i * step, char) for i, char in enumerate(text)]


def words(top, text, x=20):
    """A row of words far enough apart to stay separate tokens."""
    cells = []
    for word in text.split():
        cells.append((x, word))
        x += 6 * len(word) + 10
    return top, cells


def ricevuta(file_name="IVA_11-2026.f24.dcm"):
    """Desktop Telematico's receipt of a file."""
    return fake_pdf(
        [
            words(40, f"protocollo 27011812345678901 al seguente file: {file_name}"),
            words(60, "Data versamento : 18-01-2027 Importo versamento : E. 1.189,96"),
        ]
    )


ANNULLAMENTO = fake_pdf(
    [
        words(40, "Protocollo telematico: 27011912345678902"),
        words(60, "ANNULLATO IN DATA 15/01/2027"),
    ]
)


def quietanza(
    cf=CF,
    code="1001",
    year="2026",
    month="12",
    saldo="1.189,,96",
    protocol="27011812345678901",
):
    return fake_pdf(
        [
            (60, [(176, "QUIETANZA"), (260, "DI"), (281, "VERSAMENTO")]),
            (100, [(29, "PROTOCOLLOTELEMATICO"), (371, "Saldodelega")]),
            (110, [(165, protocol), (300, "000001"), (516, saldo)]),
            (130, [(29, "DATADELVERSAMENTO")]),
            (140, spaced(162, "18012027") + [(357, "ABI"), (380, "12345")]),
            (160, [(24, "CONTRIBUENTE")]),
            (170, [(29, "CODICEFISCALE")] + spaced(120, cf)),
            (200, [(24, "DETTAGLIODEITRIBUTI")]),
            (
                220,
                [
                    (31, "ERARIO"),
                    (154, code),
                    (325, "12"),
                    (362, year),
                    (449, "464,97"),
                    (546, "0,00"),
                ],
            ),
            (
                230,
                [
                    (31, "INPS"),
                    (118, "8901"),
                    (154, "C10"),
                    (204, "12345ROMA"),
                    (325, month),
                    (341, "2026"),
                    (449, "664,00"),
                    (546, "0,00"),
                ],
            ),
            (
                240,
                [
                    (31, "REGIONI"),
                    (118, "13"),
                    (154, "3802"),
                    (325, "00/12"),
                    (362, "2026"),
                    (454, "53,14"),
                    (546, "0,00"),
                ],
            ),
            (
                250,
                [
                    (31, "TRIB.LOCALI"),
                    (118, "A859"),
                    (154, "3847"),
                    (325, "00/12"),
                    (362, "2026"),
                    (460, "7,85"),
                    (546, "0,00"),
                ],
            ),
        ]
    )


QUIETANZA = quietanza()

DELEGA_ROWS = [
    (
        40,
        [
            (24, "Azienda"),
            (106, "Scadenza"),
            (154, "18/01/2027"),
            (371, "Mod.invio"),
            (425, "Entratel"),
            (474, "intermediario"),
        ],
    ),
    (60, [(244, "DELEGAIRREVOCABILEA:")]),
    (80, [(24, "CONTRIBUENTE")]),
    (90, spaced(115, CF)),
    (120, [(24, "SEZIONEERARIO")]),
    (130, [(174, "1001"), (232, "0012"), (282, "2026"), (368, "46497")]),
    (140, [(174, "6099"), (232, "0101"), (282, "2026"), (440, "10000")]),
    (150, [(368, "36497"), (489, "+")]),
    (170, [(24, "SEZIONEINPS")]),
    (
        180,
        [
            (20, "8901"),
            (55, "C10"),
            (92, "12345ROMA"),
            (222, "12"),
            (238, "2026"),
            (367, "664"),
            (389, "00"),
        ],
    ),
    (300, [(24, "FIRMA"), (330, "SALDOFINALE")]),
    (310, [(463, "EURO"), (530, "1.02897")]),
]
DELEGA = fake_pdf(DELEGA_ROWS)
# Printed by the Agenzia after sending: protocol, no payment date
PRINTED = fake_pdf(
    [(20, [(20, "Protocollo27011912345678902-000001")])] + DELEGA_ROWS[1:]
)


@tagged("post_install", "-at_install")
class TestF24(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.partner_id.write(
            {"name": "Test F24 SRL", "is_company": True, "l10n_it_codice_fiscale": CF}
        )
        cls.bank = cls.env["res.partner.bank"].create(
            {
                "partner_id": cls.company.partner_id.id,
                "acc_number": "IT60X0542811101000000123456",
                "l10n_it_is_f24_payment": True,
            }
        )
        Code = cls.env["l10n_it.f24.tributecode"]
        cls.code = {
            code: Code.search([("code", "=", code)], limit=1)
            for code in ("1001", "6099", "3802", "3847", "3850")
        }
        cls.F24 = cls.env["l10n_it.f24"]

    def _f24(self, lines, **vals):
        return self.F24.create(
            dict(
                {
                    "description": "Test",
                    "payment_date": "2027-01-18",
                    "bank_account_id": self.bank.id,
                    "f24line_ids": [Command.create(line) for line in lines],
                },
                **vals,
            )
        )

    def _all_sections(self):
        return self._f24(
            [
                {
                    "codice_tributo": self.code["1001"].id,
                    "rateazione": "0011",
                    "ref_year": 2026,
                    "debit": 458.14,
                },
                {
                    "codice_tributo": self.code["6099"].id,
                    "rateazione": "0101",
                    "ref_year": 2026,
                    "credit": 100.0,
                },
                {
                    "section": "inps",
                    "office_code": "8901",
                    "causale": "C10",
                    "reference": "12345ROMA",
                    "period_from": "11/2026",
                    "debit": 662.40,
                },
                {
                    "section": "regioni",
                    "ente_code": "13",
                    "codice_tributo": self.code["3802"].id,
                    "rateazione": "0011",
                    "ref_year": 2025,
                    "debit": 53.01,
                },
                {
                    "section": "imu",
                    "ente_code": "A859",
                    "codice_tributo": self.code["3847"].id,
                    "imu_acconto": True,
                    "rateazione": "0011",
                    "ref_year": 2026,
                    "debit": 8.08,
                },
                {
                    "section": "inail",
                    "office_code": "13900",
                    "reference": "12345678",
                    "inail_check_code": "05",
                    "inail_reference_number": "123456",
                    "causale": "P",
                    "debit": 50.0,
                },
                {
                    "section": "altro_previdence",
                    "office_code": "BO",
                    "causale": "COLS",
                    "reference": "123456789",
                    "period_from": "112026",
                    "period_to": "112026",
                    "debit": 10.0,
                },
            ],
            other_ente_code="0001",
        )

    def test_print_pdf(self):
        """On the Agenzia's form, and read back by the importer as a delega
        with this F24's lines: each value sits in the column it reads. Never
        attached. From the Print menu; its protocol on top, as the Agenzia
        prints it, read back too."""
        f24 = self._all_sections()
        f24.protocol_number = "27011812345678901"
        self.assertEqual(f24.sent_date, datetime.date(2027, 1, 18))
        printing = self.env.ref("l10n_it_f24_base.action_l10n_it_f24_print")
        self.assertEqual(printing.binding_type, "report")
        url = printing.with_context(
            active_model=f24._name, active_id=f24.id, active_ids=f24.ids
        ).run()["url"]
        download = self.env["l10n_it.f24.download"].browse(int(url.split("/")[4]))
        self.assertEqual(download.name, f"{f24.name.replace('/', '-')}.pdf")
        doc = parse_f24_pdf(base64.b64decode(download.file))
        self.assertEqual(
            (doc["kind"], doc["vat"], doc["payment_date"], doc["amount"]),
            ("delega", CF, datetime.date(2027, 1, 18), round(f24.amount, 2)),
        )
        self.assertEqual(doc["protocol"], "27011812345678901")
        # several F24s: one PDF, a page each
        both = f24 | self._all_sections()
        url = both.action_print_f24_pdf()["url"]
        download = self.env["l10n_it.f24.download"].browse(int(url.split("/")[4]))
        pdf = PdfFileReader(io.BytesIO(base64.b64decode(download.file)))
        self.assertEqual((download.name, len(pdf.pages)), ("F24.pdf", 2))
        for wrong in ("not a protocol", "2612", "27013212345678901"):
            f24.protocol_number = wrong
            self.assertFalse(f24.sent_date, wrong)
        self.assertIsNone(doc["lines"])  # the importer skips "altri enti"
        self.assertFalse(
            self.env["ir.attachment"].search(
                [("res_model", "=", f24._name), ("res_id", "=", f24.id)]
            )
        )
        f24.f24line_ids.filtered(
            lambda line: line.section == "altro_previdence"
        ).unlink()
        doc = parse_f24_pdf(f24_pdf(f24))
        self.assertEqual(
            sorted(
                (line["section"], line.get("code") or line["office_code"])
                + (line["debit"], line["credit"])
                for line in doc["lines"]
            ),
            sorted(
                (line.section, line.codice_tributo.code or line.office_code)
                + (line.debit, line.credit)
                for line in f24.f24line_ids
            ),
        )
        # a seventh Erario line has no row: refused, never left out
        f24.f24line_ids = [
            Command.create({"codice_tributo": self.code["1001"].id, "debit": 1.0})
            for _i in range(6)
        ]
        with self.assertRaisesRegex(UserError, "holds 6"):
            f24.action_print_f24_pdf()

    def test_file_name(self):
        f24 = self._f24(
            [], description="Ritenute & IVA di novembre — è un acconto lungo"
        )
        self.assertEqual(f24.file_name, "Ritenute-IVA-di-novembre-e")
        unnamed = self._f24([], description="?")
        self.assertEqual(unnamed.file_name, unnamed.name.replace("/", "-"))
        for bad in ("con spazio", "ab", "nome.f24", "x" * 27):
            with self.assertRaises(ValidationError):
                f24.file_name = bad
        f24.file_name = "IVA_12-2026"

    def test_name(self):
        f24 = self._f24([], description="IVA dicembre")
        self.assertTrue(f24.name.startswith("F24/2027/"))
        self.assertEqual(f24.display_name, f"{f24.name} - IVA dicembre")
        # The form sends the total with the lines of a section: lines win
        form = self.F24.create(
            {
                "payment_date": "2027-01-18",
                "amount": 0.0,
                "inps_line_ids": [
                    Command.create(
                        {
                            "section": "inps",
                            "office_code": "8901",
                            "causale": "C10",
                            "debit": 12.5,
                        }
                    )
                ],
            }
        )
        self.assertEqual(form.amount, 12.5)
        form.write(
            {
                "amount": 0.0,
                "inps_line_ids": [
                    Command.update(form.inps_line_ids.id, {"debit": 20.0})
                ],
            }
        )
        self.assertEqual(form.amount, 20.0)

    def test_record_v_all_sections(self):
        f24 = self._all_sections()
        self.assertAlmostEqual(f24.amount, 1141.63)
        records = f24._get_f24_file_content().decode().split("\r\n")
        self.assertEqual([r[:1] for r in records], ["A", "M", "V", "Z", ""])
        self.assertTrue(all(len(r) == 1898 for r in records[:4]))
        v = records[2]

        def at(position, length):
            return v[position - 1 : position - 1 + length]

        self.assertEqual(at(90, 1), "A")
        self.assertEqual(at(105, 4) + at(125, 8), "100100112026")
        self.assertEqual(at(163, 4) + at(191, 30), "6099" + "0" * 15 + f"{10000:015d}")
        # Erario totals: debit, credit, sign, saldo
        self.assertEqual(at(453, 46), f"{45814:015d}{10000:015d}P{35814:015d}")
        self.assertEqual(at(499, 37), "8901C10 12345ROMA        112026000000")
        self.assertEqual(at(813, 14), "1338020011" + "2025")
        self.assertEqual(f24.regioni_line_ids.region_code, "13")
        # The form sends the region picked, not ente_code
        veneto = self._f24(
            [
                {
                    "section": "regioni",
                    "region_code": "21",
                    "codice_tributo": self.code["3802"].id,
                    "debit": 1.0,
                }
            ]
        )
        self.assertEqual(veneto.regioni_line_ids.ente_code, "21")
        self.assertEqual(veneto._print_v_record()[812:816], "2138")
        self.assertEqual(at(1053, 11), "A859" + "0010" + "000")
        self.assertEqual(at(1371, 22), "13900" + "12345678" + "05" + "123456" + "P")
        self.assertEqual(at(1573, 9), "0001BO   ")
        self.assertEqual(at(1793, 23), f"{114163:015d}18012027")

    def test_code_pickers(self):
        f24 = self._all_sections()
        lines = f24.f24line_ids
        self.assertEqual(lines.inps_office_id.display_name, "8901 Biella")
        self.assertEqual(lines.inps_causale_id.code, "C10")
        self.assertEqual(lines.inail_office_id.code, "13900")
        self.assertEqual(lines.imu_ente_id.display_name, "A859 BIELLA (BI)")
        self.assertEqual(f24.other_ente_id.code, "0001")
        # The form sends the codes picked; leading zeros are optional
        Code = self.env["l10n_it.f24.code"]
        picked = self._f24(
            [
                {
                    "section": "inps",
                    "inps_office_id": Code._find("inps_office", "100").id,
                    "inps_causale_id": Code._find("inps_causale", "DM10").id,
                    "debit": 1.0,
                }
            ]
        )
        self.assertEqual(picked._print_v_record()[498:506], "0100DM10")
        picked.other_ente_id = Code._find("other_ente", "14")
        self.assertEqual(picked.other_ente_code, "0014")

    def test_section_rows_and_credit_saldo(self):
        f24 = self._f24(
            [{"codice_tributo": self.code["1001"].id, "ref_year": 2026, "debit": 1.0}]
            * 7
        )
        with self.assertRaises(UserError):
            f24._get_f24_file_content()
        f24 = self._f24(
            [
                {
                    "codice_tributo": self.code["1001"].id,
                    "ref_year": 2026,
                    "debit": 10.0,
                },
                {
                    "codice_tributo": self.code["6099"].id,
                    "ref_year": 2026,
                    "credit": 30.0,
                },
                {
                    "section": "inps",
                    "office_code": "8901",
                    "causale": "C10",
                    "period_from": "112026",
                    "debit": 25.0,
                },
            ]
        )
        v = f24._print_v_record()
        self.assertEqual(v[452:498], f"{1000:015d}{3000:015d}N{2000:015d}")

    def test_lifecycle(self):
        f24 = self._all_sections()
        f24.action_mark_sent()
        self.assertEqual(f24.state, "sent")
        attachment = f24.attach_id
        self.assertEqual(attachment.name, "Test.f24")
        f24.action_print_f24()
        self.assertEqual(f24.attach_id, attachment, "a sent file is frozen")
        f24.action_reset_to_draft()
        self.assertEqual(f24.state, "draft")

        account = self.env["account.account"].create(
            {"code": "F24TEST", "name": "Tax", "account_type": "liability_current"}
        )
        clearing = self.env["account.account"].create(
            {
                "code": "F24CLR",
                "name": "F24 clearing",
                "account_type": "liability_current",
                "reconcile": True,
            }
        )
        self.company.write(
            {
                "l10n_it_account_f24_journal_id": self.env["account.journal"]
                .create({"name": "F24", "code": "F24T", "type": "general"})
                .id,
                "l10n_it_account_f24_clearing_account_id": clearing.id,
            }
        )
        f24 = self._f24(
            [
                {
                    "codice_tributo": self.code["1001"].id,
                    "ref_year": 2026,
                    "debit": 100.0,
                    "debit_account_id": account.id,
                }
            ]
        )
        f24.action_confirm()
        self.assertEqual(f24.state, "confirmed")
        self.assertEqual(f24.move_id.ref, f24.display_name)
        self.assertEqual(sum(f24.move_id.line_ids.mapped("debit")), 100.0)

        intermediary = self._f24(
            [{"codice_tributo": self.code["1001"].id, "ref_year": 2026, "debit": 1.0}],
            sent_by="intermediary",
        )
        intermediary.action_mark_sent()
        self.assertFalse(intermediary.attach_id)
        with self.assertRaises(UserError):
            intermediary.action_print_f24()

    def test_parse_pdfs(self):
        doc = parse_f24_pdf(QUIETANZA)
        self.assertEqual(
            (
                doc["kind"],
                doc["protocol"],
                str(doc["payment_date"]),
                doc["amount"],
                doc["vat"],
            ),
            ("quietanza", "27011812345678901", "2027-01-18", 1189.96, CF),
        )
        self.assertEqual(
            [
                (line["section"], line.get("code") or line["causale"])
                for line in doc["lines"]
            ],
            [("erario", "1001"), ("inps", "C10"), ("regioni", "3802"), ("imu", "3847")],
        )
        self.assertEqual(doc["lines"][1]["period_from"], "122026")
        self.assertEqual(doc["lines"][2]["rateazione"], "0012")

        doc = parse_f24_pdf(DELEGA)
        self.assertEqual(
            (doc["kind"], doc["protocol"], str(doc["payment_date"]), doc["amount"]),
            ("delega", None, "2027-01-18", 1028.97),
        )
        self.assertTrue(doc["intermediary"])
        self.assertEqual(
            [
                (line.get("code") or line["causale"], line["debit"], line["credit"])
                for line in doc["lines"]
            ],
            [("1001", 464.97, 0.0), ("6099", 0.0, 100.0), ("C10", 664.0, 0.0)],
        )
        self.assertIsNone(parse_f24_pdf(fake_pdf([(100, [(50, "Fattura")])])))

    def _import(self, *pdfs):
        attachments = self.env["ir.attachment"].create(
            [{"name": f"doc{i}.pdf", "raw": pdf} for i, pdf in enumerate(pdfs)]
        )
        wizard = self.env["l10n_it.f24.import"].create(
            {"attachment_ids": [Command.set(attachments.ids)]}
        )
        action = wizard.action_import()
        action = (
            action["params"]["next"]
            if action["type"] == "ir.actions.client"
            else action
        )
        return self.F24.search(action["domain"])

    def test_import(self):
        # A delega to pay, matched to the F24 typed by hand on date and amount
        typed = self.F24.create({"payment_date": "2027-01-18", "amount": 1028.97})
        self.assertEqual(self._import(DELEGA), typed)
        self.assertEqual(len(typed.f24line_ids), 3)
        self.assertEqual(typed.state, "draft")
        self.assertEqual(typed.sent_by, "intermediary")

        printed = self._import(PRINTED)
        self.assertEqual(
            (printed.state, str(printed.payment_date), printed.protocol_number),
            ("sent", "2027-01-19", "27011912345678902"),
        )
        self.assertFalse(printed.attach_id, "sent elsewhere: no file generated")
        self.assertEqual(printed.activity_ids.summary, "Check the payment date")

        # A quietanza of an F24 nobody tracked: created, sent by the intermediary
        f24 = self._import(QUIETANZA)
        self.assertEqual(
            (
                f24.state,
                f24.sent_by,
                f24.protocol_number,
                f24.amount,
                len(f24.f24line_ids),
            ),
            ("sent", "intermediary", "27011812345678901", 1189.96, 4),
        )
        self.assertEqual(f24.description, "1001 C10 3802 3847")
        self.assertEqual(f24.inps_line_ids.period_from, "12/2026")
        # Imported again: same F24, no second attachment
        self.assertEqual(self._import(QUIETANZA), f24)
        self.assertEqual(
            self.env["ir.attachment"].search_count(
                [("res_model", "=", f24._name), ("res_id", "=", f24.id)]
            ),
            1,
        )
        with self.assertRaises(UserError):
            self._import(quietanza(cf="99999999999"))

    def test_quietanza_pays_without_move(self):
        no_move = self.F24.create(
            {"payment_date": "2027-01-18", "amount": 1189.96, "create_move": False}
        )
        self.assertEqual(self._import(QUIETANZA), no_move)
        self.assertEqual(no_move.state, "paid")
        # A quietanza matched to the wrong F24 can be undone
        no_move.action_reset_to_draft()
        self.assertEqual(no_move.state, "draft")

    def test_quietanza_then_confirm_without_move(self):
        """Created from its quietanza, the entry still to come; then confirmed
        without one: nothing would reconcile, so the quietanza pays it."""
        f24 = self._import(QUIETANZA)
        self.assertEqual(f24.state, "sent")
        f24.create_move = False
        f24.action_confirm()
        self.assertEqual(f24.state, "paid")

    def test_import_never_guesses(self):
        """Date and amount match one F24 only: two alike are named, not
        guessed; an amount it could not read matches nothing; a paid F24
        without protocol still gets its quietanza."""
        twins = self.F24.create(
            [{"payment_date": "2027-01-18", "amount": 1189.96} for _i in range(2)]
        )
        with self.assertRaisesRegex(UserError, twins[1].name):
            self._import(QUIETANZA)
        twins.unlink()
        Import = self.env["l10n_it.f24.import"]
        self.F24.create({"payment_date": "2027-01-18", "amount": 0.0})
        doc = {"payment_date": datetime.date(2027, 1, 18), "amount": None}
        held = self.env["ir.attachment"].create({"name": "x.pdf", "raw": b"x"})
        self.assertFalse(Import._find_f24(held, doc))
        paid = self.F24.create(
            {"payment_date": "2027-01-18", "amount": 1189.96, "create_move": False}
        )
        paid.state = "paid"  # reconciled with the bank, no protocol ever
        self.assertEqual(self._import(QUIETANZA), paid)

    def test_import_ricevuta(self):
        """By file name exactly ("_" is no wildcard), once checked by
        Desktop Telematico (.f24.dcm), on the payment date it gives."""
        vals = {"payment_date": "2027-01-18", "sent_by": "company"}
        lookalike = self.F24.create(dict(vals, file_name="IVAX11-2026"))
        last_year = self.F24.create(
            dict(vals, file_name="IVA_11-2026", payment_date="2026-01-16")
        )
        f24 = self.F24.create(dict(vals, file_name="IVA_11-2026"))
        self.assertEqual(self._import(ricevuta()), f24)
        self.assertEqual(
            (f24.state, f24.protocol_number), ("sent", "27011812345678901")
        )
        self.assertFalse(lookalike.protocol_number or last_year.protocol_number)
        # of a file made elsewhere: a new F24, its entry made when confirmed
        (lookalike | last_year | f24).unlink()
        made = self._import(ricevuta())
        self.assertEqual((made.state, made.create_move), ("sent", True))

    def test_import_shared_protocol(self):
        """Several deleghe sent in one telematic file share its protocol and
        payment date: the quietanza's amount says which F24 is paid, also
        before the second one has the protocol."""
        protocol = "27011812345678901"
        paid, other = (
            self.F24.create(
                {"payment_date": "2027-01-18", "amount": amount, "create_move": False}
            )
            for amount in (1189.96, 500.0)
        )
        self.assertEqual(self._import(QUIETANZA), paid)
        self.assertEqual(self._import(quietanza(saldo="500,,00")), other)
        self.assertEqual((paid.state, other.state), ("paid", "paid"))
        self.assertEqual(other.protocol_number, protocol)
        # both hold it now: the amount still picks one, or none
        self.assertEqual(self._import(QUIETANZA), paid)
        with self.assertRaisesRegex(UserError, "attach it by hand"):
            self._import(quietanza(saldo="700,,00"))

    def test_import_folder_again(self):
        """A delega imported again after its F24 got a protocol: the F24 that
        holds the file, no second draft."""
        typed = self.F24.create({"payment_date": "2027-01-18", "amount": 1028.97})
        self.assertEqual(self._import(DELEGA), typed)
        typed.protocol_number = "27011912345678902"
        count = self.F24.search_count([])
        self.assertEqual(self._import(DELEGA), typed)
        self.assertEqual(self.F24.search_count([]), count)
        # matched to the wrong F24, its protocol moved by hand to the right one
        wrong = self._import(QUIETANZA)
        right = self.F24.create(
            {"payment_date": "2027-01-18", "amount": 1189.96, "create_move": False}
        )
        wrong.protocol_number = False
        right.protocol_number = "27011812345678901"
        self.assertEqual(self._import(QUIETANZA), right)

    def test_import_unknown_code(self):
        """A tax code missing from the table: no lines, said in the chatter;
        then no entry, so its quietanza pays it. A stray year is no crash."""
        f24 = self._import(quietanza(code="ZZ99"))
        self.assertFalse(f24.f24line_ids)
        self.assertEqual((f24.create_move, f24.state), (False, "paid"))
        self.assertIn("ZZ99", f24.message_ids[0].body)
        self.assertIn("could not be read", f24.message_ids[0].body)
        f24.unlink()
        for bad in (quietanza(year="2O26"), quietanza(month="13")):
            f24 = self._import(bad)
            self.assertFalse(f24.f24line_ids)
            self.assertIn("could not be read", f24.message_ids[0].body)
            f24.unlink()
        # an F24 with its own lines: the document's do not matter
        typed = self._f24(
            [{"codice_tributo": self.code["1001"].id, "ref_year": 2026, "debit": 10.0}]
        )
        typed.write({"protocol_number": "27011812345678901", "state": "sent"})
        self.assertEqual(self._import(quietanza(code="ZZ99")), typed)
        self.assertNotIn("could not be read", typed.message_ids[0].body)
        self.assertIn("Quietanza", typed.message_ids[0].body)
        typed.unlink()
        # nothing says what was paid: no F24 made of it
        with self.assertRaisesRegex(UserError, "amount could not be read"):
            self._import(quietanza(protocol="2701181234567890X"))

    def test_annullamento(self):
        """A payment cancelled before its debit: the F24 is kept as it is and
        an activity says so; one of an untracked payment is refused."""
        printed = self._import(PRINTED)
        self.assertEqual(self._import(ANNULLAMENTO), printed)
        self.assertEqual(printed.state, "sent")
        self.assertIn("Payment cancelled", printed.activity_ids.mapped("summary"))
        printed.unlink()
        with self.assertRaisesRegex(UserError, "not tracked here"):
            self._import(ANNULLAMENTO)

    def test_code_pickers_form(self):
        Code = self.env["l10n_it.f24.code"]
        form = Form(self.F24)
        form.description = "Form"
        form.payment_date = "2027-01-18"
        form.bank_account_id = self.bank
        with form.inps_line_ids.new() as line:
            line.inps_office_id = Code._find("inps_office", "8901")
            line.inps_causale_id = Code._find("inps_causale", "C10")
            line.debit = 10.0
        with form.regioni_line_ids.new() as line:
            line.region_code = "21"
            line.codice_tributo = self.code["3802"]
            line.debit = 1.0
        # Diritto camerale: a province of table T6
        with form.imu_line_ids.new() as line:
            line.imu_ente_id = Code._find("province", "BI")
            line.codice_tributo = self.code["3850"]
            line.debit = 5.0
        # A comune typed in the manual column
        with form.imu_line_ids.new() as line:
            line.ente_code = "A859"
            line.codice_tributo = self.code["3847"]
            line.debit = 2.0
        # The INAIL causale is typed after the sede picked
        with form.inail_line_ids.new() as line:
            line.inail_office_id = Code._find("inail_office", "13900")
            line.reference = "12345678"
            line.causale = "P"
            line.debit = 3.0
        f24 = form.save()
        self.assertEqual(
            (f24.inail_line_ids.office_code, f24.inail_line_ids.causale),
            ("13900", "P"),
        )
        self.assertEqual(
            (f24.inps_line_ids.office_code, f24.inps_line_ids.causale), ("8901", "C10")
        )
        self.assertEqual(f24.regioni_line_ids.ente_code, "21")
        self.assertEqual(f24.imu_line_ids.mapped("ente_code"), ["BI", "A859"])
        self.assertEqual(
            f24.imu_line_ids.imu_ente_id.mapped("display_name"),
            ["BI BIELLA", "A859 BIELLA (BI)"],
        )
        with Form(f24) as form:
            with form.inps_line_ids.edit(0) as line:
                line.inps_office_id = Code._find("inps_office", "100")
        self.assertEqual(f24.inps_line_ids.office_code, "0100")

    def test_update_tribute_codes(self):
        account = self.env["account.account"].search([], limit=1)
        self.code["1001"].debit_account_id = account
        table = ade_table(
            [
                (1001, "D", "Erario", "00MM", "AAAA", None, None, 0, "RENAMED"),
                ("ZZ01", "E", "Erario", "0000", "AAAA", "SI", None, 0, "NEW"),
                ("ZZ02", "D", "Enti locali-Camere di commercio (*)", "0000", None)
                + (None, None, None, "NEW LOCAL"),
                ("ZZ03", "D", "Erario", "XX99", "AAAA", None, None, 0, "UNKNOWN"),
            ]
        )
        Update = self.env["l10n_it.f24.tributecode.update"]
        result = Update.create({"file": base64.b64encode(table)}).action_update()
        self.assertIn("2 codes added, 1 updated", result["params"]["message"])
        self.assertIn("ZZ03", result["params"]["message"])
        self.assertEqual(
            (self.code["1001"].description, self.code["1001"].debit_account_id),
            ("RENAMED", account),
        )
        new = self.env.ref("l10n_it_f24_base.ZZ01")
        self.assertEqual(
            (new.usage_mode, new.section, new.office_code), ("e", "erario", True)
        )
        self.assertEqual(self.env.ref("l10n_it_f24_base.ZZ02").section, "imu")
        # Without a file: the xlsx linked by the page of the Agenzia
        link = "/portale/documents/1/TABELLA_EREL01_01_2027_codice_tributo.xlsx/x?t=1"
        page = Mock(text=f'<a href="{link}">xlsx</a>')
        with patch(
            "odoo.addons.l10n_it_f24_base.wizards.f24_tributecode_update.requests.get",
            side_effect=[page, Mock(content=table)],
        ) as get:
            result = Update.create({}).action_update()
        self.assertEqual(
            get.call_args_list[1].args[0], "https://www.agenziaentrate.gov.it" + link
        )
        self.assertIn("0 codes added, 0 updated", result["params"]["message"])

    def test_person_names(self):
        """A sole trader: surname and first name in records A and M."""
        partner = self.company.partner_id
        if "lastname" in partner._fields:  # partner_firstname installed
            partner.write({"firstname": "Mario", "lastname": "Rossi"})
        else:
            partner.name = "Mario Rossi"
        partner.write(
            {"is_company": False, "l10n_it_codice_fiscale": "RSSMRA80A01H501U"}
        )
        f24 = self._f24([{"codice_tributo": self.code["1001"].id, "debit": 1.0}])
        with self.assertRaises(UserError):
            f24._check_f24_file()  # a person needs the birth place
        f24.write({"fornitore_birth_place": "ROMA", "fornitore_birth_province": "RM"})
        f24._check_f24_file()
        names = "ROSSI".ljust(24) + "MARIO".ljust(20)
        self.assertEqual(f24._print_a_record()[38:82], names)
        self.assertEqual(f24._print_m_record()[437:481], names)
        # the whole file, and the form, for a person; accents in ASCII
        f24.fornitore_birth_place = "Forlì"
        records = f24._get_f24_file_content().split(b"\r\n")
        self.assertEqual([len(r) for r in records], [1898] * 4 + [0])
        self.assertEqual(records[1][490:495], b"FORLI")
        self.assertEqual(parse_f24_pdf(f24_pdf(f24))["vat"], "RSSMRA80A01H501U")

    def test_codice_fiscale(self):
        """The file and the print refuse a codice fiscale that is missing,
        prefixed or of the other kind, saying so, not with a traceback."""
        f24 = self._f24([{"codice_tributo": self.code["1001"].id, "debit": 1.0}])
        partner = self.company.partner_id
        for code, is_company in (
            (False, True),
            ("IT" + CF, True),
            (CF, False),
            ("RSSMRA80A01H501U", True),
        ):
            partner.write({"l10n_it_codice_fiscale": code, "is_company": is_company})
            with self.assertRaisesRegex(UserError, "codice fiscale"):
                f24._get_f24_file_content()

    def test_accents_and_zero_saldo(self):
        """Accented names fold to ASCII in the file. A saldo of zero is zero:
        float sums of cents would make it a hair below, refused as negative,
        with an N on Erario's saldo."""
        self.company.partner_id.name = "Società Agricola D’Amico"
        f24 = self._f24(
            [
                {"codice_tributo": self.code["1001"].id, "ref_year": 2026, "debit": d}
                for d in (100.10, 200.20)
            ]
            + [
                {
                    "codice_tributo": self.code["6099"].id,
                    "ref_year": 2025,
                    "credit": 300.30,
                }
            ]
        )
        self.assertEqual(f24.amount, 0)
        content = f24._get_f24_file_content()
        self.assertIn(b"SOCIETA AGRICOLA D'AMICO", content)
        # the printout keeps them, in capitals
        text = " ".join(t for row in pdf_rows(f24_pdf(f24)) for _x, t in row)
        self.assertIn("SOCIETÀ", text)
        v = f24._print_v_record()
        self.assertEqual(v[452:498], f"{30030:015d}{30030:015d}P{0:015d}")
        f24.create_move = False
        f24.action_confirm()
        self.assertEqual(f24.state, "confirmed")
        with self.assertRaisesRegex(ValidationError, "negative"):
            self._f24([{"codice_tributo": self.code["1001"].id, "debit": -50.0}])

    def test_unreadable_pdfs(self):
        """Not a PDF, cut short or with a password: not an F24 document, as
        the docstring says, never an error that stops the whole import."""
        good = f24_pdf(self._all_sections())
        buffer = io.BytesIO()
        locked = canvas.Canvas(buffer, encrypt="secret")
        locked.drawString(100, 700, "QUIETANZA")
        locked.save()
        for data in (b"not a pdf at all", good[: len(good) // 3], buffer.getvalue()):
            self.assertIsNone(parse_f24_pdf(data))

    def test_period_on_the_form(self):
        """A month typed without its zero reads the same on the form as in
        the file: 1/2026 is 01 2026, not 12 026."""
        f24 = self._f24(
            [
                {
                    "section": "inps",
                    "office_code": "8901",
                    "causale": "C10",
                    "period_from": "1/2026",
                    "debit": 25.0,
                }
            ]
        )
        line = f24.inps_line_ids
        self.assertEqual(f24._print_v_record()[523:529], "012026")
        self.assertEqual(
            (_value(line, "period_from:mm"), _value(line, "period_from:aaaa")),
            ("01", "2026"),
        )

    def test_reset_and_file(self):
        """Reset to Draft: the file sent stays in the chatter, a new one is
        made when it leaves draft again. Confirmed without an entry can be
        reset. An F24 sent outside Odoo gets no file at Confirm."""
        f24 = self._all_sections()
        f24.action_mark_sent()
        sent = f24.attach_id
        f24.action_reset_to_draft()
        self.assertFalse(f24.attach_id)
        self.assertTrue(sent.exists())
        f24.f24line_ids[0].debit += 1
        f24.action_mark_sent()
        self.assertNotEqual(f24.attach_id, sent)
        self.assertNotEqual(f24.attach_id.raw, sent.raw)
        f24.create_move = False
        f24.action_confirm()
        self.assertEqual(f24.state, "confirmed")
        f24.action_reset_to_draft()
        self.assertEqual(f24.state, "draft")
        outside = self._all_sections()
        outside.write(
            {
                "state": "sent",
                "protocol_number": "27011812345678901",
                "create_move": False,
            }
        )
        outside.action_confirm()
        self.assertFalse(outside.attach_id)

    def test_paid_by_reconcile(self):
        """Paid when its payment is reconciled with the clearing line,
        confirmed again when unreconciled; never paid at Confirm, as it would
        be with a clearing account that cannot be reconciled."""
        tax, bank, clearing, loose = (
            self.env["account.account"].create(
                {
                    "code": code,
                    "name": code,
                    "account_type": "liability_current",
                    "reconcile": reconcile,
                }
            )
            for code, reconcile in (
                ("F24TAX", False),
                ("F24BNK", False),
                ("F24CLR", True),
                ("F24LSE", False),
            )
        )
        journal = self.env["account.journal"].create(
            {"name": "F24", "code": "F24T", "type": "general"}
        )
        self.company.write(
            {
                "l10n_it_account_f24_journal_id": journal.id,
                "l10n_it_account_f24_clearing_account_id": clearing.id,
            }
        )
        line = {
            "codice_tributo": self.code["1001"].id,
            "ref_year": 2026,
            "debit": 100.0,
            "debit_account_id": tax.id,
        }
        f24 = self._f24([line])
        f24.action_confirm()
        f24.move_id.auto_post = "no"  # posted now, as on its date
        f24.move_id.action_post()
        payment = self.env["account.move"].create(
            {
                "journal_id": journal.id,
                "date": "2027-01-18",
                "line_ids": [
                    Command.create({"account_id": clearing.id, "debit": 100.0}),
                    Command.create({"account_id": bank.id, "credit": 100.0}),
                ],
            }
        )
        payment.action_post()
        on_clearing = (f24.move_id | payment).line_ids.filtered(
            lambda move_line: move_line.account_id == clearing
        )
        on_clearing.reconcile()
        self.env.flush_all()  # as the commit does: residual sets the state
        self.assertEqual(f24.state, "paid")
        on_clearing.remove_move_reconcile()
        self.env.flush_all()
        self.assertEqual(f24.state, "confirmed")
        # cancelled by reversing its entry: reconciled with the reversal, not paid
        f24.move_id._reverse_moves(cancel=True)
        self.env.flush_all()
        self.assertEqual(f24.state, "confirmed")
        # the reversal undone by reversing it: open again, paid by the bank
        f24.move_id.reversal_move_ids._reverse_moves(cancel=True)
        self.env.flush_all()
        self.assertEqual(f24.state, "confirmed")
        on_clearing.reconcile()
        self.env.flush_all()
        self.assertEqual(f24.state, "paid")
        self.company.l10n_it_account_f24_clearing_account_id = loose
        with self.assertRaisesRegex(ValidationError, "reconciliation"):
            self._f24([line]).action_confirm()

    def test_amounts_in_cents(self):
        """Stored in cents, rounded half up as the entry rounds them: the
        rows, the totals and the entry add up the same."""
        f24 = self._f24(
            [
                {"codice_tributo": self.code["1001"].id, "ref_year": 2026, "debit": d}
                for d in (0.125, 0.005, 0.005)
            ]
        )
        self.assertEqual(f24.f24line_ids.mapped("debit"), [0.13, 0.01, 0.01])
        self.assertEqual(f24.amount, 0.15)

    def test_italian_iban(self):
        """Ours, with an amount to pay: debited to an Italian account only,
        as the form prints IT before the rest of the IBAN."""
        f24 = self._f24(
            [{"codice_tributo": self.code["1001"].id, "ref_year": 2026, "debit": 10.0}]
        )
        f24._get_f24_file_content()
        foreign, plain = (
            self.env["res.partner.bank"].create(
                {"partner_id": self.company.partner_id.id, "acc_number": number}
            )
            for number in ("DE89370400440532013000", "000012345678")
        )
        for bank in (foreign, plain, self.env["res.partner.bank"]):
            f24.bank_account_id = bank
            with self.assertRaisesRegex(UserError, "Italian account"):
                f24._get_f24_file_content()
        f24.bank_account_id = foreign
        f24.state = "confirmed"  # before this rule: it still prints, without it
        f24.action_print_f24_pdf()
        text = " ".join(t for row in pdf_rows(f24_pdf(f24)) for _x, t in row)
        self.assertNotIn("89370400440532013000", text.replace(" ", ""))
        f24.sent_by = "intermediary"  # its own account, on its own file
        f24.state = "draft"
        f24._check_f24_file()

    def test_period(self):
        """A period is a month and a year, as typed or as the form has it."""
        line = {"codice_tributo": self.code["1001"].id, "debit": 1.0}
        for period in ("01/2026", "1/2026", "012026", "12026", "12/2026"):
            self._f24([dict(line, period_from=period)])
        for period in ("01-2026", "2026/01", "13/2026", "00/2026", "1/26"):
            with self.assertRaisesRegex(ValidationError, "not a period"):
                self._f24([dict(line, period_from=period)])
        # zeros, as the file writes no period, read from a document: none
        doc = {"lines": [{"section": "inps", "period_from": "000000", "debit": 1.0}]}
        lines = self.env["l10n_it.f24.import"]._prepare_lines(doc)
        self.assertEqual((lines[0]["period_from"], bool(doc["lines"])), ("", True))

    def test_multi_company(self):
        """A user sees the F24s of the companies they work in only."""
        other = self.env["res.company"].create({"name": "Other F24 SRL"})
        theirs = self._all_sections().copy({"company_id": other.id})
        clerk = self.env["res.users"].create(
            {
                "name": "F24 clerk",
                "login": "f24-clerk",
                "company_id": self.company.id,
                "company_ids": [Command.set(self.company.ids)],
                "groups_id": [
                    Command.link(self.env.ref("account.group_account_user").id)
                ],
            }
        )
        F24 = self.F24.with_user(clerk)
        self.assertFalse(F24.search([("id", "=", theirs.id)]))
        self.assertFalse(
            self.env["l10n_it.f24.line"]
            .with_user(clerk)
            .search([("f24_id", "=", theirs.id)])
        )
        # its own bank and default accounts, whatever the active company
        bank = self.env["res.partner.bank"].create(
            {
                "partner_id": other.partner_id.id,
                "acc_number": "IT60X0542811101000000123456",
                "l10n_it_is_f24_payment": True,
            }
        )
        ours, account = (
            self.env["account.account"].create(
                {
                    "code": f"F24{company.id}",
                    "name": "Erario c/ritenute",
                    "account_type": "liability_current",
                    "company_ids": [Command.set(company.ids)],
                }
            )
            for company in (self.company, other)
        )
        code = self.code["1001"]
        code.debit_account_id = ours
        code.with_company(other).debit_account_id = account
        self.assertEqual(code.debit_account_id, ours)
        f24 = self.F24.create(
            {
                "description": "Other company",
                "company_id": other.id,
                "f24line_ids": [
                    Command.create(
                        {"codice_tributo": code.id, "ref_year": 2026, "debit": 10.0}
                    )
                ],
            }
        )
        self.assertEqual(f24.bank_account_id, bank)
        self.assertEqual(f24._prepare_f24_move_lines()[0][2]["account_id"], account.id)
        f24.company_id = self.company
        self.assertNotEqual(f24.bank_account_id, bank)

    def test_download_pdfs(self):
        paid, to_pay = self._import(QUIETANZA), self._import(DELEGA)
        own = self._f24([{"codice_tributo": self.code["1001"].id, "debit": 1.0}])
        own.action_print_f24()  # the .f24 file is not a PDF
        f24s = paid | to_pay | own

        def downloaded(kind=False):
            url = f24s.action_download_pdfs(kind)["url"]
            download = self.env["l10n_it.f24.download"].browse(int(url.split("/")[4]))
            return base64.b64decode(download.file)

        self.assertEqual(parse_f24_pdf(downloaded("quietanza"))["kind"], "quietanza")
        self.assertEqual(parse_f24_pdf(downloaded("delega"))["kind"], "delega")
        merged = PdfFileReader(io.BytesIO(downloaded()))
        self.assertEqual(len(merged.pages), 2)
        with self.assertRaises(UserError):
            f24s.action_download_pdfs("ricevuta")
