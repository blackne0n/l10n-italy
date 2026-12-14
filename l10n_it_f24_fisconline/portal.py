# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""The Agenzia delle Entrate's receipts (Ricevute), read with a Fisconline
login the way its web pages do. No Odoo here.

Portal(): login() once, work_for() the taxpayer, receipts() and
receipt_pdf() as often as needed, open_cassetto() then quietanze() and
quietanza_pdf() for the Cassetto fiscale, logout(). After login() the object
holds the session cookies only: the password and the PIN are not kept."""

import base64
import contextlib
import datetime
import html
import json
import re
import time

import requests

IAM = "https://iampe.agenziaentrate.gov.it"
PORTALE = "https://portale.agenziaentrate.gov.it/portale-rest"
RICEVUTE = "https://apptel.agenziaentrate.gov.it/ricevute-rest"
CASSETTO = "https://cassetto.agenziaentrate.gov.it"
CASSHOME = f"{CASSETTO}/casshome-rest"
REFERER = {
    PORTALE: "https://portale.agenziaentrate.gov.it/PortaleWeb/home",
    RICEVUTE: "https://apptel.agenziaentrate.gov.it/RicevuteComunicazioniWeb/ricevute",
    CASSHOME: f"{CASSETTO}/",
}
# A row of the Cassetto's "Elenco modelli F24": payment date, balance,
# protocol/progressive and, once the bank has debited it, the quietanza link
ROW = re.compile(r"<tr\b", re.I)  # split on it: not every row has its </tr>
ROW_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")  # 16/1/2026 too
ROW_AMOUNT = re.compile(r'headers="importo"[^>]*>\s*([\d.]+,\d\d)', re.I)
ROW_PROTOCOL = re.compile(r'headers="protocollo"[^>]*>\s*(\d{17})', re.I)
ROW_PDF = re.compile(r'href="([^"]*Ric=DetF24[^"]*stampa=Q)"', re.I)
LIST_PAGE = re.compile(r'<form\b[^>]*name="date"', re.I)  # outside the table
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


class PortalError(Exception):
    """The portal refused a call. Its text never carries a credential."""


class LoginRefused(PortalError):
    """The portal read the login and refused it: the same login again would
    count toward the Agenzia's lockout."""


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
        self.user = ""  # the login, a tax code
        self.timeout = timeout

    def login(self, user, password, pin):
        """One Fisconline login. A refusal is never retried: the Agenzia locks
        the account after repeated failures."""
        if not ((user or "").strip() and password and (pin or "").strip()):
            # never a try the Agenzia counts toward the lockout
            raise PortalError("the Fisconline user, password and PIN are all needed")
        self.user = (user or "").strip().upper()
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
            # an answer of the login service, not an outage's page
            error = LoginRefused if body and r.status_code < 500 else PortalError
            raise error(f"Fisconline login refused (HTTP {r.status_code}) {detail}")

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
        if not entries and cf != self.user:  # else it reads the login's own
            raise PortalError(f"this login has no delegation for {cf}")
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

    def open_cassetto(self):
        """After work_for(): the Cassetto fiscale. initLight first, or
        initCassetto answers 409 and the Cassetto pages 417."""
        for path in ("/rs/initLight", "/rs/initCassetto"):
            r = self._call(CASSHOME, "GET", path)
            if r.status_code >= 400:
                raise PortalError(f"Cassetto {path}: HTTP {r.status_code}")
        self._list("Ric=VERS")  # the way in of the Cassetto's own menu

    def quietanze(self, year):
        """The F24s of `year` that the Cassetto shows with a quietanza: dicts
        date, amount, protocol, url. Download a url before listing another
        year: it holds the row's position in this list."""
        return parse_quietanze(self._list(f"Ric=F24&Anno={year}"))

    def _list(self, query):
        """An "Elenco modelli F24" page. Anything else is refused: an error or
        login page would read as a year without payments."""
        r = self._page(f"/cassfisc-web/CassettoFiscaleServlet?{query}")
        text = r.content.decode("iso-8859-1")
        if not LIST_PAGE.search(text):
            raise PortalError(f"Cassetto {query}: not the list of F24 payments")
        return text

    def quietanza_pdf(self, row):
        r = self._page(row["url"])
        if not r.headers.get("content-type", "").startswith("application/pdf"):
            raise PortalError(f"quietanza {row['protocol']}: no PDF")
        return r.content

    def _page(self, path):
        """A page of the Cassetto's servlet: HTML, not the JSON of _call()."""
        r = self.http.get(
            f"{CASSETTO}{path}",
            headers={
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Referer": f"{CASSETTO}/CassHomeWeb/",
            },
            timeout=self.timeout,
            allow_redirects=False,
        )
        if r.status_code != 200:
            raise PortalError(f"Cassetto: HTTP {r.status_code}, the session has ended")
        return r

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


def parse_quietanze(page):
    """The rows of an "Elenco modelli F24" page that have a quietanza."""
    rows = []
    for tr in ROW.split(page)[1:]:
        pdf, protocol = ROW_PDF.search(tr), ROW_PROTOCOL.search(tr)
        day, amount = ROW_DATE.search(tr), ROW_AMOUNT.search(tr)
        if pdf and protocol and day:
            rows.append(
                {
                    "date": datetime.date(*map(int, reversed(day.groups()))),
                    "amount": amount
                    and float(amount.group(1).replace(".", "").replace(",", ".")),
                    "protocol": protocol.group(1),
                    "url": html.unescape(pdf.group(1)),
                }
            )
    return rows


def _json(response):
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
