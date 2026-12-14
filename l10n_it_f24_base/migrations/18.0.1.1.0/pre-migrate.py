# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo.tools import sql

TABLE = "l10n_it_f24_tributecode"
COLUMNS = ("debit_account_id", "credit_account_id")


def migrate(cr, version):
    """The tax codes' default accounts become one per company, a jsonb
    column: an integer one cannot be cast to it, so it is moved aside for
    post-migrate."""
    columns = sql.table_columns(cr, TABLE)
    for column in COLUMNS:
        if columns.get(column, {}).get("udt_name") == "int4":
            sql.rename_column(cr, TABLE, column, f"{column}_v1")
