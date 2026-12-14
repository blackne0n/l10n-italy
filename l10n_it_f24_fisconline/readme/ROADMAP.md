- Only the company's own F24 (supply F24A0, no intermediary flow): what pyF24
  sends.
- The bank's outcome (receipt I24A0, a few days after the payment date) is not
  read: the quietanza imported from the Cassetto fiscale proves the payment.
- `pyf24` is a private package, so this module cannot be published on the
  OCA as it is.
- It needs pyF24's `fetch.checker()` and `fetch.fileinternet()` (branch
  `send`): a pyF24 that bundles SOGEI's files instead needs `sogei_files()`
  changed.
- The nightly import was never run against the portal: what it answers
  for an expired password, and whether a nightly login ends a session open
  in a browser, are not known.
- Seen live on 12/12/2026 only by research scripts: the Cassetto's default
  list (`Ric=VERS`). This module asks for `Ric=F24&Anno=YYYY`, the year links
  of that page, and reads the PDF link of each row in the list it just
  fetched; the protocol in each PDF must be that row's.
- The importer has read one single-line Erario quietanza from the Cassetto:
  quietanze with more sections are untested.
- The Cassetto lists the 29/12/2025 payment under 2026: a payment of the
  last days of December may wait for January's import, when that year is
  read too.
