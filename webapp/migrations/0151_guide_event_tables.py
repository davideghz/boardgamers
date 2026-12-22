from django.db import migrations, models

# An event has tables or not, instead of tables open to the public or internal: the guide to bigger
# events says so. A paragraph changed in the admin since is left as it is.
CHANGES = {
    'body_it': (
        """## Tavoli aperti al pubblico

I **Tavoli aperti al pubblico** sono già attivi in un evento nuovo: i tavoli si vedono e si prenotano dalla sua pagina, una giornata alla volta. Se non ti servono, spegnili in **Info generali**: i tavoli restano nel programma interno, che vedono solo i gestori.""",
        """## Tavoli

I **Tavoli** sono già attivi in un evento nuovo: si vedono e si prenotano dalla sua pagina, una giornata alla volta. Se l'evento non ne ha, spegnili in **Info generali**.""",
    ),
    'body_en': (
        """## Tables open to the public

**Tables open to the public** is already on in a new event: the tables can be seen and booked from its page, one day at a time. If you don't need it, turn it off in **General info**: the tables stay in the internal program, which only the managers see.""",
        """## Tables

**Tables** are already on in a new event: they can be seen and booked from its page, one day at a time. If the event has none, turn them off in **General info**.""",
    ),
}


def replace(apps, old, new):
    for guide in apps.get_model('webapp', 'Guide').objects.filter(slug='bigger-event'):
        for field, texts in CHANGES.items():
            setattr(guide, field, (getattr(guide, field) or '').replace(texts[old], texts[new]))
        guide.save(update_fields=list(CHANGES))


class Migration(migrations.Migration):

    dependencies = [
        ('webapp', '0150_review_faq_texts'),
    ]

    operations = [
        migrations.RunPython(lambda apps, _: replace(apps, 0, 1), lambda apps, _: replace(apps, 1, 0)),
        # Its help text only, no change to the database
        migrations.AlterField(
            model_name='event',
            name='participation_enabled',
            field=models.BooleanField(
                db_default=True, default=True, verbose_name='Participation',
                help_text="On: people say they attend with «Attend» on the event page. "
                          "Off: the page only informs; the event's tables can still be booked."),
        ),
    ]
