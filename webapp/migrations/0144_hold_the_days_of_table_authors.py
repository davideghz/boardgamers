from django.db import migrations


def hold_the_missing_days(apps, schema_editor):
    """The presences a seat should hold and doesn't (services/presence.py): the authors who sat at
    the table they created were added with players.add(), which skipped the seat's signals. Only adds
    the missing rows, unchosen: running it again changes nothing."""
    Player = apps.get_model('webapp', 'Player')
    EventDate = apps.get_model('webapp', 'EventDate')
    EventParticipant = apps.get_model('webapp', 'EventParticipant')
    EventParticipantDate = apps.get_model('webapp', 'EventParticipantDate')
    FestivalDate = apps.get_model('webapp', 'FestivalDate')
    FestivalDateParticipant = apps.get_model('webapp', 'FestivalDateParticipant')

    # Events with an organizer: a seat at a table open to the public holds its day
    event_dates = {(event_id, date): pk
                   for pk, event_id, date in EventDate.objects.values_list('pk', 'event_id', 'date')}
    held = set(EventParticipantDate.objects.values_list('participant__user_profile_id', 'event_date_id'))
    seats = Player.objects.filter(
        user_profile__isnull=False, table__event__organizer_location__isnull=False,
        table__event__status='published', table__event__table_booking_enabled=True,
    ).order_by().values_list('user_profile_id', 'table__event_id', 'table__date').distinct()
    for profile_id, event_id, date in seats:
        event_date_id = event_dates.get((event_id, date))
        if event_date_id and (profile_id, event_date_id) not in held:
            participant, _created = EventParticipant.objects.get_or_create(
                event_id=event_id, user_profile_id=profile_id)
            EventParticipantDate.objects.create(participant=participant, event_date_id=event_date_id, chosen=False)

    # Legacy events without an organizer: a seat registers its player
    legacy = Player.objects.filter(user_profile__isnull=False, table__event__organizer_location__isnull=True,
                                   table__event__isnull=False)
    registered = set(EventParticipant.objects.values_list('event_id', 'user_profile_id'))
    for event_id, profile_id in legacy.order_by().values_list('table__event_id', 'user_profile_id').distinct():
        if (event_id, profile_id) not in registered:
            EventParticipant.objects.create(event_id=event_id, user_profile_id=profile_id)

    # Festivals: a presence at a published initiative holds the festival's day
    festival_dates = {(festival_id, date): pk for pk, festival_id, date in FestivalDate.objects.values_list(
        'pk', 'festival_id', 'date')}
    present = set(FestivalDateParticipant.objects.values_list('user_profile_id', 'festival_date_id'))
    presences = EventParticipantDate.objects.filter(
        participant__event__festival__isnull=False, participant__event__status='published',
    ).order_by().values_list('participant__user_profile_id', 'participant__event__festival_id',
                             'event_date__date').distinct()
    for profile_id, festival_id, date in presences:
        festival_date_id = festival_dates.get((festival_id, date))
        if festival_date_id and (profile_id, festival_date_id) not in present:
            FestivalDateParticipant.objects.create(festival_date_id=festival_date_id, user_profile_id=profile_id,
                                                   chosen=False)
            present.add((profile_id, festival_date_id))


class Migration(migrations.Migration):

    dependencies = [
        ('webapp', '0143_member_constraints_and_onboarding_models'),
    ]

    operations = [
        migrations.RunPython(hold_the_missing_days, migrations.RunPython.noop),
    ]
