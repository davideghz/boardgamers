from django.db import migrations
from django.db.models import F

# The events launch, phase 2: the guides on recurring and bigger events, published, and the FAQ
# category «Eventi», after «Sessioni di gioco (tavoli)» (the categories from 4 on move one down).

RECURRING_IT = """\
## Quando serve

La serata di ogni giovedì, il ritrovo di ogni mese: crei l'evento una volta e lo copi sulle date che vuoi. Ogni copia è un evento a sé, con la sua pagina e i suoi partecipanti.

Se invece è un unico evento su più giorni di fila, come un weekend di gioco, aggiungi le giornate allo stesso evento: lo spiega la guida [Un evento più grande](/guides/bigger-event/).

## 1. Prepara il primo

Crea e sistema il primo evento come vuoi che siano tutti: nome, tipo, descrizione, copertina, orari. Le copie partono da lì.

## 2. Duplicalo

Dalla pagina dell'evento premi **Duplica**. Lo trovi anche in **Le mie attività**, sotto ogni evento che gestisci (**Duplica evento**).

In **Ripeti** scegli ogni settimana, ogni 2 settimane o ogni mese, e quante volte. Togli la spunta alle date da saltare, come le feste, o aggiungine altre a mano. Puoi creare fino a 15 copie alla volta.

Le copie tengono gli orari dell'evento. Per cambiare nome, descrizione o copertina delle copie, premi **Modifica dettagli**.

## 3. Pubblica le copie

Le copie nascono come **bozze**: le trovi in **Gestisci → Eventi organizzati → Bozze**. Pubblicale con **Pubblica evento**.

Chi segue l'associazione riceve una notifica per ogni copia che pubblichi: conviene pubblicarle man mano, per esempio un mese alla volta.

## Cosa viene copiato

Ogni copia prende le impostazioni dell'evento, il luogo, gli spazi e le postazioni propri, le categorie dei tavoli, lo staff dei tavoli e la ludoteca dell'evento.

Non prende i partecipanti, i tavoli e il collegamento a una manifestazione. Se l'evento usa gli spazi di un'altra associazione, le copie hanno spazi propri: chiedi di nuovo quelli dell'associazione ospitante.
"""

RECURRING_EN = """\
## When you need it

The game night of every Thursday, the meetup of every month: you create the event once and copy it on the dates you want. Each copy is an event of its own, with its page and its participants.

If it is one event over several days in a row instead, like a gaming weekend, add the days to the same event: the guide [A bigger event](/en/guides/bigger-event/) explains how.

## 1. Set up the first one

Create and set up the first event the way you want all of them: name, type, description, cover, times. The copies start from there.

## 2. Duplicate it

From the event's page press **Duplicate**. You also find it in **My activities**, under every event you manage (**Duplicate event**).

In **Repeat** choose every week, every 2 weeks or every month, and how many times. Untick the dates to skip, such as holidays, or add more by hand. You can create up to 15 copies at once.

The copies keep the event's times. To change the copies' name, description or cover, press **Edit details**.

## 3. Publish the copies

The copies start as **drafts**: you find them in **Manage → Organized events → Drafts**. Publish them with **Publish event**.

Whoever follows the location gets a notification for every copy you publish: better publish them bit by bit, for instance a month at a time.

## What is copied

Each copy takes the event's settings, the venue, its own spaces and stations, the table categories, the table staff and the event library.

It doesn't take the participants, the tables and the link to a festival. If the event uses another location's spaces, the copies have spaces of their own: ask the host location for its spaces again.
"""

BIGGER_IT = """\
Tutto parte dallo stesso evento, da **Gestisci evento**: aggiungi solo quello che ti serve.

## Più giornate

In **Date** premi **Aggiungi data** per ogni giorno, con i suoi orari. Chi partecipa sceglie a quali giornate viene, e tu vedi quante persone aspettarti giorno per giorno.

## Un altro luogo

L'evento nasce nella tua associazione. In **Info generali**, sotto **Dove si svolge?**, puoi spostarlo in un'altra associazione registrata su Board Gamers o in un luogo non registrato, con il suo indirizzo. Un'associazione ospitante può prestarti le sue aree e postazioni: la richiesta la approvano i suoi gestori.

## Tavoli aperti al pubblico

I **Tavoli aperti al pubblico** sono già attivi in un evento nuovo: i tavoli si vedono e si prenotano dalla sua pagina, una giornata alla volta. Se non ti servono, spegnili in **Info generali**: i tavoli restano nel programma interno, che vedono solo i gestori.

## Spazi: aree, postazioni e categorie

Nella sezione **Spazi** della gestione:

- **Aree di gioco**: le sale o le zone, come la sala grande o l'area famiglie.
- **Postazioni**: i tavoli veri e propri, ognuno nella sua area.
- **Categorie tavoli**: per esempio novità, giochi per famiglie, dimostrazioni.

Nella tua associazione l'evento usa le sue aree e postazioni. Per dargli spazi propri scegli **Configurazione dell'evento** in **Info generali → Aree di gioco e postazioni**.

Il **Programma** mostra i tavoli per giornata, area e orario, con i filtri per area, categoria e gioco.

## Una ludoteca dell'evento

Di base l'evento usa la ludoteca della tua associazione, che si vede sulla pagina dell'associazione e non su quella dell'evento. Per mostrare sull'evento i giochi che porti, apri **Giochi** nella sezione **Ludoteca**, poi **Impostazioni**, e scegli **Selezione per l'evento** come catalogo. Rendila pubblica perché i partecipanti la vedano sulla pagina dell'evento.

## Chi crea i tavoli

In **Chi crea i tavoli** scegli tra solo i gestori, i gestori e lo staff dei tavoli, o anche i soci, quando i tavoli sono aperti al pubblico.

Lo **staff dei tavoli** sono le persone che aggiungi tu: volontari, dimostratori, master ospiti. Ognuno gestisce i propri tavoli.

## Partecipazioni, commenti e pulsante

Sempre in **Info generali**:

- **Partecipazioni**: spente, la pagina non ha «Partecipa», per esempio quando contano solo i tavoli.
- **Mostra i partecipanti**: spento, il pubblico non vede quanti e chi partecipano; tu li vedi in **Partecipanti**.
- **Commenti**: partecipanti e gestori scrivono sulla pagina dell'evento.
- Un **pulsante personalizzato** verso un altro sito, per esempio i biglietti.

## Dentro una manifestazione

Se l'evento fa parte di una fiera o di una convention su Board Gamers, collegalo da **Manifestazione** nella sua gestione: diventa una delle sue iniziative, con i tavoli e i giochi nel programma e nella ludoteca della manifestazione.
"""

