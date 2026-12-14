# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_it_f24_fisconline_user = fields.Char(
        string="Fisconline User",
        help="Tax code of the Fisconline login that last sent an F24 of this "
        "company, offered again at the next send. Passwords and PINs are "
        "never stored.",
    )
