# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Number existing F24s with the new sequence (names were "F24 - <date>")."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    sequence = env["ir.sequence"]
    for f24 in env["l10n_it.f24"].search([], order="payment_date, id"):
        f24.name = sequence.next_by_code("l10n_it.f24", sequence_date=f24.payment_date)
