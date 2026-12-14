**F24 prepared here**

1. Accounting > Journal Entries > F24: create an F24 with a description
   (it becomes the file name: letters, digits, `-` and `_`, at most 26
   characters, as Desktop Telematico requires) and its lines, one tab per
   section. Sedi INPS and INAIL, causali INPS, regioni, comuni (table T4),
   provinces for diritti camerali (table T6) and other social security
   bodies are picked from the tables of the Agenzia delle Entrate
   (Accounting > Configuration > F24 Codes, where new codes are added); a
   code missing there can be typed in the hidden "(manuale)" column.
2. Download the .f24 file, check and send it with Desktop Telematico (or
   F24 web), then press "Mark as Sent" and type the protocol: the file is
   frozen from then on. "Reset to Draft" keeps it in the chatter, and a new
   one is made when the F24 leaves draft again. A sole trader's F24 needs
   the birth place and province; the codice fiscale is checked first, and
   an amount to pay needs the IBAN of an Italian account. Periods are
   written mm/aaaa.
3. Confirm to create the accounting entry, posted at the payment date.
   The F24 becomes paid when the bank statement reconciles it; reversing
   the entry cancels it, and it does not make it paid. Without "Create
   Accounting Move", it becomes paid when its quietanza is imported. To undo
   a quietanza matched to the wrong F24: "Reset to Draft" (also from
   Confirmed while there is no entry), clear its protocol, delete the
   quietanza from its attachments, then import it again.

**F24 from documents**

"Import PDF" in the F24 list takes many PDFs at once: deleghe to pay or
printed by the Agenzia after sending, quietanze, ricevute di invio and
annullamenti. Each document goes to the chatter of the F24 that already
holds it (a folder imported again), else of the F24 with the same protocol
(when deleghe sent in one file share it, the one with the document's amount
and date), file name, or payment date and amount; otherwise a new F24 is
created (sent by the intermediary for quietanze and for deleghe of an
intermediary). A document that fits two F24s alike is not imported: the
message names them, so the right one can be given its protocol. Lines are
created only when they add up to the saldo of the document and their tax
codes are in the table (the chatter names a missing one); an F24 created
without lines has no entry, so its quietanza pays it. An annullamento adds
a note and an activity: the F24 stays as it is, as a payment is cancelled
before its debit.

**Several companies**

Each user sees the F24s of the companies they work in. An F24 takes the F24
bank account of its company, and its company cannot change once it leaves
draft. A tax code's default accounts are set for each company (in that
company): the entry of an F24 uses those of its own company.

**Downloading documents**

Select F24s in the list (e.g. filtered by payment date) and use Actions >
Download Quietanze, Deleghe, Ricevute di Invio or All PDFs: one PDF with
the documents in payment date order. The .f24 file of each F24 is
downloaded from its form.

**Printing**

Print → "Modello F24", on an F24 or on several selected in the list (one PDF,
a page each), writes it on the Agenzia's own form, the first page of
the Modello F24 ordinario (2013 edition, `data/modello_f24.pdf`, unchanged
from the Agenzia's "modello e istruzioni" page), with what its file says:
contributor and domicilio fiscale (the company's address), every section's
rows, totals and saldi, the saldo finale, the payment date and the IBAN. It is
written as the Agenzia's own F24s and the accounting programs print them: in
Courier capitals, one character per box, and its protocol on top as on the
Agenzia's copies. Made at each click and never attached: the importer would
read it back as a delega.

**Searching**

The search box finds an F24 by its number or its protocol. "Sent On" is the
day its protocol was given (the protocol starts with it); a paid F24 was paid
on its payment date, so "Paid" with a "Payment Date" period lists those paid
then.
