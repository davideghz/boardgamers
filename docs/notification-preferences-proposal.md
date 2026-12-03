# Preferenze di notifica: stato attuale, lacune e proposta

Solo proposta: nessun file del repo è stato modificato. Verificato sul codice di `ui-local` e sul
server demo (`ui-demo`, come demo_gestore, tema scuro, desktop e 375 px).

**Aggiornata** con le risposte alle domande aperte (sezione 6) e con l'invio delle email: sincrone
per pochi destinatari, in blocco con AWS SES per molti (sezione 4). Versione da commentare:
«Preferenze di notifica: proposta» su claude.ai.

## 1. Stato attuale

**Pagina**: `/account/notifications/edit` (`account-notifications-edit`), raggiunta da Account ›
«Gestione notifiche» e dal pulsante «Preferenze» della lista Notifiche.

- Vista: `edit_notification_preferences` in `webapp/views/account_views.py:237`
- Form: `UserNotificationPreferencesForm` in `webapp/forms.py:944`
- Template: `webapp/templates/accounts/account_notifications_preferences.html`
- Campi: `UserProfile` in `webapp/models.py:612-622`

| Campo | Default | Nella pagina | Chi lo legge davvero |
|---|---|---|---|
| `push_notification_new_table` | sì | Push › Nuovo tavolo | `send_push_notifications` (NEW_TABLE e TABLES_ADDED) |
| `push_notification_new_player` | sì | Push › Nuovo sfidante | `send_push_notifications` (NEW_PLAYER) |
| `notification_new_table` | sì | Email › Nuovo tavolo | `send_queued_notifications` (NEW_TABLE e TABLES_ADDED) |
| `notification_new_player` | no | Email › Nuovo sfidante | `signals.notify_players_on_new_player` (email inviata subito) |
| `notification_new_comments` | sì | Email › Nuovo commento | `send_comment_digests` (riepilogo) |
| `notification_leaderboard_reminder` | sì | **no** | **nessuno** |
| `notification_leaderboard_update` | sì | **no** | **nessuno** |

Le notifiche in-app (la pagina Notifiche e il contatore) arrivano sempre: nessuna preferenza le spegne.

### Difetti della pagina di oggi

1. **Classifica azzerata a ogni salvataggio.** I due campi `notification_leaderboard_*` sono nel form
   ma non nel template: una checkbox assente nel POST vale `False`, quindi chiunque salvi la pagina li
   spegne. Oggi non fa danni solo perché nessun codice li legge.
2. **Senza email non si salva niente.** La vista accetta il POST solo `if has_email`: chi è entrato con
   Telegram e non ha un'email non riesce a salvare nemmeno le preferenze push, e non vede nessun
   errore.
3. **Nessun redirect dopo il salvataggio.** C'è un `render(...)` con il risultato scartato (riga 246) e
   la pagina viene renderizzata di nuovo dal POST: ricaricando si invia di nuovo il form.
4. **Markup scritto a mano invece dei componenti.** L'interruttore è copiato 5 volte invece di usare
   `components/switch_field.html`, a cui mancano anche l'anello `focus-visible` e `aria-describedby`;
   il pulsante non usa `button`; le icone sono SVG scritti in linea invece di `icon`.
5. **Colori fissi.** `bg-amber-50 border-amber-200 text-amber-800` nell'avviso email,
   `hover:bg-slate-700` sul pulsante, `text-green-600`/`text-red-600`/`text-amber-600` nello stato
   delle push: nel tema scuro non si adattano. C'è anche un `-mt-6` per agganciare la riga di stato.
6. **Testi.** «quando l'app**è** in background» (refuso nel `.po`); «Nuovo sfidante» (la parola usata
   altrove è «giocatore», «2/5 giocatori»); il titolo `<h1>` dice «Gestione notifiche», quello della
   pagina «Preferenze di notifica».
7. **Le stesse voci ripetute per canale.** Ogni argomento compare una volta sotto Push e una sotto
   Email: con gli eventi si arriverebbe a una dozzina di interruttori in due elenchi che si ripetono. A
   375 px il salvataggio è già fuori dallo schermo (pagina alta 1123 px).

## 2. Le notifiche reali di eventi e manifestazioni

