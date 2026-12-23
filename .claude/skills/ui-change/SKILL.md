---
name: ui-change
description: Rules and checks for every change to the Board Gamers interface. Use it before touching anything a user sees (templates, template tags, components, inline CSS/JS, user-facing strings, or view context that changes what a page shows or which actions it offers), and follow its verification steps before calling the change done.
---

# Changing the interface

Every change a user can see follows this skill. It sits on top of the Frontend and Translations
sections of `CONTRIBUTING.md` and the words in `docs/ui-glossary.md`: read those too, they win
on anything they cover.

## 1. Start from the personas

Each page is seen by several audiences, and each must get the right actions, never an invite that
is already satisfied or impossible. Before writing code, list which of these personas the change
touches and what each should see and be able to do afterwards.

| Persona | Demo user (`<persona>@ui-demo.example.com`) | Who they are in the demo data |
|---|---|---|
| Visitor | none (anonymous) | Sees what is public; every action goes through the login. |
| Newcomer | `newcomer`, demo_nuovo | Signed up, city set, no ties: follows nothing, member of nothing. |
| Player | `player`, demo_giocatore | Follows the Negozio, plays two tables, attends an event and a festival day, membership pending at the Circolo. |
| Member | `member`, demo_socio | Active member of Circolo and Associazione, created a members-only table, attends the evenings, proposed a draft event. |
| Staff | `staff`, demo_staff | Active member and library staff at the Circolo; activities and info staff at the Negozio (no member registry, permissions or team access). Signed up without first and last name: the Circolo's members see its registry's. |
| Manager | `manager`, demo_gestore | Manages the Negozio, created Circolo and Associazione; author of most demo tables and events. |
| Organizer | `organizer`, demo_organizzatore | Runs the Manifestazione Demo only: no location, table or membership. |
| Administrator | `admin`, demo_amministratore | Staff and superuser, with no ties: the Django admin, approves festivals, manages any event or table (not the locations). |

Everyone lives in Milano, as do the three locations; the Negozio belongs to the national network
«Federazione Demo», Circolo and Associazione to «Rete Ludica Demo». The events cover both pages
of an event: at the Negozio, «Evento Demo» with bookable tables (in the shop's two rooms and three
stations, with two categories: its program has filters and a grid; the Member in its table staff) and «Pomeriggio Demo», one
afternoon open to everyone without them (with the defaults of a new event: the shop's tables and
games); at the Associazione, the members-only «Serata Demo» evenings, without tables; at the fair,
the two events of the «Manifestazione Demo» (the shop's stand with spaces of its own, two pavilions and
three stations, three categories and a table with neither, on both days). The command also draws images (`seed_ui_personas(images=True)`):
a logo for each network and a cover for the Negozio and the Circolo, none for the Associazione, so
the event cards and pages show both an organizer with an image and one without. Tests seed without
images, or with a temporary `MEDIA_ROOT` (`test_ui_personas_images.py`).

The data comes from `webapp/services/ui_personas.py` (`seed_ui_personas`), on a DEBUG database:
`python manage.py seed_ui_personas` (`--reset` to recreate it). On the running demo, `/dev/personas/`
(DEBUG only, listed with the other developer pages at `/dev/`) signs in as any persona with one click, or out as a visitor.
The password is the `PASSWORD` constant there: never paste it in chat, commits or PRs. If the change needs a situation the demo
data lacks, extend `seed_ui_personas` rather than building it by hand.

Rules that hold for every persona:

- Each one finds their own things: what they play, attend, organize, propose or manage shows
  up in Home ("Le tue prossime attività") and in My activities, drafts included for who made them.
  Both read `webapp/services/my_activities.py`: change what counts as "mine" there, never in one
  of the two pages.
- No invite that makes no sense for the viewer: a manager is not asked to join their own location
  (following stays offered: it brings the new-table notifications), a member is not asked to become
  one, a visitor's action (join, follow, attend) leads to the login and back, and nothing is
  offered to create (no "+ Crea", no «Crea un tavolo qui»): that needs an account first.
- When an action is not allowed, say why (sign in, members only, membership pending, managers
  only) instead of hiding it silently.

## 2. Use what exists

Look at `/dev/ui/` (DEBUG only: every component in both themes) before writing markup. New markup
for something a component already does is a bug.

The same holds for whole sections and pages, and for the view code behind them: before building
one, look for the page that already shows the same thing for a sibling object (an event and a
festival, a location and an event, a card and a row) and reuse it. When it is not reusable as it
is, make it so first (a partial with a few parameters, a function the two views call) and then use
it in both places: never a second version that looks or works differently. A shared partial takes
its styles with it (`base.html`), never in the `{% block style %}` of the page it came from. Write
the least code that does the job. Examples: the hero (`partials/_hero.html`), «Tavoli» (`events/_event_tables.html`, `tables_section`) and the
program (`events/_program.html`, `program_context`, `program_grid`) serve both an event and a
festival, as the library (`events/_event_library.html`, `events/_library.html`,
`library_context`); card and row share `appointment_body.html`.

**Components** (`webapp/templates/components/`, tags in `webapp/templatetags/custom_tags.py`):