BIGGER_EN = """\
It all starts from the same event, from **Manage event**: add only what you need.

## More days

In **Dates** press **Add date** for every day, with its times. Whoever attends chooses which days they come, and you see how many people to expect day by day.

## Another venue

The event starts at your location. In **General info**, under **Where does it take place?**, you can move it to another location registered on Board Gamers or to an unregistered venue, with its address. A host location can lend you its play areas and stations: its managers approve the request.

## Tables open to the public

**Tables open to the public** is already on in a new event: the tables can be seen and booked from its page, one day at a time. If you don't need it, turn it off in **General info**: the tables stay in the internal program, which only the managers see.

## Spaces: areas, stations and categories

In the **Spaces** section of the management:

- **Play areas**: the rooms or zones, such as the main hall or the family area.
- **Stations**: the actual tables, each in its area.
- **Table categories**: for instance new releases, family games, demos.

At your location the event uses its play areas and stations. To give it spaces of its own choose **Event layout** in **General info → Play areas and stations**.

The **Program** shows the tables by day, area and time, with filters by area, category and game.

## An event library

By default the event uses your location's library, which is shown on the location's page and not on the event's. To show the games you bring on the event's page, open **Games** in the **Library** section, then **Settings**, and choose **Event selection** as the catalog. Make it public so the participants see it on the event's page.

## Who creates tables

In **Who creates tables** choose between the managers only, the managers and the table staff, or the members too, when the tables are open to the public.

The **table staff** are the people you add: volunteers, demonstrators, guest game masters. Each of them runs their own tables.

## Participation, comments and button

Again in **General info**:

- **Participation**: off, the page has no «Attend», for instance when only the tables count.
- **Show participants**: off, the public doesn't see how many attend or who; you see them in **Participants**.
- **Comments**: participants and managers write on the event's page.
- A **custom button** to another website, for instance the tickets.

## Inside a festival

If the event is part of a fair or a convention on Board Gamers, link it from **Festival** in its management: it becomes one of its initiatives, with its tables and games in the festival's program and library.
"""

GUIDES = [
    {
        'slug': 'recurring-events', 'order': 2, 'is_published': True,
        'title_it': 'Serate ricorrenti: un evento su più date',
        'title_en': 'Recurring evenings: one event on many dates',
        'summary_it': "La serata di ogni giovedì o il ritrovo di ogni mese: crei l'evento una volta e lo duplichi "
                      "sulle date che vuoi.",
        'summary_en': 'The game night of every Thursday or the meetup of every month: create the event once and '
                      'duplicate it on the dates you want.',
        'body_it': RECURRING_IT, 'body_en': RECURRING_EN,
    },
    {
        'slug': 'bigger-event', 'order': 3, 'is_published': True,
        'title_it': 'Un evento più grande',
        'title_en': 'A bigger event',
        'summary_it': 'Quando una serata non basta: più giornate, tavoli da prenotare, aree e postazioni, una '
                      "ludoteca per l'evento e lo staff che ti aiuta.",
        'summary_en': 'When an evening is not enough: more days, tables to book, play areas and stations, an event '
                      'library and the staff who helps you.',
        'body_it': BIGGER_IT, 'body_en': BIGGER_EN,
    },
]

FAQ_CATEGORY = {'name_it': 'Eventi', 'name_en': 'Events', 'order': 4}