| Notifica | Chi la riceve | Canali | Preferenza |
|---|---|---|---|
| **Evento annullato** (`EVENT_CANCELLED`, `services/cancellation.py: cancel_event`) | chi partecipa a una giornata ancora da venire o gioca a un suo tavolo ancora da venire | solo in-app | **nessuna** |
| **Manifestazione annullata**, ai partecipanti (`FESTIVAL_CANCELLED`) | chi partecipa a una giornata ancora da venire | solo in-app | **nessuna** |
| **Manifestazione annullata**, ai gestori delle iniziative scollegate (`FESTIVAL_CANCELLED` con `event`) | titolare e gestori dell'associazione organizzatrice | solo in-app | **nessuna** |
| **Invito di una manifestazione / richiesta di un'iniziativa / risposta accettata** (`services/master_events.notify_link_request`, `emails/email_notification_master_link*`) | gestori dell'associazione organizzatrice dell'evento, oppure gestori della manifestazione | solo email (nessuna notifica in-app: c'è solo la voce «Invito a una manifestazione» in «Da fare») | **nessuna**: parte sempre se c'è un'email |
| Evento o manifestazione pubblicati (`send_admin_notification_event_published`) | l'indirizzo di `settings.ADMIN_PERSONAL_EMAIL` | email | non riguarda gli utenti: fuori ambito |
| Nuovo giocatore a un tavolo dell'evento (`NEW_PLAYER`, solo se il tavolo è pubblico) | giocatori del tavolo | in-app, email, push | sì: «Nuovo sfidante» (email e push) |
| Nuovo commento a un tavolo dell'evento | giocatori del tavolo | in-app, riepilogo email | sì: «Nuovo commento» (email) |
| Tavolo dell'evento eliminato (`TABLE_DELETED`) | giocatori | in-app, email | nessuna (parte sempre) |
| Aggiunto a nuove sessioni (`TABLES_ADDED`, duplicazione con i giocatori) | giocatori copiati | in-app, email, push | sì, ma sotto «Nuovo tavolo», che dice tutt'altro |
| Nuovo tavolo in un evento | **non parte**: `EventTableForm` esclude `location` e `notify_followers_on_new_table` guarda `instance.location` | — | — |

**Non esistono proprio** (nessun tipo, nessun invio):

- nuovo evento (o nuova manifestazione) pubblicato da un'associazione che segui, l'equivalente di
  «Nuovo tavolo»;
- un evento a cui partecipi cambia date, orari o luogo;
- promemoria il giorno prima di una giornata a cui partecipi;
- il gestore non sa quando un socio propone un evento (lo vede solo in «Da fare»), né il socio quando
  viene pubblicato;
- **Telegram**: il bot fa solo la configurazione dei gruppi delle associazioni e la Mini App, quindi
  non c'è nessun canale personale. **Push**: `SUPPORTED_TYPES` contiene solo NEW_TABLE, NEW_PLAYER e
  TABLES_ADDED, per cui gli annullamenti non arrivano mai come push e nemmeno via email.

**In sintesi:** dell'evento l'utente controlla solo quello che passa per i tavoli. L'annullamento,
cioè la notizia più importante, arriva solo dentro l'app, e chi non la apre non lo sa.

## 3. Preferenze nuove per gli eventi

Resta lo schema di oggi, un campo per argomento e per canale: la migrazione aggiunge soltanto
campi, e nessuno inizia a ricevere email che prima non riceveva.

| Campo nuovo | Titolo (it) | Testo (it) | Default | Cosa serve oltre al campo |
|---|---|---|---|---|
| `notification_new_event`, `push_notification_new_event` | **Nuovo evento** | Un'associazione che segui organizza, ospita o sponsorizza un evento, o collabora a una manifestazione | sì / sì (come «Nuovo tavolo») | Una notifica nuova, il tipo `NEW_EVENT`, con `event` oppure `master_event`; i dettagli sono sotto |
| `notification_festival_links` (email) | **Manifestazioni e iniziative** | Una manifestazione invita un tuo evento, un'iniziativa chiede di entrare nella tua manifestazione, o rispondono a te | sì (oggi l'email arriva sempre) | Un tipo nuovo in-app, `FESTIVAL_LINK`, creato da `notify_link_request` per ogni destinatario, con icona e link alla pagina di gestione nella lista Notifiche. L'email parte solo se il campo è acceso |

**«Nuovo evento», chi lo riceve.** Lo ricevono i follower di tutte le associazioni legate
all'evento:

- per un evento, quando viene pubblicato: chi segue l'associazione organizzatrice
  (`organizer_location`), quella ospitante (`venue_location`) o una delle sponsor
  (`sponsor_locations`);
