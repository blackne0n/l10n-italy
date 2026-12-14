- Only the company's own F24 (supply F24A0, no intermediary flow): what pyF24
  sends.
- The bank's outcome (receipt I24A0, a few days after the payment date) is not
  read: the quietanza imported from the Cassetto fiscale proves the payment.
- `pyf24` is a private package, so this module cannot be published on the
  OCA as it is.
