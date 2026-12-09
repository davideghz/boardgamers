from django.db import migrations

# The first guide for the managers, published, and the banner that announces the events to them,
# off: it is turned on from the admin once the pages are online (docs/banners.md).

GUIDE_BODY_IT = """\
## Prima di cominciare

Gli eventi li crea chi gestisce l'associazione: il titolare e i gestori. Se vuoi che anche i soci possano proporne, sceglilo in **Gestisci → Permessi**: i loro eventi restano bozze finché un gestore non li pubblica.

## 1. Crea l'evento

Dalla pagina dell'associazione premi **Crea qui → Evento**, oppure vai in **Gestisci → Eventi organizzati → Crea evento**.

Bastano il nome, il tipo (Evento, Serata giochi, Ritrovo o Torneo) e il giorno con l'orario. Descrizione e copertina sono facoltative: senza copertina l'evento usa quella dell'associazione.

L'evento si svolge nella sede dell'associazione, con i suoi tavoli e la sua ludoteca: non c'è altro da impostare.

## 2. Pubblicalo

L'evento nasce come **bozza**: lo vedono solo i gestori. Quando è pronto, premi **Pubblica evento** nella sua gestione.

Da quel momento compare sulla pagina dell'associazione, tra le attività e nella ricerca, e chi segue l'associazione riceve una notifica.

## 3. Fallo sapere

Dalla pagina dell'evento premi **Condividi** e manda il link nel gruppo dell'associazione o sui social. Chi lo apre vede data, luogo e descrizione, e partecipa con un tocco.

Se vuoi che partecipino solo i soci, sceglilo in **Gestisci → Permessi** dell'associazione.

## 4. Guarda chi viene

La pagina dell'evento mostra quante persone partecipano e chi sono. Nella gestione dell'evento, **Partecipanti** ha l'elenco completo, anche quando hai nascosto i partecipanti al pubblico (**Dati e pubblicazione → Mostra i partecipanti**).

## Se qualcosa cambia

Puoi modificare l'evento in ogni momento. Se salta, **Annulla l'evento** dalla sua gestione: sparisce dalle liste e chi partecipa viene avvisato. Puoi sempre ripristinarlo.

## Quando vuoi di più

Lo stesso evento cresce con te, dalla sua gestione:

- **Più giornate**, in *Date e programma*.
- **Tavoli aperti al pubblico**, da prenotare, anche divisi per aree di gioco e postazioni.
- **Una ludoteca dell'evento**, con i soli giochi che porti.
- **Lo staff dei tavoli**: volontari e dimostratori che aprono i tavoli dell'evento.
- **Appuntamenti ricorrenti**: dalla pagina dell'evento, **Altro → Duplica** lo copia su nuove date.
- **Una manifestazione**: collega l'evento alla fiera o alla convention a cui partecipi.
"""

GUIDE_BODY_EN = """\
## Before you start

Events are created by who runs the location: its owner and its managers. If you want members to propose events too, choose it in **Manage → Permissions**: their events stay drafts until a manager publishes them.

## 1. Create the event

From the location's page press **Create here → Event**, or go to **Manage → Organized events → Create event**.

The name, the type (Event, Game night, Meetup or Tournament) and the day with its times are enough. Description and cover are optional: without a cover the event uses the location's.

The event takes place at the location, with its tables and its game library: there is nothing else to set up.

## 2. Publish it

The event starts as a **draft**: only the managers see it. When it is ready, press **Publish event** in its management.

From then on it shows up on the location's page, among the activities and in the search, and whoever follows the location gets a notification.

## 3. Spread the word

From the event's page press **Share** and send the link to the location's group chat or on social media. Whoever opens it sees the date, the place and the description, and attends with one tap.

If you want only members to attend, choose it in the location's **Manage → Permissions**.

## 4. See who is coming

The event's page shows how many people attend and who they are. In the event's management, **Participants** has the whole list, even when you hid the participants from the public (**Details and publication → Show participants**).

## If something changes

You can edit the event at any time. If it is called off, **Cancel the event** from its management: it leaves the lists and the people attending are notified. You can always restore it.

## When you want more

The same event grows with you, from its management:

- **More days**, in *Dates and program*.
- **Tables open to the public**, to book, also split into play areas and stations.
- **An event library**, with only the games you bring.
- **The table staff**: volunteers and demonstrators who open the event's tables.
- **Recurring meetups**: from the event's page, **More → Duplicate** copies it on new dates.
- **A festival**: link the event to the fair or convention you take part in.
"""

GUIDE = {
    'slug': 'first-event',
    'order': 1,
    'is_published': True,
    'title_it': 'Il primo evento della tua associazione',
    'title_en': "Your location's first event",
    'summary_it': 'Una serata di gioco con i suoi partecipanti, in cinque minuti: crearla, pubblicarla, '
                  'farla sapere e vedere chi viene.',
    'summary_en': 'A game night with its participants, in five minutes: create it, publish it, spread the '
                  'word and see who is coming.',
    'body_it': GUIDE_BODY_IT,
    'body_en': GUIDE_BODY_EN,
}

BANNER = {
    'version': 1,
    'is_active': False,
    'title_it': 'Novità: gli eventi della tua associazione',
    'title_en': "New: your location's events",
    'message_it': 'Organizza una serata nella tua associazione e raccogli i partecipanti: tu sai chi viene, '
                  'loro ricevono gli aggiornamenti. Ed è solo l\'inizio: più giornate, tavoli, ludoteca.',
    'message_en': 'Organize a game night at your location and gather its participants: you know who is coming, '
                  'they get the updates. And it is only the start: more days, tables, games.',
    'action_label_it': 'Scopri come funziona',
    'action_label_en': 'See how it works',
    'action_url': '/organize-events',
    'audience': 'managers',
    'placement': 'site',
    'priority': 10,
    'dismissal': 'days',
    'dismissal_days': 14,
}


def seed(apps, schema_editor):
    alias = schema_editor.connection.alias
    Guide = apps.get_model('webapp', 'Guide')
    Banner = apps.get_model('webapp', 'Banner')
    guide = dict(GUIDE)
    for field in ('title', 'summary', 'body'):
        guide[field] = guide[f'{field}_it']
    Guide.objects.using(alias).get_or_create(slug=guide.pop('slug'), defaults=guide)
    banner = dict(BANNER)
    for field in ('title', 'message', 'action_label'):
        banner[field] = banner[f'{field}_it']
    Banner.objects.using(alias).get_or_create(key='events-launch', defaults=banner)


def unseed(apps, schema_editor):
    alias = schema_editor.connection.alias
    apps.get_model('webapp', 'Guide').objects.using(alias).filter(slug='first-event').delete()
    apps.get_model('webapp', 'Banner').objects.using(alias).filter(key='events-launch').delete()


class Migration(migrations.Migration):

    dependencies = [
        ("webapp", "0135_guides"),
    ]

    operations = [migrations.RunPython(seed, unseed)]