- per una manifestazione: chi segue un'associazione che vi collabora (`collaborators`). La notifica
  parte alla pubblicazione per le iniziative già collegate, e più tardi quando un'iniziativa di
  un'altra associazione entra in una manifestazione già pubblicata.

Ogni persona riceve una sola notifica per evento e una per manifestazione, anche se segue più
associazioni coinvolte. Chi ha pubblicato non la riceve.

**Notifiche che partono sempre, senza preferenza** (decisione 1): **evento o manifestazione
annullati**. Oggi arrivano solo in-app; con la proposta arrivano in-app, via email e come push, come
già fa «Tavolo eliminato». Valgono per chi partecipa e per i gestori delle iniziative scollegate. Per
la push, `EVENT_CANCELLED` e `FESTIVAL_CANCELLED` entrano in `SUPPORTED_TYPES` e in `_build_payload`,
senza nessun controllo di preferenza. L'email parte come spiegato nella sezione 4.

Ritocchi alle voci esistenti, che restano gli stessi campi:

- «Nuovo sfidante» diventa **«Nuovo giocatore»**: «Qualcuno si iscrive a un tavolo in cui giochi» (il
  segnale avvisa tutti i giocatori del tavolo, non solo l'autore come dice il testo di oggi).
- «Nuovo tavolo»: «Un'associazione che segui crea un tavolo, o vieni aggiunto alle nuove date di un
  tavolo», così si capisce che copre anche TABLES_ADDED.
- «Nuovo commento» diventa **«Nuovi commenti»**: «Un riepilogo dei commenti nei tavoli in cui giochi».

Le parole seguono `docs/ui-glossary.md`: Associazione, Evento, Manifestazione, Iniziativa (solo dentro
una manifestazione), partecipare, iscriversi (solo ai tavoli), «annullato/a».

## 4. Come partono le email

### Oggi

- **Sincrone**: `send_mail` (django-ses) dentro la richiesta, una chiamata per destinatario. Le usano
  tavolo eliminato, nuovo giocatore, inviti e richieste delle manifestazioni, documento firmato; il
  riepilogo dei commenti è un comando, ma manda una `send_mail` per persona. Con molti destinatari la
  richiesta resta bloccata a lungo.
- **In blocco**: `send_queued_notifications` (Heroku Scheduler, ogni 10 minuti) legge le
  `Notification` con `sent=False` e `is_read=False`. Prepara una voce `BulkEmailEntries` per
  destinatario, con i valori della persona, e chiama `send_bulk_email` di SES v2 con un template
  salvato su SES, 50 indirizzi per chiamata. I template li carica `setup_ses_template`: renderizza i
  template Django `emails/…` con i segnaposto Handlebars (`{{title}}`, `{{#if …}}`) e li ricrea su
  SES. Oggi i template sono due, `NewTableNotification` e `TablesAddedNotification`.

### Regola proposta

- **Soglia** `EMAIL_BULK_THRESHOLD` in `settings`: 10 (decisione 9). Conta i
  destinatari che riceverebbero davvero l'email, cioè con un indirizzo e con la preferenza accesa.
- **Un solo punto di invio**, per esempio `services/notification_emails.py: deliver(notifications)`.
  Si chiama con `transaction.on_commit` dopo aver creato le `Notification`:
  - fino alla soglia invia subito con `send_mail`, nella lingua di ciascuno (`preferred_language`),
    e mette `sent=True`;
  - sopra la soglia lascia `sent=False`, e al giro successivo `send_queued_notifications` le manda
    in blocco con SES.
- **Un solo template per tipo.** I file Django `emails/email_notification_<tipo>.html` e
  `_html.html` servono a tutti e due i percorsi: `send_mail` li riempie con i valori veri,
  `setup_ses_template` con i segnaposto, come già succede per il nuovo tavolo, e su SES ne esiste una
  copia per lingua (vedi «Lingua» sotto). Per ogni tipo nuovo servono:
  1. i due file del template;
  2. la sua voce in `setup_ses_template` (nome, oggetto, segnaposto, campi da escapare);
  3. un `_send_<tipo>` in `send_queued_notifications` che costruisce i valori di ogni persona,
     controlla la preferenza e chiama `_send_bulk`.

| Notifica | Destinatari tipici | Percorso | Template SES |
|---|---|---|---|
| Nuovo evento (`NEW_EVENT`) | i follower di più associazioni: decine o centinaia | quasi sempre in blocco | `NewEventNotification` |
| Evento annullato | chi partecipa e chi gioca ai tavoli: da pochi a centinaia | soglia | `EventCancelledNotification` |
| Manifestazione annullata, ai partecipanti e ai gestori delle iniziative | centinaia | soglia | `FestivalCancelledNotification` |
| Manifestazioni e iniziative (`FESTIVAL_LINK`) | da 1 a 5 gestori | sincrono (resta sotto la soglia) | nessuno; se serve, si aggiunge |
| Nuovo giocatore, tavolo eliminato | i giocatori di un tavolo, di solito meno di 10 | sincrono come oggi; per i tavoli grandi vale la soglia (lavoro successivo) | nessuno |

### Cose da sapere

- **Ritardo (decisione 10).** Sopra la soglia l'email parte al giro successivo del comando, quindi al
  massimo dopo 10 minuti. Un blocco che fallisce resta `sent=False` e viene riprovato da solo al giro
  dopo.
- **Già letta.** Il comando salta chi ha già letto la notifica in-app (`is_read`). Per l'annullamento
  va bene: chi l'ha letta lo sa già.
- **Lingua (decisione 11): un template SES per lingua.**
  - `setup_ses_template` crea `<Nome>_<lingua>` per ogni lingua di `settings.LANGUAGES` (per esempio
    `NewEventNotification_it` e `NewEventNotification_en`). Renderizza i file Django con
    `translation.override(lingua)`.
  - L'oggetto, che oggi è una stringa italiana fissa dentro il comando, diventa una stringa
    traducibile.
  - `send_queued_notifications` raggruppa i destinatari per `preferred_language` (se manca,
    `LANGUAGE_CODE`). Per ogni lingua attiva quella lingua per i valori calcolati (per esempio
    «3 sessioni») e chiama `_send_bulk` con il template di quella lingua.
  - La regola vale anche per i due template di oggi, `NewTableNotification` e
    `TablesAddedNotification`, così tutte le email in blocco arrivano nella lingua di ognuno. Dopo il
    passaggio, i vecchi template senza suffisso si possono cancellare da SES.
- **Rilascio.** Dopo il deploy bisogna lanciare `setup_ses_template` in produzione prima del primo
  invio in blocco, altrimenti SES risponde che il template non esiste. Va aggiornata la nota del
  Readme sul comando, e anche `docs/notifications.md`, che in parte è già superata (dice che i campi
  della classifica comandano delle email).
- **Push.** `send_push_notifications` non compare tra i job pianificati del Readme. Le push nuove
  partono solo se il comando gira: da verificare su Heroku.

## 5. La pagina proposta

### Struttura: argomenti per righe, canali per colonne (decisione 2)

Una sezione per argomento. Ogni riga dice *cosa* succede e ha a destra due interruttori, *Email* e
*Push*, sotto un'intestazione di colonna ripetuta in ogni sezione. Se un canale non esiste per quella
riga c'è un trattino (con «Non disponibile» per i lettori di schermo). Le notifiche che partono
sempre hanno una riga senza interruttori, con scritto «Sempre»: si sa che arrivano. Non c'è un
pulsante di salvataggio, perché ogni interruttore salva da solo (decisione 6).

```
← Notifiche
Preferenze di notifica                              ✓ Salvato
Scegli di cosa ti avvisiamo e come. Le trovi comunque tutte in Notifiche.

┌ Come ti avvisiamo ─────────────────────────────────────────┐
│ ✉  Email   a nome@esempio.com                                │
│ 🔔 Push    Attive su questo dispositivo                      │
└──────────────────────────────────────────────────────────────┘
  (senza email: riga in bg-warning-soft «Aggiungi un'email per
   riceverle anche lì» → Modifica profilo; colonna Email spenta)

Tavoli                                           Email    Push
┌──────────────────────────────────────────────────────────────┐
│ Nuovo tavolo                                      (●)     (●) │
│ Un'associazione che segui crea un tavolo, o…                  │
├──────────────────────────────────────────────────────────────┤
│ Nuovo giocatore                                   ( )     (●) │
│ Qualcuno si iscrive a un tavolo in cui giochi                 │
├──────────────────────────────────────────────────────────────┤
│ Nuovi commenti                                    (●)      —  │
│ Un riepilogo dei commenti nei tavoli in cui giochi            │
└──────────────────────────────────────────────────────────────┘

Eventi e manifestazioni                          Email    Push
┌──────────────────────────────────────────────────────────────┐
│ Nuovo evento                                      (●)     (●) │
│ Un'associazione che segui organizza, ospita o…                │
├──────────────────────────────────────────────────────────────┤
│ Evento o manifestazione annullati                    Sempre   │
│ Ti avvisiamo sempre, nell'app, via email e con le push        │
└──────────────────────────────────────────────────────────────┘

Gestione                        (solo gestori e organizzatori)
┌──────────────────────────────────────────────────────────────┐
│ Manifestazioni e iniziative                       (●)      —  │
│ Inviti, richieste e risposte tra manifestazioni ed eventi     │
└──────────────────────────────────────────────────────────────┘
```

### Salvataggio a ogni interruttore

- Al cambio di un interruttore, uno script vanilla invia **tutto il form** con `fetch` (`FormData`,
  `X-CSRFToken`, `X-Requested-With`), così il POST porta sempre il valore di ogni campo. Le richieste
  partono una alla volta, in ordine.
- La vista risponde `204` a una richiesta `fetch`, oppure `400` con gli errori; a un POST normale
  risponde con `messages.success` e il redirect.
- Accanto al titolo c'è una riga di stato con `aria-live="polite"`: «Salvato» in `text-success` per
  qualche secondo. Se il salvataggio non riesce, l'interruttore torna com'era e compare «Non siamo
  riusciti a salvare. Riprova.» in `text-danger`.
- Accendere una push salva la preferenza e chiede a questo browser di iscriversi
  (`ensurePushSubscription`, come oggi); lo stato del dispositivo compare in «Come ti avvisiamo».
- Senza JavaScript compare un pulsante «Salva preferenze» dentro `<noscript>` (`button`, primary):
  la pagina funziona anche così.

### Componenti

- **`components/switch_field.html` va reso riusabile, non riscritto.** Gli servono due parametri:
  `grouped` (senza bordo né arrotondamento, per stare nelle righe `divide-y divide-divider-soft` di
  una card `rounded-xl border border-divider bg-surface`) e un secondo campo opzionale, `field2`, per
  la colonna Push. Senza i parametri nuovi resta com'è, quindi i moduli degli eventi e delle
  manifestazioni non cambiano. Ogni interruttore ha un'etichetta nascosta «Nuovo tavolo – Email» per
  i lettori di schermo. La variante va aggiunta in `/dev/ui/` (`dev/_ui_gallery_items.html`) con il
  suo test.
- `back_link` («Notifiche») e il titolo come oggi.
- `icon` per busta, campanella e avviso, al posto degli SVG in linea.
- Colori solo con i token: `bg-warning-soft text-warning` per l'avviso (come
  `partials/_draft_note.html`), `text-success`, `text-danger`, `text-warning` e `text-content-muted`
  per gli stati.

