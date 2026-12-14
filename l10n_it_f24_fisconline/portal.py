# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""The Agenzia delle Entrate's receipts (Ricevute), read with a Fisconline
login the way its web pages do. No Odoo here.

Portal(): login() once, work_for() the taxpayer, receipts() and
receipt_pdf() as often as needed, logout(). After login() the object holds
the session cookies only: the password and the PIN are not kept."""

import base64
import contextlib
import json
import time

import requests

IAM = "https://iampe.agenziaentrate.gov.it"
PORTALE = "https://portale.agenziaentrate.gov.it/portale-rest"
RICEVUTE = "https://apptel.agenziaentrate.gov.it/ricevute-rest"
REFERER = {
    PORTALE: "https://portale.agenziaentrate.gov.it/PortaleWeb/home",
    RICEVUTE: "https://apptel.agenziaentrate.gov.it/RicevuteComunicazioniWeb/ricevute",
}
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


class PortalError(Exception):
    """The portal refused a call. Its text never carries a credential."""


class Portal:
    def __init__(self, timeout=60):
        self.http = requests.Session()
        self.http.headers.update(
            {
                "User-Agent": UA,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "it-IT,it;q=0.9",
            }
        )
        self.appl = {}  # x-appl token of each web app
        self.timeout = timeout

    def login(self, user, password, pin):
        """One Fisconline login. A refusal is never retried: the Agenzia locks
        the account after repeated failures."""
        page = f"{IAM}/sam/UI/Login?realm=/agenziaentrate"
        self.http.get(page, timeout=self.timeout)
        r = self.http.post(
            f"{IAM}/api/login/telematico",
            json={
                "username": (user or "").strip().upper(),
                "password": password or "",
                "pin": (pin or "").strip(),
            },
            headers={"Origin": IAM, "Referer": page},
            timeout=self.timeout,
            allow_redirects=False,
        )
        body = _json(r)
        if not (r.ok and body.get("success")):
            detail = {k: body[k] for k in ("code", "error", "message") if k in body}
            raise PortalError(
                f"Fisconline login refused (HTTP {r.status_code}) {detail}"
            )

    def work_for(self, cf):
        """Switch the working profile to taxpayer `cf`, as the portal's
        "cambia utenza" page does. Nothing to do when the login is cf itself."""
        self._call(PORTALE, "GET", "/rs/initPortale")
        r = self._call(PORTALE, "GET", "/rs/listaIncarichi")
        entries = [
            e
            for e in _json(r).get("listaIncarichi") or []
            if cf in str(e.get("chiave"))
        ]
        if len(entries) > 1:
            raise PortalError(f"{len(entries)} profiles for {cf}: switch by hand")
        if entries:
            r = self._call(
                PORTALE,
                "POST",
                "/rs/cambiautenza",
                {
                    "chiave": entries[0]["chiave"],
                    "autorizationId": entries[0].get("autorizationId", ""),
                    "typeRole": "2",
                },
            )
            if r.status_code not in (200, 409):  # 409 is the portal's success
                raise PortalError(f"profile switch refused (HTTP {r.status_code})")
        self._call(RICEVUTE, "GET", "/rs/initLight")

    def receipts(self, since, until):
        """Receipt rows acquired from date `since` to date `until`, as the
        Ricevute search lists them: protocolloTelematico, nomeFile,
        codiceFornitura, statoElaborazione (ELABORATO, SCARTATO),
        codiceScarto, descrizioneScarto, numDocOk, numDocKo, ..."""
        body = _json(
            self._call(
                RICEVUTE,
                "POST",
                "/rs/ricevute/ricerca",
                {
                    "dataInizio": since.strftime("%d/%m/%Y"),
                    "dataFine": until.strftime("%d/%m/%Y"),
                    "protocollo": "",
                    "tipoRicerca": "1",
                    "codFornitura": "",
                    "statoElab": "",
                },
            )
        )
        if body.get("esito") != "OK":
            raise PortalError(f"receipt search: {body.get('messaggio') or body}")
        return body.get("lista") or []

    def receipt_pdf(self, row):
        """The receipt PDF of a search row, or None when there is none yet."""
        body = _json(
            self._call(
                RICEVUTE,
                "POST",
                "/rs/ricevute/attachment",
                {
                    "tipo": 1,
                    "codFornitura": row["codiceFornitura"],
                    "protocollo": row["protocolloTelematico"],
                },
            )
        )
        data = (body.get("file") or {}).get("fileBase64")
        return base64.b64decode(data) if data else None

    def logout(self):
        siamp = next((c.value for c in self.http.cookies if c.name == "SIAMP"), "")
        with contextlib.suppress(requests.RequestException):  # the session ends anyway
            self.http.post(
                f"{IAM}/api/logout", json={}, headers={"SIAMP": siamp}, timeout=30
            )
        self.http.cookies.clear()

    def _call(self, base, method, path, body=None):
        headers = {"Content-Type": "application/json", "Referer": REFERER[base]}
        headers["Origin"] = "/".join(REFERER[base].split("/")[:3])
        if base in self.appl:
            headers["x-appl"] = self.appl[base]
        r = self.http.request(
            method,
            f"{base}{path}?v={int(time.time() * 1000)}",
            data=None if body is None else json.dumps(body),
            headers=headers,
            timeout=self.timeout,
            allow_redirects=False,
        )
        if r.headers.get("x-appl"):
            self.appl[base] = r.headers["x-appl"]
        if r.status_code in (401, 403) or 300 <= r.status_code < 400:
            raise PortalError(f"{path}: HTTP {r.status_code}, the session has ended")
        return r


def _json(response):
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
