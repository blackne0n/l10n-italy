- Install the Python package pyF24 on the server from its private
  repository, at a commit with `f24.fetch.checker()` (branch `send`,
  c9a4cb5 or later): `pip install --no-deps <checkout>`. Never
  `pip install pyf24` from PyPI: that name is not pyF24's, and whoever
  registers it would get the Fisconline passwords and PINs. Without pyF24
  the module installs, and its buttons say pyF24 is missing.
- pyF24 needs `python-dateutil` and `python-stdnum`, which Odoo has, and
  `cryptography` to send. Its `send` extra asks for `cryptography>=44`, but
  the envelope builds with Ubuntu 24.04's 41.0.7: `--no-deps` keeps that one.
- The server needs HTTPS access to `jws.agenziaentrate.it` (SOGEI's files),
  `telematici.agenziaentrate.gov.it` (the upload), `iampe`, `portale`,
  `apptel.agenziaentrate.gov.it` (the receipts) and
  `cassetto.agenziaentrate.gov.it` (the quietanze). SOGEI's `macro` runs on
  x86-64 Linux and macOS only.
- SOGEI's files are downloaded at each check and send into
  `~/.cache/f24` of the user running Odoo. pyF24 accepts only the versions it
  was verified on: after a SOGEI release that pyF24 does not know yet, check
  and send stop with that message until pyF24 is updated.
- To save a login, the server's `odoo.conf` needs a key, generated on that
  server and kept out of the database:
  `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
  and, in `[options]`, `f24_fisconline_key = <that key>`. Each server its
  own key, and none on a copy for tests: a copy of the database then holds
  logins nobody can read (they are skipped, never sent anywhere). A
  neutralized database (`odoo-bin neutralize`) loses its saved logins. The
  key and the database together give the login: whoever can read both can
  log in as that user and, when the login's PIN is also the taxpayer's, send
  F24s.
- The Fisconline login must be the taxpayer or work on its behalf
  ("incaricato"), for both the upload and the portal.
- The receipt check runs in the Odoo worker that sent the F24, for 30
  minutes; a restart of the server stops it. The "F24 Receipt" activity,
  scheduled at the send, stays until a receipt is applied: Check Receipt
  starts another watch.
- F24s already sent outside Odoo must carry their protocol (or be marked
  sent) before this module is used: an F24 in draft without a protocol can
  be sent, and pyF24's ledger knows only the sends it made itself.
