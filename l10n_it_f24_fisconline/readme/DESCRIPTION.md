**Italiano**

Controlla, prepara e invia gli F24 di `l10n_it_f24_base` all'Agenzia delle
Entrate con un'utenza Fisconline, senza Desktop Telematico, e ne legge la
ricevuta. Il controllo è quello di SOGEI (port Python, pacchetto `pyf24`); i
file di SOGEI (plugin di controllo, `macro`, impostazioni di File Internet)
sono scaricati dal sito di aggiornamento dell'Agenzia. Password e PIN si
digitano a ogni invio e non sono mai salvati. Dopo l'invio la ricevuta è
cercata sul portale per 30 minuti: accettato (ELABORATO) o scartato
(SCARTATO, con il motivo: l'F24 torna in bozza per essere corretto e
reinviato).

**English**

Checks, prepares and sends the F24s of `l10n_it_f24_base` to the Agenzia delle
Entrate with a Fisconline login, without Desktop Telematico, and reads their
receipt. The check is SOGEI's own (Python port, package `pyf24`); SOGEI's files
(checker plugin, `macro`, File Internet settings) are downloaded from the
Agenzia's update site. The password and the PINs are typed at each send and
never stored. After the send the receipt is searched on the portal for 30
minutes: accepted (ELABORATO) or rejected (SCARTATO, with its reason: the F24
goes back to draft to be fixed and sent again).
