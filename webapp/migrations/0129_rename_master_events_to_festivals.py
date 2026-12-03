import django.db.models.deletion
from django.db import migrations, models

import webapp.fields

OLD_MODELS = ('masterevent', 'mastereventdate', 'mastereventdateparticipant', 'mastereventlinkrequest')


def rename_link_initiator(apps, schema_editor):
    FestivalLinkRequest = apps.get_model('webapp', 'FestivalLinkRequest')
    FestivalLinkRequest.objects.filter(initiated_by='master').update(initiated_by='festival')


def restore_link_initiator(apps, schema_editor):
    FestivalLinkRequest = apps.get_model('webapp', 'FestivalLinkRequest')
    FestivalLinkRequest.objects.filter(initiated_by='festival').update(initiated_by='master')


def rename_permissions(apps, schema_editor, old=True):
    """The content types follow RenameModel on their own, the permissions' codenames do not."""
    Permission = apps.get_model('auth', 'Permission')
    for model in OLD_MODELS:
        new_model = model.replace('masterevent', 'festival')
        source, target = (model, new_model) if old else (new_model, model)
        for action in ('add', 'change', 'delete', 'view'):
            Permission.objects.filter(content_type__app_label='webapp', codename=f'{action}_{source}').update(
                codename=f'{action}_{target}', name=f'Can {action} {target}')


class Migration(migrations.Migration):

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("webapp", "0128_notification_preferences_events"),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="event", name="linked_event_requires_organizer"),
        migrations.RemoveConstraint(model_name="mastereventdate", name="master_event_date_once"),
        migrations.RemoveConstraint(model_name="mastereventdateparticipant", name="master_event_participant_day_once"),
        migrations.RemoveConstraint(model_name="mastereventlinkrequest", name="master_event_link_request_once"),
        migrations.RenameModel("MasterEvent", "Festival"),
        migrations.RenameModel("MasterEventDate", "FestivalDate"),
        migrations.RenameModel("MasterEventDateParticipant", "FestivalDateParticipant"),
        migrations.RenameModel("MasterEventLinkRequest", "FestivalLinkRequest"),
        migrations.RenameField("event", "master_event", "festival"),
        migrations.RenameField("notification", "master_event", "festival"),
        migrations.RenameField("festivaldate", "master_event", "festival"),
        migrations.RenameField("festivaldateparticipant", "master_event_date", "festival_date"),
        migrations.RenameField("festivallinkrequest", "master_event", "festival"),
        migrations.AlterField(
            model_name="festival",
            name="cover",
            field=webapp.fields.ManagedImageField(blank=True, max_side=1200, null=True, upload_to="festival-covers",
                                                  verbose_name="Cover"),
        ),
        migrations.AlterField(
            model_name="festival",
            name="creator",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="owned_festivals", to="webapp.userprofile", verbose_name="Owner"),
        ),
        migrations.AlterField(
            model_name="festival",
            name="managers",
            field=models.ManyToManyField(blank=True, related_name="managed_festivals", to="webapp.userprofile"),
        ),
        migrations.AlterField(
            model_name="festival",
            name="sponsors",
            field=models.ManyToManyField(blank=True, related_name="festivals", to="webapp.sponsor",
                                         verbose_name="Sponsors"),
        ),
        migrations.AlterField(
            model_name="festival",
            name="venue_location",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="festivals_at_venue", to="webapp.location",
                                    verbose_name="Venue location"),
        ),
        migrations.AlterField(
            model_name="festivaldateparticipant",
            name="user_profile",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="festival_registrations",
                                    to="webapp.userprofile"),
        ),
        migrations.AlterField(
            model_name="festivallinkrequest",
            name="created_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="festival_link_requests", to="webapp.userprofile"),
        ),
        migrations.AlterField(
            model_name="festivallinkrequest",
            name="event",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="festival_link_requests",
                                    to="webapp.event"),
        ),
        migrations.AlterField(
            model_name="festivallinkrequest",
            name="initiated_by",
            field=models.CharField(choices=[("festival", "Manifestation"), ("event", "Event")], max_length=10),
        ),
        migrations.AddConstraint(
            model_name="event",
            constraint=models.CheckConstraint(
                condition=models.Q(("festival__isnull", True), ("organizer_location__isnull", False), _connector="OR"),
                name="linked_event_requires_organizer"),
        ),
        migrations.AddConstraint(
            model_name="festivaldate",
            constraint=models.UniqueConstraint(fields=("festival", "date"), name="festival_date_once"),
        ),
        migrations.AddConstraint(
            model_name="festivaldateparticipant",
            constraint=models.UniqueConstraint(fields=("festival_date", "user_profile"),
                                               name="festival_participant_day_once"),
        ),
        migrations.AddConstraint(
            model_name="festivallinkrequest",
            constraint=models.UniqueConstraint(fields=("festival", "event"), name="festival_link_request_once"),
        ),
        migrations.RunPython(rename_link_initiator, restore_link_initiator),
        migrations.RunPython(rename_permissions, lambda apps, schema_editor: rename_permissions(apps, schema_editor, old=False)),
    ]
