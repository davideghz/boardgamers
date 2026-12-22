# Permessi granulari per gestori e staff delle associazioni — piano

Obiettivo: superare il modello «tutto o niente» di `Location.is_manager` permettendo alle
associazioni di delegare compiti operativi allo **Staff** su singole aree (ludoteca, attività/spazi,
comunicazione/info, soci) senza esporre il Libro Soci (GDPR) né l'amministrazione dell'associazione,
e filtrando di conseguenza pannello, to-do e notifiche.

> Stato: **implementato** in 5 PR in stacking (Fase 1 [#221](https://github.com/davideghz/boardgamers/pull/221), Fase 2 [#223](https://github.com/davideghz/boardgamers/pull/223), Fase 3 [#226](https://github.com/davideghz/boardgamers/pull/226), Fase 4 [#227](https://github.com/davideghz/boardgamers/pull/227), Fase 5 su `feat/location-permissions-phase5`).
> Card Trello: [#229 — Permessi granulari per gestori e staff delle associazioni](https://trello.com/c/4bcoowRQ/229-permessi-granulari-per-gestori-e-staff-delle-associazioni)

---

## Scope

Dentro:

1. **Modello a 3 livelli sulla `Location`**:
   - **Titolare** (`Location.creator`): accesso completo + esclusiva sul trasferimento titolarità (non rimovibile).
   - **Gestore** (`is_full_manager=True`): accesso completo a tutte le 4 aree + permessi globali dell'associazione + gestione Team in **parità** con il Titolare (correggendo l'attuale incoerenza UI/backend).
   - **Staff** (`is_full_manager=False` + 1–4 aree combinabili):
     - `members` — **Soci e adesioni** *(GDPR)*: libro soci, approvazione/gestione adesioni, toggle apertura adesioni, moduli online, PDF firmati, export CSV.
     - `library` — **Ludoteca e prestiti**: catalogo giochi, tag, import BGG/CSV, export CSV giochi e prestiti, **impostazioni ludoteca** (pubblica/privata, prestiti, durata), registrazione prestiti e restituzioni.
     - `activities` — **Attività e spazi**: eventi dell'associazione (`Event.is_manager` delega qui), inviti a manifestazioni, gestione/moderazione tavoli e commenti, riepilogo tavoli, aree di gioco, postazioni, assegnazione postazioni, richieste layout esterni.
     - `info` — **Comunicazione e info**: dati e visibilità sede (nome, descrizione, indirizzo, copertina, orari, link social, sezioni pagina pubblica), affiliazioni reti nazionali, integrazioni (Telegram, Widget).
2. **To-do e notifiche filtrati per area**: Home, barra gestionale e email inviano a ciascuno solo ciò che riguarda le sue aree.
3. **Privacy sulla ricerca soci nei prestiti**: chi ha solo `library` cerca soci attivi per registrare un prestito senza vedere email né anagrafica sensibile.
4. **Nuova persona demo `staff`** in `seed_ui_personas`, lasciando `member` come socio puro.
5. **Migrazione 100% retrocompatibile**: tutti i `Location.managers` esistenti diventano Gestori completi.

Fuori:

- **Permessi granulari per-evento o su `Festival`**: gli eventi di una location delegano già a `organizer_location` (quindi ereditano automaticamente l'area `activities`), e `Event.allowed_table_creators` («Staff dei tavoli») copre i volontari del singolo evento; `Event.managers` resta solo per i vecchi eventi legacy; le `Festival` non hanno libro soci né ludoteca propria.
- **Permessi atomici per singola azione** (es. «solo lettura soci» o «solo prestiti senza modifica catalogo»): si resta volutamente sulle 4 aree per mantenere semplice il modello mentale e la UI.

---

## Stato attuale del codice

- Controllo unico `Location.is_manager(user_profile)` ([webapp/models.py](../webapp/models.py)): vero per `creator` o presenza in `Location.managers` (M2M semplice).
- Unica esclusiva del Titolare: `TransferOwnershipView` ([webapp/views/location_views.py](../webapp/views/location_views.py)).
- Incoerenza sul Team: [location_manage_managers.html](../webapp/templates/locations/location_manage_managers.html) passa `can_remove=is_owner`, ma `RemoveLocationManagerView` e `AddLocationManagerView` controllano solo `location.is_manager`.
- `Event.is_manager(user_profile)` ([webapp/models.py](../webapp/models.py)): se `organizer_location_id` è valorizzato, delega direttamente a `organizer_location.is_manager`.
- `Viewer._ties` ([webapp/services/viewer.py](../webapp/services/viewer.py)): carica in una sola query le relazioni utente-location (`created`, `managed`, `member`, `pending`, `followed`, `event_creation`).
- `manager_todo(location_ids)` ([webapp/services/manager_todo.py](../webapp/services/manager_todo.py)): restituisce tutti i 6 tipi di to-do (`membership_requests`, `overdue_loans`, `layout_requests`, `festival_invitations`, `draft_events`, `events_without_tables`) a tutti i gestori.
- Notifiche: `_location_managers()` in [webapp/services/memberships.py](../webapp/services/memberships.py), `_notify_managers()` in [webapp/services/member_documents.py](../webapp/services/member_documents.py) e [webapp/services/festivals.py](../webapp/services/festivals.py) notificano indistintamente tutti i gestori.
- `member_search_view` ([webapp/api/search_views.py](../webapp/api/search_views.py)): esposto a `is_manager`, restituisce `member.email` come `subtitle` quando il socio non ha un account collegato.
- Merge account: [webapp/services/profile_merge.py](../webapp/services/profile_merge.py) copia `Location.managers.through`.
- Ultima migrazione al momento della stesura: `0143_member_constraints_and_onboarding_models`.

---

## Matrice permessi target

| Sezione / Azione | Titolare | Gestore | Staff `members` | Staff `library` | Staff `activities` | Staff `info` |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| Trasferisci titolarità | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Team (aggiungi/modifica/rimuovi gestori e staff) | ✅ | ✅ *(no Titolare)* | ❌ | ❌ | ❌ | ❌ |
| Permessi location (chi crea/partecipa tavoli ed eventi) | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| Libro soci, adesioni, moduli firmati, CSV | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ |
| Ludoteca, tag, impostazioni ludoteca, prestiti, CSV | ✅ | ✅ | ❌ | ✅ | ❌ | ❌ |
| Eventi, inviti fiere, tavoli, moderazione, spazi/postazioni | ✅ | ✅ | ❌ | ❌ | ✅ | ❌ |
| Info sede, copertina, orari, reti nazionali, Telegram, Widget | ✅ | ✅ | ❌ | ❌ | ❌ | ✅ |
| Pannello gestione (solo sezioni autorizzate) e `?as=visitor` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| Bypass `members_only` / `managers_only` su tavoli ed eventi | ✅ | ✅ | ❌ | ❌ | ✅ | ❌ |

---

## Fase 1 — Modello dati, migrazione retrocompatibile e API permessi

Obiettivo: introdurre il modello dati e l'API dei permessi senza cambiare ancora il comportamento visibile (tutti i gestori esistenti continuano ad avere accesso completo).

### 1.1 Modello `LocationManager` e `LocationPerm` (`webapp/models.py`)

Introdurre una classe di costanti/enum `LocationPerm`:

```python
class LocationPerm(models.TextChoices):
    ADMIN = 'admin', _('Full management')
    MEMBERS = 'members', _('Members and memberships')
    LIBRARY = 'library', _('Game library and loans')
    ACTIVITIES = 'activities', _('Activities and spaces')
    INFO = 'info', _('Communication and info')
```

Creare il through-model `LocationManager(DateTimeModel)` per `Location.managers`:

```python
class LocationManager(DateTimeModel):
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='manager_roles')
    user_profile = models.ForeignKey('UserProfile', on_delete=models.CASCADE, related_name='location_roles')
    is_full_manager = models.BooleanField(default=True)
    can_manage_members = models.BooleanField(default=False)
    can_manage_library = models.BooleanField(default=False)
    can_manage_activities = models.BooleanField(default=False)
    can_manage_info = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['location', 'user_profile'],
                name='unique_location_manager_per_profile',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(is_full_manager=True)
                    | models.Q(can_manage_members=True)
                    | models.Q(can_manage_library=True)
                    | models.Q(can_manage_activities=True)
                    | models.Q(can_manage_info=True)
                ),
                name='location_manager_requires_at_least_one_scope',
            ),
        ]
```

> Nota migrazione: in Django non si può aggiungere `through=` direttamente a una M2M auto-generata senza perdere dati. Strategia sicura in 3 step nella stessa serie di migrazioni:
> 1. Creare il modello `LocationManager` (nuova tabella) + migrazione dati che copia ogni `(location_id, userprofile_id)` dalla vecchia M2M con `is_full_manager=True` (saltando eventuali righe duplicate del `creator`).
> 2. Rimuovere il vecchio campo M2M `managers` e ridefinirlo con `through='LocationManager'` (oppure usare `SeparateDatabaseAndState` se si vuole riusare lo stesso nome di campo in modo pulito).
> 3. Verificare con test che `location.managers.all()` continui a funzionare per compatibilità durante la transizione.

### 1.2 Metodi su `Location` ed `Event`

Su `Location`:
- `Location.has_permission(self, user_profile, perm)`:
  - `False` se `user_profile` è `None`.
  - `True` se `self.creator_id == user_profile.pk`.
  - Altrimenti controlla `LocationManager`: `is_full_manager=True` soddisfa ogni `perm` (incluso `ADMIN`); per `MEMBERS` / `LIBRARY` / `ACTIVITIES` / `INFO` controlla il rispettivo flag.
- `Location.has_any_management_access(self, user_profile)`: `True` per `creator` o qualsiasi riga in `LocationManager`.
- `Location.scopes_for(self, user_profile) -> frozenset[str]`: restituisce l'insieme dei `LocationPerm` posseduti.
- `Location.role_for(self, user_profile) -> str | None`: `'creator'`, `'manager'` (se `is_full_manager`), `'staff'` (se solo aree parziali), o `None`.
- `Location.managers_with_permission(self, perm)`: helper queryset/lista che restituisce `creator` + utenti con `is_full_manager=True` o il flag di `perm` (con `select_related('user')`), da usare per notifiche e badge.
- `Location.is_manager(self, user_profile)`: in Fase 1 resta compatibile, poi in Fase 3 viene sostituito esplicitamente da `has_permission(..., perm)` / `has_any_management_access(...)` in ogni chiamante così nessun punto resti ambiguo.

Su `Event`:
- `Event.is_manager(self, user_profile)`: quando `organizer_location_id` è presente, chiama `self.organizer_location.has_permission(user_profile, LocationPerm.ACTIVITIES)`.
- `Event.objects.managed_by(profile)`: aggiornare la query corrispondente perché includa `is_full_manager=True` o `can_manage_activities=True`.

### 1.3 Admin e Merge profili

- `webapp/admin.py`: sostituire il widget M2M di `Location.managers` con un `TabularInline` su `LocationManager`.
- `webapp/services/profile_merge.py`: sostituire la gestione generica di `Location.managers.through` con un helper `_merge_location_roles(keeper, duplicate)` che, se entrambi hanno una riga sulla stessa location, fa l'**OR logico** di `is_full_manager` e dei 4 flag (e rimuove la riga se `keeper` è già `location.creator`).

---

## Fase 2 — `Viewer`, regole di accesso, `manager_todo` e notifiche

Obiettivo: portare gli ambiti in `Viewer` (mantenendo 1 sola query per request), aggiornare le regole di accesso a tavoli/eventi e filtrare to-do e notifiche.

### 2.1 `Viewer` (`webapp/services/viewer.py`)

- In `_ties`: sostituire il semplice `Exists(Location.managers.through...)` con una query leggera su `LocationManager.objects.filter(user_profile=profile)` (unita a `Location` dove `creator=profile`, membro, pending, follower), popolando:
  - `managed_scopes: dict[int, frozenset[str]]` (per il `creator` o `is_full_manager=True`: tutti gli scope incluso `ADMIN`; per lo Staff: solo i flag attivi).
  - `full_managed_location_ids`: `creator` o `ADMIN` in `managed_scopes`.
  - `managed_location_ids`: tutte le location con almeno 1 scope (chi accede al pannello).
  - `staff_location_ids`: `managed_location_ids - full_managed_location_ids`.
  - `event_creation`: chi ha `ACTIVITIES` in `managed_scopes`, oppure socio dove `event_creation_permission == PERM_MEMBERS_ONLY`.
- `Viewer.has_location_permission(location, perm)` e `Viewer.location_scopes(location)`: letture O(1) senza query aggiuntive.
- `Viewer.my_locations`: ordinamento ruoli `['creator', 'manager', 'staff', 'member', 'pending', 'follower']`.
- `Viewer.sees_as_visitor`: attivo per chiunque abbia `managed_location_ids` (anche lo Staff può verificare come appare la pagina pubblica).
- `Viewer._access` e `Location._access` / `table_creation_locations` / `event_creation_locations`:
  - Il bypass di `members_only` / `managers_only` per tavoli ed eventi vale **solo** se l'utente ha `LocationPerm.ACTIVITIES` (Titolare, Gestore, Staff `Attività`).
  - Lo Staff senza `ACTIVITIES` (es. solo `Ludoteca` o `Info`) usa normalmente il proprio stato `Membership` per tavoli ed eventi.

### 2.2 `manager_todo` (`webapp/services/manager_todo.py`)

Mappa esplicita `TODO_REQUIRED_PERM`:
- `MEMBERSHIP_REQUESTS` → `LocationPerm.MEMBERS`
- `OVERDUE_LOANS` → `LocationPerm.LIBRARY`
- `LAYOUT_REQUESTS` → `LocationPerm.ACTIVITIES`
- `FESTIVAL_INVITATIONS` → `LocationPerm.ACTIVITIES`
- `DRAFT_EVENTS` → `LocationPerm.ACTIVITIES`
- `EVENTS_WITHOUT_TABLES` → `LocationPerm.ACTIVITIES`

`manager_todo(location_scopes)` accetta `{location_id: scopes}` (o un helper retrocompatibile se chiamato per una singola location) e calcola/emette solo i `TodoItem` il cui permesso è presente in `scopes`.

### 2.3 Notifiche mirate

Sostituire `_location_managers()` nei 3 punti di invio con `location.managers_with_permission(...)`:
- `webapp/services/memberships.py` (`notify_membership_request`) → `LocationPerm.MEMBERS`
- `webapp/services/member_documents.py` (`_notify_managers`) → `LocationPerm.MEMBERS`
- `webapp/services/festivals.py` (inviti e link request verso la location) → `LocationPerm.ACTIVITIES`

---

## Fase 3 — Enforcement su tutte le view, API e servizi

Obiettivo: sostituire ogni check `location.is_manager(...)` con il permesso esatto dell'area corrispondente.

### 3.1 Helper di autorizzazione

Introdurre helper compatto in `webapp/views/location_views.py` (o `webapp/views/permissions.py`):

```python
def require_location_permission(request, location, perm):
    if not location.has_permission(request.user.user_profile, perm):
        raise PermissionDenied
```

### 3.2 Mappatura completa delle view e dei servizi

1. **Solo Titolare** (`location.creator_id == profile.pk`):
   - `TransferOwnershipView`
2. **`LocationPerm.ADMIN`** (Titolare + Gestori completi):
   - `LocationManagePermissionsView`
   - `LocationManageManagersView`
   - `AddLocationManagerView` (accetta scelta ruolo `full` vs `staff` + checkbox delle 4 aree)
   - `EditLocationManagerView` *(nuova)*: modifica ruolo/aree di un Gestore o Staff esistente (mai del Titolare)
   - `RemoveLocationManagerView` (parità Titolare e Gestore; resta vietata la rimozione del Titolare)
3. **`LocationPerm.MEMBERS`**:
   - `LocationManageMembersView`, `ToggleMembershipView`, `MemberDetailEditView`, `AddMemberView`, `ApproveMembershipView`, `EditMembershipView`, `AddMembershipView`, `DeleteMembershipView`, `DownloadMembersCSVView`
   - `LocationManageMembershipDocumentsView`, `MembershipDocumentActionView`
   - Tutte le view gestionali in `webapp/views/member_document_views.py` (`_managed_location`)
4. **`LocationPerm.LIBRARY`**:
   - `LocationManageGamesView`, `LocationGamesTransferView`, `LocationLibrarySettingsView`, `LocationGameTagsView`, `AddLocationGameView`, `LocationGameDetailView`, import BGG/CSV, batch import, CRUD/reorder tag, `LocationGameArchiveView`, `DeleteLocationGameView`, `DownloadGamesCSVView`
   - `LocationGamesView` (visibilità ludoteca privata e bottone «Gestisci»)
   - Tutte le view in `webapp/views/game_loan_views.py` e controlli in `webapp/services/game_loans.py` (`create_game_loan`, `return_game_loan`)
   - **Privacy su `member_search_view`** (`webapp/api/search_views.py`):
     - Accessibile se `has_permission(MEMBERS)` **oppure** `has_permission(LIBRARY)`.
     - Se l'utente ha **solo** `LIBRARY` (senza `MEMBERS`):
       - forza il filtro sui soli soci attivi (`active_members(location)`) o comunque esclude qualsiasi dato anagrafico extra;
       - `subtitle` restituisce `profile.nickname if profile else ''` (mai `member.email`!).
5. **`LocationPerm.ACTIVITIES`**:
   - `Event.is_manager` e tutte le view in `webapp/views/event_views.py`, `services/cancellation.py`, `services/duplication.py`, `services/event_attendance.py`, `services/event_games.py`
   - `webapp/services/tables.py`: `is_table_host`, `can_manage_roster`, `can_moderate_comments`, `comment_badges` (mostrare badge `manager` o `staff` coerente)
   - `webapp/views/decorators.py`: `only_author_or_admin_can_edit`
   - `webapp/forms.py`: selezione postazioni (`PhysicalTable`) visibili solo a chi gestisce gli spazi (`ACTIVITIES`)
   - `LocationLayoutOwner` (`PlayArea`, `PhysicalTable`, reorder/delete/edit), `LocationManageStationAssignmentView`, `LocationVenueLayoutRequestsView`, `LocationVenueLayoutDecisionView`, `Event.can_manage_venue_layout`
   - `LocationFestivalInvitationsView`, `LocationFestivalInvitationDecisionView`
   - `LocationManageTableSummaryView`, `LocationCalendarView` (azioni gestionali)
   - `webapp/api/search_views.py`: ricerca per staff/eventi della location
6. **`LocationPerm.INFO`**:
   - `LocationManageDataView`, `LocationUpdateView`
   - `LocationManageNetworksView`, `LocationRemoveNetworkView`
   - `LocationManageTelegramView`, `DisconnectTelegramGroupView`, `webapp/api/telegram_views.py`
   - `LocationManageWidgetView`
7. **Accesso generico al pannello** (`has_any_management_access`):
   - `LocationManageIndexView`

---

## Fase 4 — UI, Team, Glossario e pagine pubbliche (regole `ui-change`)

Obiettivo: rendere chiara, semplice e senza rumore l'esperienza sia per chi configura il team sia per lo Staff.

### 4.1 Glossario (`docs/ui-glossary.md`)

Aggiungere la voce:
- **Staff** (`LocationManager` con `is_full_manager=False`): collaboratori dell'associazione con accesso a una o più aree (`Soci e adesioni`, `Ludoteca e prestiti`, `Attività e spazi`, `Comunicazione e info`). Distinto da **Staff dei tavoli** (`Event.allowed_table_creators`), che riguarda solo la creazione dei propri tavoli in un singolo evento.

### 4.2 Pannello di gestione (`location_manage_index.html`)

Passare dal context `scopes` (o booleani `can_admin`, `can_members`, `can_library`, `can_activities`, `can_info`) e mostrare **solo** le sezioni e i tile a cui l'utente ha accesso:
- **In attesa di te**: solo i `todo_card` delle aree possedute.
- **Dati e visibilità**:
  - «Info associazione» e «Affiliazioni nazionali» → `can_info`
  - «Permessi» → `can_admin`
  - *(la sezione appare se `can_info or can_admin`)*
- **Attività** e **Spazi** → `can_activities`
- **Persone**:
  - «Soci» e «Moduli di adesione» → `can_members`
  - «Gestori e staff» → `can_admin`
  - *(la sezione appare se `can_members or can_admin`)*
- **Ludoteca** → `can_library`
- **Integrazioni** (Telegram, Widget) → `can_info`

### 4.3 Pagina Team (`location_manage_managers.html` e `partials/_team.html`)

- Titolo pagina/tile: **Gestori e staff** (o mantenere «Gestori» sul tile e «Gestori e staff» nella pagina, da rifinire con il glossario).
- `can_remove=True` sia per il Titolare sia per i Gestori completi (rimozione bloccata solo sul Titolare).
- **Lista del Team**:
  - Riga Titolare: badge `Titolare`.
  - Riga Gestore completo: badge `Gestore` + azione «Modifica» (per passare a Staff) + `×` (con `confirm_dialog`).
  - Riga Staff: badge `Staff` + pill compatte delle aree assegnate (`Soci`, `Ludoteca`, `Attività`, `Info`) + azione «Modifica» + `×` (con `confirm_dialog`).
- **Form «Aggiungi al team»** (e form «Modifica permessi»):
  - Picker utente (`UserPickerWidget`).
  - Scelta radio (stile pill/card coerente con `location_manage_permissions.html`):
    - `(•) Gestore completo` — *Accesso a tutte le aree, ai permessi e alla gestione del team.*
    - `( ) Staff (solo alcune aree)` — mostra i 4 checkbox:
      - `[ ] Soci e adesioni` — *Libro soci, approvazione richieste e moduli firmati (include dati personali).*
      - `[ ] Ludoteca e prestiti` — *Catalogo giochi, impostazioni ludoteca, prestiti e restituzioni.*
      - `[ ] Attività e spazi` — *Eventi, tavoli, sale, postazioni e inviti a manifestazioni.*
      - `[ ] Comunicazione e info` — *Scheda associazione, copertina, reti nazionali, Telegram e widget.*
  - Validazione lato form e lato modello: se «Staff», almeno 1 area obbligatoria (con `error_summary` + `field_errors`).
  - *Nota riuso*: verificare se estendere `partials/_team.html` con un blocco opzionale o tenere `_team.html` snello per `Event`/`Festival` e usare un partial dedicato/esteso per `Location` senza duplicare la markup base.

### 4.4 Pagina pubblica della location, Home e Account

- `locations/_location_actions.html`:
  - Se `can_manage_any`: mostra il pulsante «Gestisci associazione».
  - **Miglioria importante per lo Staff**: se l'utente è Staff (non Gestore completo) e `location.enable_membership` è attivo, **mostrare comunque** lo stato della sua adesione («La mia adesione» / «Adesione in attesa» / «Richiedi l'adesione») se non bypassa `members_only`, così un volontario di ludoteca o comunicazione non resta bloccato senza pulsante di adesione!
- `locations/_manager_bar.html`:
  - Visibile a Titolare, Gestore e Staff (con testo adattato: «Gestisci questa associazione» per Titolare/Gestore, «Fai parte dello staff» per Staff), `location_todo` già filtrato e link «Vedi come un visitatore».
- `components/location_row.html`, `components/my_locations.html`, `accounts/account_locations.html`, `custom_tags.py`:
  - Supportare il ruolo `'staff'` (nota «Staff» e icona ingranaggio verso il pannello di gestione).
  - In `Account › Associazioni che gestisci` includere anche le location in cui l'utente è Staff (con nota «Staff»).

---

## Fase 5 — Personas demo, test completi e traduzioni

### 5.1 Nuova persona demo `staff` (`webapp/services/ui_personas.py`)

Aggiungere `staff` (`demo_staff`, `staff@ui-demo.example.com`) a `PERSONAS` e `seed_ui_personas`:
- **Al Circolo Demo**: socio attivo + **Staff (`Ludoteca`)**. Ha almeno un prestito scaduto (`overdue_loans`) da vedere nei propri to-do, mentre **non** vede la richiesta di adesione pendente di `player` (`membership_requests`) né il Libro Soci.
- **Al Negozio Demo**: **Staff (`Attività`, `Info`)**. Gestisce gli eventi e le postazioni del Negozio e la scheda/Telegram, ma **non** accede a Permessi né a Team.
- `member` (`demo_socio`) resta invariato come socio puro senza privilegi di location.
- Aggiornare `.claude/skills/ui-change/SKILL.md` e `/dev/personas/` con la nuova persona.

### 5.2 Test automatizzati

1. **Matrice di autorizzazione** (nuovo `webapp/tests/test_location_staff_permissions.py`):
   - Per ogni endpoint gestionale (ADMIN, MEMBERS, LIBRARY, ACTIVITIES, INFO, TransferOwnership) verificare 200 vs 403 per tutti i profili (Titolare, Gestore, Staff per ciascuna singola area, Socio, Visitatore).
   - Verificare `member_search_view`: Staff `LIBRARY` trova soci attivi senza campo email nel `subtitle`; Staff `ACTIVITIES` / `INFO` ricevono 403; Staff `MEMBERS` vede tutto.
   - Verificare parità Titolare/Gestore su aggiunta, modifica permessi e rimozione di altri Gestori e Staff, e blocco assoluto sulla rimozione del Titolare o sul trasferimento titolarità da parte di un Gestore.
   - Verificare constraint DB: impossibile salvare `LocationManager` senza `is_full_manager` e senza nessuna delle 4 aree.
2. **To-do e notifiche**:
   - `manager_todo` restituisce a ogni ruolo solo i contatori delle proprie aree.
   - `notify_membership_request` e `_notify_managers` (documento firmato) notificano solo Titolare, Gestori e Staff `MEMBERS`.
   - Inviti a manifestazioni notificano solo Titolare, Gestori e Staff `ACTIVITIES`.
3. **Accesso a tavoli/eventi e merge account**:
   - Staff `ACTIVITIES` bypassa `members_only`/`managers_only`; Staff `LIBRARY` (non socio) viene bloccato su tavoli `members_only` con il messaggio corretto.
   - `merge_accounts` unisce i flag di `LocationManager` in OR logico senza errori di unicità.
4. **Test UI per persona**:
   - Aggiornare `test_ui_smoke.py`, `test_action_bar.py`, `test_home_modules.py`, `test_location_management.py`, `test_location_page_ctas.py`, `test_viewer.py`.
5. **Verifica completa**:
   - `python manage.py test webapp.tests --parallel auto`
   - `python manage.py makemessages -l it --no-location -i "venv/*" -i ".venv/*"` → traduzione in `django.po` → `compilemessages`.
   - Controllo visuale su `/dev/personas/` (desktop e 375 px, light e dark mode) come `manager`, `staff`, `member`, `player`.