| Need | Use |
|---|---|
| Page title, count, state, main action, back link | `page_header` (`status` for a setting that lasts), `back_link` (its label names the destination). Seldom used tools (imports, exports) get a page of their own linked from the list, not a menu (e.g. `location_manage_games_transfer.html`, `location_manage_members_transfer.html`) |
| From a section's first items to all of them («Vedi tutti →») | `see_all`, always under the section after its items, never by the title (`feminine`, `aria_label`, the toggle's `tabs`) |
| A management page's state | It depends on how long it lasts. A state waiting for an action (a draft to publish, a cancelled event to restore) is a box on top: icon, the state as its title, one line on what it means, the action on the right (`partials/_publication_box.html`, an event's and a festival's panel). A setting that lasts (a library public or private) is a `status_badge` by the title (`page_header`'s `status`), changed in its settings, with a `subtitle` only when something keeps it from working. Never a loose line of text under the title |
| Buttons | `button` (primary, secondary, danger, on_dark for a banner; two sizes; `tone` danger or link for a secondary one; `target` for a new tab, `dialog` to open one): never a button's classes by hand. Its label follows «Button labels» in `docs/ui-glossary.md`: a verb and its object, or the page it leads to, about three words, not repeating the page. In a row of buttons the most used comes first, on the left, and the rarest last: in a library's row «Impostazioni» first, its public page last |
| States, types, roles | One way each, words of the glossary. The viewer's own tie in a list (Titolare, Gestore, Socio, Adesione in attesa, Seguita, Organizzatore, Sei iscritto, Stai partecipando): a note by the title, `note` / `location_tie` (`components/note.html`), as in `appointment_body`. The state of a thing (Bozza, Attiva, In attesa, Scaduta, Rifiutata): `status_badge`. Another person's role (the team, a comment's author): `role_badge`. The type: `type_badge` (outlined). Other labels: `badge`. Never a pill written by hand |
| A row in any list of tables, events, festivals | `appointment_row` |
| A card with a cover (home, location page) | `table_card`, `event_card` (`tags/activity_card.html`); `festival_card` (`tags/festival_feature_card.html`, its page's band) |
| "Your locations" (home, locations index) | `viewer.my_locations` rendered by `components/my_locations.html`: one list, one meaning, with the role |
| A location as a row (the viewer's locations, Account › Associazioni che gestisci, a table's page, choosing where to create a table, a form's context, an event's «Organizzato da» and sponsors, a festival's «Sponsor» and «In collaborazione con», a game's «Dove si gioca») | `components/location_row.html`: cover, name, the city as the second line, always; with `role` the tie as a note and the gear for who manages; `url` for another destination, `plain` when it is no link; on the right `aside` (a count) or `remove_url` (a × for the page's `.js-remove` script). A festival's sponsor is one too: `logo` a wider image that fits its logo, `sponsored` its website in a new tab (`Sponsor.link`, `Sponsor.city`). The cards of the locations list stay `location_card` |
| Nothing to show | `empty_state`, with `access` when the reason is a permission, `compact` when nothing is a normal state |
| Detail page actions | `action_bar`: Edit straight to the data form, Manage (a table: «Giocatori», `manage_label` and `manage_icon`), More (Duplicate, Share). A table and a location have Share by the back link (`partials/_share_by_back_link.html`), at the right, on phones its icon alone |
| Copies on new dates (a table's, an event's duplicate page) | `partials/_duplicate_dates.html` (the recurrence, `kind`), `partials/_duplicate_details.html` (the summary until «Modifica dettagli»), `DuplicateDatesForm`, `services/duplication.py` |
| Creating things | `create_menu` ("+ Crea"), only with the entries the viewer may use; not for visitors, who can create nothing without signing in |
| Management panels | `todo_card` for what waits for an answer, `manage_tile` for the tools: one page each, the tile saying its state («7 giochi», «Pubblica · prestiti attivi»). An area with pages of its own (a library) has one tile, to the page where its management starts, which links the others; each of those comes back to it. The settings of an area are a page, never a switch at the top of a list |
| "You're in" / "You're attending" | `participation_status`; `joined_dialog` after joining |
| Confirming a POST | `confirm_dialog` (a `<dialog>`); never `confirm()` |
| Form errors | `error_summary` at the top (no focus ring on the `tabindex="-1"` container; field label underlined, message plain, with `exclamation` icon) and `field_errors` by each field (aria-describedby, aria-invalid) |
| A description (location, event, festival) | `partials/_about.html`: three lines and «Espandi» when long, first in the main column |
| A yes/no setting in a form | `components/switch_field.html`: title, what on and off do, the switch (the field's label and help text by default) |
| Choosing the days to attend | `components/attend_days_dialog.html` (an event's and a festival's) |
| Icons | `icon` / `components/icon.html` (inline SVG, Heroicons style); add new ones there |
| Any image a page edits (covers, logos) | `partials/_cover_field.html` with the form's `image_input` (or `NetworkLogoField`): preview, «Rimuovi immagine» when one is saved, picker, `crop_ratio` for covers, `logo` for logos; never a file input of its own |
| Menus that pop over | `popover` + `data-popover-menu` (positioned by the script in `base_webapp.html`) |
| A list's filter with more values | `filter_menu_chip` (a chip that opens its values; GET links, the page dropped) |
| A filter over values from the whole site | `LocationPickerWidget(chip_label=…)` (the search dialog as a chip, Search's) |
| A game in any list of games | `components/game_card.html` (the cover tile; a library passes its `entry`) |
| A library's management, a location's and an event's | The list (`location_manage_games.html`, `event_manage_games.html`), where it all starts (one tile of the panel, «Gestisci» on the public library page): «Aggiungi gioco», «Pubblica» or «Privata» by the title (`page_header`'s `status`; an event's, hidden by its location's library, says why in the subtitle), `partials/_library_tools.html` (by how often they are used: «Impostazioni» (titled «Impostazioni della ludoteca»), where it is made public, «Tag», a location's «Importa ed esporta», then its public page or the preview), «Tutti · In prestito · Usciti» (who has it, until when, the overdue first, «Registra restituzione» as the row's `aside`), `_library_manage_row.html` (a game's row, with the page's `details`), searched on the server and paged (`LIBRARY_MANAGE_PAGE`). The settings (`partials/_library_settings_form.html`: visibility and loans, an event's visibility and catalog), the tags (`partials/_game_tags_panel.html`) and the imports and exports (`location_manage_games_transfer.html`: BGG, CSV, the games' and the loans' CSV) on pages of their own, back to the list. A game's page with its loan and the last returns (the whole history in the loans' CSV), `_library_game_picker.html`, `_library_choice_chips.html`, `_library_form_actions.html`, its removal in `_danger_zone.html` (`dialog`) with `confirm_dialog` |
| A location's member registry | Follows the library pattern (`location_manage_members.html`): `page_header` with count, persistent requests badge (`requests_open` / `requests_closed`) and «Aggiungi socio»; tools bar («Impostazioni», «Documenti», «Inviti», «Importa ed esporta»); warning banner when possible duplicates exist linking to `location_manage_member_duplicates.html`; segmented status control («Tutti · Attivi · In attesa · Scaduti»); search on Enter; toggle chip for missing signed forms (`member-unsigned-filter`); single-column `<ul>` list, `empty_state`, and native `<dialog>` for quick approval. Settings (`location_manage_members_settings.html`), signed email invites (`location_manage_member_invites.html`, `location_accept_member_invite.html`), possible duplicates (`location_manage_member_duplicates.html`), member merge (`location_manage_member_merge.html`), and import/export (`location_manage_members_transfer.html`, `location_manage_members_csv_import.html`) live on pages of their own, back to the list; member detail (`location_manage_member_detail.html`) offers safe deletion via `partials/_danger_zone.html` and a native `<dialog>` (blocked when open game loans exist) |
| An event's or a festival's dates in its panel | `components/dates_manager.html` (hours changed in place, × with a confirmation, «Aggiungi data» with the errors by the field) |
| Claiming an unlinked member record by verified email | `partials/_member_claim_banner.html` (`services/memberships.py`: `claimable_members`, `claim_member` with auto-follow, `dismiss_member_claim`); shown on the location page and in Account › Le mie adesioni only for verified users |
| Another yes/no question about the viewer's member record | `partials/_question_banner.html`, the claim banner's body, as `_member_name_banner.html` (using the registry's name in the profile too: `member_to_name_after`, `use_member_name`; the registry's name is never copied without the user's yes) |
| A name next to a nickname | At a location's tables, `Player.shown_full_name` after `services.tables.set_member_names`: the profile's name, to everyone or only to the fellow members (`show_full_name`), else, to the fellow members only, the registry's. Never read `Member` or `get_full_name` in a page |
| A checkbox with its explanation, in a form | `partials/_checkbox_card.html` |
| Asking to enable push notifications | `partials/_push_prompt.html`: contextual double opt-in shown only after a high-intent action (follow, membership request or claim) and triggered strictly on click; never call `Notification.requestPermission()` on page load |
| Unverified email notice | `partials/alerts.html` inside the main content column (never outside the sidebar flex column), linking to `auth/verify_email_code.html` (`email-verify-code`, 6-digit OTP) and resending via POST |

**Who may do what** comes from code, not from template conditions:

- `get_viewer(request)` in views and `viewer` in templates (`webapp/services/viewer.py`): roles,
  `relation(location)`, `can_create_events`, `own_location_ids`, `managed_location_ids`, and the
  `*_access(location)` helpers that return a `LocationAccess` with `allowed` and the reason.
- `location.is_manager(user_profile)` for location permissions. Never rebuild chains like
  `is_manager or permission == …` in a template; compute once in the view and pass the result.
- Managers can preview a location as a visitor with `?as=visitor`: keep that working.

## 3. Follow the page patterns

- **Lists** follow Search and My activities (`search/appointments.html`,
  `accounts/account_activities.html`): `page_header` with the count; segmented controls for the
  2–5 exclusive values of one dimension (the type; the period, only «In programma» / «Passati»);
  the text field, run on Enter; a row of filter chips; `appointment_row`; pagination with
  `{% querystring %}`. The URL keeps the state.
- **Filter chips** apply at once and show their own state, so there is no "Filtri" dialog, no
  "Applica" button and no separate list of active filters; "Azzera" closes the row when something
  is set and keeps the type and the period.
  - A yes/no filter is a toggle chip: a link, `aria-current="true"` and a check when on.
  - A choice reads the filter's name when off («Associazione ▾», «Luogo ▾») and the value when on
    («Circolo Demo ▾»). Among the known values of the page (the user's own locations, a program's
    games) it is `filter_menu_chip`: a `popover` menu of links, with a short title saying where the
    entries come from when it helps, «Tutte/Tutti» first and a check on the current one; past
    `FILTER_MENU_LOOKUP` values the menu gets a field on top that looks them up as one types.
    Among the whole site's (every location) it is the search picker as a chip:
    `LocationPickerWidget(..., chip_label=...)`, with a × to remove it.
  - A filter with a single value is not shown, unless it is the one chosen (it must be removable):
    `filter_menu_chip` does it, the page only leaves out the empty row.
  - An order, not a filter, can be a chip too when it needs a choice: the locations index's «Vicino a
    Milano ▾» picks where the distance starts (the address, «Dove sono ora», «Ovunque, per
    nome»). "Azzera" leaves it alone. The browser's position goes to the session through a POST,
    rounded to about a kilometre, never into the URL.
- **Detail pages** have one `action_bar` with only the allowed actions. The page's main action
  (join, create a table here) sits in the side column on desktop and in the one fixed bar on
  phones: never twice on the same screen. On an event's and a festival's page «Partecipa» is in the
  banner at every width and, from lg up, at the top of the side column too, with «Condividi» under
  it (`services/attend.py`).
- **Navigation** (`partials/_navigation.html`, the same in the sidebar and the drawer): the main
  button is «Trova dove giocare» (the search, every type) for visitors and for who has no tie to a
  location, with "+ Crea" under it only when signed in; "+ Crea" itself for the others. Then Home,
  Le mie attività; Esplora: Attività, Manifestazioni, Associazioni, Giochi; Aiuto, Informazioni. On phones,
  visitors also get a compact «Accedi» button in the topbar (`base_webapp.html`); login and signup
  links carry `?next=` back to the current page (except on home and auth pages).
- **Help** («Aiuto», `/guides/`, `guides/guide_index.html`) has a section per `HelpTopic`, in its
  order, anchored by its slug: the page that explains the topic (`TOPIC_OVERVIEWS`), its guides as
  `manage_tile`, its FAQ (`partials/_faq_list.html`). The FAQ live there, the only page with their
  JSON-LD; a page that explains a topic shows that topic's own FAQ (`/organize-events` «events»,
  `/organize-tables` «tables», About «getting-started», with «Vedi tutte» to Help). A topic's
  overview page is `staticpages/organize.html` with its texts in the view (`_topic_overview`): a new
  one adds its view and its entry in `TOPIC_OVERVIEWS`, never a template of its own. A guide leads
  back to its topic's section.
- **The event page** says who and where as the cards do. Its hero (`partials/_hero.html`, the
  festival page's too, with `events/_hero_meta.html` and `events/_hero_action.html`; `_event_hero`
  in the view) has on top the organizing location (a link; the city for an event without one),
  then the name, the dates and, with a pin, the venue when it is another one and its address with
  the city (`venue_address_line`). An event of a public festival belongs to it: on top the
  festival's band and bar («Iniziative» current, `festivals/_festival_band.html`), as on the
  festival's other pages, and the event's own head first in the main column
  (`events/_initiative_head.html`): its own cover when it has one (never the festival's, which is in
  the band, nor its organizer's), the organizer, the name, the same lines, «Partecipa» on phones. The side column has, after the dates, «Dove» («Nella
  sede dell'associazione», or the venue with its link, its address to the maps and the map,
  `partials/_side_where.html`), «Contatti» (the event's phone and email) and «Organizzato da», a
  small card of the location. Cards
  and rows read `Event.place_label`: the organizing location, and the venue when another one.
  Attending, the same on an event's and a festival's page (`services/attend.py`,
  `partials/_attend_action.html`, `_attend_side.html`, `_attend_dialogs.html`): «Partecipa» in the
  banner at every width and, from lg up, at the top of the side column, with «Condividi» always
  under it (not in the action bar). One day left: «Partecipa» registers it at once. More days: it
  opens the panel (`components/attend_days_dialog.html`): one tile per day (the date block, the
  hours, the people expected) that the whole tile ticks, «Tutte le giornate», one button to save;
  nothing ticked, it turns red, «Annulla partecipazione». Once in, the banner says «Stai
  partecipando»; the side column has «Modifica partecipazione» (blue, the page's call as «Partecipa»
  was) with more days, «Annulla partecipazione» with a confirmation with one; phones have them by
  the badge. «Date» (`partials/_side_dates.html`) ticks the days chosen. «Partecipazioni»
  (`participation_enabled`, on by default) off: no «Partecipa»; its tables, if it has them, stay
  bookable.
  «Mostra i partecipanti» (`Event.show_participants`, `Festival.show_participants`, on by
  default, a switch in the data form): off, nobody sees on the public pages how many attend or who
  (the list, «N persone partecipano», the count on cards and rows through `appointment_summary`,
  the people expected on the days to choose and, on a festival, by day and in all), its managers
  neither: they have them in the management panel. A festival's and its events' are separate.
  The main column lists the participants
  (`_event_participants.html`, the people behind the count, each with their days when the event
  has more than one), as a table lists its players.
  When the event has tables, the main column lists them («Tavoli»,
  `events/_event_tables.html`, `EventDetailView._tables_section`): one day at a time (a segmented
  control when there are more), at most `EVENT_PAGE_TABLES` compact rows (`appointment_row …
  compact=True within_event=True`), the viewer's marked «Sei iscritto» and, when two clash, «Si
  sovrappone»; the toggle chip «Solo i miei
  tavoli» lists all of the viewer's (there is no separate «I tuoi tavoli»), «+ Crea un tavolo qui»
  for who may, then the program for the grid and the areas. The header has no program button.
  `Event.table_booking_enabled` is «Tavoli» in the event's general info (`events/_tables_switches.html`,
  before «Classifica nei tavoli», shown only while it is on): whether the event has tables. Off, nobody
  creates any, its managers neither, it has no «Tavoli» and no program, and nothing asks for them; it
  can't be turned off while there are some. Who creates and who joins them are other questions, with a
  page of their own («Permessi dei tavoli», `EventTablePermissionsForm`): neither page changes the
  other's setting. Both are «Come l'associazione» unless the event chooses otherwise, and follow it live:
  read `Event.table_creation_rule` and `table_join_rule` (or the `*_access`), never the fields. The table
  staff creates and joins them whatever the choice; who can't join the tables doesn't create them either. A table
  created outside an event of the same hours at the location only gets a notice, never a block, for the
  managers too (`services/event_overlaps.py`, `tables/_event_overlap.html`). With none yet, «Tavoli» and the
  program say who creates them, with the way to it for the viewer who may (`events/_no_tables.html`,
  a compact `empty_state`: no tables yet is a normal state). The reminder «Evento senza tavoli»
  (`events_without_tables`) is only for the events whose tables only the managers (and the table
  staff) create; it leads to the event when it is the only one, else to the list filtered «Senza tavoli».
  «Ludoteca» (`events/_event_library.html`), right after «Tavoli», is only for an event with a
  library of its own: one that uses its location's library shows none (the location's page has
  it). The number of games by the title, then at most `EVENT_PAGE_GAMES`
  (`services.event_games.library_preview`), the featured first with their tag on the cover: a
  strip on phones, a grid from tablets, «Vedi tutti» under it. Under a game, «N tavoli» only when it has tables still to
  be played, here and in the library page; no word when it has none. Its managers, when the
  library is private or still empty, get a line saying so with «Gestisci la ludoteca». A
  location's page has the same section after «Attività» (`location_library_preview`). A game of
  a location's library says where it is with the same word there and on its events
  (`game_loans.availability`: «In prestito», «A casa di un socio», «Da portare» at another venue,
  none on site); its library page adds, for the active members, the loan's dates and «Prendi in
  prestito», and tells the others why they can't.
- **The festival's pages** (`festivals/base_festival.html`, `festival_context` in the views) are
  four, each with the festival's banner (`partials/_hero.html` with `festivals/_hero_meta.html` and
  `partials/_attend_action.html`: «Manifestazione», name, dates, venue, «Partecipa»), whole on the
  overview and a band (`hero_compact`: smaller, no action) on the others, so one always knows where
  one is; then **the festival's bar** (`festivals/_festival_nav.html`, `festival_nav`): «Panoramica»,
  «Iniziative», «Programma» and «Ludoteca» (the last two only when the festival has them), the
  current one marked, also under the hero of its events («Iniziative» current). No back links on
  those pages: one way around the festival, everywhere. «Partecipa» opens the panel with its days.
  - **Panoramica** (`festivals/detail.html`): the action bar, for its managers; «Informazioni» first;
    «La tua manifestazione», the user's tables and events there as compact rows
    (`festival_activities`, the rows of My activities), only when there are some; «Cosa puoi fare», `manage_tile` invites to
    the other pages with what they hold («Prenota un tavolo», N tables with free seats; «Scopri la
    ludoteca», N games; «Vedi le iniziative»); «Sponsor», as location rows
    (the logo, its location's city; its website with `rel="sponsored"`, else its location's page);
    «In collaborazione con», the locations running its published initiatives
    (`services.festivals.collaborators`), as location rows too: never twice the same location.
    The side column is an event's: «Partecipa» and «Condividi», «Date» with the user's days ticked
    and the people attending (the visitor logs in first, and comes back with the panel open),
    «Dove», «Contatti» (its phone and email, `partials/_side_contacts.html`), «Link» (`partials/_web_links.html`, shared with the location page). The managers' figures are on the management panel, not on the public page.
  - **Iniziative** (`festivals/initiatives.html`): the festival's events («iniziative» inside a
    festival, «eventi» elsewhere), one row each with what it brings («Tavoli prenotabili», «Ludoteca
    · N», else «Gioco libero»; on phones under its name).
  - **Programma** (`festivals/program.html`): the event program's body (`events/_program.html`,
    `program_context`) with all its events' public tables, the initiatives in the place of the areas,
    by name («Iniziativa», «Tutte»), as filters and as the grid's columns, the location running each
    under its name. The program's filters (an event's too: areas or initiatives, categories, games)
    are `filter_menu_chip` at every width with «Azzera»; the days stay a row of pills.
  - **Ludoteca** (`festivals/catalog.html`): the event library's page (`events/_library.html`,
    `library_context`, `FestivalCatalog.entries` as `CatalogEntry`) with the games of all its events'
    public libraries (a location's library counts here: a club brings its games to the fair), each
    with who brings it, filtered by initiative as the program. The library pages (an event's, a
    festival's, a location's) follow the list pattern: `page_header` with the count, the search
    field alone, the filters as `filter_menu_chip` with «Azzera» (first the games' own data,
    `services/game_filters.py`: «Giocatori», «Durata», «Modalità», «Complessità», each with the
    values some game of the library has; then the tags and the places), `empty_state`.
  A table opened from the festival's program (`?from=festival-program`, `TABLE_BACK_PAGES`) leads
  back there, also after joining it; opened from its event, to the event.
- **Creating** goes through "+ Crea"; ask for the context (which location) only when it is not
  known, and offer only the locations where the viewer may create. The lists (Associazioni,
  Eventi, Manifestazioni) offer no way to add a location, an event or a festival. The home invites to add a
  location (the dashed card closing «Associazioni» and the banner under it) only who is signed in
  and has no location: neither runs one nor is a member of one (`viewer.has_no_location`);
  visitors have the hero's «Trova dove giocare» / «Cerca la tua associazione» as primary discovery actions and a dedicated «Gestisci un'associazione?» panel with «Porta qui la tua associazione» instead.
- **A table's form and page** put the game first (`tables/table_add_or_edit.html`): picking a game cascades into players, suggested playtime/duration (on create, until edited by hand) and the title default (`Table.display_title`: title, else the game's name, else «Gioco da decidere»). `_bgg_game_modal.html` lists the location's or event's library first whenever the user may view it (`location_picker_games`, `event_picker_games`). On create, «Titolo personalizzato» starts folded behind progressive disclosure (and opens on edit/duplicate, typed value or error). Table notes (`Table.description`, «Note del tavolo») stay separate from the game's description («Sul gioco» on `table_detail.html`, through `partials/_about.html`). When the title matches the game (or is empty), the table page names the game once in `<h1>` with a «Scheda del gioco» link carrying `?from_table=` so `game_detail.html` leads back to the table.
- **A location's event** is created where most are: one evening at the location itself. `EventCreateView`
  skips the chooser when the user has only one location and otherwise lists them with `location_row`
  (`page_header`, `empty_state`). The form (`location_event_form.html`, and `festivals/create_initiative.html`)
  opens with the organizing location (`location_row`), puts the event type first as visible radio pills
  (`events/_type_field.html`) before the optional name (which defaults to the chosen type and updates its
  placeholder on switch), then the date and hours, optional description, and the optional cover folded
  inside a native `<details>` on create (`events/_cover_section.html`). Both `form` and `date_form` feed
  `error_summary`. The event takes place at the
  organizing location, with its tables (`layout_mode` venue) and its game library
  (`catalog_mode` location), as a box in the form says. Another venue, the event's own spaces or
  a selection of games are chosen afterwards from «Dati e pubblicazione»; moving to another
  location there switches to the event's own spaces. Phone and email belong to an unregistered
  venue only, in its fields: a registered location has its own contacts. Festival events have needs of their own.