FAQS = [
    {
        'question_it': "Che differenza c'è tra un tavolo e un evento?",
        'question_en': "What's the difference between a table and an event?",
        'answer_it': 'Un tavolo è una partita: un gioco, un orario e dei posti, a cui ci si iscrive. Un evento è un '
                     "appuntamento dell'associazione, come una serata, un ritrovo o un weekend, a cui si partecipa; "
                     'può avere i suoi tavoli.',
        'answer_en': 'A table is a game: a game, a time and seats, which people join. An event is an appointment of '
                     'the location, such as a game night, a meetup or a weekend, which people attend; it can have '
                     'its own tables.',
    },
    {
        'question_it': 'Chi può creare un evento?',
        'question_en': 'Who can create an event?',
        'answer_it': "Il titolare e i gestori dell'associazione. In **Gestisci → Permessi** possono permettere anche "
                     'ai soci di proporne, se le **Richieste di adesione** sono attive in **Gestisci → Soci**: i loro eventi '
                     'restano bozze finché un gestore non li pubblica.',
        'answer_en': "The location's owner and managers. In **Manage → Permissions** they can let members propose "
                     'events too, if **Membership requests** are on in **Manage → Members**: those stay drafts until a '
                     'manager publishes them.',
    },
    {
        'question_it': 'Posso far partecipare solo i soci?',
        'question_en': 'Can I let only members attend?',
        'answer_it': "Sì: in **Gestisci → Permessi** dell'associazione scegli **Chi può partecipare agli eventi**. Prima "
                     'attiva le **Richieste di adesione** in **Gestisci → Soci**.',
        'answer_en': "Yes: in the location's **Manage → Permissions** choose **Who can join events**. First turn on "
                     '**Membership requests** in **Manage → Members**.',
    },
    {
        'question_it': 'Chi partecipa viene avvisato se annullo un evento?',
        'question_en': 'Are the people attending notified if I cancel an event?',
        'answer_it': "Sì. Annullato, l'evento esce dagli elenchi e chi partecipa riceve una notifica. Puoi "
                     'ripristinarlo dalla sua gestione: torna in bozza, da pubblicare di nuovo.',
        'answer_en': 'Yes. Once cancelled, the event leaves the lists and the people attending get a notification. '
                     'You can restore it from its management: it goes back to a draft, to be published again.',
    },
    {
        'question_it': 'Come organizzo una serata ogni settimana?',
        'question_en': 'How do I run a game night every week?',
        'answer_it': "Crea la prima serata, poi premi **Duplica** sulla pagina dell'evento: scegli ogni quanto si "
                     'ripete e crei fino a 15 copie alla volta, come bozze da pubblicare. Lo spiega passo per passo '
                     'la guida «Serate ricorrenti».',
        'answer_en': "Create the first game night, then press **Duplicate** on the event's page: choose how often it "
                     'repeats and create up to 15 copies at once, as drafts to publish. The «Recurring evenings» '
                     'guide explains it step by step.',
    },
    {
        'question_it': 'Un evento può durare più giorni?',
        'question_en': 'Can an event last several days?',
        'answer_it': 'Sì: aggiungi le giornate in **Date**. Chi partecipa sceglie a quali viene, e puoi aprire i '
                     'tavoli al pubblico, con aree, postazioni e una ludoteca per l\'evento.',
        'answer_en': 'Yes: add the days in **Dates**. Whoever attends chooses which ones, and you can open the '
                     'tables to the public, with play areas, stations and an event library.',
    },
]


def _localized(values, fields):
    values = dict(values)
    for field in fields:
        values[field] = values[f'{field}_it']
    return values


def seed(apps, schema_editor):
    alias = schema_editor.connection.alias
    Guide = apps.get_model('webapp', 'Guide')
    FAQCategory = apps.get_model('webapp', 'FAQCategory')
    FAQ = apps.get_model('webapp', 'FAQ')
    for guide in GUIDES:
        guide = _localized(guide, ('title', 'summary', 'body'))
        Guide.objects.using(alias).get_or_create(slug=guide.pop('slug'), defaults=guide)
    categories = FAQCategory.objects.using(alias)
    if categories.filter(name_it=FAQ_CATEGORY['name_it']).exists():
        return
    categories.filter(order__gte=FAQ_CATEGORY['order']).update(order=F('order') + 1)
    category = categories.create(**_localized(FAQ_CATEGORY, ('name',)))
    FAQ.objects.using(alias).bulk_create(
        FAQ(category=category, order=order, is_active=True, **_localized(faq, ('question', 'answer')))
        for order, faq in enumerate(FAQS, start=1))


def unseed(apps, schema_editor):
    alias = schema_editor.connection.alias
    apps.get_model('webapp', 'Guide').objects.using(alias).filter(
        slug__in=[guide['slug'] for guide in GUIDES]).delete()
    categories = apps.get_model('webapp', 'FAQCategory').objects.using(alias)
    category = categories.filter(name_it=FAQ_CATEGORY['name_it']).first()
    if category:
        apps.get_model('webapp', 'FAQ').objects.using(alias).filter(category=category).delete()
        category.delete()
        categories.filter(order__gt=FAQ_CATEGORY['order']).update(order=F('order') - 1)


class Migration(migrations.Migration):

    dependencies = [
        ("webapp", "0136_seed_events_launch"),
    ]

    operations = [migrations.RunPython(seed, unseed)]
