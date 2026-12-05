from django.db import migrations, models


def chosen_from_inferred(apps, schema_editor):
    """A day inferred from a booking was not chosen; every other one was."""
    EventParticipantDate = apps.get_model('webapp', 'EventParticipantDate')
    EventParticipantDate.objects.filter(inferred_from_booking=True).update(chosen=False)


def inferred_from_chosen(apps, schema_editor):
    EventParticipantDate = apps.get_model('webapp', 'EventParticipantDate')
    EventParticipantDate.objects.filter(chosen=False).update(inferred_from_booking=True)


class Migration(migrations.Migration):
    """Presences on every level say whether the user chose them (services/presence.py): a table's
    seat holds its event's day, an initiative's day its festival's."""

    dependencies = [
        ('webapp', '0122_merge_20261202_0932'),
    ]

    operations = [
        migrations.AddField(
            model_name='eventparticipantdate',
            name='chosen',
            field=models.BooleanField(db_default=True, default=True),
        ),
        migrations.AddField(
            model_name='mastereventdateparticipant',
            name='chosen',
            field=models.BooleanField(db_default=True, default=True),
        ),
        migrations.RunPython(chosen_from_inferred, inferred_from_chosen),
        migrations.RemoveField(
            model_name='eventparticipantdate',
            name='inferred_from_booking',
        ),
    ]