- **Management** is a panel by task: "In attesa di te" first (`services/manager_todo.py`), then the
  tools grouped by what one wants to do.
- **Home** is made of modules by role: to-do, next activities, my locations, first steps, discover.
  In discover, «Attività» shows the tables and the events together, by day
  (`upcoming_appointments` and `past_appointments` from `_by_day` in `static_page_views.py`), with
  In programma / Passati; the past events follow the same rule as the upcoming ones (the user's
  locations, else all), the most recent first; every location's tables are there, none opts out.
  Under it the festivals, as their pages' band (`festival_card`, a `wide` strip). Change what the
  home lists in the queries «Attività» is made of (`future_tables`, `past_tables`,
  `upcoming_events`, `past_events`).
- **A location's page** has the same «Attività»: its tables and the events it organizes, hosts
  or sponsors, by day, In programma / Passati, at most `ACTIVITY_CARDS` cards, «Vedi tutte»
  to the search at the location. The home and the location page share
  `services/appointments.py` (`by_day`, `events_at`, `past_events`) and the whole section,
  `partials/_activities_section.html` (title, toggle, cards, «Vedi tutte» under them; only the
  intro and the empty state are the page's own), with `showTab(tab, prefix)` in
  `base_webapp.html`: a third list of activities uses it too. Creating a table stays the page's
  main action, not the section's. Following updates inline via `fetch` (`Accept: application/json`,
  with full POST fallback), shows a discreet «Seguita» badge link in the page header when active,
  and completes automatically on login/signup/OAuth when coming from «Accedi per seguire»
  (`services/follow_intent.py`).
