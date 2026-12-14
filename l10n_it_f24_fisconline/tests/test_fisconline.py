# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
import datetime
import json
import re
from unittest.mock import Mock, create_autospec, patch

import f24
import requests
from cryptography.fernet import Fernet
from f24 import send as f24_send
from f24.api import Diagnostic, Result

from odoo import Command, fields, sql_db
from odoo.exceptions import AccessError, UserError
from odoo.modules.neutralize import get_neutralization_queries
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged
from odoo.tools import config

from odoo.addons.l10n_it_f24_base.tests.test_f24 import quietanza

from ..models.company import KEY_OPTION, fernet
from ..models.f24 import (
    QUIETANZA_ACTIVITY,
    QUIETANZE_LOCK,
    RECEIPT_ACTIVITY,
    REJECTED_ACTIVITY,
    sogei_files,
)
from ..portal import LoginRefused, Portal, PortalError, parse_quietanze

MODULE = "odoo.addons.l10n_it_f24_fisconline.models.f24"
CF = "12345670546"  # synthetic partita IVA
PROTOCOL = "26121400000000001"
OK = Result("ok", (), "7.5.1 del 11/12/2026", True)
KO = Result(
    "ko",
    (
        Diagnostic("warning", "W001", "M", "DT_VERSAMENTO", "18012027", "data"),
        Diagnostic(
            "error",
            "E002",
            "V",
            "E_R1_C3",
            "    ",
            "rateazione/mese di riferimento: formato 00MM",
        ),
    ),
    "7.5.1 del 11/12/2026",
    True,
)
LOGIN = {
    "login": "rssmra80a01h501u",
    "password": "Never-Stored-1",
    "login_pin": "1111111111",
}
SECRETS = {**LOGIN, "file_pin": "2222222222"}
SAVED = ("RSSMRA80A01H501U", "Never-Stored-1", "1111111111")
KEY = Fernet.generate_key().decode()  # this server's key, in odoo.conf


def row(state="ELABORATO", protocol=PROTOCOL, name="x.fcf", **values):
    return dict(
        {
            "protocolloTelematico": protocol,
            "nomeFile": name,
            "codiceFornitura": "F24A0",
            "statoElaborazione": state,
            "codiceScarto": 0,
            "descrizioneScarto": "",
            "numDocOk": 1 if state == "ELABORATO" else 0,
            "numDocKo": 0,
        },
        **values,
    )


PAID = "27011812345678901"  # the protocol of the base tests' quietanza
# The Cassetto's "Elenco modelli F24" as it writes it: days without their
# leading zero, a row without its </tr>, a payment with no quietanza
VERS = """<table class="table table-hover"><tr><th id="data">Data versamento</th>
<th id="protocollo">Protocollo telematico</th><th id="stampa">Quietanza</th></tr>
<tr> <th> 9/12/2026 </th><TD headers="numero"> 1 </td>
<TD headers="importo" class="text-right"> 1.189,96 &euro; </td>
<td headers="protocollo"> 27011812345678901/000001 </td><td headers="stampa">
<a href="/cassfisc-web/CassettoFiscaleServlet?Ric=DetF24&amp;Anno=2026&amp;indice=0\
&amp;dataDal=&amp;dataAl=&amp;stampa=Q">pdf</a></td>
<tr> <th> 16/11/2026 </th><TD headers="importo"> 120,00 &euro; </td>
<td headers="protocollo"> </td><td headers="stampa"> </td></TR>
<tr> <th> 30/12/2025 </th><TD headers="importo"> 1.000,00 &euro; </td>
<td headers="protocollo"> 25123000000000002/000001 </td><td headers="stampa">
<a href="/cassfisc-web/CassettoFiscaleServlet?Ric=DetF24&Anno=2026&indice=2\
&dataDal=&dataAl=&stampa=Q">pdf</a></td></TR></table>"""


class FakePortal:
    def __init__(self, rows=(), error=None, paid=(), pdf=b""):
        self.rows, self.error = list(rows), error
        self.paid, self.pdf, self.downloads = list(paid), pdf, []

    def receipts(self, since, until):
        if self.error:
            raise self.error
        return self.rows

    def receipt_pdf(self, row):
        return b"%PDF-1.4 receipt"

    def open_cassetto(self):
        pass

    def quietanze(self, year):
        return [r for r in self.paid if r["date"].year == year]

    def quietanza_pdf(self, row):
        self.downloads.append(row["protocol"])
        return self.pdf


def paid_row(protocol=PAID, days_ago=5):
    day = fields.Date.today() - datetime.timedelta(days=days_ago)
    return {"date": day, "amount": 1189.96, "protocol": protocol, "url": "/q"}


class Common:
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
                "acc_number": "IT25O0306909606100000012345",  # a bank F24s accept
                "l10n_it_is_f24_payment": True,
            }
        )
        cls.manager = new_test_user(
            cls.env,
            "f24manager",
            groups="account.group_account_manager,account.group_account_user",
        )
        code = cls.env["l10n_it.f24.tributecode"].search(
            [("code", "=", "1001")], limit=1
        )
        cls.f24 = (
            cls.env["l10n_it.f24"]
            .create(
                {
                    "description": "Ritenute novembre",
                    "payment_date": "2027-01-18",
                    "bank_account_id": cls.bank.id,
                    "f24line_ids": [
                        Command.create(
                            {
                                "codice_tributo": code.id,
                                "rateazione": "0011",
                                "ref_year": 2026,
                                "debit": 458.14,
                            }
                        )
                    ],
                }
            )
            .with_user(cls.manager)
        )

    def _key(self, key=KEY):
        patcher = patch.dict(config.options, {KEY_OPTION: key})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _save(self, nightly=True):
        self._key()
        self.company.with_user(self.manager)._fisconline_save_login(
            *LOGIN.values(), nightly=nightly
        )


