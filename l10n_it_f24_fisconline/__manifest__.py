# Copyright 2026 Alberto Giardino
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).

{
    "name": "Italy - F24 - Fisconline",
    "version": "18.0.1.0.0",
    "category": "Accounting/Localizations",
    "development_status": "Alpha",
    "summary": "Send F24s with a Fisconline login and read their receipts",
    "author": "Alberto Giardino, Odoo Community Association (OCA)",
    "website": "https://github.com/OCA/l10n-italy",
    "license": "AGPL-3",
    "depends": ["l10n_it_f24_base"],
    "external_dependencies": {"python": ["pyf24", "requests"]},
    "data": [
        "views/f24.xml",
        "views/templates.xml",
    ],
    "installable": True,
}
