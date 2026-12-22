from django.db import migrations

# «Chi crea i tavoli» becomes «Permessi dei tavoli», which start from the location's: the guide to
# bigger events says so. A paragraph changed in the admin since is left as it is.
CHANGES = {
    'body_it': (
        """## Chi crea i tavoli

In **Chi crea i tavoli** scegli tra solo i gestori, i gestori e lo staff dei tavoli, o anche i soci, quando i tavoli sono aperti al pubblico.

Lo **staff dei tavoli** sono le persone che aggiungi tu: volontari, dimostratori, master ospiti. Ognuno gestisce i propri tavoli.""",
        """## Permessi dei tavoli

Chi può creare i tavoli e chi può unirsi lo decidono i permessi della tua associazione, anche quando li cambi. Se per questo evento vuoi altro, sceglilo in **Permessi dei tavoli**.

Lo **staff dei tavoli** sono le persone che aggiungi tu: volontari, dimostratori, master ospiti. Creano tavoli qualunque sia il permesso, e ognuno gestisce i propri.""",
    ),
    'body_en': (
        """## Who creates tables

In **Who creates tables** choose between the managers only, the managers and the table staff, or the members too, when the tables are open to the public.

The **table staff** are the people you add: volunteers, demonstrators, guest game masters. Each of them runs their own tables.""",
        """## Table permissions

Your location's permissions decide who can create tables and who can join them, also when you change them. If you want something else for this event, choose it in **Table permissions**.

The **table staff** are the people you add: volunteers, demonstrators, guest game masters. They create tables whatever the permission, and each of them runs their own.""",
    ),
}


def replace(apps, old, new):
    for guide in apps.get_model('webapp', 'Guide').objects.filter(slug='bigger-event'):
        for field, texts in CHANGES.items():
            setattr(guide, field, (getattr(guide, field) or '').replace(texts[old], texts[new]))
        guide.save(update_fields=list(CHANGES))


class Migration(migrations.Migration):

    dependencies = [
        ('webapp', '0152_event_table_permissions'),
    ]

    operations = [
        migrations.RunPython(lambda apps, _: replace(apps, 0, 1), lambda apps, _: replace(apps, 1, 0)),
    ]