@tagged("post_install", "-at_install")
class TestFisconline(Common, TransactionCase):
    def setUp(self):
        super().setUp()
        for target, value in (
            (f"{MODULE}.sogei_files", ("plugin", "macro", "config")),
            (f"{MODULE}.f24.check", OK),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _send(self, result=None, error=None):
        # pyF24's signature: a renamed argument fails here, not at the Agenzia
        upload = create_autospec(f24_send.send, side_effect=error, return_value=result)
        with patch.object(f24_send, "send", upload):
            return self.f24._fisconline_send(**SECRETS), upload

    def _messages(self):
        messages = self.f24.sudo().message_ids
        return " ".join(
            messages.mapped("body")
            + messages.tracking_value_ids.mapped("new_value_char")
        )

    def _receipt_activity(self):
        return self.f24.activity_ids.filtered(
            lambda a: a.activity_type_id == self.env.ref(RECEIPT_ACTIVITY)
        )

    def test_check(self):
        self.assertEqual(
            self.f24.action_fisconline_check()["params"]["type"], "success"
        )
        with patch(f"{MODULE}.f24.check", return_value=KO):
            with self.assertRaises(UserError) as raised:
                self.f24.action_fisconline_check()
        report = raised.exception.args[0].splitlines()[1:]
        self.assertEqual(
            report,
            [
                "Erario, row 1 (1001): rateazione/mese di riferimento: "
                "formato 00MM [E002]",
                "Payment: data (in the file: DT_VERSAMENTO '18012027') [W001]",
            ],
        )

    def test_no_pyf24(self):
        with patch(f"{MODULE}.fetch", None):
            with self.assertRaisesRegex(UserError, "pyF24 is not installed"):
                sogei_files()

    def test_send(self):
        self.f24.attach_id = self.env["ir.attachment"].create(
            {
                "name": "old.f24",
                "raw": b"an earlier file",
                "res_model": self.f24._name,
                "res_id": self.f24.id,
            }
        )
        protocol, upload = self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self.assertEqual(protocol, PROTOCOL)
        self.assertRecordValues(
            self.f24,
            [
                {
                    "state": "sent",
                    "protocol_number": PROTOCOL,
                    "fisconline_state": "received",
                }
            ],
        )
        self.assertRegex(self.f24.fisconline_file, r"^Ritenute-nov-\d{12}\.fcf$")
        self.assertEqual(self.f24.attach_id.raw, upload.call_args.args[0])
        self.assertTrue(self._receipt_activity())
        kwargs = upload.call_args.kwargs
        self.assertEqual(upload.call_args.args[0], self.f24._get_f24_file_content())
        # passed as typed: pyF24 normalises them
        sent = {k: kwargs[k] for k in ("user", "password", "login_pin", "file_pin")}
        self.assertEqual(list(sent.values()), list(SECRETS.values()))
        self.assertEqual(
            (kwargs["again"], kwargs["filename"]), (False, self.f24.fisconline_file)
        )
        self.assertEqual(self.company.l10n_it_f24_fisconline_user, "RSSMRA80A01H501U")
        for secret in ("Never-Stored-1", "1111111111", "2222222222"):
            self.assertNotIn(secret, self._messages())
        with self.assertRaisesRegex(UserError, "Only a draft"):
            self._send(f24_send.Receipt(PROTOCOL, "00 ok"))

    def test_send_freezes_upload(self):
        """The file frozen is the one uploaded, also when the F24 was
        edited while the upload ran."""

        def upload(data, **kwargs):
            self.f24.f24line_ids.debit = 500.0
            return f24_send.Receipt(PROTOCOL, "00 ok")

        _protocol, sent = self._send(error=upload)
        self.assertEqual(self.f24.attach_id.raw, sent.call_args.args[0])
        self.assertIn(b"45814", self.f24.attach_id.raw)

    def test_blank_login(self):
        """A blank user, password or PIN is never tried: the Agenzia counts
        a refused login toward locking the account."""
        for blank in SECRETS:
            upload = create_autospec(f24_send.send)
            with patch.object(f24_send, "send", upload):
                with self.assertRaisesRegex(UserError, "all needed"):
                    self.f24._fisconline_send(**dict(SECRETS, **{blank: " "}))
            upload.assert_not_called()
        portal = Portal()
        with (
            patch.object(portal.http, "get") as get,
            patch.object(portal.http, "post") as post,
        ):
            for i in range(3):
                typed = list(LOGIN.values())
                typed[i] = " "
                with self.assertRaisesRegex(PortalError, "all needed"):
                    portal.login(*typed)
        get.assert_not_called()
        post.assert_not_called()

    def test_quietanze_one_at_a_time(self):
        """Two imports for a company at once would both create the F24 of a
        quietanza nobody tracks: the second one leaves it to the next."""
        other = sql_db.db_connect(self.env.cr.dbname).cursor()
        self.addCleanup(other.close)
        other.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)", [QUIETANZE_LOCK, self.company.id]
        )
        portal = FakePortal(paid=[paid_row()], pdf=quietanza())
        done, notes = self.f24._fisconline_quietanze(portal, self.company)
        self.assertFalse(done)
        self.assertEqual(notes, ["Another import of the quietanze is running."])
        self.assertFalse(portal.downloads)
        other.rollback()
        done, notes = self.f24._fisconline_quietanze(portal, self.company)
        self.assertTrue(done)

    def test_send_refused(self):
        with self.assertRaisesRegex(UserError, "Nothing was sent: HTTP 401"):
            self._send(
                error=f24_send.SendError("HTTP 401: Fisconline refused the login")
            )
        self.assertRecordValues(
            self.f24,
            [
                {
                    "state": "draft",
                    "fisconline_state": False,
                    "fisconline_file": False,
                    "fisconline_date": False,
                }
            ],
        )
        with patch(f"{MODULE}.f24.check", return_value=KO):
            with self.assertRaisesRegex(UserError, "refuses"):
                self._send()

    def test_already_sent(self):
        """The earlier upload's receipt is searched from its day, the
        protocol's; payments already another F24's are refused."""
        earlier = "26120100000000001"
        protocol, _upload = self._send(error=f24_send.AlreadySent(earlier))
        self.assertEqual(protocol, earlier)
        self.assertRecordValues(
            self.f24,
            [
                {
                    "state": "sent",
                    "fisconline_state": "received",
                    "fisconline_date": datetime.date(2026, 12, 1),
                    "fisconline_file": False,
                }
            ],
        )
        self.assertIn("nothing sent now", self._messages())
        lines = self.f24.f24line_ids.copy_data()
        copy = self.f24.copy({"f24line_ids": [Command.create(v) for v in lines]})
        upload = create_autospec(
            f24_send.send, side_effect=f24_send.AlreadySent(earlier)
        )
        with patch.object(f24_send, "send", upload):
            with self.assertRaisesRegex(UserError, self.f24.name):
                copy._fisconline_send(**SECRETS)
        self.assertRecordValues(
            copy,
            [{"state": "draft", "protocol_number": False, "fisconline_state": False}],
        )

    def test_confirm_waits_for_receipt(self):
        """Confirmed only once accepted: a rejected F24 goes back to draft,
        which one with its accounting move cannot."""
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self.f24.create_move = False
        with self.assertRaisesRegex(UserError, "Wait for the receipt"):
            self.f24.action_confirm()
        self.assertTrue(self.f24._fisconline_poll(FakePortal([row()])))
        self.f24.action_confirm()
        self.assertEqual(self.f24.state, "confirmed")

    def test_no_codice_fiscale(self):
        """Said before any login, in the cron's log too."""
        self.company.partner_id.l10n_it_codice_fiscale = False
        with patch(f"{MODULE}.Portal") as portal:
            with self.assertRaisesRegex(UserError, "codice fiscale"):
                self.f24._fisconline_portal(self.company, *LOGIN.values())
        portal.assert_not_called()

    def test_work_for(self):
        """A login with no delegation for the company would read its own
        receipts and Cassetto: refused, unless it is the company's own."""
        portal = Portal()
        portal.user = "RSSMRA80A01H501U"
        answer = Mock(status_code=200)
        answer.json.return_value = {"listaIncarichi": [{"chiave": "99999999999"}]}
        with patch.object(Portal, "_call", return_value=answer) as call:
            with self.assertRaisesRegex(PortalError, "no delegation for " + CF):
                portal.work_for(CF)
            portal.user = CF
            portal.work_for(CF)
        self.assertNotIn("cambiautenza", str(call.call_args_list))

    def test_diagnostic_without_field(self):
        line = Diagnostic("error", "E999", "A", None, None, "file")
        self.assertEqual(self.f24._fisconline_diagnostic(line), "File: file [E999]")

    def test_outcome_unknown(self):
        protocol, _upload = self._send(
            error=f24_send.OutcomeUnknown("upload interrupted")
        )
        self.assertFalse(protocol)
        self.assertRecordValues(
            self.f24, [{"state": "sent", "fisconline_state": "unknown"}]
        )
        with self.assertRaisesRegex(UserError, "Only a draft"):
            self.f24.action_fisconline_send()
        # the receipt check finds it by file name
        portal = FakePortal([row(name=self.f24.fisconline_file.upper())])
        self.assertTrue(self.f24._fisconline_poll(portal))
        self.assertRecordValues(
            self.f24, [{"fisconline_state": "accepted", "protocol_number": PROTOCOL}]
        )

    def test_never_arrived(self):
        self.f24.fisconline_state = "sending"  # its upload may still run
        with self.assertRaisesRegex(UserError, "may still be running"):
            self.f24.action_fisconline_lost()
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE l10n_it_f24 SET write_date = write_date - interval '2 hours' "
            "WHERE id = %s",
            [self.f24.id],
        )
        self.f24.invalidate_recordset(["write_date"])
        self.f24.action_fisconline_lost()  # a worker that died uploading
        self.assertEqual(self.f24.fisconline_state, "lost")
        self.f24.fisconline_state = False
        self._send(error=f24_send.OutcomeUnknown("upload interrupted"))
        clerk = new_test_user(self.env, "f24clerk", groups="account.group_account_user")
        with self.assertRaises(AccessError):
            self.f24.with_user(clerk).action_fisconline_lost()
        self.f24.action_fisconline_lost()
        self.assertRecordValues(
            self.f24, [{"state": "draft", "fisconline_state": "lost"}]
        )
        self.assertFalse(self._receipt_activity())
        _protocol, upload = self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self.assertTrue(upload.call_args.kwargs["again"])

    def test_gate(self):
        self.f24.protocol_number = "26010100000000009"
        with self.assertRaisesRegex(UserError, "it was sent"):
            self.f24.action_fisconline_send()
        self.f24.write({"protocol_number": False, "sent_by": "intermediary"})
        with self.assertRaisesRegex(UserError, "Only a draft"):
            self.f24.action_fisconline_send()

    def test_receipt_accepted(self):
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        rows = [row(protocol="26121400000000002"), row(state="SCARTATO"), row()]
        rows[1]["statoElaborazione"] = "IN ELABORAZIONE"
        self.assertTrue(self.f24._fisconline_poll(FakePortal(rows)))
        self.assertRecordValues(
            self.f24, [{"state": "sent", "fisconline_state": "accepted"}]
        )
        self.assertIn(
            f"{PROTOCOL}_F24A0.pdf", self.f24.message_ids.attachment_ids.mapped("name")
        )
        self.assertFalse(self.f24.activity_ids)

    def test_receipt_rejected(self):
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        rejected = row(
            "SCARTATO",
            codiceScarto=3,
            descrizioneScarto="Codice di autenticazione non riconosciuto",
        )
        self.assertTrue(self.f24._fisconline_poll(FakePortal([rejected])))
        self.assertRecordValues(
            self.f24,
            [
                {
                    "state": "draft",
                    "fisconline_state": "rejected",
                    "protocol_number": False,
                }
            ],
        )
        self.assertIn("code 3: Codice di autenticazione", self._messages())
        rejection = self.f24.activity_ids.filtered(
            lambda a: a.activity_type_id == self.env.ref(REJECTED_ACTIVITY)
        )
        self.assertIn("F24 rejected", rejection.summary)
        _protocol, upload = self._send(f24_send.Receipt("26121400000000003", "00 ok"))
        self.assertTrue(upload.call_args.kwargs["again"])
        self.f24._fisconline_poll(FakePortal([row(protocol="26121400000000003")]))
        self.assertEqual(self.f24.fisconline_state, "accepted")
        self.assertFalse(rejection.exists())

    def test_payment_refused(self):
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self.f24._fisconline_poll(FakePortal([row(numDocOk=0, numDocKo=1)]))
        self.assertRecordValues(
            self.f24, [{"state": "draft", "fisconline_state": "rejected"}]
        )
        self.assertIn("1 payments refused", self._messages())
        # one of two refused: the other was filed, so no second send
        _protocol, upload = self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self.assertTrue(upload.call_args.kwargs["again"])
        self.f24._fisconline_poll(FakePortal([row(numDocOk=1, numDocKo=1)]))
        self.assertRecordValues(
            self.f24, [{"state": "sent", "fisconline_state": "accepted"}]
        )
        self.assertIn("payments refused", self.f24.activity_ids[-1:].summary)

    def test_poll_waits_then_stops(self):
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self.assertFalse(self.f24._fisconline_poll(FakePortal()))
        network = requests.ConnectionError("connection reset")
        self.assertFalse(self.f24._fisconline_poll(FakePortal(error=network)))
        self.assertTrue(self.f24._fisconline_poll(FakePortal(), last=True))
        self.assertIn("No receipt in 30 minutes", self._messages())
        self.assertEqual(self._receipt_activity().summary, "Check the F24 receipt")
        self.assertNotIn("Receipt check stopped", self._messages())
        error = PortalError("/rs/ricevute/ricerca: HTTP 401, the session has ended")
        with self.assertRaises(PortalError):  # the watch stops, the night notes it
            self.f24._fisconline_poll(FakePortal(error=error))
        self.assertEqual(self.f24.fisconline_state, "received")
        # the receipt decided, its copy refused: it counts all the same
        portal = FakePortal([row()])
        portal.receipt_pdf = Mock(side_effect=PortalError("HTTP 500"))
        self.assertTrue(self.f24._fisconline_poll(portal))
        self.assertEqual(self.f24.fisconline_state, "accepted")
        self.assertIn("could not be downloaded: HTTP 500", self._messages())

    def test_watch_login_refused(self):
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        refused = PortalError(
            "Fisconline login refused (HTTP 200) {'code': 'INVALID_CREDENTIALS'}"
        )
        with (
            patch.object(Portal, "login", side_effect=refused) as login,
            patch.object(Portal, "logout") as logout,
        ):
            with self.assertRaisesRegex(UserError, "INVALID_CREDENTIALS"):
                self.f24._fisconline_watch(**LOGIN)
        self.assertEqual(login.call_count, 1)  # never retried
        logout.assert_called_once()

    def test_watch_thread(self):
        """The watch started after the commit: its own cursor, a poll, the
        quietanze, the logout. Run in this thread, on the test transaction."""
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        # a quietanza nobody tracked: it creates its F24, said on this one
        portal = FakePortal([row()], paid=[paid_row()], pdf=quietanza())
        portal.login, portal.work_for, portal.logout = Mock(), Mock(), Mock()
        with patch(f"{MODULE}.Portal", return_value=portal):
            self.f24._fisconline_watch(**LOGIN)
        portal.login.assert_called_once_with(*LOGIN.values())
        portal.work_for.assert_called_once_with(CF)
        thread = self.env.cr.postcommit._funcs.pop().__self__  # thread.start
        self.assertFalse(thread.is_alive())
        self.env.flush_all()  # as the commit before it does
        self.registry.enter_test_mode(self.env.cr)
        self.addCleanup(self.registry.leave_test_mode)
        thread.run()
        portal.logout.assert_called_once()
        self.f24.invalidate_recordset()
        self.assertEqual(self.f24.fisconline_state, "accepted")
        created = self.env["l10n_it.f24"].search([("protocol_number", "=", PAID)])
        self.assertTrue(created)
        self.assertIn(
            f"Quietanze imported from the Cassetto fiscale: {created.name}",
            self._messages(),
        )

    def test_real_sogei(self):
        """The base module's file through SOGEI's checker (pyF24's port) and
        into a signed, compressed .fcf (a fake PIN, nothing uploaded), when
        SOGEI's files are on this machine (Desktop Telematico, F24_CACHE)."""
        try:
            plugin = f24.plugin_path()
            macro, config = f24_send.runtime()
        except FileNotFoundError:
            self.skipTest("no SOGEI files on this machine")
        with patch(f"{MODULE}.f24.check", f24.api.check):
            with patch(f"{MODULE}.sogei_files", return_value=(plugin, None, None)):
                data, result = self.f24._fisconline_check()
        self.assertTrue(result.ok, result.diagnostics)
        fcf = f24_send.build(
            data, file_pin="TESTPIN000", plugin=plugin, macro=macro, config=config
        )
        self.assertTrue(fcf.startswith(f24_send.HEADER))
        # a 1919 without its month: what the checker says must point at it
        code = self.env["l10n_it.f24.tributecode"].search(
            [("code", "=", "1919")], limit=1
        )
        self.f24.f24line_ids.write({"codice_tributo": code.id, "rateazione": False})
        with patch(f"{MODULE}.f24.check", f24.api.check):
            with patch(f"{MODULE}.sogei_files", return_value=(plugin, None, None)):
                with self.assertRaisesRegex(UserError, r"Erario, row 1 \(1919\): "):
                    self.f24.action_fisconline_check()

    def test_quietanze(self):
        """Through the F24 importer: the sent F24 is matched by protocol and
        stops awaiting a receipt; old, held or foreign rows are not fetched."""
        self._send(f24_send.Receipt(PAID, "00 ok"))
        portal = FakePortal(
            paid=[paid_row(), paid_row("26090100000000005", days_ago=90)],
            pdf=quietanza(),
        )
        done, notes = self.f24._fisconline_quietanze(portal, self.company)
        self.assertEqual((done, notes, portal.downloads), (self.f24, [], [PAID]))
        self.assertEqual(self.f24.fisconline_state, "accepted")
        self.assertFalse(self._receipt_activity())
        self.assertIn(
            f"{PAID}_quietanza.pdf",
            self.f24.sudo().message_ids.attachment_ids.mapped("name"),
        )
        self.assertFalse(self.f24._fisconline_quietanze(portal, self.company)[0])
        self.assertEqual(portal.downloads, [PAID])  # held: not downloaded again
        # the Cassetto gave the quietanza of another row: skipped, said why
        portal = FakePortal(paid=[paid_row("27011800000000002")], pdf=quietanza())
        done, notes = self.f24._fisconline_quietanze(portal, self.company)
        self.assertFalse(done)
        self.assertIn("another document", notes[0])

    def test_quietanza_of_lost_f24(self):
        """An F24 whose upload never showed a receipt but whose quietanza did:
        paid, so it is no longer sendable."""
        # the base tests' quietanza: same payment date, this amount, no protocol
        self.f24.f24line_ids.debit = 1189.96
        self._send(error=f24_send.OutcomeUnknown("upload interrupted"))
        self.f24.action_fisconline_lost()
        done, _notes = self.f24._fisconline_quietanze(
            FakePortal(paid=[paid_row()], pdf=quietanza()), self.company
        )
        self.assertEqual(done, self.f24)
        self.assertRecordValues(
            self.f24, [{"protocol_number": PAID, "fisconline_state": "accepted"}]
        )
        with self.assertRaises(UserError):
            self.f24._fisconline_sendable()

    def test_quietanze_due(self):
        """The nightly check: no login, one activity per F24 whose quietanza
        should be in the Cassetto by now, gone once it is imported."""
        self._send(f24_send.Receipt(PAID, "00 ok"))
        due = self.env.ref(QUIETANZA_ACTIVITY)
        # older than an import looks: an activity nothing would clear
        self.f24.payment_date = fields.Date.today() - datetime.timedelta(days=90)
        self.f24._cron_fisconline()
        self.assertNotIn(due, self.f24.activity_ids.activity_type_id)
        self.f24.payment_date = fields.Date.today() - datetime.timedelta(days=10)
        self.f24._cron_fisconline()
        self.f24._fisconline_quietanze_due()
        self.assertEqual(
            len(self.f24.activity_ids.filtered(lambda a: a.activity_type_id == due)), 1
        )
        self.assertIn(
            f"/l10n_it_f24_fisconline/quietanze?company_id={self.company.id}",
            self.f24.activity_ids.filtered(lambda a: a.activity_type_id == due).note,
        )
        self.f24._fisconline_quietanze(
            FakePortal(paid=[paid_row()], pdf=quietanza()), self.company
        )
        self.assertNotIn(due, self.f24.activity_ids.activity_type_id)
        self.f24._fisconline_quietanze_due()
        self.assertNotIn(due, self.f24.activity_ids.activity_type_id)

    def test_saved_login(self):
        """Encrypted with the configured key, readable by the system only,
        skipped (and kept) under another key."""
        for key in ("", "not a key", False):
            self._key(key)
            with self.assertRaisesRegex(UserError, KEY_OPTION):
                self.company._fisconline_save_login(*LOGIN.values())
        self._save()
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT l10n_it_f24_fisconline_secret FROM res_company WHERE id = %s",
            [self.company.id],
        )
        raw = self.env.cr.fetchone()[0]
        self.assertTrue(raw)
        for secret in SAVED:
            self.assertNotIn(secret, raw)
        self.assertEqual(self.company._fisconline_saved_login(), SAVED)
        self.assertEqual(self.company.l10n_it_f24_fisconline_saved_uid, self.manager)
        with self.assertRaises(AccessError):
            self.company.with_user(self.manager).read(["l10n_it_f24_fisconline_secret"])
        # bound to its taxpayer: another code would read another delegation
        partner = self.company.partner_id
        partner.l10n_it_codice_fiscale = "76543210546"  # synthetic, valid
        self.assertIsNone(self.company._fisconline_saved_login())
        partner.l10n_it_codice_fiscale = CF
        self.assertEqual(self.company._fisconline_saved_login(), SAVED)
        unbound = self.company.sudo().l10n_it_f24_fisconline_secret
        self.company.sudo().l10n_it_f24_fisconline_secret = (
            fernet().encrypt(json.dumps(list(SAVED)).encode()).decode()
        )  # as saved before logins were bound to a taxpayer
        self.assertIsNone(self.company._fisconline_saved_login())
        self.company.sudo().l10n_it_f24_fisconline_secret = unbound
        self._key(Fernet.generate_key().decode())  # a copy on another server
        self.assertIsNone(self.company._fisconline_saved_login())
        self.assertTrue(self.company.l10n_it_f24_fisconline_saved)

    def test_neutralize(self):
        self._save()
        self.env.flush_all()
        for query in get_neutralization_queries(["l10n_it_f24_fisconline"]):
            self.env.cr.execute(query)
        self.company.invalidate_recordset()
        self.assertFalse(self.company.l10n_it_f24_fisconline_saved)
        self.assertIsNone(self.company._fisconline_saved_login())

    def test_receipt_saved_login(self):
        """Check Receipt asks for a login only when none is saved."""
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self.assertEqual(
            self.f24.action_fisconline_receipt()["type"], "ir.actions.act_url"
        )
        self._save(nightly=False)
        with patch.object(type(self.f24), "_fisconline_watch") as watch:
            action = self.f24.action_fisconline_receipt()
        watch.assert_called_once_with(*SAVED)
        self.assertEqual(action["tag"], "display_notification")
        clerk = new_test_user(self.env, "f24clerk", groups="account.group_account_user")
        with self.assertRaises(AccessError):
            self.f24.with_user(clerk).action_fisconline_receipt()
        # refused from the button: forgotten for good, though the click fails
        refused = LoginRefused("Fisconline login refused (HTTP 200) {'code': 'X'}")
        with (
            patch.object(Portal, "login", side_effect=refused),
            patch.object(Portal, "logout"),
            patch.object(type(self.f24), "_fisconline_commit") as commit,
        ):
            with self.assertRaisesRegex(UserError, "forgotten"):
                self.f24.action_fisconline_receipt()
        commit.assert_called()
        self.assertFalse(self.company.l10n_it_f24_fisconline_saved)

    def _nightly(self, portal):
        with patch(f"{MODULE}.Portal", return_value=portal):
            self.env["l10n_it.f24"]._cron_fisconline()  # as the cron: OdooBot

    def test_nightly(self):
        """One login per company: the receipts awaited, the quietanze."""
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self._save()
        portal = FakePortal([row()], paid=[paid_row()], pdf=quietanza())
        portal.login, portal.work_for, portal.logout = Mock(), Mock(), Mock()
        self._nightly(portal)
        portal.login.assert_called_once_with(*SAVED)
        portal.work_for.assert_called_once_with(CF)
        portal.logout.assert_called_once()
        self.assertEqual(self.f24.fisconline_state, "accepted")
        self.assertTrue(
            self.env["l10n_it.f24"].search([("protocol_number", "=", PAID)])
        )
        self.assertIn(
            "1 receipts awaited, 1 quietanze imported",
            self.company.l10n_it_f24_fisconline_log,
        )
        self.company.l10n_it_f24_fisconline_nightly = False  # asked for, or none
        portal.login.reset_mock()
        self._nightly(portal)
        portal.login.assert_not_called()

    def test_nightly_receipts_refused(self):
        """A receipt search refused: said once in the log, the other F24s
        still searched, the quietanze imported all the same."""
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self.f24.copy({"description": "Other", "fisconline_state": "received"})
        self._save()
        portal = FakePortal(paid=[paid_row()], pdf=quietanza())
        portal.login, portal.work_for, portal.logout = Mock(), Mock(), Mock()
        searches = []

        def receipts(since, until):
            searches.append(since)
            if len(searches) == 1:
                raise PortalError("receipt search: servizio non disponibile")
            return []

        portal.receipts = receipts
        self._nightly(portal)
        log = self.company.l10n_it_f24_fisconline_log
        self.assertEqual(len(searches), 2)
        self.assertIn(
            "2 receipts awaited, 1 quietanze imported; receipts: receipt search", log
        )
        self.assertNotIn("Receipt check stopped", self._messages())

    def test_watch_refused(self):
        """The portal refuses the search: the watch stops, says so on the
        F24, and still logs out."""
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        portal = FakePortal(error=PortalError("receipt search: sessione scaduta"))
        portal.login, portal.work_for, portal.logout = Mock(), Mock(), Mock()
        with patch(f"{MODULE}.Portal", return_value=portal):
            self.f24._fisconline_watch(**LOGIN)
        thread = self.env.cr.postcommit._funcs.pop().__self__  # thread.start
        self.env.flush_all()
        self.registry.enter_test_mode(self.env.cr)
        self.addCleanup(self.registry.leave_test_mode)
        thread.run()
        portal.logout.assert_called_once()
        self.f24.invalidate_recordset()
        self.assertIn("Receipt check stopped: receipt search", self._messages())
        self.assertEqual(self.f24.fisconline_state, "received")

    def test_nightly_rejection(self):
        """A rejection found at night lands on a person, not on OdooBot."""
        self._send(f24_send.Receipt(PROTOCOL, "00 ok"))
        self.f24.activity_ids.unlink()
        self._save()
        rejected = row("SCARTATO", codiceScarto=3, descrizioneScarto="Codice errato")
        portal = FakePortal([rejected])
        portal.login, portal.work_for, portal.logout = Mock(), Mock(), Mock()
        self._nightly(portal)
        self.assertEqual(self.f24.fisconline_state, "rejected")
        self.assertEqual(self.f24.activity_ids.user_id, self.manager)

    def test_nightly_login_refused(self):
        """Refused: forgotten at once, as a retry counts toward the lockout,
        and whoever saved it is told. Unreachable: kept for the next night."""
        self._save()
        down = requests.ConnectionError("portal down")
        with (
            patch.object(Portal, "login", side_effect=down) as login,
            patch.object(Portal, "logout"),
        ):
            self.env["l10n_it.f24"]._cron_fisconline()
        self.assertEqual(self.company._fisconline_saved_login(), SAVED)
        self.assertIn("portal down", self.company.l10n_it_f24_fisconline_log)
        refused = LoginRefused("Fisconline login refused (HTTP 200) {'code': 'X'}")
        with (
            patch.object(Portal, "login", side_effect=refused) as login,
            patch.object(Portal, "logout"),
            patch.object(type(self.f24), "_fisconline_commit") as commit,
        ):
            self.env["l10n_it.f24"]._cron_fisconline()
            self.env["l10n_it.f24"]._cron_fisconline()
        self.assertEqual(login.call_count, 1)
        commit.assert_called()  # whatever fails later that night
        self.assertFalse(self.company.l10n_it_f24_fisconline_saved)
        self.assertIsNone(self.company._fisconline_saved_login())
        activity = self.company.partner_id.activity_ids
        self.assertEqual(activity.user_id, self.manager)
        self.assertIn("refused", activity.summary)

    def test_nightly_other_taxpayer(self):
        """A codice fiscale changed since the save: no login at all, and the
        last import says why."""
        self._save()
        self.company.partner_id.l10n_it_codice_fiscale = "76543210546"
        with patch(f"{MODULE}.Portal") as portal:
            self.env["l10n_it.f24"]._cron_fisconline()
        portal.assert_not_called()
        self.assertIn("another codice fiscale", self.company.l10n_it_f24_fisconline_log)
        self.assertTrue(self.company.l10n_it_f24_fisconline_saved)  # forgotten by hand