- **Creating on a location's page** happens in one place, its main action
  (`locations/_create_here.html`, side column on desktop, fixed bar on phones): «+ Crea qui»
  (Tavolo, Evento) for who may create both, else «Crea un tavolo qui» or «Proponi un evento»;
  who may create nothing gets the reason or the membership action instead (the fixed bar on phones
  also shows the membership action whenever joining a table or event requires membership). The managers' box
  holds only what waits for them and «Vedi come un visitatore»; «Attività» creates nothing
  except its empty state's «Crea il primo tavolo» and «Proponi un evento», each for who may. The site's «+ Crea» also creates here
  (table and, if allowed, event at this location), and `create_menu(location=…)` lists only the
  entries the viewer may use.
- **Rows are the same for every kind; cards give the festivals their weight; every form says the
  same things.** Lists to scan (Search, Manifestazioni, My activities, management lists) use
  `appointment_row`, one shape for tables, events and festivals: that is where they mix. Showcases
  with covers (the home's festivals and «Attività», a location's «Attività») use cards, and there
  each kind has its own section, so the cards can rank them: tables and events are activity cards
  (`table_card`, `event_card`, `tags/activity_card.html`), festivals the band their pages open with
  (`festival_card`, `tags/festival_feature_card.html` on `partials/_hero_band.html`), twice as wide. A festival is known by one sign everywhere, its violet (the `festival` token, never the blue of
  links and calls to action): the kicker of its band (on its pages and its events') and of its
  overview's banner, its type and the left edge of its row. Cards and rows take their contents from
  `appointment_summary` (custom_tags.py), so they can't drift apart: a card puts the same words in
  its own places (`caption`, `card_detail`, `venue` and `spot`, a festival's `range` and `event_count`), never words of
  its own. The type word is the item's own (`Event.type`, `Festival.type`: «Torneo», «Fiera»,
  through `get_type_display`), «Tavolo» for a table, and its gender sets the state's word
  (`FEMININE_TYPES`, `FEMININE_STATES`: «Serata giochi · Annullata»); the festival's pages open with
  the same word as its card.
  The two rows (row, compact row) are built on one body,
  `components/appointment_body.html`, with fixed slots, so each has the same lines in the same places:
  - the date block (`components/date_block.html`: day of the week, day, month, the year when it is
    not this one, the time under a thin line; an event or festival by its next day, else the last,
    in a list the day it matched);
  - next to it always three lines, each truncated to one: the title (a table without one: its game,
    else «Gioco da decidere») with, on its right, a note worth knowing, a dot and a word: the
    viewer's participation («Sei iscritto», «Stai partecipando») where the list is not theirs; else
    the state unless it is the usual one (`QUIET_STATES`: open, published, upcoming), «Passato»
    once over; else «Organizzi tu» in the viewer's own lists when they neither play nor attend;
    level with the top of the date block. Then the type and one detail (a table's game, unless it
    is its title, and its event; an event's festival once published; a festival's city). Then the
    place line (`components/place_line.html`: pin, place with play area and station, and on its
    right a table's players or the people expected that day), level with the bottom of the date
    block. No count for a festival or an event not published yet.
  All of it comes from `appointment_summary`: never a rule in one template only.
  People expected are counted as the event page does (`day_attendance`): pages of cards pass
  `day_attendance` for all of them, lists count with `with_row_counts` (`paginate_appointments`
  calls it): never a query per card or row. Never add to a row a line of its own, or a line that
  only some items have: it goes in a slot, or in the item's page. A card may lay out one of the
  row's slots on more lines when it has the room (the place as `venue` and, on its own line,
  `spot`), with the row's same words and nothing more: a missing part leaves no line, and the strip
  keeps the cards as tall as each other, the time and the count at the bottom.
  An activity card has on its cover (130 px) the note in the top-right corner and the type with the
  `caption` (a table's game, unless it is its title; an event's festival once published), no gear
  (management is on the event's page); under it the date block without the time, the title on up to two lines, the rest of the
  detail (`card_detail`), the place (`venue`) and, on a line of its own, the play area and the
  station (`spot`);
  at the bottom the time and the count. On phones, where the strip makes every card as tall as the
  tallest, a lower cover and the title on one line keep them short and alike. A festival's card has its kicker, title, span of days, where,
  its public initiatives (`initiative_count`, `services.appointments.festival_cards`) and, for who
  attends (`attended_festival_ids`), «Stai partecipando». Between rows what differs is only the
  frame. A row (`appointment_row`) has the cover on its left edge, as tall as the
  row: the public lists (Search, management). A compact row (`appointment_row … compact=True`)
  has no cover and the date block as its left edge: the user's own lists («Le tue prossime
  attività» on the home, My activities, both `mine=True`), with «Modifica» and «Duplica» under
  it in My activities (`edit=False` on the home), and an event's tables (its «Tavoli», its
  program's agenda, a festival's program). There `within_event` leaves out the venue, and the
  event unless `show_event` (a festival's, whose table); `joined`, `overlaps` and `conflict` set the
  note («Sei iscritto», «Si sovrappone», «Conflitto»), `back` the way back from the table; the
  program has day headers and no time-slot headers (the time is in the date block). A location
  in a list is `components/location_row.html`.
  Sections side by side use the same form: never rows for one kind and cards for another.
  Cards in a section go in `partials/_card_strip.html` (the home's «Attività» and festivals, a
  location's «Attività»): a strip that scrolls sideways on phones, the next card peeking, and a
  grid from tablets with as many columns as the strip's own width holds (15rem each: 3 on the home,
  2 beside a location page's side column), never columns chosen by the screen's width, which
  squeeze the cards in a narrower column (`wide`, the festivals: 2), never a carousel hiding cards
  on a desktop. At most `ACTIVITY_CARDS` (6) or `FESTIVAL_CARDS` (4), then «Vedi tutte».
- **Covers.** Everything listed with an image (locations, tables, events, festivals) has a
  `cover_url` that never comes back empty: its own image, else a fallback (an event uses its
  organizer location's cover, a table its game's), else the static default named in
  `settings.DEFAULT_*_COVER_URL` (`boardGames/static/images/*.webp`, flat illustrations in the
  site's palette). Templates always use `cover_url`, never the field or a related object's cover.
  - The field is a `ManagedImageField(..., max_side=COVER_MAX_SIDE)` on a model that inherits
    `DateTimeModel`, so the file is normalized and removed when replaced.
  - Forms use `CroppedCoverMixin` (optional, 5 MB limit, the file input the partial expects)
    and the view passes `request.FILES`; the form tag has `enctype="multipart/form-data"`.
  - The page renders it with `partials/_cover_field.html` (variant `location`, `crop_ratio` and
    `preview_ratio` of the place where it is shown: 16:9 / `video` for events and festivals,
    square for locations) and a help text saying which image is used without one.
  - The cover reaches the page through the shared row and card components; a new kind of item
    gets a branch in them (as festivals did in `appointment_row`) or a card made from an existing
    piece (as `festival_card` from the festival pages' band), not markup
    of its own. Events and festivals share their days through `ScheduleMixin`.

## 4. Style, words and accessibility

- Semantic color tokens only (`bg-surface`, `text-content`, `text-content-muted`, `text-link`, `text-festival`,
  `border-divider`, `bg-primary`, `text-danger`, `bg-success-soft`, …): no raw grays, blues or hex
  values, so dark mode keeps working. Radius by size, as in the table in `CONTRIBUTING.md`.
- Tailwind Play CDN, vanilla JS inline, no Alpine, no new frontend dependency.
- Every user-facing string is translatable, in English in the code, with the Italian word from
  `docs/ui-glossary.md`. Use a translation context (`pgettext` / `{% trans … context "…" %}`) when
  an English word is ambiguous, reusing an existing context where one fits (search for `context "`
  in the templates and `pgettext` in the Python code), e.g. `status`, `navigation`, `page actions`.
- Every page sets its own title (`meta.title`); `base.html` adds the site name.
- Links and buttons have a visible `focus-visible` ring; the current menu entry has
  `aria-current="page"`; dialogs close with Escape and return focus; form fields have labels.
- Layout works at 375 px: nothing scrolls sideways, the first result or the main action is visible
  without scrolling.

## 5. Verify before calling it done

1. **Tests per persona.** Add or extend a test that seeds `seed_ui_personas()` in
   `setUpTestData` and checks, for each persona the change touches, what is shown and what is not
   (see `test_action_bar.py`, `test_home_modules.py`, `test_own_activities.py`). Italian text in
   assertions goes through `italian()` from `test_location_table_access.py`. A new page goes in
   `test_ui_smoke.py`. Then run the whole suite: `python manage.py test webapp.tests`.
2. **Strings.** `makemessages -l it --no-location -i "venv/*" -i ".venv/*"`, translate every new
   or fuzzy entry following the glossary, then `compilemessages`. Commit `.po` and `.mo`.
3. **Look at it as each persona,** on the demo data, at 375 px and at desktop width, in the light
   and the dark theme. The demo server runs with `--noreload`: restart it after changing Python
   code or templates. In the browser, switch persona from `/dev/personas/`. To check a page from a
   script, render it with the test client and open the copy:

   ```python
   # python manage.py shell, on the demo database
   from django.test import Client
   from django.test.utils import setup_test_environment
   from webapp.models import UserProfile
   from webapp.services.ui_personas import email_for
   setup_test_environment()
   client = Client(HTTP_HOST='127.0.0.1:8139')
   client.force_login(UserProfile.objects.get(user__username=email_for('member')).user)
   open('boardGames/static/_page.html', 'w').write(client.get('/the/page/').content.decode())
   ```

   Open `/static/_page.html` on the demo server, remove `#djDebug` if it is in the way, and
   **delete the `_*.html` copies when done**.
4. **A new component** goes in `/dev/ui/` (`dev/_ui_gallery_items.html`) with a rendering test.
5. **Report** which personas you checked and how, and anything you could not verify.
