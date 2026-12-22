# UI glossary

One word for each concept in the Italian interface. The English msgids stay as they are, unless
they are ambiguous in English too; the URLs (`/locations/`, `/events/`, …) don't change.

## Concepts

| Concept (code) | Italian | Avoid | Notes |
|---|---|---|---|
| `Location` | **Associazione**, plural **Associazioni** | Location, locations, sede, luogo | The place registered on Board Gamers: association, game library, shop. |
| The viewer's locations (`viewer.my_locations`) | **Le associazioni che frequenti** | Le tue associazioni | Every tie: created, managed, member, pending, followed. The account page of the ones created or managed is «Associazioni che gestisci». |
| Menu entry and index of the locations | **Associazioni** | Dove giocare, Locations | The plain "Locations" msgid, as for the concept; the page title is "Game Locations". |
| Where an event takes place (`venue_*`) | **Luogo** | Associazione, when it is not a registered one | A registered location is «Associazione ospitante». |
| `organizer_location` | **Associazione organizzatrice** | | |
| `Network` (national networks) | **Rete nazionale**, plural **Reti nazionali** | Associazione nazionale | |
| Who runs an event or a festival | **Organizzatore** | Owner, creator | |
| `Location.creator` | **Titolare** | Owner | The titolare is one of the gestori. «Trasferisci la titolarità». **Proprietario** is the owner of a game in the ludoteca. |
| `Location.managers`, `Event.managers` | **Gestore**, plural **Gestori** | Manager, managers, admin | «Solo i gestori» covers the titolare too. |
| `Event.allowed_table_creators` | **Staff dei tavoli** | Admin tavoli, gestori dei tavoli, table creators | Volunteers, demonstrators, guest game masters: they create tables in an event and run their own. «Chi crea i tavoli» is the event's choice (`table_creation_permission`), «Chiunque» by default. |
| `Event.tables_mode` | **Tavoli dell'evento**: Li preparate voi, Li propongono i partecipanti, Nessun tavolo prenotabile | Tavoli aperti al pubblico (as a setting) | One choice in the event's data form over `table_booking_enabled` and `free_play`. |
| `Event.TABLE_CREATION_LOCATION` | **Come l'associazione** | Ereditato, predefinito | Who creates an event's tables, with the rule it gives now in brackets; any other choice is «Diverso per questo evento». |
| `Event.free_play` | **Gioco libero** | Serata libera, senza programma | The organizers prepare no tables, the participants propose them: the event leaves the reminder of events without tables («Scegli il gioco libero» from its empty «Tavoli»). An initiative of a festival without bookable tables nor library is «Gioco libero» too. |
| `Member` | **Socio** | Associato/a, membro | |
| `Membership` | **Adesione** | Membership, iscrizione | «Diventa socio», «Richiedi l’adesione», «Le mie adesioni», «Libro soci». |
| Joining a table | **Iscriversi**, **iscrizione** | | Only for tables, never for membership. |
| Attending an event or a festival | **Partecipare**, **partecipazione** | Iscriversi, registrarsi | «Partecipa», «Stai partecipando», «Modifica partecipazione», «Annulla partecipazione»; its days are **giornate**. |
| `LocationGame` (the games of a location) | **Ludoteca** | Libreria | «Ludoteca dell'associazione organizzatrice». As a kind of venue, write «ludoteca» only in prose. |
| `Event` | **Evento** | | An event of a location, also over several days. |
| `Festival` | **Manifestazione** | | Groups events of different organizers. |
| `Event.type` (the word its cards and rows show) | **Evento** (default), **Serata giochi**, **Ritrovo**, **Torneo** | | Only the label: pages and messages keep saying «evento». «Serata giochi» is feminine: «Annullata», «Passata». |
| `Festival.type` (the word its cards, rows and pages show) | **Manifestazione** (default), **Fiera**, **Convention** | | Only the label: pages and messages keep saying «manifestazione». All feminine. |
| An event inside a festival | **Iniziativa**, plural **Iniziative** | Evento | Only inside a festival: its bar, its page «Iniziative». Elsewhere, and on the event's own page, it stays **Evento**. |
| Home page | **Home** | Homepage | |
| The home section with tables and events together | **Attività** | Tavoli ed eventi, Appuntamenti | The same name as the menu entry of the search, where its «Vedi tutte» leads (`{% trans "Activities" context "navigation" %}`); «Le tue prossime attività» are the user's own. |
| Tables and events together, anywhere else | **Attività** | Tavoli, when events count too | What a location's followers see, the first steps, empty states, invitations, page descriptions: «Partecipa alla tua prima attività», «Le sue nuove attività compariranno nella tua home». **Tavolo** only where it is about tables alone (joining, seats, leaderboard, stations). |
| The Help page (`/guides/`) and its menu entry | **Aiuto** | Guide, Supporto, Centro assistenza | Guides, FAQ and the pages that explain a topic. A guide's back link says «Aiuto». |
| `HelpTopic` | **Argomento**, plural **Argomenti** | Categoria | What groups the guides and the FAQ: «Eventi», «Tavoli». |
| `cover` (the image of a location, table, event, festival) | **Copertina**, in forms «Immagine di copertina» | Cover | |

## States

| State | Italian |
|---|---|
| Draft | **Bozza** |
| Published | **Pubblicato** (feminine for a festival and a feminine type: «Pubblicata») |
| Cancelled (an event or a festival its organizers called off) | **Annullato** (feminine for a festival and a feminine type, such as «Serata giochi»: «Annullata»); the action is «Annulla l’evento», «Annulla la manifestazione», never «Elimina» |
| Past tables and events | **Passati** («Passate» for activities) |
| Upcoming | **In programma** |
| Open (a table with free seats) | **Aperto** |
| Full | **Completo** |

## Page titles

Views set only the page part of the title, in `meta.title`; `base.html` adds
« – Board-Gamers.com». Parts of a title are joined by an en dash: «Stazioni – Circolo Demo».
Pages built from a model (`as_meta()`) use its name. `test_ui_smoke` checks that the main
pages have their own title.

## Back links

The label of `{% back_link %}` names the page it leads to: «Gestione» for the management index
of a location or an event, the location or event name for its public page, «Associazioni» for
the index of the locations.

## Button labels

A button says in a few words what happens, in the glossary's words:

- An action is a verb and its object, without the article: «Registra prestito», «Annulla
  evento», «Aggiungi sponsor». The verb alone when the page makes the object clear: «Salva»,
  «Modifica».
- A button that leads to another page names that page, as a back link does («Tag», «Vedi pagina
  pubblica»), in the shortest form that is still clear there.
- It doesn't repeat what the page already says: in the «Ludoteca» its settings are «Impostazioni»,
  even if the page they lead to is titled «Impostazioni della ludoteca».
- About three words at most. What needs more goes on the page, next to the button, not on it.