@tagged("post_install", "-at_install")
class TestPortal(TransactionCase):
    def test_login_refused_hides_secrets(self):
        response = Mock(ok=True, status_code=200, headers={})
        response.json.return_value = {"success": False, "code": "INVALID_CREDENTIALS"}
        portal = Portal()
        with (
            patch.object(portal.http, "get"),
            patch.object(portal.http, "post", return_value=response) as post,
        ):
            with self.assertRaises(LoginRefused) as raised:
                portal.login(*LOGIN.values())
        self.assertIn("INVALID_CREDENTIALS", str(raised.exception))
        self.assertNotIn("Never-Stored-1", str(raised.exception))
        self.assertEqual(post.call_args.kwargs["json"]["username"], "RSSMRA80A01H501U")

    def test_login_outage(self):
        """An outage's page is not a refusal: the saved login stays."""
        response = Mock(ok=False, status_code=503, headers={})
        response.json.side_effect = ValueError("an HTML page")
        portal = Portal()
        with (
            patch.object(portal.http, "get"),
            patch.object(portal.http, "post", return_value=response),
        ):
            with self.assertRaises(PortalError) as raised:
                portal.login(*LOGIN.values())
        self.assertNotIsInstance(raised.exception, LoginRefused)

    def test_cassetto_list_page(self):
        """Only the list page counts: a login or error page served with 200
        must not read as a year without payments."""
        portal = Portal()
        page = Mock(status_code=200, headers={})
        with patch.object(portal.http, "get", return_value=page):
            page.content = b"<html><title>Accesso</title></html>"
            with self.assertRaisesRegex(PortalError, "not the list"):
                portal.quietanze(2026)
            page.content = (VERS + '<FORM name="date" method="POST">').encode()
            self.assertEqual(len(portal.quietanze(2026)), 2)

    def test_parse_quietanze(self):
        rows = parse_quietanze(VERS)
        self.assertEqual(
            [(r["date"], r["amount"], r["protocol"]) for r in rows],
            [
                (datetime.date(2026, 12, 9), 1189.96, PAID),
                (datetime.date(2025, 12, 30), 1000.0, "25123000000000002"),
            ],
        )
        self.assertEqual(
            rows[0]["url"],
            "/cassfisc-web/CassettoFiscaleServlet?Ric=DetF24&Anno=2026&indice=0"
            "&dataDal=&dataAl=&stampa=Q",
        )


