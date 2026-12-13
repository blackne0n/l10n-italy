# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
import base64
import html
import io
import re
from urllib.parse import urljoin

import openpyxl
import requests

from odoo import _, fields, models
from odoo.exceptions import UserError

# The table of erario and regioni tax codes; its xlsx changes name at each edition
TABLE_PAGE = (
    "https://www.agenziaentrate.gov.it/portale/strumenti/codici-attivita-e-tributo/"
    "f24-codici-tributo-per-i-versamenti/tabelle-dei-codici-tributo-e-altri-codici-"
    "per-il-modello-f24/tabella-codici-tributo-erariali-e-regionali"
)
TABLE_LINK_RE = re.compile(
    r'href="((?:https://www\.agenziaentrate\.gov\.it)?/portale/documents/'
    r'[^"]*TABELLA_EREL[^"]*\.xlsx[^"]*)"'
)


class F24TributeCodeUpdate(models.TransientModel):
    _name = "l10n_it.f24.tributecode.update"
    _description = "Update F24 Tax Codes"

    file = fields.Binary(
        help="The xlsx of the table of the Agenzia delle Entrate. Empty: "
        "downloaded from its site."
    )

    def _download_table(self):
        try:
            page = requests.get(TABLE_PAGE, timeout=30)
            page.raise_for_status()
            link = TABLE_LINK_RE.search(page.text)
            if not link:
                raise UserError(
                    _("No table found at %s: download it and upload it here.")
                    % TABLE_PAGE
                )
            table = requests.get(
                urljoin(TABLE_PAGE, html.unescape(link.group(1))), timeout=30
            )
            table.raise_for_status()
        except requests.RequestException as error:
            raise UserError(
                _("Download from the Agenzia delle Entrate failed: %s") % error
            ) from error
        return table.content

    def _read_table(self, content):
        """Values of the tax codes in the xlsx: code, usage, section,
        rateazione, year, office code, act code, max year, description."""
        try:
            sheet = openpyxl.load_workbook(
                io.BytesIO(content), read_only=True, data_only=True
            ).active
        except Exception as error:
            raise UserError(_("The file is not the xlsx of the table.")) from error
        rows = {}
        for row in sheet.iter_rows(min_row=3, max_col=9, values_only=True):
            code, usage, section, rate, year, office, act, max_year, desc = row
            # Legend and notes follow the codes
            if code is None or usage not in ("D", "E", "R"):
                continue
            rows[str(code).strip().zfill(4)] = {
                "usage_mode": usage.lower(),
                "section": "regioni"
                if section.startswith("Regioni")
                else "imu"
                if section.startswith("Enti locali")
                else "erario",
                "rateazione": rate or "0000",
                "ref_year": year or "0000",
                "office_code": office == "SI",
                "act_code": act == "SI",
                "max_ref_year": int(max_year or 0),
                "description": str(desc or "").strip(),
            }
        if not rows:
            raise UserError(_("The file is not the xlsx of the table."))
        return rows

    def action_update(self):
        content = base64.b64decode(self.file) if self.file else self._download_table()
        Code = self.env["l10n_it.f24.tributecode"].with_context(active_test=False)
        fields_ = Code._fields
        existing = {code.code: code for code in Code.search([])}
        created, updated, skipped = 0, 0, []
        for code, vals in self._read_table(content).items():
            if any(
                vals[name] not in dict(fields_[name].selection)
                for name in ("rateazione", "ref_year")
            ):
                skipped.append(code)
                continue
            record = existing.get(code)
            if not record:
                record = Code.create(dict(vals, code=code))
                # The data file of the module names codes after themselves
                self.env["ir.model.data"]._update_xmlids(
                    [
                        {
                            "xml_id": f"l10n_it_f24_base.{code}",
                            "record": record,
                            "noupdate": True,
                        }
                    ]
                )
                created += 1
            elif any(record[name] != value for name, value in vals.items()):
                # Only what the Agenzia sets: accounts stay
                record.write(vals)
                updated += 1
        message = _("%(created)s codes added, %(updated)s updated.") % {
            "created": created,
            "updated": updated,
        }
        if skipped:
            message += " " + _("Skipped, unknown format: %s") % ", ".join(skipped)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("F24 Tax Codes"),
                "message": message,
                "sticky": bool(skipped),
                "next": {"type": "ir.actions.act_window_close"},
            },
        }