### Vista e form

- Il `Viewer` decide le sezioni: «Gestione» compare se `viewer.managed_location_ids`,
  `viewer.manages_events` o `viewer.manages_festivals`. Il form toglie i campi delle sezioni che non
  mostra, così un POST non li azzera.
- I due `notification_leaderboard_*` escono dal form: con il salvataggio a ogni interruttore
  verrebbero azzerati al primo clic (decisione 8). I campi restano nel modello: non li legge nessuno.
- Il salvataggio vale sempre. Senza email i campi email sono `disabled=True`, e Django conserva il
  valore che avevano.

### Persone e cosa vede ognuna

| Persona | Cosa vede |
|---|---|
| Visitatore | `login_required`: passa dal login e torna qui. Nessuna modifica. |
| Nuovo (demo_nuovo) | Tavoli, Eventi e manifestazioni. Non segue nessuna associazione, quindi sotto «Nuovo tavolo» e «Nuovo evento» compare una riga attenuata: «Segui un'associazione per ricevere i suoi tavoli ed eventi», con il link ad Associazioni. Niente «Gestione». |
| Giocatore | Tavoli, Eventi e manifestazioni. Segue il Negozio e partecipa a un evento e a una giornata della manifestazione, quindi tutte le voci lo riguardano, compresa la riga «Sempre». Niente «Gestione». |
| Socio | Come il Giocatore. Le notifiche sulle proposte di evento arrivano con il lavoro successivo. |
| Gestore | Tutte e tre le sezioni. Sotto «Nuovo tavolo» c'è in più: «Nelle associazioni che gestisci con postazioni, anche ogni tavolo da assegnare». «Manifestazioni e iniziative» compare anche nella lista Notifiche. |
| Organizzatore | Tavoli, Eventi e manifestazioni, Gestione (le richieste delle iniziative alla Manifestazione Demo, ora anche in-app). |
| Amministratore | Come il Nuovo: l'email di pubblicazione va a `ADMIN_PERSONAL_EMAIL`, che non è una sua preferenza. |
| Chi non ha email (Telegram) | La riga di avviso in «Come ti avvisiamo» e la colonna Email spenta; le push si salvano. |

