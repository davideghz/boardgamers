from django.db import migrations

# «Chi crea i tavoli» starts from the location's permissions: the guide to bigger events says so. A
# paragraph changed in the admin since is left as it is.
CHANGES = {
    'body_it': (
        "In **Chi crea i tavoli** scegli tra solo i gestori, i gestori e lo staff dei tavoli, o anche i soci, quando i tavoli sono aperti al pubblico.",
        "In **Chi crea i tavoli** l'evento segue i permessi della tua associazione, anche quando cambiano. Se per questo evento vuoi altro, scegli tra solo i gestori, i gestori e lo staff dei tavoli, anche i soci, o chiunque.",
    ),
    'body_en': (
        "In **Who creates tables** choose between the managers only, the managers and the table staff, or the members too, when the tables are open to the public.",
        "In **Who creates tables** the event follows your location's permissions, also when they change. If you want something else for this event, choose between the managers only, the managers and the table staff, the members too, or anyone.",
    ),
}


def replace(apps, old, new):
    for guide in apps.get_model('webapp', 'Guide').objects.filter(slug='bigger-event'):
        for field, texts in CHANGES.items():
            setattr(guide, field, (getattr(guide, field) or '').replace(texts[old], texts[new]))
        guide.save(update_fields=list(CHANGES))


class Migration(migrations.Migration):

    dependencies = [
        ('webapp', '0151_event_tables_as_the_location'),
    ]

    operations = [
        migrations.RunPython(lambda apps, _: replace(apps, 0, 1), lambda apps, _: replace(apps, 1, 0)),
    ]
