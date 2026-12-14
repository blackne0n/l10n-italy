On a draft F24 sent by the company:

- **Check File** runs SOGEI's checker on the file and lists its errors and
  warnings.
- **Send to Fisconline** (accounting managers) opens a page that asks for the
  Fisconline login (tax code, password, PIN) and the taxpayer's PIN, the one
  Desktop Telematico asks when it prepares a file. The F24 is checked,
  stamped, signed with that PIN, compressed and uploaded, and the file
  uploaded is the one attached. The protocol goes on the F24, which becomes
  Sent; then the receipt is searched every 2 minutes for 30 minutes with the
  portal session. A blank user, password or PIN is refused before any login:
  the Agenzia counts a refused login toward locking the account.

The receipt decides:

| Receipt | Fisconline state | F24 |
|---------|------------------|-----|
| ELABORATO | Accepted | stays Sent: the bank debits it on the payment date, the quietanza proves it; if only some of its payments were refused, an activity says so |
| SCARTATO, or every payment refused | Rejected | back to Draft, protocol removed; the reason is in the chatter and in an **F24 Rejected** activity, done by the next receipt or the quietanza; it can be fixed and sent again |
| none in 30 minutes | Received | the **F24 Receipt** activity, scheduled at the send, stays: **Check Receipt** searches again, with the saved login or one it asks for |
| the portal refuses the search | unchanged | the check stops, said in the chatter (at night, once in the log) |

A receipt whose PDF cannot be downloaded is applied all the same: its copy
stays on the portal.

When the upload's outcome is unknown (a timeout, a broken reply) the F24 is
Sent with state Outcome Unknown and cannot be sent again: the receipt check
looks for its file name. **Never Arrived** is only for when the receipts on
the portal show no such file: it allows a second send, and not within an hour
of an upload still running. Confirm waits for the receipt: a rejected F24 goes
back to draft to be sent again, which one with its accounting entry cannot.

An F24 is never sent twice: besides these states, pyF24 keeps a ledger of the
payments sent (`~/.local/state/f24/sent.jsonl` of the user running Odoo,
shared by every database on the server) and refuses the same payments again
unless the receipt rejected them. When it does, the F24 takes the earlier
protocol, and its receipt is searched from that day; if another F24 already
holds that protocol, nothing changes and the error names it.

Quietanze come from the Cassetto fiscale ("Elenco modelli F24"), a few days
after the bank's debit:

- **Accounting > F24 Fisconline** imports, with the saved login or one it
  asks for,
  through the F24 importer, the quietanze of the last 60 days that no F24
  holds yet: the F24 with their protocol (or, without one, their payment date
  and amount) becomes Paid when it has no accounting entry, and stops
  awaiting a receipt. A quietanza of an F24 nobody tracked creates it. One
  import runs at a time for a company: another one started meanwhile says
  so and imports nothing. A second delega paid under the same protocol on
  the same day is imported by hand, with Import PDF.
- Every receipt check does the same at its end, with its session.
- Each night, an **F24 Quietanza** activity goes on every sent F24 whose
  payment date is 5 days past and that has no quietanza; its note links to
  the import page of the F24's company (Odoo refuses it to a user who does
  not work in that company).

Saving the login: every login page has **Save this login** (and **import
receipts and quietanze with it every night**). The login, its password and
its PIN are saved once the portal accepts them, encrypted; the taxpayer's PIN
never is. A saved login works only for the codice fiscale the company had when
it was saved: a login with delegations for other taxpayers is never pointed at
one of them by an edit of the company's code. Then **Check Receipt** starts without a page, the import page runs
with it, and, if asked, each night logs in once per company: the receipts
still awaited, then the new quietanze. A refused login is forgotten at once
(the Agenzia locks an account after repeated refusals; an expired password
is the likely cause) and an activity asks whoever saved
it to save it again; a portal that does not answer is tried the next night.
**Accounting > F24 Fisconline** shows the saved login, the last night's
outcome, and stops the nightly import or forgets the login.
