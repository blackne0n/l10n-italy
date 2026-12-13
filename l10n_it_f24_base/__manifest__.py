# Copyright 2025 Alberto Giardino
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).

{
    "name": "Italy - F24 - Base",
    "version": "18.0.1.0.0",
    "category": "Accounting/Localizations",
    "development_status": "Alpha",
    "summary": "F24 tracker: telematic file, PDF import, receipts, accounting",
    "author": "Alberto Giardino, Odoo Community Association (OCA)",
    "website": "https://github.com/OCA/l10n-italy",
    "license": "AGPL-3",
    "depends": [
        "account",
        "attachment_zipped_download",
        "l10n_it_edi",
        "l10n_it_edi_extension",
        "partner_firstname",
    ],
    "external_dependencies": {"python": ["pdfminer"]},
    "data": [
        "security/ir.model.access.csv",
        "data/ir_sequence.xml",
        "data/f24_tribute_codes.xml",
        "data/l10n_it.f24.code.csv",
        "wizards/f24_import.xml",
        "views/f24.xml",
    ],
    "installable": True,
}
