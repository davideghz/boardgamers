from django.db import migrations

# The FAQ live in the database: their texts get the same review as the interface's. No em dashes,
# and in Italian the glossary's words (associazione, titolare, adesione, ludoteca). Each pair is a
# passage of the seeded texts: an answer rewritten from the admin doesn't have it and stays as it is.
# `seed_faqs` has the new texts.
PASSAGES = [
    # Getting started
    ('circoli e associazioni di giochi da tavolo. Ti permette di gestire sessioni di gioco (tavoli), tenere '
     'traccia dei soci, mantenere una biblioteca di giochi e tenere viva la tua comunità — tutto in un unico posto.',
     'circoli e associazioni di giochi da tavolo. Ti permette di gestire sessioni di gioco (tavoli), tenere '
     'traccia dei soci, curare la ludoteca e tenere viva la tua community, tutto in un unico posto.'),
    ('and keep your community engaged — all in one place.', 'and keep your community engaged, all in one place.'),
    ('un account per creare locations, partecipare', "un account per creare un'associazione, partecipare"),
    ('Sfogliare le locations pubbliche e i tavoli in programma è aperto a tutti senza registrazione.',
     'Le associazioni e i tavoli in programma si possono consultare senza registrarsi.'),
    # Locations
    ("Cos'è una location?", "Cos'è un'associazione su Board-Gamers.com?"),
    ('Una location rappresenta il tuo circolo, la tua associazione o qualsiasi posto fisico dove giocate a giochi '
     'da tavolo. Una volta creata, puoi gestire sessioni di gioco, soci e una biblioteca di giochi.',
     "Un'associazione rappresenta il tuo circolo, la tua ludoteca, il tuo negozio o qualsiasi posto fisico dove "
     'giocate a giochi da tavolo. Una volta creata, puoi gestire sessioni di gioco, soci e ludoteca.'),
    ('Chi può creare una location?', "Chi può creare un'associazione?"),
    ("Qualsiasi utente registrato può creare una location. Il creatore diventa l'owner e può nominare altri "
     'gestori per aiutarlo ad amministrarlo.',
     "Qualsiasi utente registrato può creare un'associazione. Chi la crea ne diventa il titolare e può nominare "
     'altri gestori che lo aiutino ad amministrarla.'),
    ('Posso avere più gestori per la mia location?', 'Posso avere più gestori per la mia associazione?'),
    ("L'owner della location può aggiungere quanti gestori desidera. I gestori hanno lo stesso accesso "
     "amministrativo dell'owner, tranne che non possono trasferire l'ownership.",
     "Il titolare dell'associazione può aggiungere quanti gestori desidera. I gestori hanno lo stesso accesso "
     'amministrativo del titolare, ma non possono trasferire la titolarità.'),
    # Tables
    ('Un tavolo è una sessione di gioco creata in una location.',
     "Un tavolo è una sessione di gioco creata in un'associazione."),
    ('I soci possono unirsi con un solo tap.', 'I giocatori si iscrivono con un tocco.'),
    ('Members can join with one tap.', 'Players join with one tap.'),
    ('un numero di giocatori esterni — persone che parteciperanno ma',
     'un numero di giocatori esterni, cioè persone che parteciperanno ma'),
    ('a number of external players — people who will', 'a number of external players: people who will'),
    ('Ogni location ha un widget con il calendario live — una singola riga di codice',
     'Ogni associazione ha un widget con il calendario in tempo reale: una sola riga di codice'),
    ('per mostrare le sessioni di gioco in programma e quelle passate in tempo reale.',
     'per mostrare le sessioni di gioco in programma e quelle passate.'),
    ('has a live schedule widget — a single line', 'has a live schedule widget: a single line'),
    # Members
    ("registrata nell'anagrafica del tuo circolo.", 'registrata nel libro soci del tuo circolo.'),
    ('Come funzionano i periodi di tesseramento?', 'Come funzionano i periodi di adesione?'),
    ('uno o più periodi di tesseramento con una data', 'uno o più periodi di adesione, con una data'),
    ('Un socio può richiedere il tesseramento autonomamente?', "Un socio può richiedere l'adesione da solo?"),
    ('Se abiliti le richieste di tesseramento per la tua location, i soci possono inviare una richiesta dalla '
     'pagina pubblica della location.',
     'Se attivi le richieste di adesione per la tua associazione, i soci possono inviare una richiesta dalla sua '
     'pagina pubblica.'),
    # Rankings
    ("si basano sull'attività — principalmente il numero", "si basano sull'attività, principalmente il numero"),
    ('Ogni location può abilitare o disabilitare le classifiche in modo indipendente.',
     'Ogni associazione può attivare o disattivare le classifiche in modo indipendente.'),
    ('based on activity — primarily the number', 'based on activity, primarily the number'),
    ('Le classifiche sono per location o globali?', 'Le classifiche sono per associazione o globali?'),
    ('calcolate per gioco in ogni location. Non esiste una classifica globale unica — ogni circolo',
     'calcolate per gioco in ogni associazione. Non esiste una classifica globale unica: ogni circolo'),
    ('There is no single global leaderboard — each club', 'There is no single global leaderboard: each club'),
]
FIELDS = [f'{name}{suffix}' for name in ('question', 'answer') for suffix in ('', '_it', '_en')]


def review(text):
    for old, new in PASSAGES:
        text = text.replace(old, new)
    return text


def review_faqs(apps, schema_editor):
    for faq in apps.get_model('webapp', 'FAQ').objects.all():
        changed = []
        for field in FIELDS:
            value = getattr(faq, field)
            if value and review(value) != value:
                setattr(faq, field, review(value))
                changed.append(field)
        if changed:
            faq.save(update_fields=changed)


class Migration(migrations.Migration):

    dependencies = [
        ('webapp', '0149_location_manager_roles'),
    ]

    operations = [
        migrations.RunPython(review_faqs, migrations.RunPython.noop),
    ]
