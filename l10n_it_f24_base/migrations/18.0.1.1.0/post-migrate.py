# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import SUPERUSER_ID, api
from odoo.tools import SQL, sql

TABLE = "l10n_it_f24_tributecode"
COLUMNS = ("debit_account_id", "credit_account_id")


def migrate(cr, version):
    """Each default account, kept for every company it belongs to; amounts
    in cents, as the entry has them, and the totals of the F24s summed
    again from them."""
    cr.execute(
        "UPDATE l10n_it_f24_line SET debit = round(debit, 2), credit = round(credit, 2)"
        " WHERE debit <> round(debit, 2) OR credit <> round(credit, 2)"
    )
    for column in COLUMNS:
        old = f"{column}_v1"
        if not sql.column_exists(cr, TABLE, old):
            continue
        cr.execute(
            SQL(
                """
                UPDATE %(table)s code SET %(new)s = accounts.value
                FROM (
                    SELECT code.id,
                        jsonb_object_agg(rel.res_company_id::text, code.%(old)s)
                        AS value
                    FROM %(table)s code
                    JOIN account_account_res_company_rel rel
                        ON rel.account_account_id = code.%(old)s
                    GROUP BY code.id
                ) accounts
                WHERE code.id = accounts.id
                """,
                table=SQL.identifier(TABLE),
                new=SQL.identifier(column),
                old=SQL.identifier(old),
            )
        )
        cr.execute(
            SQL(
                "ALTER TABLE %s DROP COLUMN %s",
                SQL.identifier(TABLE),
                SQL.identifier(old),
            )
        )
    env = api.Environment(cr, SUPERUSER_ID, {})
    F24 = env["l10n_it.f24"]
    env.add_to_compute(
        F24._fields["amount"], F24.search([("f24line_ids", "!=", False)])
    )
    env.flush_all()
