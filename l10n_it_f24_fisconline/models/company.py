# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""A Fisconline login saved for the nightly import, if asked: encrypted with
a key of the server's configuration file, never of the database, so a dump
or a copy of the database holds only what that key alone opens."""

import json
import logging

from cryptography.fernet import Fernet, InvalidToken

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.tools import config

_logger = logging.getLogger(__name__)

KEY_OPTION = "f24_fisconline_key"  # in odoo.conf, see the module's configuration


def fernet():
    """The box of the configured key, or None: no key, or not a Fernet key."""
    try:
        # a bare "False" in odoo.conf is read as a bool
        return Fernet(str(config.get(KEY_OPTION) or "").encode())
    except ValueError:
        return None


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_it_f24_fisconline_user = fields.Char(
        string="Fisconline User",
        help="Tax code of the Fisconline login that last sent an F24 of this "
        "company, offered again at the next send.",
    )
    # login, password and PIN of the login, never the taxpayer's file PIN
    l10n_it_f24_fisconline_secret = fields.Char(
        groups="base.group_system", copy=False, prefetch=False
    )
    l10n_it_f24_fisconline_saved = fields.Datetime(
        string="Fisconline Login Saved",
        readonly=True,
        copy=False,
        help="Set while a login is saved: Check Receipt and the quietanze "
        "import run with it, without asking.",
    )
    l10n_it_f24_fisconline_nightly = fields.Boolean(
        string="Fisconline Nightly Import",
        copy=False,
        help="Every night, with the saved login: the receipts awaited and the "
        "new quietanze.",
    )
    l10n_it_f24_fisconline_saved_uid = fields.Many2one(
        "res.users", string="Fisconline Login Saved By", readonly=True, copy=False
    )
    l10n_it_f24_fisconline_log = fields.Char(
        string="Last Nightly Import", readonly=True, copy=False
    )

    def _fisconline_save_login(self, login, password, pin, nightly=False):
        """Save a login the portal just accepted, encrypted."""
        self.ensure_one()
        box = fernet()
        if not box:
            raise UserError(
                _(
                    "No key to save the login with: add %s to the server's "
                    "odoo.conf (see the module's configuration)."
                )
                % KEY_OPTION
            )
        # bound to this taxpayer: one of the login's other delegations, by an
        # edit of the company's codice fiscale, is never read with it
        secret = json.dumps(
            [
                login.strip().upper(),
                password,
                pin.strip(),
                self._l10n_it_f24_codice_fiscale(),
            ]
        )
        self.sudo().write(
            {
                "l10n_it_f24_fisconline_secret": box.encrypt(secret.encode()).decode(),
                "l10n_it_f24_fisconline_saved": fields.Datetime.now(),
                "l10n_it_f24_fisconline_saved_uid": self.env.uid,
                "l10n_it_f24_fisconline_nightly": nightly,
                "l10n_it_f24_fisconline_log": False,
            }
        )

    def _fisconline_saved_login(self):
        """(login, password, PIN) saved for this company, or None. A key that
        cannot open it (a copy of another server's database), or a codice
        fiscale changed since, is logged."""
        self.ensure_one()
        token, box = self.sudo().l10n_it_f24_fisconline_secret, fernet()
        if not token:
            return None
        if not box:
            _logger.warning("%s: saved Fisconline login, no key to open it", self.name)
            return None
        try:
            *login, taxpayer = json.loads(box.decrypt(token.encode()))
        except InvalidToken:
            _logger.warning("%s: saved Fisconline login, not this key's", self.name)
            return None
        try:
            code = self._l10n_it_f24_codice_fiscale()
        except UserError:
            code = taxpayer  # the portal says what is missing, before any login
        if taxpayer != code:
            _logger.warning(
                "%s: saved Fisconline login, for another taxpayer", self.name
            )
            return None
        return tuple(login)

    def _fisconline_unreadable(self):
        return _(
            "The saved Fisconline login cannot be used: it was saved with "
            "another server's key, for another codice fiscale, or before "
            "logins were bound to one. Forget it and save it again."
        )

    def _fisconline_refused(self, error):
        """The portal refused the saved login: forget it for good, committed
        at once (what follows may still fail and roll back), as each retry
        counts toward the Agenzia's lockout. Whoever saved it is told."""
        self.ensure_one()
        user = self.l10n_it_f24_fisconline_saved_uid
        self._fisconline_forget_login(f"{fields.Datetime.now()}: {error}")
        self.env["l10n_it.f24"]._fisconline_commit()
        # an accountant may not write the company's partner: the notice still goes
        self.partner_id.sudo().activity_schedule(
            "mail.mail_activity_data_todo",
            summary=_("Fisconline login refused: save it again"),
            note=_(
                "The saved Fisconline login was refused, so it was forgotten "
                "(an expired password?). %s"
            )
            % error,
            user_id=user.id,
        )
        self.env["l10n_it.f24"]._fisconline_commit()  # the button's error follows

    def _fisconline_forget_login(self, reason=False):
        self.sudo().write(
            {
                "l10n_it_f24_fisconline_secret": False,
                "l10n_it_f24_fisconline_saved": False,
                "l10n_it_f24_fisconline_nightly": False,
                "l10n_it_f24_fisconline_log": reason,
            }
        )
