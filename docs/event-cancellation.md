# Annullare eventi e manifestazioni

Un evento o una manifestazione non si eliminano: i loro organizzatori li **annullano**. Lo stato
`cancelled` («Annullato», «Annullata» per una manifestazione) li toglie da elenchi, ricerca,
programma e prenotazioni. Tavoli, partecipanti e giornate restano al loro posto, quindi un
ripristino non perde nulla. [Servizio](../webapp/services/cancellation.py)

## Perché non la cancellazione

Eliminare un evento cancellava in cascata tavoli, giocatori, commenti, date, partecipanti, spazi e
ludoteca. Per ogni tavolo pubblico partiva anche una notifica con email a ogni giocatore: decine di
messaggi a persona su una convention. I giocatori perdevano lo storico delle partite e i link
condivisi rispondevano 404. Nell’admin la cancellazione definitiva resta solo ai superuser.
[Admin](../webapp/admin.py)

## Modello

`CancellableModel`, astratto, aggiunge a `Event` e `MasterEvent`:

| Campo | Significato |
| --- | --- |
| `status = 'cancelled'` | Quarto valore di `Event.STATUS_CHOICES`, che la manifestazione riusa |
| `cancelled_at`, `cancelled_by` | Quando e chi |
| `status_before_cancellation` | Cosa era: se era pubblicato, la sua pagina resta e dice che è annullato (`cancelled_publicly`); una bozza annullata resta nascosta |

Quasi tutti i filtri pubblici cercano `PUBLISHED`, quindi un annullato sparisce senza altre modifiche:
`Table.public_condition`, presenze (`services/presence.py`), richieste di collegamento, pagine della
manifestazione. Il segnale `resync_the_days_of_the_event` ricalcola le giornate tenute dai tavoli
quando cambia lo stato. Le richieste di collegamento accettano solo eventi in bozza o pubblicati.
[Modello](../webapp/models.py)

## Regole

| | Evento | Manifestazione |
| --- | --- | --- |
| Chi annulla e ripristina | I gestori (`is_manager`), un superuser | Solo il titolare (`is_owner`), un superuser |
| Quando | In bozza o pubblicato, con un giorno ancora da venire | Idem |
| Bloccato da un admin | Non annullabile dalla gestione | Idem |
| Iniziative collegate | — | Scollegate (`set_master(..., unlink=True)`): restano eventi delle loro associazioni |
| Ripristino | Sempre in **bozza**, da ripubblicare; non si pubblica un annullato | Idem; le iniziative chiedono di nuovo di farne parte |

## Notifiche

Una sola notifica in app per persona, senza email né push. Il messaggio è il nome dell’evento o
della manifestazione; la scheda porta alla sua pagina. Chi annulla non la riceve. [Notifiche](notifications.md)

- `event_cancelled`: chi partecipa a una giornata ancora da venire e chi gioca a un tavolo ancora da
  venire, solo se l’evento era pubblicato. Su un evento legacy, senza giornate, tutti i partecipanti.
- `festival_cancelled`: chi partecipa a una giornata ancora da venire, e i gestori di ogni iniziativa
  scollegata («La tua iniziativa … non ne fa più parte»).

## Interfaccia

- **Zona pericolosa** in fondo al pannello di gestione, «Annulla l’evento» o «Annulla la
  manifestazione». Quando non si può, dice perché: già svolto, solo il titolare. Lo stesso
  partial serve l’eliminazione del tavolo nei due form. [Partial](../webapp/templates/partials/_danger_zone.html)
- **Conferma** su una pagina che conta le conseguenze: persone avvisate, iniziative scollegate, link
  che resta. [Pagina](../webapp/templates/events/cancel_confirm.html)
- **Pannello**: il riquadro di pubblicazione mostra «Annullato il …» e «Ripristina come bozza».
  [Riquadro](../webapp/templates/partials/_publication_box.html)
- **Pagina pubblica**: chi non gestisce l’evento vede nome, date barrate, «Gli organizzatori hanno
  annullato questo evento», l’associazione organizzatrice e l’elenco degli eventi, con stato HTTP 410.
  Vale per la pagina, il programma, la ludoteca e i tavoli dell’evento, e per le pagine della
  manifestazione. I gestori vedono la pagina intera con un avviso rosso.
  [Pagina](../webapp/templates/events/cancelled.html)
- **Elenchi dei gestori**: l’annullato resta in «In programma» della gestione eventi
  dell’associazione e nelle attività di chi lo gestisce, con la nota «Annullato». Le proposte
  annullate spariscono dalle attività del socio che le aveva proposte.
- **Admin**: azioni «Annulla» e «Ripristina come bozza» su eventi e manifestazioni, con le regole
  del servizio.

## Verifiche

`webapp/tests/test_cancellation.py` copre:

- chi può annullare;
- una sola notifica per persona, nessuna email;
- la pagina 410 per visitatori e giocatori, la pagina intera per i gestori;
- la bozza annullata che resta nascosta;
- il ripristino e la ripubblicazione;
- l’evento passato;
- la manifestazione con le iniziative scollegate;
- il gestore che non è titolare.