@tagged("post_install", "-at_install")
class TestPage(Common, HttpCase):
    def test_page(self):
        self.authenticate("f24manager", "f24manager")
        url = f"/l10n_it_f24_fisconline/{self.f24.id}/send"
        page = self.url_open(url)
        self.assertEqual(page.status_code, 200)
        self.assertIn('name="file_pin"', page.text)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]
        model = type(self.env["l10n_it.f24"])
        with (
            patch.object(model, "_fisconline_send", return_value=PROTOCOL) as sent,
            patch.object(model, "_fisconline_watch") as watched,
        ):
            reply = self.url_open(
                url,
                data={"csrf_token": token, "user": SECRETS["login"], **SECRETS},
                allow_redirects=False,
            )
        self.assertEqual(reply.status_code, 303)
        self.assertTrue(
            reply.headers["Location"].endswith(f"/odoo/l10n_it.f24/{self.f24.id}")
        )
        self.assertEqual(
            sent.call_args.args, ("rssmra80a01h501u", *list(SECRETS.values())[1:])
        )
        self.assertEqual(watched.call_args.args, tuple(LOGIN.values()))
        self.assertNotIn("Never-Stored-1", self.url_open(url).text)

    def test_quietanze_page(self):
        self.authenticate("f24manager", "f24manager")
        url = "/l10n_it_f24_fisconline/quietanze"
        page = self.url_open(url)
        self.assertIn("Fisconline of", page.text)
        self.assertNotIn('name="file_pin"', page.text)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]
        model = type(self.env["l10n_it.f24"])
        with patch.object(
            model,
            "_fisconline_import_quietanze",
            return_value=(self.f24, ["x: not an F24 of this company."]),
        ) as imported:
            reply = self.url_open(
                url, data={"csrf_token": token, "user": LOGIN["login"], **LOGIN}
            )
        self.assertIn("1 quietanze imported", reply.text)
        self.assertIn("not an F24 of this company", reply.text)
        self.assertNotIn("Never-Stored-1", reply.text)
        self.assertEqual(imported.call_args.args[1:], tuple(LOGIN.values()))

    def test_quietanze_page_company(self):
        """The activity's link opens the page of the F24's company; Odoo
        refuses one the user does not work in."""
        other = self.env["res.company"].create({"name": "Other F24 SRL"})
        self.authenticate("f24manager", "f24manager")
        url = f"/l10n_it_f24_fisconline/quietanze?company_id={other.id}"
        self.assertEqual(self.url_open(url).status_code, 403)
        self.manager.company_ids += other
        self.assertIn("Fisconline of Other F24 SRL", self.url_open(url).text)

    def test_save_login_page(self):
        """Saved only once the portal accepted it; then no login is asked,
        until it is forgotten. Without a key, nothing is done."""
        self.authenticate("f24manager", "f24manager")
        url = "/l10n_it_f24_fisconline/quietanze"
        token = re.search(
            r'name="csrf_token" value="([^"]+)"', self.url_open(url).text
        )[1]
        form = {"csrf_token": token, "user": LOGIN["login"], **LOGIN, "save": "on"}
        model = type(self.env["l10n_it.f24"])
        with patch.object(
            model,
            "_fisconline_import_quietanze",
            return_value=(self.env[model._name], []),
        ) as imported:
            self._key("")
            reply = self.url_open(url, data=form)
            self.assertIn(KEY_OPTION, reply.text)
            imported.assert_not_called()
            self._key()
            self.url_open(url, data={**form, "nightly": "on"})
            self.assertEqual(self.company._fisconline_saved_login(), SAVED)
            self.assertTrue(self.company.l10n_it_f24_fisconline_nightly)
            page = self.url_open(url).text
            self.assertIn("saved on", page)
            self.assertNotIn('name="password"', page)
            self.assertNotIn("Never-Stored-1", page)
            self.url_open(url, data={"csrf_token": token})
            self.assertEqual(imported.call_args.args[1:], SAVED)
        self.url_open(url, data={"csrf_token": token, "nightly_set": "off"})
        self.assertFalse(self.company.l10n_it_f24_fisconline_nightly)
        self.url_open(url, data={"csrf_token": token, "forget": "1"})
        self.assertFalse(self.company.l10n_it_f24_fisconline_saved)
        self.assertIn('name="password"', self.url_open(url).text)
