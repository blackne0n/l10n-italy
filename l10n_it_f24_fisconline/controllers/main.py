# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""The pages that ask for the Fisconline login and the PINs. They travel in
the POST to this request only, so no record holds them (a wizard would: the
form saves it before its button runs), unless "save this login" is ticked:
then the login, once the portal accepted it, is stored encrypted."""

from werkzeug.exceptions import NotFound

from odoo import _, http
from odoo.exceptions import UserError
from odoo.http import request

from ..models.company import KEY_OPTION, fernet


def _login(post):
    return post.get("password", ""), post.get("login_pin", "")


def _check_save(post):
    """Refuse a save the server cannot make before anything is done."""
    if post.get("save") and not fernet():
        raise UserError(
            _("No key to save the login with: add %s to the server's odoo.conf.")
            % KEY_OPTION
        )


def _save(company, user, post):
    if post.get("save"):
        company._fisconline_save_login(
            user, *_login(post), nightly=bool(post.get("nightly"))
        )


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
        company = f24.company_id
        user = (post.get("user") or company.l10n_it_f24_fisconline_user or "").strip()
        error = None
        if request.httprequest.method == "POST":
            password, login_pin = _login(post)
            try:
                _check_save(post)
                if mode == "send":
                    f24._fisconline_send(
                        user, password, login_pin, post.get("file_pin", "")
                    )
                try:
                    f24._fisconline_watch(user, password, login_pin)
                    _save(company, user, post)  # the portal just accepted it
                except UserError as watch_error:
                    if mode != "send":
                        raise
                    f24.message_post(body=watch_error.args[0])
                return request.redirect(f"/odoo/l10n_it.f24/{f24.id}")
            except UserError as send_error:
                error = send_error.args[0]
        return request.render(
            "l10n_it_f24_fisconline.fisconline_page",
            {
                "f24": f24,
                "mode": mode,
                "user": user,
                "error": error,
                "company": company,
            },
        )

    @http.route(
        "/l10n_it_f24_fisconline/quietanze",
        type="http",
        auth="user",
        methods=["GET", "POST"],
    )
    def quietanze(self, **post):
        """The current company's saved login, and its new quietanze imported
        from the Cassetto, with that login or one typed now."""
        if not request.env.user.has_group("account.group_account_manager"):
            raise NotFound()
        company = request.env.company
        if (post.get("company_id") or "").isdecimal():
            # an activity's link: Odoo refuses a company the user does not work in
            company = request.env(
                context=dict(
                    request.env.context, allowed_company_ids=[int(post["company_id"])]
                )
            ).company
        user = (post.get("user") or company.l10n_it_f24_fisconline_user or "").strip()
        values = {"mode": "quietanze", "user": user, "company": company}
        if request.httprequest.method == "POST":
            F24 = request.env["l10n_it.f24"]
            try:
                if post.get("forget"):
                    company._fisconline_forget_login()
                elif post.get("nightly_set"):
                    company.sudo().l10n_it_f24_fisconline_nightly = (
                        post["nightly_set"] == "on"
                    )
                elif company.l10n_it_f24_fisconline_saved:
                    login = company._fisconline_saved_login()
                    if not login:
                        raise UserError(company._fisconline_unreadable())
                    values["done"], values["notes"] = F24._fisconline_import_quietanze(
                        company, *login
                    )
                else:
                    _check_save(post)
                    values["done"], values["notes"] = F24._fisconline_import_quietanze(
                        company, user, *_login(post)
                    )
                    _save(company, user, post)
            except UserError as error:
                values["error"] = error.args[0]
        return request.render("l10n_it_f24_fisconline.fisconline_page", values)