Per i test, in `seed_ui_personas` tutte le persone hanno le email spente (`ui_personas.py:130-134`).
Per vedere la riga «senza email» serve una persona senza indirizzo, oppure il test lo prepara da sé.

### 375 px

- Il titolo e la descrizione di ogni riga vanno a capo a sinistra; le due colonne restano fisse a
  destra (circa 110 px), quindi restano circa 200 px di testo e niente scorre di lato. Le
  intestazioni «Email» e «Push» sono allineate alle colonne, in `text-xs`.
- «Come ti avvisiamo» va su due righe impilate. L'indirizzo email è troncato (`truncate`).
- Il primo interruttore si vede senza scorrere. Senza pulsante, non c'è niente da tenere fisso in
  basso. Lo stato «Salvato» sta sotto il titolo, perché accanto non ci entra.

### Tema chiaro e scuro

Solo token: `bg-surface`, `bg-surface-alt` al passaggio, `bg-surface-input` per l'interruttore
spento e `bg-primary` per quello acceso (come `switch_field`), `border-divider`,
`divide-divider-soft`, `text-content` e `text-content-muted`, `bg-warning-soft` e `text-warning`,
`text-success` e `text-danger`. Spariscono amber, slate, green e red. Da controllare per ogni persona
nei due temi e alle due larghezze, come chiede la skill.

