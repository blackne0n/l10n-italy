# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""Check, prepare and send an F24 to the Agenzia delle Entrate with pyF24,
then watch the portal for its receipt.

The Fisconline password and the PINs are method arguments, never logged or
shown; a login is stored only when asked, encrypted (see res.company), for
Check Receipt and the nightly import. pyF24 refuses a second send of the same payments
through its ledger (~/.local/state/f24/sent.jsonl of the Odoo user, shared by
every database of the host); the "sending" state committed before the upload
blocks a second send from Odoo as well."""

import logging
import re
import subprocess
import threading
import time
from datetime import timedelta

import requests

from odoo import Command, _, api, fields, models, modules
from odoo.exceptions import AccessError, UserError

from odoo.addons.l10n_it_f24_base.models.f24 import SECTIONS
from odoo.addons.l10n_it_f24_base.wizards.f24_import import parse_f24_pdf

from ..portal import LoginRefused, Portal, PortalError

_logger = logging.getLogger(__name__)

try:
    import f24
    from f24 import fetch
    from f24 import send as f24_send
except ImportError:  # pragma: no cover, sogei_files() tells
    f24 = fetch = f24_send = None

WATCH_MINUTES = 30
POLL_SECONDS = 120
RECEIPT_ACTIVITY = "l10n_it_f24_fisconline.activity_receipt"
QUIETANZA_ACTIVITY = "l10n_it_f24_fisconline.activity_quietanza"
REJECTED_ACTIVITY = "l10n_it_f24_fisconline.activity_rejected"
QUIETANZE_PAGE = "/l10n_it_f24_fisconline/quietanze"
QUIETANZE_LOCK = 0xF24  # with the company id: one quietanze import at a time
QUIETANZA_DAYS = 60  # how far back an import looks: bounds a first run
QUIETANZA_LAG = 5  # days after the payment date before the Cassetto shows it
# Before the upload, nothing was filed: pyF24 maps every upload failure
# that could have reached the Agenzia to OutcomeUnknown
NOT_SENT = (ValueError, RuntimeError, OSError, ImportError, subprocess.SubprocessError)
# Record V's row fields, as pyF24 names them: section letter, row, column
ROW_FIELD = re.compile(r"([EIRLNM])_R(\d+)_C\d+$")
SECTION_LETTERS = dict(zip("EIRLNM", (key for key, _label in SECTIONS), strict=True))


def sogei_files(send=False):
    """SOGEI's checker plugin (and, to send, File Internet's `macro` and
    settings), downloaded from the Agenzia's update site as Desktop Telematico
    updates, then cached. pyF24 takes only files whose SHA-256 it pins."""
    if not fetch:
        raise UserError(_("pyF24 is not installed: see this module's configuration."))
    try:
        plugin = fetch.checker()
        return (plugin, *fetch.fileinternet()) if send else (plugin, None, None)
    except Exception as error:
        raise UserError(
            _("SOGEI's files could not be downloaded from the Agenzia: %s") % error
        ) from error


class F24(models.Model):
    _inherit = "l10n_it.f24"

    fisconline_state = fields.Selection(
        [
            ("sending", "Sending"),
            ("unknown", "Outcome Unknown"),
            ("received", "Received"),
            ("accepted", "Accepted"),
            ("rejected", "Rejected"),
            ("lost", "Never Arrived"),
        ],
        string="Fisconline",
        readonly=True,
        copy=False,
        tracking=True,
        help="Received: the Agenzia gave a protocol, its receipt is awaited. "
        "Accepted: the receipt says ELABORATO (paid only on the payment date). "
        "Rejected: the receipt says SCARTATO, nothing was filed. "
        "Outcome unknown: the upload may have arrived, search the receipts "
        "before anything else.",
    )
    fisconline_file = fields.Char(
        string="Sent File",
        readonly=True,
        copy=False,
        help="Name of the .fcf uploaded, as the receipt shows it.",
    )
    fisconline_date = fields.Date(string="Uploaded On", readonly=True, copy=False)

    def _fisconline_check(self, plugin=None):
        """The F24 file and SOGEI's checker's verdict on it (pyF24's port)."""
        self.ensure_one()
        if self.sent_by != "company":
            raise UserError(_("This F24 is sent by the intermediary: no file."))
        data = self._get_f24_file_content()
        return data, f24.check(data, plugin=plugin or sogei_files()[0])

    def action_fisconline_check(self):
        self.ensure_one()
        _data, result = self._fisconline_check()
        report = "\n".join(
            self._fisconline_diagnostic(d)
            for d in result.errors + result.unsupported + result.warnings
        )
        if not result.ok:
            raise UserError(
                _("SOGEI's checker %(checker)s: %(outcome)s.\n%(report)s")
                % {
                    "checker": result.checker,
                    "outcome": result.outcome,
                    "report": report,
                }
            )
        message = _("SOGEI's checker %s: ok.") % result.checker
        if not result.verified:
            message += " " + _(
                "pyF24 was never verified on this version: it cannot send."
            )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("F24 checked"),
                "message": "\n".join(filter(None, [message, report])),
                "type": "success" if result.verified else "warning",
                "sticky": bool(report),
            },
        }

    def _fisconline_diagnostic(self, d):
        """A checker line as the paper form reads: where (section, row and
        code of this F24's line), what is wrong, what the file holds, then
        SOGEI's code."""
        match = d.record == "V" and ROW_FIELD.match(d.field or "")
        if match:
            section, row = SECTION_LETTERS[match[1]], int(match[2])
            # in the order _print_v_record writes them
            lines = self.f24line_ids.filtered(lambda line: line.section == section)
            line = lines[row - 1 : row]
            code = line.codice_tributo.code or line.causale
            where = _("%(section)s, row %(row)s") % {
                "section": dict(SECTIONS)[section],
                "row": row,
            }
            where += f" ({code})" if code else ""
            field = ""
        else:
            where = {"A": _("File"), "M": _("Payment"), "Z": _("File")}.get(
                d.record, d.record or _("File")
            )
            field = d.field
        value = (d.value or "").strip()
        held = " ".join(filter(None, [field, value and f"'{value}'"]))
        held = _(" (in the file: %s)") % held if held else ""
        return f"{where}: {d.message}{held} [{d.code or d.severity}]"

    def _fisconline_page(self, mode):
        self.ensure_one()
        if mode == "send":
            self._fisconline_sendable()
        return {
            "type": "ir.actions.act_url",
            "url": f"/l10n_it_f24_fisconline/{self.id}/{mode}",
            "target": "self",
        }

    def action_fisconline_send(self):
        return self._fisconline_page("send")

    def action_fisconline_receipt(self):
        """With a saved login, start the watch now; without, ask for one."""
        self.ensure_one()
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(_("Only an accounting manager can check a receipt."))
        login = self.company_id._fisconline_saved_login()
        if not login:
            return self._fisconline_page("receipt")
        self._fisconline_watch(*login)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Receipt check started"),
                "message": _(
                    "With the saved login, for %s minutes: the result goes in "
                    "the chatter."
                )
                % WATCH_MINUTES,
                "type": "info",
            },
        }

    def action_confirm(self):
        """Not while a receipt is awaited: a rejected F24 goes back to draft
        to be sent again, which an F24 with its accounting move cannot."""
        if self.filtered(
            lambda r: r.fisconline_state in ("sending", "unknown", "received")
        ):
            raise UserError(
                _(
                    "Wait for the receipt of the Fisconline upload: a rejected "
                    "F24 is fixed and sent again before it is confirmed."
                )
            )
        return super().action_confirm()

    def action_fisconline_lost(self):
        """The upload's outcome was unknown and the portal shows no receipt:
        back to draft, and the next send passes pyF24's again."""
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(_("Only an accounting manager can allow a second send."))
        recent = fields.Datetime.now() - timedelta(hours=1)
        if self.filtered(
            lambda r: r.fisconline_state == "sending" and r.write_date > recent
        ):
            raise UserError(
                _(
                    "The upload may still be running: wait an hour, then search "
                    "the receipts before allowing a second send."
                )
            )
        for record in self.filtered(
            lambda r: r.fisconline_state in ("sending", "unknown")
        ):
            record.fisconline_state = "lost"
            record.action_reset_to_draft()
            record.activity_unlink([RECEIPT_ACTIVITY])

    def _fisconline_sendable(self):
        self.ensure_one()
        if self.sent_by != "company" or self.state != "draft":
            raise UserError(_("Only a draft F24 sent by us can be sent."))
        if self.protocol_number:
            raise UserError(
                _(
                    "This F24 has protocol %s: it was sent. "
                    "Only a rejected F24 is sent again."
                )
                % self.protocol_number
            )
        if self.fisconline_state not in (False, "rejected", "lost"):
            raise UserError(
                _("This F24 is %s on Fisconline: it cannot be sent again.")
                % dict(
                    self._fields["fisconline_state"]._description_selection(self.env)
                )[self.fisconline_state]
            )

    # "login", never "user": odoo's _() takes a local named user for the uid
    def _fisconline_send(self, login, password, login_pin, file_pin):
        """Check, prepare and send this F24 for the taxpayer in its record A,
        then start the receipt watch. Returns the protocol, or False when the
        outcome is unknown. Raises UserError when nothing was filed."""
        self.ensure_one()
        self.check_access("write")
        self._fisconline_sendable()
        if not all((v or "").strip() for v in (login, password, login_pin, file_pin)):
            # a blank one is a refused login, which the Agenzia counts
            raise UserError(
                _("Nothing was sent: the user, password and PINs are all needed.")
            )
        plugin, macro, config = sogei_files(send=True)
        data, result = self._fisconline_check(plugin)
        if not result.ok:
            raise UserError(_("SOGEI's checker refuses this F24: check it first."))
        before = {
            name: self[name]
            for name in ("fisconline_state", "fisconline_file", "fisconline_date")
        }
        previous, already = before["fisconline_state"], False
        # 29 characters at most: the longest name the portal shows is 30
        name = f"{self.file_name[:12]}-{fields.Datetime.now():%y%m%d%H%M%S}.fcf"
        self.write(
            {
                "fisconline_state": "sending",
                "fisconline_file": name,
                "fisconline_date": fields.Date.context_today(self),
            }
        )
        self._fisconline_commit()
        try:
            protocol = f24_send.send(
                data,
                file_pin=file_pin,
                user=login,
                password=password,
                login_pin=login_pin,
                plugin=plugin,
                macro=macro,
                config=config,
                again=previous in ("rejected", "lost"),
                filename=name,
            ).protocol
            body = _(
                "Sent to the Agenzia delle Entrate as %(file)s: protocol %(protocol)s."
            )
        except f24_send.AlreadySent as error:
            protocol = error.protocol
            # 3: the same payments, already another F24's
            other = self.search(
                [
                    ("protocol_number", "=", protocol),
                    ("company_id", "=", self.company_id.id),
                    ("id", "!=", self.id),
                ],
                limit=1,
            )
            if other:
                self.write(before)
                self._fisconline_commit()
                raise UserError(
                    _(
                        "These payments were sent as %(f24)s, protocol "
                        "%(protocol)s: nothing sent now."
                    )
                    % {"f24": other.display_name, "protocol": protocol}
                ) from error
            body = _("Already sent earlier, protocol %(protocol)s: nothing sent now.")
            already = True
        except f24_send.OutcomeUnknown as error:
            self.fisconline_state = "unknown"
            self._fisconline_commit()
            self._fisconline_sent(data)
            self.message_post(
                body=_(
                    "Upload of %(file)s: outcome unknown (%(error)s). It may have "
                    "arrived: wait for the receipt check, or search the receipts, "
                    "before sending again."
                )
                % {"file": name, "error": error}
            )
            self._fisconline_commit()
            return False
        except (f24_send.SendError, *NOT_SENT) as error:
            self.write(before)
            self._fisconline_commit()
            raise UserError(_("Nothing was sent: %s") % error) from error
        # the protocol first: it alone refuses a second send if what follows fails
        self.write(
            {
                "protocol_number": protocol,
                "fisconline_state": "received",
                "state": "sent",
            }
        )
        if already:  # its receipt is of that upload: from its day, its file
            self.write(
                {
                    "fisconline_file": before["fisconline_file"],
                    "fisconline_date": self.sent_date or self.fisconline_date,
                }
            )
        self._fisconline_commit()
        self._fisconline_sent(data)
        self.company_id.sudo().l10n_it_f24_fisconline_user = login.strip().upper()
        self.message_post(body=body % {"file": name, "protocol": protocol})
        self._fisconline_commit()
        return protocol

    def _fisconline_sent(self, data):
        """On its way, or maybe: freeze the file just uploaded, `data` (an
        earlier one may be attached; the record may have been edited during
        the upload), and remind its receipt until one is applied, as a watch
        dies with its worker."""
        self._store_f24_file(data)
        self.action_mark_sent()
        self.activity_schedule(RECEIPT_ACTIVITY, user_id=self._fisconline_assignee())

    def _fisconline_assignee(self):
        """Who gets this F24's activities: whoever acts now, else whoever saved
        the login, else its creator. An accountant, never the cron's bot; none
        of them: the activity type's default."""
        for user in (
            self.env.user,
            self.company_id.l10n_it_f24_fisconline_saved_uid,
            self.create_uid,
        ):
            if (
                user
                and not user._is_superuser()
                and user.has_group("account.group_account_user")
            ):
                return user.id
        return False

    def _fisconline_commit(self):
        # The upload cannot be rolled back: what it did must outlive a later
        # error or a retry of the request
        if not modules.module.current_test:
            self.env.cr.commit()  # pylint: disable=invalid-commit

    def _fisconline_watch(self, login, password, login_pin):
        """Log in to the portal now and start the receipt watch: a thread
        that searches every POLL_SECONDS for WATCH_MINUTES at most, with the
        session cookies only (the password and the PIN end with this request).
        A worker restart stops it: the Check Receipt button starts another."""
        self.ensure_one()
        if self.fisconline_state not in ("sending", "unknown", "received"):
            raise UserError(_("No receipt is awaited for this F24."))
        portal = self._fisconline_portal(self.company_id, login, password, login_pin)
        registry, uid, context, model, f24_id = (
            self.env.registry,
            self.env.uid,
            dict(self.env.context),
            self._name,
            self.id,
        )

        def watch():
            deadline = time.monotonic() + WATCH_MINUTES * 60
            try:
                while True:
                    last = time.monotonic() + POLL_SECONDS > deadline
                    with registry.cursor() as cr:
                        env = api.Environment(cr, uid, context)
                        record = env[model].browse(f24_id)
                        try:
                            if record._fisconline_poll(portal, last):
                                return
                        except PortalError as error:
                            record.message_post(
                                body=_("Receipt check stopped: %s") % error
                            )
                            return
                    time.sleep(POLL_SECONDS)
            except Exception:
                _logger.exception("F24 %s: receipt check stopped", f24_id)
            finally:
                try:  # still logged in: bring in the quietanze as well
                    with registry.cursor() as cr:
                        env = api.Environment(cr, uid, context)
                        record = env[model].browse(f24_id)
                        record._fisconline_watch_quietanze(portal)
                except (PortalError, requests.RequestException) as error:
                    _logger.info("F24 %s: quietanze not imported: %s", f24_id, error)
                except Exception:
                    _logger.exception("F24 %s: quietanze not imported", f24_id)
                portal.logout()

        thread = threading.Thread(
            target=watch, name=f"f24-receipt-{f24_id}", daemon=True
        )
        self.env.cr.postcommit.add(thread.start)

    def _fisconline_watch_quietanze(self, portal):
        """At the end of this F24's receipt watch, still logged in: the new
        quietanze, said in its chatter as nobody is watching the page."""
        done, notes = self._fisconline_quietanze(portal, self.company_id)
        if done or notes:
            self.message_post(
                body=_("Quietanze imported from the Cassetto fiscale: %s")
                % "; ".join([", ".join(done.mapped("name")) or _("none"), *notes])
            )

    @api.model
    def _fisconline_portal(self, company, login, password, login_pin):
        """A portal session working for `company`, the taxpayer of record A.
        The password and the PIN end here: the session holds cookies only."""
        code = company._l10n_it_f24_codice_fiscale()
        portal = Portal()
        try:
            portal.login(login, password, login_pin)
            portal.work_for(code)
        except LoginRefused as error:
            portal.logout()
            typed = ((login or "").strip().upper(), password, (login_pin or "").strip())
            if typed == company._fisconline_saved_login():
                company._fisconline_refused(error)
                raise UserError(
                    _(
                        "The saved Fisconline login was refused, so it was "
                        "forgotten: save it again. %s"
                    )
                    % error
                ) from error
            raise UserError(_("Not logged in to Fisconline: %s") % error) from error
        except (PortalError, requests.RequestException) as error:
            portal.logout()
            raise UserError(_("Not logged in to Fisconline: %s") % error) from error
        return portal

    @api.model
    def _fisconline_import_quietanze(self, company, login, password, login_pin):
        """Log in, import the Cassetto's new quietanze, log out."""
        portal = self._fisconline_portal(company, login, password, login_pin)
        try:
            return self._fisconline_quietanze(portal, company)
        except (PortalError, requests.RequestException) as error:
            raise UserError(_("Cassetto fiscale: %s") % error) from error
        finally:
            portal.logout()

    @api.model
    def _fisconline_quietanze(self, portal, company, since=None):
        """Import, through the F24 importer, the quietanze of the Cassetto
        fiscale paid since `since` (QUIETANZA_DAYS ago by default) that no F24
        holds yet. Returns the F24s that got one, and what was skipped."""
        F24 = self.browse().with_company(company)
        # One at a time per company (a watch, the cron, the page): two would
        # both create the F24 of a quietanza nobody tracks.
        # ponytail: the snapshot predates the lock, so an import committed
        # during this one's login is not seen; a second F24 is then possible
        # (rare, visible, deleted by hand). Read `held` from a new cursor if seen.
        self.env.cr.execute(
            "SELECT pg_try_advisory_xact_lock(%s, %s)", [QUIETANZE_LOCK, company.id]
        )
        if not self.env.cr.fetchone()[0]:
            return F24, [_("Another import of the quietanze is running.")]
        today = fields.Date.context_today(self)
        since = since or today - timedelta(days=QUIETANZA_DAYS)
        sent = F24.search(
            [("company_id", "=", company.id), ("protocol_number", "!=", False)]
        )
        held = set(sent._fisconline_quietanza_held().mapped("protocol_number"))
        portal.open_cassetto()
        done, notes = F24, []
        for year in range(since.year, today.year + 1):
            for row in portal.quietanze(year):  # its PDFs before the next year
                if row["date"] < since or row["protocol"] in held:
                    continue
                pdf = portal.quietanza_pdf(row)
                doc = parse_f24_pdf(pdf)
                if not doc or (doc["kind"], doc.get("protocol")) != (
                    "quietanza",
                    row["protocol"],
                ):
                    notes.append(
                        _("%s: the Cassetto gave another document.") % row["protocol"]
                    )
                    continue
                wizard = (
                    self.env["l10n_it.f24.import"]
                    .with_company(company)
                    .create(
                        {
                            "attachment_ids": [
                                Command.create(
                                    {
                                        "name": f"{row['protocol']}_quietanza.pdf",
                                        "raw": pdf,
                                    }
                                )
                            ]
                        }
                    )
                )
                try:
                    imported = wizard.action_import()  # one file: it, or an error
                except UserError as error:
                    notes.append(f"{row['protocol']}: {error.args[0]}")
                    continue
                finally:
                    wizard.attachment_ids.unlink()  # the chatter keeps a copy
                # ponytail: keyed by protocol, so a second delega of one file
                # paid the same day is imported by hand; key on the amount too
                # if that happens
                held.add(row["protocol"])
                f24 = F24.browse(imported["domain"][0][2])
                if f24.fisconline_state not in (False, "accepted"):
                    f24.fisconline_state = "accepted"  # paid: never sent again
                f24.activity_unlink(
                    [RECEIPT_ACTIVITY, QUIETANZA_ACTIVITY, REJECTED_ACTIVITY]
                )
                done |= f24
        return done, notes

    def _fisconline_quietanza_held(self):
        """Those of these F24s that are paid or hold a quietanza."""
        named = set(
            self.env["ir.attachment"]
            .search(
                [
                    ("res_model", "=", self._name),
                    ("res_id", "in", self.ids),
                    ("name", "ilike", "quietanza"),
                ]
            )
            .mapped("res_id")
        )
        return self.filtered(lambda f: f.state == "paid" or f.id in named)

    @api.model
    def _cron_fisconline(self):
        """Nightly: with each saved login asked for it, the receipts awaited
        and the new quietanze; then, for every company, an activity on each
        F24 whose quietanza the Cassetto should show by now."""
        companies = self.env["res.company"].search(
            [("l10n_it_f24_fisconline_nightly", "=", True)]
        )
        for company in companies:
            login = company._fisconline_saved_login()
            if not login:
                company.sudo().l10n_it_f24_fisconline_log = (
                    f"{fields.Datetime.now()}: {company._fisconline_unreadable()}"
                )
                continue
            try:  # outside the savepoint: a refused login is forgotten, committed
                portal = self._fisconline_portal(company, *login)
            except UserError as error:  # refused, or the portal: next night
                company.sudo().l10n_it_f24_fisconline_log = (
                    f"{fields.Datetime.now()}: {error.args[0]}"
                )
                continue
            try:
                with self.env.cr.savepoint():
                    self.with_company(company)._fisconline_nightly(company, portal)
            except Exception:  # the next company still runs
                _logger.exception("%s: nightly Fisconline import failed", company.name)
            finally:
                portal.logout()
        self._fisconline_quietanze_due()

    @api.model
    def _fisconline_nightly(self, company, portal):
        now = fields.Datetime.now()
        try:
            awaited = self.search(
                [
                    ("company_id", "=", company.id),
                    ("fisconline_state", "in", ("sending", "unknown", "received")),
                ]
            )
            receipts = []
            for f24 in awaited:
                try:
                    f24._fisconline_poll(portal)
                except PortalError as error:  # in the log, not on each F24
                    receipts.append(_("receipts: %s") % error)
            done, notes = self._fisconline_quietanze(portal, company)
            notes = list(dict.fromkeys(receipts)) + notes
            log = _(
                "%(now)s: %(receipts)s receipts awaited, %(done)s quietanze imported"
            ) % {
                "now": now,
                "receipts": len(awaited),
                "done": len(done),
            }
            company.sudo().l10n_it_f24_fisconline_log = "; ".join([log, *notes])
        except (PortalError, requests.RequestException) as error:
            company.sudo().l10n_it_f24_fisconline_log = f"{now}: {error}"

    @api.model
    def _fisconline_quietanze_due(self):
        """Without a login: an activity on each F24 whose quietanza the
        Cassetto should show by now, within what an import looks at. Its note
        links to the import page."""
        today = fields.Date.context_today(self)
        due = self.search(
            [
                ("state", "in", ("sent", "confirmed")),
                ("protocol_number", "!=", False),
                ("payment_date", "<=", today - timedelta(days=QUIETANZA_LAG)),
                ("payment_date", ">=", today - timedelta(days=QUIETANZA_DAYS)),
            ]
        )
        kind = self.env.ref(QUIETANZA_ACTIVITY)
        for f24 in due - due._fisconline_quietanza_held():
            if kind not in f24.activity_ids.activity_type_id:
                f24.activity_schedule(
                    QUIETANZA_ACTIVITY,
                    # the import page of the F24's company, not the current one
                    note=str(kind.default_note or "").replace(  # Markup's escapes
                        f'href="{QUIETANZE_PAGE}"',
                        f'href="{QUIETANZE_PAGE}?company_id={f24.company_id.id}"',
                    ),
                    user_id=f24._fisconline_assignee(),
                )

    def _fisconline_poll(self, portal, last=False):
        """One search of the receipts. True when the watch is over: a receipt
        decided, the F24 moved on, or `last`. The portal refusing the search
        raises PortalError, for the caller to stop."""
        self.ensure_one()
        if self.fisconline_state not in ("sending", "unknown", "received"):
            return True
        try:
            rows = portal.receipts(
                self.fisconline_date or fields.Date.context_today(self),
                fields.Date.context_today(self),
            )
            row = next(
                (
                    r
                    for r in rows
                    if r.get("codiceFornitura") == "F24A0"
                    and r.get("statoElaborazione") in ("ELABORATO", "SCARTATO")
                    and (
                        r.get("protocolloTelematico") == self.protocol_number
                        if self.protocol_number
                        else (r.get("nomeFile") or "").lower()
                        == (self.fisconline_file or "").lower()
                    )
                ),
                None,
            )
        except requests.RequestException as error:  # the network: next poll
            _logger.warning("F24 %s: receipt search failed: %s", self.id, error)
            row = None
        if row:
            try:
                pdf = portal.receipt_pdf(row)
            except (PortalError, requests.RequestException) as error:
                pdf = None  # the receipt counts, its copy is in the portal
                self.message_post(
                    body=_("The receipt's PDF could not be downloaded: %s") % error
                )
            self._fisconline_receipt(row, pdf)
            return True
        if last:
            self.message_post(
                body=_("No receipt in %s minutes: check it again later.")
                % WATCH_MINUTES
            )
        return last

    def _fisconline_receipt(self, row, pdf):
        """Apply an F24A0 receipt row. ELABORATO: accepted, which is not paid
        yet (the bank debits on the payment date). SCARTATO, or every payment
        refused inside an ELABORATO file: rejected, nothing was filed, back to
        draft so it can be fixed and sent again."""
        protocol = row["protocolloTelematico"]
        refused, filed = int(row.get("numDocKo") or 0), int(row.get("numDocOk") or 0)
        values = {
            "protocol": protocol,
            "code": row.get("codiceScarto") or "-",
            "reason": row.get("descrizioneScarto") or "-",
        }
        attachments = [(f"{protocol}_F24A0.pdf", pdf)] if pdf else []
        # this receipt decides: an earlier send's rejection is over either way
        self.activity_unlink([RECEIPT_ACTIVITY, REJECTED_ACTIVITY])
        if row["statoElaborazione"] == "ELABORATO" and (filed or not refused):
            self.write({"fisconline_state": "accepted", "protocol_number": protocol})
            self.message_post(
                body=_(
                    "Receipt %(protocol)s: accepted (ELABORATO). The quietanza "
                    "in the Cassetto fiscale will prove the payment."
                )
                % values,
                attachments=attachments,
            )
            if refused:  # some filed: never unlock a second send of those
                self.activity_schedule(
                    "mail.mail_activity_data_todo",
                    summary=_("F24: %s payments refused, see the receipt") % refused,
                    user_id=self._fisconline_assignee(),
                )
            return
        if row["statoElaborazione"] == "ELABORATO":
            values["reason"] = _("%s payments refused") % refused
        self.write({"fisconline_state": "rejected", "protocol_number": False})
        self.action_reset_to_draft()
        self.message_post(
            body=_(
                "Receipt %(protocol)s: rejected (SCARTATO), code %(code)s: "
                "%(reason)s. Nothing was filed: fix the F24 and send it again."
            )
            % values,
            attachments=attachments,
        )
        self.activity_schedule(
            REJECTED_ACTIVITY,
            summary=_("F24 rejected: %s") % values["reason"],
            user_id=self._fisconline_assignee(),
        )
