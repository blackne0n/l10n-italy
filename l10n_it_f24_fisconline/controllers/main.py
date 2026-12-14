# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""The page that asks for the Fisconline login and the PINs. They travel in
the POST to this request only, so no record ever holds them (a wizard would:
the form saves it before its button runs)."""

from werkzeug.exceptions import NotFound

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request


class F24Fisconline(http.Controller):
    @http.route(
        "/l10n_it_f24_fisconline/<int:f24_id>/<any(send, receipt):mode>",
        type="http",
        auth="user",
        methods=["GET", "POST"],
    )
    def fisconline(self, f24_id, mode, **post):
        f24 = request.env["l10n_it.f24"].browse(f24_id).exists()
        if not f24 or not request.env.user.has_group("account.group_account_manager"):
            raise NotFound()
        f24.check_access("write")
        user = (
            post.get("user") or f24.company_id.l10n_it_f24_fisconline_user or ""
        ).strip()
        error = None
        if request.httprequest.method == "POST":
            password, login_pin = post.get("password", ""), post.get("login_pin", "")
            try:
                if mode == "send":
                    f24._fisconline_send(
                        user, password, login_pin, post.get("file_pin", "")
                    )
                try:
                    f24._fisconline_watch(user, password, login_pin)
                except UserError as watch_error:
                    if mode != "send":
                        raise
                    f24.message_post(body=watch_error.args[0])
                return request.redirect(f"/odoo/l10n_it.f24/{f24.id}")
            except UserError as send_error:
                error = send_error.args[0]
        return request.render(
            "l10n_it_f24_fisconline.fisconline_page",
            {"f24": f24, "mode": mode, "user": user, "error": error},
        )

    @http.route(
        "/l10n_it_f24_fisconline/quietanze",
        type="http",
        auth="user",
        methods=["GET", "POST"],
    )
    def quietanze(self, **post):
        """Import the current company's new quietanze from the Cassetto."""
        if not request.env.user.has_group("account.group_account_manager"):
            raise NotFound()
        company = request.env.company
        user = (post.get("user") or company.l10n_it_f24_fisconline_user or "").strip()
        values = {"mode": "quietanze", "user": user, "company": company}
        if request.httprequest.method == "POST":
            try:
                values["done"], values["notes"] = request.env[
                    "l10n_it.f24"
                ]._fisconline_import_quietanze(
                    company, user, post.get("password", ""), post.get("login_pin", "")
                )
            except UserError as error:
                values["error"] = error.args[0]
        return request.render("l10n_it_f24_fisconline.fisconline_page", values)