### Lavoro previsto (per quando la proposta è approvata)

1. **Modello**: `notification_new_event`, `push_notification_new_event`,
   `notification_festival_links`; i tipi `NEW_EVENT` e `FESTIVAL_LINK`; la migrazione.
2. **Email**: la soglia in `settings`, il servizio `deliver`, i tre template nuovi, uno per lingua come anche i due di oggi (file Django, voci in
   `setup_ses_template`, `_send_<tipo>` in `send_queued_notifications`), e l'aggiornamento di Readme
   e `docs/notifications.md`.
3. **Annullamenti**: email e push sempre, senza preferenza.
4. **`NEW_EVENT`**: creazione alla pubblicazione dell'evento, della manifestazione e all'ingresso di
   un'iniziativa, con una sola notifica per persona; poi email, push, e icona e link nella lista
   Notifiche.
5. **`FESTIVAL_LINK`**: notifica in-app, ed email solo con la preferenza accesa.
6. **Pagina**: `switch_field` con `grouped` e `field2`, più la sua voce in `/dev/ui/`; il template;
   il salvataggio a ogni interruttore; le correzioni di vista e form.
7. **Stringhe**: in inglese nel codice e in italiano nel `.po` (correggere anche «l'appè»), poi
   `makemessages` e `compilemessages`.
8. **Test** per persona: sezioni visibili, campi non mostrati che non si azzerano, salvataggio via
   `fetch` e senza JavaScript, utenti senza email. Test dei comandi: soglia, preferenze, chunk da 50,
   una sola notifica per persona. Poi tutta la suite con `--parallel auto`.
9. **Rilascio**: `setup_ses_template` in produzione prima del primo invio in blocco; controllare che
   `send_push_notifications` sia pianificato.

## 6. Decisioni

1. **Annullamento**: parte sempre, senza preferenza (in-app, email, push).
2. **Struttura**: righe per argomento, con le colonne Email e Push.
3. **Nuovo evento**: tutti, cioè gli eventi che un'associazione seguita organizza, ospita o
   sponsorizza e le manifestazioni a cui collabora.
4. **Manifestazioni e iniziative**: anche in-app.
5. **Notifiche che oggi non esistono** (modifica di date o luogo, promemoria del giorno prima,
   proposte di evento): in un lavoro successivo.
6. **Salvataggio**: a ogni interruttore.
7. **Email**: sopra la soglia di destinatari partono in blocco con SES e un template caricato su SES;
   sotto, restano sincrone.
8. **Classifica**: i due campi `notification_leaderboard_*` escono dal form, così nessun salvataggio
   li azzera. Restano nel modello, inutilizzati; le notifiche della classifica restano solo in-app.
9. **Soglia**: 10 destinatari, in `settings`.
10. **Tempi dell'invio in blocco**: al giro successivo di `send_queued_notifications`, entro 10 minuti.
11. **Lingua**: un template SES per lingua, anche per i due template di oggi.

Non restano domande aperte: la proposta è pronta per essere implementata.
