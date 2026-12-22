from django.db import migrations

# «Tavoli dell'evento» replaces the switch «Tavoli aperti al pubblico»: the guide to bigger events
# explains it. A paragraph changed in the admin since is left as it is.
CHANGES = {
    'body_it': (
        """## Tavoli aperti al pubblico

I **Tavoli aperti al pubblico** sono già attivi in un evento nuovo: i tavoli si vedono e si prenotano dalla sua pagina, una giornata alla volta. Se non ti servono, spegnili in **Info generali**: i tavoli restano nel programma interno, che vedono solo i gestori.""",
        """## Tavoli dell'evento

I tavoli si vedono e si prenotano dalla pagina dell'evento, una giornata alla volta. In **Info generali → Tavoli dell'evento** scegli chi li prepara:

- **Li preparate voi**: il programma è vostro, e ti ricordiamo l'evento finché non ha tavoli.
- **Li propongono i partecipanti**: è il gioco libero, chi partecipa crea i tavoli e gli altri prenotano un posto.
- **Nessun tavolo prenotabile**: per una fiera o una serata senza prenotazioni. I tavoli che crei restano nel programma interno, che vedono solo i gestori.""",
    ),
    'body_en': (
        """## Tables open to the public

**Tables open to the public** is already on in a new event: the tables can be seen and booked from its page, one day at a time. If you don't need it, turn it off in **General info**: the tables stay in the internal program, which only the managers see.""",
        """## Event tables

The tables can be seen and booked from the event's page, one day at a time. In **General info → Event tables** choose who prepares them:

- **You prepare them**: the program is yours, and we remind you of the event while it has no tables.
- **The participants propose them**: free play, the participants create the tables and the others book a seat.
- **No bookable tables**: for a fair or an evening without bookings. The tables you create stay in the internal program, which only the managers see.""",
    ),
}


def replace(apps, old, new):
    for guide in apps.get_model('webapp', 'Guide').objects.filter(slug='bigger-event'):
        for field, texts in CHANGES.items():
            setattr(guide, field, (getattr(guide, field) or '').replace(texts[old], texts[new]))
        guide.save(update_fields=list(CHANGES))


class Migration(migrations.Migration):

    dependencies = [
        ('webapp', '0149_event_free_play'),
    ]

    operations = [
        migrations.RunPython(lambda apps, _: replace(apps, 0, 1), lambda apps, _: replace(apps, 1, 0)),
    ]
