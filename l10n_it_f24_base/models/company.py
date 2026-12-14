from stdnum.it import codicefiscale

from odoo import _, fields, models
from odoo.exceptions import UserError


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_it_account_f24_journal_id = fields.Many2one(
        "account.journal",
        string="F24 Journal",
        domain="[('company_id', '=', id), ('type', '=', 'general')]",
    )

    l10n_it_account_f24_clearing_account_id = fields.Many2one(
        "account.account",
        string="F24 Clearing Account",
    )

    def _l10n_it_f24_codice_fiscale(self):
        """The taxpayer's codice fiscale, compact: 11 digits for a company,
        16 characters for a person, or a UserError saying what to fix."""
        self.ensure_one()
        partner = self.partner_id
        code = codicefiscale.compact(partner.l10n_it_codice_fiscale or "")
        if not codicefiscale.is_valid(code) or (len(code) == 11) != partner.is_company:
            raise UserError(
                _(
                    "Set a valid codice fiscale on %s: 11 digits for a company, "
                    "16 characters for a person."
                )
                % partner.name
            )
        return code
