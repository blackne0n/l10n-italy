- Install the Python package `pyf24` on the server (it is not on PyPI). It
  needs `cryptography`, which Odoo already has.
- The server needs HTTPS access to `jws.agenziaentrate.it` (SOGEI's files),
  `telematici.agenziaentrate.gov.it` (the upload) and `iampe`, `portale`,
  `apptel.agenziaentrate.gov.it` (the receipts). SOGEI's `macro` runs on
  x86-64 Linux and macOS only.
- SOGEI's files are downloaded at each check and send into
  `~/.cache/f24` of the user running Odoo. pyF24 accepts only the versions it
  was verified on: after a SOGEI release that pyF24 does not know yet, check
  and send stop with that message until pyF24 is updated.
- The Fisconline login must be the taxpayer or work on its behalf
  ("incaricato"), for both the upload and the portal.
- The receipt check runs in the Odoo worker that sent the F24, for 30
  minutes; a restart of the server stops it.
